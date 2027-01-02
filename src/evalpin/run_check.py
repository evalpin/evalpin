"""The ``check`` pipeline: replay the recordings, score them, and apply the gate (#13).

``evaluate`` is the one scoring path. ``check`` and ``record`` both call it, so a score that
``record`` writes is the score that ``check`` calculates. Nothing here opens a socket or calls a
provider. The reports are the only files that ``check`` writes.
"""

import contextlib
import os
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

from evalpin import baseref, grade_changes, paths, scorefile, weaker_gate
from evalpin.check_result import (
    CheckResult,
    JudgeGrade,
    Move,
    Note,
    NoteKind,
    Reply,
    ReplyChange,
    StaleRecording,
    SuiteResult,
    WeakerGate,
    WeakerKind,
)
from evalpin.check_styled import check_lines
from evalpin.config import (
    Case,
    FakeProviderConfig,
    LlmRubricGraderConfig,
    Project,
    ProviderConfig,
    SuiteConfig,
    SuiteFiles,
    load_project,
)
from evalpin.errors import (
    BaseRefError,
    ConfigError,
    ConfigIssue,
    Findings,
    KeyMaterialError,
    UsageError,
    internal_error_line,
)
from evalpin.graders.deterministic import build_grader
from evalpin.graders.rubric import (
    Grade,
    InvalidGradeError,
    LlmRubricGrader,
    find_limit,
    grade_fix,
    recorded_options,
)
from evalpin.keys import build_key_material, request_key
from evalpin.messages import JsonValue, Message
from evalpin.recordings import (
    NO_VALID_GRADE,
    REQUEST_CHANGED,
    Fresh,
    Missing,
    RecordingReadError,
    Stale,
    Status,
    classify,
    find_orphans,
    parse_recording,
)
from evalpin.render import make_environment, render_suite
from evalpin.report_files import SUMMARY_VARIABLE, ReportFiles, standard_output
from evalpin.scoring import (
    GatedMetric,
    MetricScore,
    NotCompared,
    UnscoredMetric,
    apply_gate,
    gate_units,
    metric_score,
    score_replies,
)
from evalpin.stale import find_changes
from evalpin.styled import PLAIN, Look
from evalpin.text import count, one_line, path_list

RECORD_HINT = "Run `evalpin record`, then commit the files in .evalpin/."
INVALID_GRADE_HINT = (
    "A grade has no valid score. {fix} "
    "Then run `evalpin record`, and commit the files in .evalpin/. "
    "You pay for this grade again, and for each grade of the grader after a changed rubric, "
    "model, or param."
)
WRITE_HINT = "Run `evalpin check --write-scores`, then commit .evalpin/scores.json."


# ---------------------------------------------------------------- the recordings and the scores


@dataclass(frozen=True, slots=True)
class PreparedCase:
    """One case with its rendered request, its key, and the path of its recording."""

    suite: SuiteConfig
    provider: ProviderConfig
    case: Case
    messages: tuple[Message, ...]
    material: dict[str, JsonValue]
    request_key: str
    path: Path

    @property
    def label(self) -> str:
        """Return ``<suite>/<case id>``."""
        return f"{self.suite.name}/{self.case.id}"


@dataclass(frozen=True, slots=True)
class PreparedGrade:
    """The request to the judge for one reply, its key, and the path of its recording."""

    case: PreparedCase
    grader: LlmRubricGrader
    reply: str
    messages: tuple[Message, ...]
    material: dict[str, JsonValue]
    request_key: str
    path: Path

    @property
    def name(self) -> str:
        """Return ``<case id>.<grader id>``, the name of the recording."""
        return grade_name(self.case.case.id, self.grader.grader_id)

    @property
    def metric(self) -> str:
        """Return ``<suite>/<grader id>``."""
        return f"{self.case.suite.name}/{self.grader.grader_id}"

    @property
    def label(self) -> str:
        """Return ``<suite>/<case id>.<grader id>``."""
        return f"{self.case.suite.name}/{self.name}"


@dataclass(frozen=True, slots=True)
class EvaluatedCase:
    """One case and the status of its recording."""

    prepared: PreparedCase
    status: Status


@dataclass(frozen=True, slots=True)
class EvaluatedGrade:
    """The status of the recording of one grade, and the grade if it is valid.

    ``invalid`` says why the recorded answer has no valid score. The status is then stale.
    """

    prepared: PreparedGrade
    status: Status
    grade: Grade | None = None
    invalid: InvalidGradeError | None = None


@dataclass(frozen=True, slots=True)
class Evaluation:
    """The status of every case, and the metrics of each suite that has only fresh recordings.

    ``grades`` has the grades of the judges for each fresh reply. The other replies are not known.
    """

    cases: tuple[EvaluatedCase, ...]
    metrics: tuple[MetricScore, ...]
    grades: tuple[EvaluatedGrade, ...] = ()

    @property
    def recordings(self) -> tuple[EvaluatedCase | EvaluatedGrade, ...]:
        """Return the cases in config order, and then the grades."""
        return (*self.cases, *self.grades)

    @property
    def scored_suites(self) -> tuple[str, ...]:
        """Return the names of the suites that have scores, in config order."""
        return tuple(dict.fromkeys(metric.suite for metric in self.metrics))


@contextlib.contextmanager
def _key_of(where: str) -> Iterator[None]:
    """Name the case or the grade in the error of a request that has no key."""
    try:
        yield
    except KeyMaterialError as exc:
        what = "the request has no valid key"
        raise KeyMaterialError(what, where=where, why=exc.what) from exc


def prepare(project: Project) -> tuple[PreparedCase, ...]:
    """Render each case of the project and calculate its request key. Read no recording.

    Raise ``ConfigError`` with the render issues of all suites, or ``KeyMaterialError``.
    """
    environment = make_environment()
    rendered: list[tuple[SuiteFiles, tuple[tuple[Message, ...], ...]]] = []
    issues: list[ConfigIssue] = []
    for files in project.suites:
        try:
            rendered.append((files, render_suite(environment, files)))
        except ConfigError as exc:
            issues.extend(exc.issues)
    if issues:
        raise ConfigError(issues)
    prepared: list[PreparedCase] = []
    for files, suite_messages in rendered:
        suite = files.suite
        provider = project.loaded.config.providers[suite.provider]
        for case, messages in zip(files.cases, suite_messages, strict=True):
            with _key_of(f"{suite.name}/{case.id}"):
                material = build_key_material(suite, provider, messages)
                key = request_key(material)
            path = paths.recording_path(project.loaded.root, suite.name, case.id)
            prepared.append(PreparedCase(suite, provider, case, messages, material, key, path))
    return tuple(prepared)


def grade_name(case_id: str, grader_id: str) -> str:
    """Return the name of the recording of a grade. No id has a dot, so it is never a case id."""
    return f"{case_id}.{grader_id}"


def judges_of(project: Project, suite: SuiteConfig) -> list[LlmRubricGrader]:
    """Return the graders of the suite that need a judge."""
    providers = project.loaded.config.providers
    return [LlmRubricGrader(config, providers[config.provider]) for config in suite.judges]


def prepare_grades(project: Project, case: PreparedCase, reply: str) -> list[PreparedGrade]:
    """Build the request to each judge of the suite for one reply. Read no recording."""
    prepared: list[PreparedGrade] = []
    for grader in judges_of(project, case.suite):
        name = grade_name(case.case.id, grader.grader_id)
        with _key_of(f"{case.suite.name}/{name}"):
            messages = grader.messages(case.case, case.messages, reply)
            material = grader.key_material(messages)
            key = request_key(material)
        path = paths.recording_path(project.loaded.root, case.suite.name, name)
        prepared.append(PreparedGrade(case, grader, reply, messages, material, key, path))
    return prepared


def evaluate_grade(prepared: PreparedGrade) -> EvaluatedGrade:
    """Compare a grade with its recording, and read the score from the recorded answer."""
    status = classify(prepared.path, prepared.request_key)
    if not isinstance(status, Fresh):
        return EvaluatedGrade(prepared, status)
    answer = status.recording.response
    try:
        grade = prepared.grader.grade(answer.text, prepared.reply, answer.finish_reason)
    except InvalidGradeError as exc:
        stale = Stale(f"{NO_VALID_GRADE}: {exc.problem}", status.recording)
        return EvaluatedGrade(prepared, stale, invalid=exc)
    return EvaluatedGrade(prepared, status, grade)


def evaluate(project: Project) -> Evaluation:
    """Compare every case with its recording, and score each suite that has only fresh recordings.

    A suite with a stale or missing recording gets no metrics, because partial scores can
    mislead. This function reads recordings and writes nothing.
    """
    cases = tuple(
        EvaluatedCase(prepared, classify(prepared.path, prepared.request_key))
        for prepared in prepare(project)
    )
    replies = [
        (x.prepared, x.status.recording.response.text) for x in cases if isinstance(x.status, Fresh)
    ]
    grades = tuple(
        evaluate_grade(prepared)
        for case, reply in replies
        for prepared in prepare_grades(project, case, reply)
    )
    metrics = [
        metric
        for files in project.suites
        for metric in _suite_metrics(
            files,
            [(case.case, reply) for case, reply in replies if case.suite.name == files.suite.name],
            [item for item in grades if item.prepared.case.suite.name == files.suite.name],
        )
    ]
    return Evaluation(cases, tuple(metrics), grades)


def _suite_metrics(
    files: SuiteFiles, replies: Sequence[tuple[Case, str]], grades: Sequence[EvaluatedGrade]
) -> Iterator[MetricScore]:
    """Score a suite. There is no metric if a reply or a grade of the suite is not there."""
    suite = files.suite
    if len(replies) != len(files.cases) or any(item.grade is None for item in grades):
        return
    for config in suite.graders:
        if isinstance(config, LlmRubricGraderConfig):
            own = [item for item in grades if item.prepared.grader.grader_id == config.id]
            scores = [(item.prepared.case.case.id, item.grade.score) for item in own if item.grade]
            yield metric_score(suite.name, own[0].prepared.grader, scores, config.gate)
        else:
            grader = build_grader(config)
            found = score_replies(suite.name, grader, replies)
            ids = [case.id for case, _ in replies]
            yield metric_score(suite.name, grader, list(zip(ids, found, strict=True)), config.gate)


# ---------------------------------------------------------------- the base branch


@dataclass(frozen=True, slots=True)
class Base:
    """What ``check`` knows about the base branch. ``commit`` is ``None`` for no base ref."""

    commit: baseref.BaseCommit | None = None
    path: str = ""
    scores: scorefile.ScoreFile | None = None
    changed: tuple[baseref.ChangedRecording, ...] = ()
    changed_cases: tuple[str, ...] = ()

    def entry(self, metric: MetricScore) -> scorefile.MetricEntry | None:
        """Return the metric in the score file of the base."""
        suite = None if self.scores is None else self.scores.suites.get(metric.suite)
        return None if suite is None else suite.metrics.get(metric.grader_id)


def read_base(project: Project, ref: str | None, suites: Sequence[str] = ()) -> Base:
    """Read the base score file and the lists of changed files from the base ref.

    ``suites`` limits the changed recordings to these suites. Empty means all recordings. The
    changed cases files are always those of the suites in ``project``.
    Raise an ``EvalpinError`` with exit code 2 if the ref does not resolve, git fails, or the
    file cannot be read. ``scores`` is ``None`` only if the ref resolves and has no such file.
    """
    if ref is None:
        return Base()
    root = project.loaded.root
    commit = baseref.resolve_commit(root, ref)  # one time: all reads use this commit
    found = baseref.read_base_score_file(root, commit)
    scores = None
    if found.content is not None:
        scores = scorefile.parse_base_score_file(found.content, where=f"{found.path} on {ref}")
    cases_files = dict.fromkeys(
        name for files in project.suites for name in paths.with_links(root, files.suite.cases)
    )
    # First the recordings that a case uses, and of these the old files. The printed list is cut, so
    # a pull request that adds many files must not hide an edited reply.
    used = {
        paths.recording_path(Path(), files.suite.name, name).as_posix()
        for files in project.suites
        for name in _recording_names(files)
    }
    changed = sorted(
        baseref.changed_recordings(root, commit, suites),
        key=lambda c: (c.project_path not in used, c.status == "A", c.path),
    )
    changed_cases = baseref.changed_files(root, commit, list(cases_files))
    return Base(commit, found.path, scores, tuple(changed), changed_cases)


def gate_metrics(metrics: Sequence[MetricScore], base: Base) -> tuple[GatedMetric, ...]:
    """Apply the gate to each metric. ``max_drop`` needs a base score of the same grader."""
    if base.commit is None:
        return tuple(GatedMetric(metric, None, NotCompared.NO_BASE_REF) for metric in metrics)
    return tuple(
        apply_gate(
            metric,
            base_e4=None if (entry := base.entry(metric)) is None else entry.score_e4,
            base_fingerprint=None if entry is None else entry.grader_fingerprint,
        )
        for metric in metrics
    )


@dataclass(frozen=True, slots=True)
class _ChangedReply:
    """A case with its reply on the base and its reply now.

    ``change`` has the change of the score for each deterministic grader, and ``points`` for each
    judge. Above 0 is better. ``unknown``: a grader did not compare the replies.
    """

    case: PreparedCase
    before: str
    after: str
    points: Mapping[str, int]
    change: dict[str, Fraction] = field(default_factory=dict)

    def result(self, *, unknown: bool) -> ReplyChange:
        """Return the first word that applies. A deterministic grader comes before a judge."""
        worse = [grader for grader, delta in self.change.items() if delta < 0]
        lower = [grader for grader, delta in self.points.items() if delta < 0]
        words = (
            (bool(worse), Move.WORSE),
            (bool(lower), Move.WORSE_GRADE),
            (unknown, Move.NOT_COMPARED),  # so a score can be worse
            (any(delta > 0 for delta in self.change.values()), Move.BETTER),
            (any(delta > 0 for delta in self.points.values()), Move.BETTER_GRADE),
        )
        move = next((move for applies, move in words if applies), Move.OTHER)
        return ReplyChange(self.case.label, move, self.before, self.after, (*worse, *lower))


def _reply_changes(
    project: Project,
    evaluation: Evaluation,
    base: Base,
    judged: Mapping[str, Mapping[str, int]],
) -> tuple[tuple[ReplyChange, ...], list[Note]]:
    """Compare each reply with the reply on the base. The graders and cases of this run score both.

    ``judged`` has the change in points of each judge that graded both replies of a case.
    This is information, and it has no effect on the gate. So a base recording that cannot be read
    or scored is a notice, and not an error.
    """
    if base.commit is None:
        return (), []
    root = project.loaded.root
    old_files = {change.project_path for change in base.changed if change.status != "A"}
    cases = {
        file: (item.prepared, item.status.recording.response.text)
        for item in evaluation.cases
        if isinstance(item.status, Fresh)
        and (file := item.prepared.path.relative_to(root).as_posix()) in old_files
    }
    try:
        contents = baseref.read_base_files(root, base.commit, cases)
    except BaseRefError as exc:
        return (), [_notice(f"the replies on the base are not known: {exc.what}")]
    suites: dict[str, list[_ChangedReply]] = {}
    unknown: list[str] = []
    for file, (case, after) in cases.items():
        try:
            before = parse_recording(contents[file]).response.text
        except (KeyError, RecordingReadError):
            unknown.append(case.label)
            continue
        if before != after:
            points = judged.get(case.label, {})
            reply = _ChangedReply(case, before, after, points)
            suites.setdefault(case.suite.name, []).append(reply)
    changes: list[ReplyChange] = []
    notes: list[Note] = []
    known = {(x.suite, x.grader_id): dict(x.case_scores) for x in evaluation.metrics}
    for replies in suites.values():
        stopped = _score_changes(replies, known, notes)
        judges = {judge.id for judge in replies[0].case.suite.judges}
        changes += [x.result(unknown=stopped or not judges <= x.points.keys()) for x in replies]
    if unknown:
        notes.append(_notice(f"the replies on the base are not known {path_list(unknown)}"))
    order = list(Move)
    return tuple(sorted(changes, key=lambda change: order.index(change.move))), notes


def _score_changes(
    replies: Sequence[_ChangedReply],
    known: Mapping[tuple[str, str], Mapping[str, Fraction]],
    notes: list[Note],
) -> bool:
    """Score the old and the new replies of one suite with each grader that is no judge.

    A higher score is better, but not if ``max`` is the only limit of the grader. A grader that
    stops at a limit gives a notice. Return whether this occurred. ``known`` has the scores of the new
    replies, but not for a suite with a stale or missing recording.
    """
    suite, stopped = replies[0].case.suite, False
    before = [(x.case.case, x.before) for x in replies]
    after = [(x.case.case, x.after) for x in replies]
    for config in suite.graders:
        if isinstance(config, LlmRubricGraderConfig):
            continue  # see ``points``
        gate = gate_units(config.gate)
        sign = -1 if gate is not None and gate.lower_is_better else 1
        try:
            new = known.get((suite.name, config.id))
            texts = before if new else before + after
            scores = score_replies(suite.name, build_grader(config), texts)
        except UsageError as exc:
            where = f"{suite.name}/{config.id}"
            notes.append(_notice(f"{where}: the replies on the base are not compared: {exc.what}"))
            stopped = True
            continue
        if new:
            scores += [new[case.id] for case, _ in after]
        for reply, old, now in zip(replies, scores, scores[len(replies) :], strict=False):
            reply.change[config.id] = sign * (now - old)
    return stopped


@dataclass(frozen=True, slots=True)
class _JudgeChange:
    """What is different in a judge. ``same_judge``: only its ``pass_at`` is different."""

    text: str
    same_judge: bool


def _judge_changes(
    project: Project,
    gated: Sequence[GatedMetric],
    base: Base,
    grades: grade_changes.Comparison,
) -> dict[str, _JudgeChange]:
    """Explain each judge that is different from the base. The key is the name of the metric.

    The gate can be weaker with a new ``pass_at``, so a reviewer must see it. The score file of the
    base has only the fingerprint. The other options come from this run, or from a grade on the base.
    """
    judges = {
        f"{files.suite.name}/{judge.grader_id}": judge
        for files in project.suites
        for judge in judges_of(project, files.suite)
    }
    found: dict[str, _JudgeChange] = {}
    for item in gated:
        name, entry = item.label, base.entry(item.metric)
        if name not in judges or item.not_compared is not NotCompared.GRADER_CHANGED or not entry:
            continue
        judge, now = judges[name], judges[name].limit
        fingerprint = entry.grader_fingerprint
        old = find_limit(fingerprint, judge.grader_id, judge.fingerprint_data())
        same_judge = old is not None
        if old is None and name in grades.old_judges:
            with contextlib.suppress(KeyMaterialError, RecursionError):
                options = recorded_options(grades.old_judges[name])
                old = find_limit(fingerprint, judge.grader_id, options)
        if old is not None:
            limit = now.change_from(old)
        else:
            limit = f"now {now.text()}, the old value is not known" if now.pass_at else ""
        texts = (grades.changed_parts.get(name), f"pass_at: {limit}" if limit else "")
        found[name] = _JudgeChange("; ".join(filter(None, texts)), same_judge)
    return found


# ---------------------------------------------------------------- notes


def _notice(text: str) -> Note:
    return Note(NoteKind.NOTICE, text)


def _warning(text: str) -> Note:
    return Note(NoteKind.WARNING, text)


def _base_notes(
    base: Base,
    gated: Sequence[GatedMetric],
    judges: Mapping[str, _JudgeChange],
    replies: Sequence[ReplyChange],
) -> Iterator[Note]:
    """Yield a visible note for each comparison with the base that does not or cannot occur."""
    if base.commit is None:
        yield _notice(baseref.NO_BASE_REF_NOTICE)
        return
    if base.commit.is_head:
        yield _notice(baseref.same_commit_notice(base.commit.ref))
    if base.scores is None:
        yield _warning(baseref.missing_base_file_warning(base.path, base.commit.ref))
        return
    for item in gated:
        skipped = "; `max_drop` is not checked" if item.max_drop_skipped else ""
        if item.not_compared is NotCompared.GRADER_CHANGED:
            text = judges[item.label].text if item.label in judges else ""
            parts = f" ({text})" if text else ""
            yield _warning(
                f"{item.label}: grader changed{parts}; the scores are not comparable{skipped}"
            )
        elif skipped:
            yield _warning(f"{item.label}: {item.not_compared}{skipped}")
    for name, judge in judges.items():
        # With only a new ``pass_at``, it is the same judge, so its points are comparable.
        suite = f"{name.partition('/')[0]}/"
        changed = sum(change.label.startswith(suite) for change in replies)
        if changed and not judge.same_judge:
            what = count(changed, "reply", "replies")
            text = f"{name}: the grader and {what} changed together; no comparison shows"
            yield _warning(f"{text} if the replies are worse")


def _cases_notes(
    base: Base, gated: Sequence[GatedMetric], weaker: Sequence[WeakerGate]
) -> Iterator[Note]:
    """Yield a note for each sign that the cases are not those of the base score.

    Removed cases, easy new cases, and a changed ``expected`` value can all increase a score. There
    is no note about the number of cases if the removed cases in ``weaker`` explain it completely.
    With new cases too, the note stays, because ``weaker`` does not show them.
    """
    left = {item.suite: item.now for item in weaker if item.kind is WeakerKind.CASES}
    for metric in (item.metric for item in gated):
        entry, now = base.entry(metric), metric.case_count
        if entry is not None and entry.case_count != now != left.get(metric.suite):
            text = f"{metric.label}: the number of cases changed"
            yield _warning(f"{text}: base {entry.case_count}, now {now}")
    # One note for each file. A list with a limit can hide a file behind new files.
    yield from (_notice(f"cases file changed: {path}") for path in base.changed_cases)


def _project_notes(project: Project, not_checked: Sequence[str]) -> Iterator[Note]:
    """Yield a notice for suites that are not checked, and for each judge that is no model."""
    config = project.loaded.config
    if not_checked:
        checked = f"{len(project.suites)} of {len(config.suites)} suites checked"
        yield _notice(f"{checked}; not checked {path_list(not_checked)}")
    for suite in (files.suite for files in project.suites):
        if isinstance(config.providers[suite.provider], FakeProviderConfig):
            continue
        for judge in suite.judges:
            if isinstance(config.providers[judge.provider], FakeProviderConfig):
                text = "the judge is a `fake` provider, and not a model"
                yield _notice(f"{suite.name}/{judge.id}: {text}")


def _finish_reason_notes(evaluation: Evaluation) -> Iterator[Note]:
    """Yield a notice with the replies that did not end in the normal way, for example a cut one.

    ``null`` is not counted, because a provider can leave the reason out.
    """
    labels = [
        item.prepared.label
        for item in evaluation.cases
        if isinstance(item.status, Fresh)
        and item.status.recording.response.finish_reason not in (None, "stop")
    ]
    if labels:
        yield _notice(f"replies with a `finish_reason` that is not `stop` {path_list(labels)}")


# ---------------------------------------------------------------- orphans


def _recording_names(files: SuiteFiles) -> list[str]:
    """Return the name of each recording that the suite uses, without ``.json``."""
    names = [case.id for case in files.cases]
    names += [grade_name(case.id, j.id) for case in files.cases for j in files.suite.judges]
    return names


def removed_suite_dirs(project: Project) -> list[Path]:
    """Return the recording folders of suites that are not in the config, sorted.

    Call ``find_orphans`` for the suites of the config first. It refuses a symbolic link in the
    place of ``.evalpin`` or ``recordings``.
    """
    config_names = {suite.name for suite in project.loaded.config.suites}
    folder = paths.recordings_root(project.loaded.root)
    try:
        with os.scandir(folder) as entries:
            names = [entry.name for entry in entries if entry.is_dir(follow_symlinks=False)]
    except (FileNotFoundError, NotADirectoryError):
        return []
    return [folder / x for x in sorted(names) if x not in config_names and not x.startswith(".")]


def orphan_recordings(project: Project, *, all_suites: bool) -> list[Path]:
    """Return the recordings that no case of the config uses.

    Without ``all_suites``, only the folders of the suites in ``project`` count. ``OSError``: a
    folder cannot be listed.
    """
    folder = paths.recordings_root(project.loaded.root)
    orphans = [
        path
        for files in project.suites
        for path in find_orphans(folder / files.suite.name, _recording_names(files))
    ]
    for removed in removed_suite_dirs(project) if all_suites else ():
        orphans.extend(find_orphans(removed, ()))
    return orphans


def _orphans(project: Project, *, all_suites: bool) -> tuple[tuple[str, ...] | None, list[Note]]:
    """Return the recordings that no case of the config uses, and a notice with them.

    Orphans do not change the exit code. So a folder that cannot be listed gives a notice too,
    and not an error. The list is then ``None``.
    """
    try:
        orphans = orphan_recordings(project, all_suites=all_suites)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        text = f"the orphan recordings are not known; a folder cannot be read: {reason}"
        return None, [_notice(text)]
    names = tuple(path.relative_to(project.loaded.root).as_posix() for path in orphans)
    return names, [_notice(f"orphan recordings {path_list(names)}")] if names else []


# ---------------------------------------------------------------- the score file


def score_file_name(root: Path) -> str:
    """Return the name of the score file for an error."""
    return f"score file {paths.score_file_path(root).relative_to(root).as_posix()}"


def write_scores(root: Path, new: scorefile.ScoreFile) -> bool:
    """Write the score file if a compared field changed. Return whether it changed."""
    try:
        return scorefile.write_if_changed(paths.score_file_path(root), new)
    except OSError as exc:
        raise paths.cannot_write(score_file_name(root), exc) from None


def new_score_file(
    project: Project, metrics: Sequence[MetricScore], old: scorefile.ScoreFile | None
) -> scorefile.ScoreFile:
    """Return the score file with these metrics. The other suites of the config keep their entry."""
    names = [suite.name for suite in project.loaded.config.suites]
    return scorefile.updated(old, scorefile.from_metrics(metrics), config_suites=names)


def _read_scores(
    project: Project, evaluation: Evaluation, *, replace: bool
) -> scorefile.ScoreFile | None:
    """Read the score file. With ``replace``, a damaged file is the same as no file.

    ``replace`` needs new scores for all suites of the config. If not, the entries that only the
    damaged file has would go.
    """
    try:
        return scorefile.read_score_file(paths.score_file_path(project.loaded.root))
    except scorefile.ScoreFileError:
        if replace and len(evaluation.scored_suites) == len(project.loaded.config.suites):
            return None
        raise


def _new_scores(
    project: Project, evaluation: Evaluation, committed: scorefile.ScoreFile | None
) -> tuple[scorefile.ScoreFile | None, list[Note]]:
    """Return the file that ``--write-scores`` must write, if it changes, and the notices."""
    if committed is None and not evaluation.metrics:
        return None, []
    new = new_score_file(project, evaluation.metrics, committed)
    old = new.suites.keys() - set(evaluation.scored_suites)
    kept = [files.suite.name for files in project.suites if files.suite.name in old]
    reason = "the score file keeps the old scores, because a recording is stale or missing"
    notes = [_notice(f"{reason} {path_list(kept)}")] if kept else []
    if committed is not None and committed.suites == new.suites:
        return None, notes
    text = "the new scores differ from .evalpin/scores.json"
    return new, [*notes, _notice(f"{text}. The last step of this run writes the file.")]


# ---------------------------------------------------------------- the result


def _stale_recording(prepared: PreparedCase | PreparedGrade, status: Stale) -> StaleRecording:
    """Return the reason, and for a changed request also the changed fields."""
    old = status.recording
    changed = old is not None and status.reason == REQUEST_CHANGED
    return StaleRecording(
        prepared.label,
        status.reason,
        find_changes(old.key_material, prepared.material) if old and changed else (),
        None if old is None else old.request_key,
        prepared.request_key,
    )


def _suite_result(
    files: SuiteFiles, evaluation: Evaluation, gated: Mapping[str, GatedMetric]
) -> SuiteResult:
    """Return a selected suite with every metric in config order, also those with no score."""
    suite = files.suite
    grades: dict[str, dict[str, JudgeGrade]] = {judge.id: {} for judge in suite.judges}
    for item in evaluation.grades:
        of = item.prepared
        if of.case.suite.name == suite.name and (grade := grade_changes.judge_grade(item)):
            grades[of.grader.grader_id][of.case.case.id] = grade
    replies = {
        x.prepared.case.id: Reply(
            x.prepared.messages[-1].content,
            x.prepared.case.expected,
            x.status.recording.response.text,
        )
        for x in evaluation.cases
        if x.prepared.suite.name == suite.name and isinstance(x.status, Fresh)
    }
    return SuiteResult(
        suite.name,
        len(files.cases),
        tuple(
            gated.get(f"{suite.name}/{grader.id}")
            or UnscoredMetric(suite.name, grader.id, gate_units(grader.gate))
            for grader in suite.graders
        ),
        replies,
        len(suite.judges),
        grades,
        frozenset(grader.id for grader in suite.graders if grader.type == "regex"),
    )


def _differences(
    project: Project,
    evaluation: Evaluation,
    committed: scorefile.ScoreFile | None,
    *,
    all_suites: bool,
) -> tuple[str, ...]:
    """Compare the score file with the scored suites, and with old ones that left the config."""
    names = list(evaluation.scored_suites)
    if all_suites and committed is not None:
        known = {suite.name for suite in project.loaded.config.suites}
        names += [name for name in committed.suites if name not in known]
    if not names:
        return ()
    return scorefile.differences(
        committed, scorefile.from_metrics(evaluation.metrics), suites=names
    )


def _fix(evaluation: Evaluation, *, stale: bool, differences: Collection[str]) -> str | None:
    """Return the next step if the recordings or the score file are not up to date."""
    invalid = [grade.invalid.fix for grade in evaluation.grades if grade.invalid is not None]
    if invalid:
        return INVALID_GRADE_HINT.format(fix=grade_fix(invalid))
    if stale:
        return RECORD_HINT
    return WRITE_HINT if differences else None


def collect(
    project: Project, suites: Sequence[str], ref: str | None, *, new_scores: bool = False
) -> CheckResult:
    """Compare and score the project, and return all facts. This function prints and writes nothing.

    With ``new_scores``, the result has the score file to write, and no differences from the old one.
    """
    all_suites = not suites
    evaluation = evaluate(project)
    committed = _read_scores(project, evaluation, replace=new_scores)
    new, write_notes, differences = None, list[Note](), tuple[str, ...]()
    if new_scores:
        new, write_notes = _new_scores(project, evaluation, committed)
    else:
        differences = _differences(project, evaluation, committed, all_suites=all_suites)
    base = read_base(project, ref, suites)
    gated = gate_metrics(evaluation.metrics, base)
    changed = {change.project_path for change in base.changed}
    root = project.loaded.root
    grades = grade_changes.compare(
        root,
        base.commit,
        evaluation.grades,
        [x for x in evaluation.grades if x.prepared.path.relative_to(root).as_posix() in changed],
    )
    replies, reply_notes = _reply_changes(project, evaluation, base, grades.new_replies)
    if grades.problem is not None:
        reply_notes.append(_notice(f"the grades on the base are not known: {grades.problem}"))
    weaker, weaker_notes = None, list[Note]()
    if base.commit is not None and base.scores is not None:
        found = weaker_gate.compare(project, base.commit, base.scores)
        weaker = found.weaker
        weaker_notes = [_notice(f"removed: {name}") for name in found.removed]
        if found.problem is not None:
            weaker_notes.append(_notice(f"the removed cases are not known: {found.problem}"))
    orphans, orphan_notes = _orphans(project, all_suites=all_suites)
    selected = {files.suite.name for files in project.suites}
    names = [suite.name for suite in project.loaded.config.suites]
    not_checked = tuple(name for name in names if name not in selected)
    judges = _judge_changes(project, gated, base, grades)
    stale = tuple(
        _stale_recording(item.prepared, item.status)
        for item in evaluation.recordings
        if isinstance(item.status, Stale)
    )
    missing = tuple(
        x.prepared.label for x in evaluation.recordings if isinstance(x.status, Missing)
    )
    by_name = {item.label: item for item in gated}
    return CheckResult(
        suites=tuple(_suite_result(files, evaluation, by_name) for files in project.suites),
        base_ref=ref,
        stale=stale,
        missing=missing,
        differences=differences,
        changed=None if base.commit is None else base.changed,
        notes=(
            *_base_notes(base, gated, judges, replies),
            *map(_warning, grades.warnings),
            *_cases_notes(base, gated, weaker or ()),
            *reply_notes,
            *weaker_notes,
            *_project_notes(project, not_checked),
            *_finish_reason_notes(evaluation),
            *orphan_notes,
            *write_notes,
        ),
        fix=_fix(evaluation, stale=bool(stale or missing), differences=differences),
        reply_changes=replies,
        orphans=orphans,
        not_checked=not_checked,
        new_scores=new,
        grades=grades.review,
        weaker=weaker,
    )


def run_check(
    *,
    config: Path,
    suites: Sequence[str],
    base_ref: str | None,
    report_md: Path | None,
    report_json: Path | None = None,
    write_scores: bool = False,
    emit: Callable[[str], None],
    environ: Mapping[str, str] | None = None,
    look: Look = PLAIN,
    annotate: Callable[[CheckResult], None] | None = None,
) -> Findings:
    """Run ``check`` and print each line with ``emit``. Return what the run found.

    ``annotate`` gets the result after the last line and the last write. An error in it is only a
    warning.
    The base ref is ``base_ref``, else ``origin/$GITHUB_BASE_REF`` from ``environ`` (default:
    the process environment). Raise an ``EvalpinError`` with exit code 2 for a problem in the
    config, the files, the score file, or the base ref.
    The Markdown report goes to ``report_md`` and to the file that ``GITHUB_STEP_SUMMARY`` names.
    The JSON report goes to ``report_json``. With ``write_scores``, the new scores replace the score
    file. This is the last write, so a run with exit code 2 does not change the file.
    A run that stops with an error writes a report with the error. A report file that cannot be
    written is exit code 2. A bug in the report code is only a warning.
    """
    env = os.environ if environ is None else environ
    summary = env.get(SUMMARY_VARIABLE, "")
    with standard_output() as output:
        files = ReportFiles(config, report_md, report_json, summary, output)
        try:
            files.refuse_own_files()
            ref = baseref.resolve_base_ref(base_ref, env)
            if write_scores:
                paths.refuse_link_to_config(config, "write scores")
            project = load_project(config, suites=suites, on_config=files.accept)
            result = collect(project, suites, ref, new_scores=write_scores)
            _deliver(result, files, project.loaded.root, emit, look, annotate)
        except Exception as exc:
            for warning in files.write_error(exc):
                with contextlib.suppress(Exception):  # the first error can come from emit
                    emit(warning)
            raise
    return result.findings


def _deliver(
    result: CheckResult,
    files: ReportFiles,
    root: Path,
    emit: Callable[[str], None],
    look: Look,
    annotate: Callable[[CheckResult], None] | None,
) -> None:
    for line in check_lines(result, look):
        emit(line)
    # After the console lines, so that a problem with a report does not hide the result.
    for warning in files.write(result, root):
        emit(one_line(warning))
    if result.new_scores is not None:
        write_scores(root, result.new_scores)
    if annotate is not None:  # last, because an error above changes the exit code to 2
        try:
            annotate(result)
        except Exception as exc:  # noqa: BLE001 - only a warning: the result is already known
            reason = internal_error_line(exc)
            emit(one_line(f"warning: the annotation for GitHub Actions is missing: {reason}"))
