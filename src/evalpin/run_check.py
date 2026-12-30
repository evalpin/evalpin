"""The ``check`` pipeline: replay the recordings, score them, and apply the gate (#13).

``evaluate`` is the one scoring path. ``check`` and ``record`` both call it, so a score that
``record`` writes is the score that ``check`` calculates. Nothing here opens a socket or calls a
provider. The reports are the only files that ``check`` writes.
"""

import contextlib
import os
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from evalpin import (
    baseref,
    grade_changes,
    json_report,
    paths,
    report,
    scorefile,
    weaker_gate,
)
from evalpin.check_result import (
    CaseFacts,
    CaseState,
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
from evalpin.check_text import count, path_list, plain_lines
from evalpin.config import (
    Case,
    FakeProviderConfig,
    LlmRubricGraderConfig,
    Project,
    ProviderConfig,
    SuiteConfig,
    SuiteFiles,
    load_project,
    one_line,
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
from evalpin.graders import LlmRubricGrader, build_grader, build_judge
from evalpin.graders.rubric import (
    Grade,
    InvalidGradeError,
    Limit,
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
from evalpin.report_files import ReportFiles
from evalpin.scoring import (
    GatedMetric,
    MetricScore,
    NotCompared,
    UnscoredMetric,
    apply_gate,
    gate_units,
    metric_score,
    score_metric,
    score_replies,
)
from evalpin.stale import Change, find_changes

RECORD_HINT = "Run `evalpin record`, then commit the files in .evalpin/."
INVALID_GRADE_HINT = (
    "A grade has no valid score. {fix} "
    "Then run `evalpin record`, and commit the files in .evalpin/. "
    "You pay for this grade again, and for each grade of the grader after a changed rubric, "
    "model, or param."
)
WRITE_HINT = "Run `evalpin check --write-scores`, then commit .evalpin/scores.json."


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
class EvaluatedCase:
    """One case and the status of its recording."""

    prepared: PreparedCase
    status: Status


@dataclass(frozen=True, slots=True)
class PreparedGrade:
    """The request to the judge for one reply, its key, and the path of its recording."""

    case: PreparedCase
    config: LlmRubricGraderConfig
    provider: ProviderConfig
    grader: LlmRubricGrader
    reply: str
    messages: tuple[Message, ...]
    material: dict[str, JsonValue]
    request_key: str
    path: Path

    @property
    def name(self) -> str:
        """Return ``<case id>.<grader id>``, the name of the recording."""
        return grade_name(self.case.case.id, self.config.id)

    @property
    def label(self) -> str:
        """Return ``<suite>/<case id>.<grader id>``."""
        return f"{self.case.suite.name}/{self.name}"


@dataclass(frozen=True, slots=True)
class EvaluatedGrade:
    """The status of the recording of one grade, and the grade if it is valid.

    ``problem`` says why the recorded answer has no valid score, and ``fix`` is the first thing to do.
    The status is then stale.
    """

    prepared: PreparedGrade
    status: Status
    grade: Grade | None = None
    problem: str | None = None
    fix: str = ""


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
    def stale(self) -> tuple[tuple[PreparedCase | PreparedGrade, Stale], ...]:
        """Return the stale recordings: the cases in config order, and then the grades."""
        return tuple(
            (item.prepared, item.status)
            for item in self.recordings
            if isinstance(item.status, Stale)
        )

    @property
    def missing(self) -> tuple[PreparedCase | PreparedGrade, ...]:
        """Return the cases and the grades with no recording, in the same order."""
        return tuple(i.prepared for i in self.recordings if isinstance(i.status, Missing))

    @property
    def scored_suites(self) -> tuple[str, ...]:
        """Return the names of the suites that have scores, in config order."""
        return tuple(dict.fromkeys(metric.suite for metric in self.metrics))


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
            try:
                material = build_key_material(suite, provider, messages)
                key = request_key(material)
            except KeyMaterialError as exc:
                raise KeyMaterialError(
                    "the request has no valid key",
                    where=f"{suite.name}/{case.id}",
                    why=exc.what,
                ) from exc
            path = paths.recording_path(project.loaded.root, suite.name, case.id)
            prepared.append(PreparedCase(suite, provider, case, messages, material, key, path))
    return tuple(prepared)


def grade_name(case_id: str, grader_id: str) -> str:
    """Return the name of the recording of a grade. No id has a dot, so it is never a case id."""
    return f"{case_id}.{grader_id}"


def prepare_grades(project: Project, case: PreparedCase, reply: str) -> list[PreparedGrade]:
    """Build the request to each judge of the suite for one reply. Read no recording."""
    prepared: list[PreparedGrade] = []
    root, suite = project.loaded.root, case.suite
    for config in suite.judges:
        provider = project.loaded.config.providers[config.provider]
        grader = build_judge(config, provider)
        name = grade_name(case.case.id, config.id)
        try:
            messages = grader.messages(case.case, case.messages, reply)
            material = grader.key_material(messages)
            key = request_key(material)
        except KeyMaterialError as exc:
            raise KeyMaterialError(
                "the request has no valid key", where=f"{suite.name}/{name}", why=exc.what
            ) from exc
        path = paths.recording_path(root, suite.name, name)
        prepared.append(
            PreparedGrade(case, config, provider, grader, reply, messages, material, key, path)
        )
    return prepared


def evaluate_grade(prepared: PreparedGrade) -> EvaluatedGrade:
    """Compare a grade with its recording, and read the score from the recorded answer."""
    status = classify(prepared.path, prepared.request_key)
    if not isinstance(status, Fresh):
        return EvaluatedGrade(prepared, status)
    try:
        answer = status.recording.response
        grade = prepared.grader.grade(answer.text, prepared.reply, answer.finish_reason)
    except InvalidGradeError as exc:
        stale = Stale(f"{NO_VALID_GRADE}: {exc.problem}", status.recording)
        return EvaluatedGrade(prepared, stale, problem=exc.problem, fix=exc.fix)
    return EvaluatedGrade(prepared, status, grade)


def evaluate(project: Project) -> Evaluation:
    """Compare every case with its recording, and score each suite that has only fresh recordings.

    A suite with a stale or missing recording gets no metrics, because partial scores can
    mislead. This function reads recordings and writes nothing.
    """
    evaluated = tuple(
        EvaluatedCase(prepared, classify(prepared.path, prepared.request_key))
        for prepared in prepare(project)
    )
    outputs: dict[str, dict[str, str]] = {files.suite.name: {} for files in project.suites}
    for item in evaluated:
        if isinstance(item.status, Fresh):
            texts = outputs[item.prepared.suite.name]
            texts[item.prepared.case.id] = item.status.recording.response.text
    grades = tuple(
        evaluate_grade(prepared)
        for item in evaluated
        if isinstance(item.status, Fresh)
        for prepared in prepare_grades(project, item.prepared, item.status.recording.response.text)
    )
    metrics: list[MetricScore] = []
    for files in project.suites:
        metrics.extend(_suite_metrics(files, outputs[files.suite.name], grades))
    return Evaluation(cases=evaluated, metrics=tuple(metrics), grades=grades)


def _suite_metrics(
    files: SuiteFiles, outputs: Mapping[str, str], grades: Sequence[EvaluatedGrade]
) -> list[MetricScore]:
    """Score a suite. The list is empty if a reply or a grade of the suite is not there."""
    suite = files.suite
    own = [item for item in grades if item.prepared.case.suite.name == suite.name]
    if len(outputs) != len(files.cases) or any(item.grade is None for item in own):
        return []
    metrics: list[MetricScore] = []
    for config in suite.graders:
        if isinstance(config, LlmRubricGraderConfig):
            mine = [item for item in own if item.prepared.config.id == config.id]
            scores = [(item.prepared.case.case.id, item.grade.score) for item in mine if item.grade]
            metrics.append(metric_score(suite.name, mine[0].prepared.grader, scores, config.gate))
        else:
            grader = build_grader(config)
            metrics.append(score_metric(suite.name, grader, files.cases, outputs, config.gate))
    return metrics


def _recording_names(files: SuiteFiles) -> list[str]:
    """Return the name of each recording that the suite uses, without ``.json``."""
    names = [case.id for case in files.cases]
    names += [grade_name(case.id, j.id) for case in files.cases for j in files.suite.judges]
    return names


_Scores = scorefile.ScoreFile | None


@dataclass(frozen=True, slots=True)
class Base:
    """What ``check`` knows about the base branch. ``ref`` is ``None`` for no base ref."""

    ref: str | None
    path: str = ""
    scores: scorefile.ScoreFile | None = None
    changed: tuple[baseref.ChangedRecording, ...] = ()
    is_head: bool = False
    changed_cases: tuple[str, ...] = ()
    commit: baseref.BaseCommit | None = None


def read_base(project: Project, ref: str | None, suites: Sequence[str] = ()) -> Base:
    """Read the base score file and the lists of changed files from the base ref.

    ``suites`` limits the changed recordings to these suites. Empty means all recordings. The
    changed cases files are always those of the suites in ``project``.
    Raise an ``EvalpinError`` with exit code 2 if the ref does not resolve, git fails, or the
    file cannot be read. ``scores`` is ``None`` only if the ref resolves and has no such file.
    """
    if ref is None:
        return Base(ref=None)
    root = project.loaded.root
    commit = baseref.resolve_commit(root, ref)  # one time: all reads use this commit
    found = baseref.read_base_score_file(root, commit)
    scores = None
    if found.content is not None:
        scores = scorefile.parse_base_score_file(found.content, where=f"{found.path} on {ref}")
    changed = baseref.changed_recordings(root, commit, suites)
    cases_files = dict.fromkeys(
        name for files in project.suites for name in paths.with_links(root, files.suite.cases)
    )
    return Base(
        ref,
        found.path,
        scores,
        _used_first(project, commit.prefix, changed),
        commit.is_head,
        baseref.changed_files(root, commit, list(cases_files)),
        commit,
    )


def _used_first(
    project: Project, prefix: str, changed: Sequence[baseref.ChangedRecording]
) -> tuple[baseref.ChangedRecording, ...]:
    """Sort the changed recordings: first those that a case uses, and of these the old files.

    The printed list is cut. So a pull request that adds many files must not hide an edited reply.
    """
    folder = os.fsencode(prefix).decode("utf-8", errors="replace")  # as in the changed paths
    used = {
        f"{folder}{paths.recording_path(Path(), files.suite.name, name).as_posix()}"
        for files in project.suites
        for name in _recording_names(files)
    }
    return tuple(sorted(changed, key=lambda c: (c.path not in used, c.status == "A", c.path)))


def gate_metrics(metrics: Sequence[MetricScore], base: Base) -> tuple[GatedMetric, ...]:
    """Apply the gate to each metric. ``max_drop`` needs a base score of the same grader."""
    if base.ref is None:
        return tuple(GatedMetric(metric, None, NotCompared.NO_BASE_REF) for metric in metrics)
    suites = {} if base.scores is None else base.scores.suites
    gated: list[GatedMetric] = []
    for metric in metrics:
        suite = suites.get(metric.suite)
        entry = None if suite is None else suite.metrics.get(metric.grader_id)
        gated.append(
            apply_gate(
                metric,
                base_e4=None if entry is None else entry.score_e4,
                base_fingerprint=None if entry is None else entry.grader_fingerprint,
            )
        )
    return tuple(gated)


# A case, its reply on the base, and its reply now.
type _ChangedReply = tuple[PreparedCase, str, str]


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
    folder = os.fsencode(base.commit.prefix).decode("utf-8", errors="replace")
    old_files = {change.path for change in base.changed if change.status != "A"}
    root = project.loaded.root
    cases: dict[str, tuple[PreparedCase, str]] = {}
    for item in evaluation.cases:
        file = item.prepared.path.relative_to(root).as_posix()
        if isinstance(item.status, Fresh) and f"{folder}{file}" in old_files:
            cases[file] = (item.prepared, item.status.recording.response.text)
    try:
        contents = baseref.read_base_files(root, base.commit, cases)
    except BaseRefError as exc:
        return (), [_notice(f"the replies on the base are not known: {exc.what}")]
    changed: list[_ChangedReply] = []
    unknown: list[str] = []
    for file, (prepared, after) in cases.items():
        try:
            before = parse_recording(contents[file]).response.text
        except (KeyError, RecordingReadError):
            unknown.append(prepared.label)
            continue
        if before != after:
            changed.append((prepared, before, after))
    changes, notes = _score_changes(changed, evaluation.metrics, judged)
    order = list(Move)
    changes.sort(key=lambda change: order.index(change.move))
    if unknown:
        notes.append(_notice(f"the replies on the base are not known {path_list(unknown)}"))
    return tuple(changes), notes


def _score_changes(
    changed: Sequence[_ChangedReply],
    metrics: Sequence[MetricScore],
    judged: Mapping[str, Mapping[str, int]],
) -> tuple[list[ReplyChange], list[Note]]:
    """Compare the score of each reply before and after the change.

    A higher score is better, but not if ``max`` is the only limit of the grader.

    A grader that stops at a limit gives a notice. Then its replies are not compared, and also those
    of a judge that is not in ``judged``. A suite with a stale recording is not in ``metrics``, so
    its new replies get their scores here.
    """
    known = {(metric.suite, metric.grader_id): dict(metric.case_scores) for metric in metrics}
    notes: list[Note] = []
    suites: dict[str, list[_ChangedReply]] = {}
    for item in changed:
        suites.setdefault(item[0].suite.name, []).append(item)
    result: list[ReplyChange] = []
    for name, items in suites.items():
        lost: list[list[str]] = [[] for _ in items]
        better = [False] * len(items)
        judges, unknown = {judge.id for judge in items[0][0].suite.judges}, False
        for config in items[0][0].suite.graders:
            if isinstance(config, LlmRubricGraderConfig):
                continue  # see ``judged``
            grader, scores = build_grader(config), known.get((name, config.id))
            gate = gate_units(config.gate)
            sign = -1 if gate is not None and gate.lower_is_better else 1
            try:
                before_scores = score_replies(name, grader, [(p.case, old) for p, old, _ in items])
                if scores is None:
                    after_scores = score_replies(
                        name, grader, [(p.case, new) for p, _, new in items]
                    )
                else:
                    after_scores = [scores[p.case.id] for p, _, _ in items]
            except UsageError as exc:
                where = f"{name}/{config.id}"
                notes.append(
                    _notice(f"{where}: the replies on the base are not compared: {exc.what}")
                )
                unknown = True
                continue
            for i, (old, new) in enumerate(zip(before_scores, after_scores, strict=True)):
                change = sign * (new - old)
                better[i] = better[i] or change > 0
                if change < 0:
                    lost[i].append(config.id)
        for (prepared, before, after), worse, up in zip(items, lost, better, strict=True):
            points = judged.get(prepared.label, {})
            lower = [grader for grader, delta in points.items() if delta < 0]
            higher = any(delta > 0 for delta in points.values())
            move = _move(
                worse=bool(worse),
                lower=bool(lower),
                unknown=unknown or not judges <= points.keys(),
                better=up,
                higher=higher,
            )
            result.append(ReplyChange(prepared.label, move, before, after, (*worse, *lower)))
    return result, notes


def _move(*, worse: bool, lower: bool, unknown: bool, better: bool, higher: bool) -> Move:
    """Return the first word that applies. A deterministic grader comes before a judge.

    With ``unknown``, a grader did not compare the replies, so a score can be worse.
    """
    if worse:
        return Move.WORSE
    if lower:
        return Move.WORSE_GRADE
    if unknown:
        return Move.NOT_COMPARED
    if better:
        return Move.BETTER
    return Move.BETTER_GRADE if higher else Move.OTHER


def _changed_grades(project: Project, evaluation: Evaluation, base: Base) -> list[EvaluatedGrade]:
    """Return the grades whose files are not the files of the base."""
    folder = "" if base.commit is None else base.commit.prefix
    folder = os.fsencode(folder).decode("utf-8", errors="replace")  # as in the changed paths
    changed = {change.path for change in base.changed}
    root = project.loaded.root
    return [
        item
        for item in evaluation.grades
        if f"{folder}{item.prepared.path.relative_to(root).as_posix()}" in changed
    ]


def _new_limits(
    project: Project,
    gated: Sequence[GatedMetric],
    base: Base,
    old_judges: Mapping[str, Mapping[str, JsonValue]],
) -> tuple[dict[str, str], set[str]]:
    """Return the text about a new ``pass_at`` of each judge, and the judges with no other change.

    The gate can be weaker with a new limit, so a reviewer must see it. The score file of the base
    has only the fingerprint. The other options come from this run, or from a grade on the base.
    """
    providers = project.loaded.config.providers
    judges = {
        f"{files.suite.name}/{config.id}": build_judge(config, providers[config.provider])
        for files in project.suites
        for config in files.suite.judges
    }
    texts: dict[str, str] = {}
    same_judge: set[str] = set()
    for item in gated:
        suite, grader = item.metric.suite, item.metric.grader_id
        label = f"{suite}/{grader}"
        if (
            label not in judges
            or base.scores is None
            or item.not_compared is not NotCompared.GRADER_CHANGED
        ):
            continue
        fingerprint = base.scores.suites[suite].metrics[grader].grader_fingerprint
        judge, now = judges[label], Limit(judges[label].pass_at, judges[label].scale)
        old = find_limit(fingerprint, grader, judge.fingerprint_data())
        if old is not None:
            same_judge.add(label)
        elif label in old_judges:
            try:
                old = find_limit(fingerprint, grader, recorded_options(old_judges[label]))
            except (KeyMaterialError, RecursionError):
                old = None
        if old is not None:
            text = now.change_from(old)
        else:
            text = f"now {now.text()}, the old value is not known" if now.pass_at else ""
        if text:
            texts[label] = f"pass_at: {text}"
    return texts, same_judge


def _together_notes(
    project: Project,
    gated: Sequence[GatedMetric],
    replies: Sequence[ReplyChange],
    same_judge: Collection[str],
) -> list[Note]:
    """Return a warning if a judge and the replies that it grades changed together.

    With only a new ``pass_at``, it is the same judge, so its points are comparable.
    """
    judges = {(files.suite.name, j.id) for files in project.suites for j in files.suite.judges}
    notes: list[Note] = []
    for item in gated:
        suite, grader = item.metric.suite, item.metric.grader_id
        changed = sum(change.label.startswith(f"{suite}/") for change in replies)
        if (
            changed
            and (suite, grader) in judges
            and item.not_compared is NotCompared.GRADER_CHANGED
            and f"{suite}/{grader}" not in same_judge
        ):
            what = count(changed, "reply", "replies")
            text = f"{suite}/{grader}: the grader and {what} changed together; no comparison shows"
            notes.append(_warning(f"{text} if the replies are worse"))
    return notes


def _stale_recording(prepared: PreparedCase | PreparedGrade, status: Stale) -> StaleRecording:
    """Return the reason, and for a changed request also the changed fields."""
    changes: tuple[Change, ...] = ()
    if status.reason == REQUEST_CHANGED and status.recording is not None:
        changes = find_changes(status.recording.key_material, prepared.material)
    stored = None if status.recording is None else status.recording.request_key
    return StaleRecording(prepared.label, status.reason, changes, stored, prepared.request_key)


def _case_facts(item: EvaluatedCase) -> CaseFacts:
    prepared, recording = item.prepared, None
    match item.status:
        case Fresh():
            state, recording = CaseState.FRESH, item.status.recording
        case Stale():
            state, recording = CaseState.STALE, item.status.recording
        case Missing():
            state = CaseState.MISSING
    reply = None if recording is None else recording.response.text
    return CaseFacts(prepared.case.id, state, prepared.messages, prepared.case.expected, reply)


def _suite_results(
    project: Project, evaluation: Evaluation, gated: Sequence[GatedMetric]
) -> tuple[SuiteResult, ...]:
    """Return the selected suites with every metric in config order, also those with no score."""
    grades: dict[tuple[str, str], dict[str, JudgeGrade]] = {}
    for judged in evaluation.grades:
        if (grade := grade_changes.judge_grade(judged)) is not None:
            of, grader = judged.prepared.case, judged.prepared.config.id
            grades.setdefault((of.suite.name, grader), {})[of.case.id] = grade
    replies: dict[str, dict[str, Reply]] = {files.suite.name: {} for files in project.suites}
    cases: dict[str, list[CaseFacts]] = {files.suite.name: [] for files in project.suites}
    for item in evaluation.cases:
        cases[item.prepared.suite.name].append(_case_facts(item))
        if isinstance(item.status, Fresh):
            case = item.prepared.case
            text = item.status.recording.response.text
            replies[item.prepared.suite.name][case.id] = Reply(
                item.prepared.messages[-1].content, case.expected, text
            )
    scored = {(item.metric.suite, item.metric.grader_id): item for item in gated}
    return tuple(
        SuiteResult(
            files.suite.name,
            len(files.cases),
            tuple(
                scored.get((files.suite.name, grader.id))
                or UnscoredMetric(files.suite.name, grader.id, gate_units(grader.gate))
                for grader in files.suite.graders
            ),
            replies[files.suite.name],
            len(files.suite.judges),
            {j.id: grades.get((files.suite.name, j.id), {}) for j in files.suite.judges},
            frozenset(g.id for g in files.suite.graders if g.type == "regex"),
            tuple(cases[files.suite.name]),
        )
        for files in project.suites
    )


def _compared_suites(
    project: Project,
    evaluation: Evaluation,
    committed: scorefile.ScoreFile | None,
    *,
    all_suites: bool,
) -> list[str]:
    """Return the suites to compare: the scored ones, and old ones that left the config."""
    names = list(evaluation.scored_suites)
    if all_suites and committed is not None:
        config_names = {suite.name for suite in project.loaded.config.suites}
        names.extend(name for name in committed.suites if name not in config_names)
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
            names = [
                entry.name
                for entry in entries
                if not entry.name.startswith(".") and entry.is_dir(follow_symlinks=False)
            ]
    except (FileNotFoundError, NotADirectoryError):
        return []
    return [folder / name for name in sorted(names) if name not in config_names]


def _notice(text: str) -> Note:
    return Note(NoteKind.NOTICE, text)


def _warning(text: str) -> Note:
    return Note(NoteKind.WARNING, text)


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
    if all_suites:
        for removed in removed_suite_dirs(project):
            orphans.extend(find_orphans(removed, ()))
    return orphans


def _orphans(project: Project, *, all_suites: bool) -> tuple[tuple[str, ...] | None, list[Note]]:
    """Return the recordings that no case of the config uses, and a notice with them.

    Orphans do not change the exit code. So a folder that cannot be listed gives a notice too,
    and not an error. The list is then ``None``. With ``--suite``, only the folders of the selected
    suites are listed.
    """
    try:
        orphans = orphan_recordings(project, all_suites=all_suites)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        text = f"the orphan recordings are not known; a folder cannot be read: {reason}"
        return None, [_notice(text)]
    names = tuple(path.relative_to(project.loaded.root).as_posix() for path in orphans)
    return names, [_notice(f"orphan recordings {path_list(names)}")] if names else []


def _weaker(project: Project, base: Base) -> tuple[tuple[WeakerGate, ...] | None, list[Note]]:
    """Return what is weaker than on the base, or ``None`` if the base has no score file."""
    if base.commit is None or base.scores is None:
        return None, []
    found = weaker_gate.compare(project, base.commit, base.scores)
    notes = [_notice(f"removed: {name}") for name in found.removed]
    if found.problem is not None:
        notes.append(_notice(f"the removed cases are not known: {found.problem}"))
    return found.weaker, notes


def _base_notes(
    base: Base, gated: Sequence[GatedMetric], changed_parts: Mapping[str, str]
) -> list[Note]:
    """Return a visible note for each comparison with the base that does not or cannot occur.

    ``changed_parts`` says for a judge what is different in the grader.
    """
    if base.ref is None:
        return [_notice(baseref.NO_BASE_REF_NOTICE)]
    notes = [_notice(baseref.same_commit_notice(base.ref))] if base.is_head else []
    if base.scores is None:
        return [*notes, _warning(baseref.missing_base_file_warning(base.path, base.ref))]
    for item in gated:
        label = f"{item.metric.suite}/{item.metric.grader_id}"
        skipped = "; `max_drop` is not checked" if item.max_drop_skipped else ""
        if item.not_compared is NotCompared.GRADER_CHANGED:
            parts = f" ({changed_parts[label]})" if label in changed_parts else ""
            text = f"{label}: grader changed{parts}; the scores are not comparable{skipped}"
            notes.append(_warning(text))
        elif skipped:
            notes.append(_warning(f"{label}: {item.not_compared}{skipped}"))
    return notes


def _cases_notes(
    base: Base, gated: Sequence[GatedMetric], weaker: Sequence[WeakerGate]
) -> list[Note]:
    """Return a note for each sign that the cases are not those of the base score.

    Removed cases, easy new cases, and a changed ``expected`` value can all increase a score. There
    is no note about the number of cases if the removed cases in ``weaker`` explain it completely.
    With new cases too, the note stays, because ``weaker`` does not show them.
    """
    left = {item.suite: item.now for item in weaker if item.kind is WeakerKind.CASES}
    notes: list[Note] = []
    suites = {} if base.scores is None else base.scores.suites
    for metric in (item.metric for item in gated):
        suite = suites.get(metric.suite)
        entry = None if suite is None else suite.metrics.get(metric.grader_id)
        if entry is None or left.get(metric.suite) == metric.case_count:
            continue
        if entry.case_count != metric.case_count:
            notes.append(
                _warning(
                    f"{metric.suite}/{metric.grader_id}: the number of cases changed: "
                    f"base {entry.case_count}, now {metric.case_count}"
                )
            )
    # One note for each file. A list with a limit can hide a file behind new files.
    notes.extend(_notice(f"cases file changed: {path}") for path in base.changed_cases)
    return notes


def _not_checked(project: Project) -> tuple[str, ...]:
    """Return the suites that ``--suite`` leaves out."""
    selected = {files.suite.name for files in project.suites}
    names = (suite.name for suite in project.loaded.config.suites)
    return tuple(name for name in names if name not in selected)


def _not_checked_notes(project: Project, not_checked: Sequence[str]) -> list[Note]:
    if not not_checked:
        return []
    count = f"{len(project.suites)} of {len(project.loaded.config.suites)} suites checked"
    return [_notice(f"{count}; not checked {path_list(not_checked)}")]


def _fake_judge_notes(project: Project) -> list[Note]:
    """Return a notice for each judge that is no model, if the replies are from a live model."""
    providers = project.loaded.config.providers
    return [
        _notice(f"{files.suite.name}/{judge.id}: the judge is a `fake` provider, and not a model")
        for files in project.suites
        if not isinstance(providers[files.suite.provider], FakeProviderConfig)
        for judge in files.suite.judges
        if isinstance(providers[judge.provider], FakeProviderConfig)
    ]


def _finish_reason_notes(evaluation: Evaluation) -> list[Note]:
    """Return a notice with the replies that did not end in the normal way, for example a cut one.

    ``null`` is not counted, because a provider can leave the reason out.
    """
    labels = [
        item.prepared.label
        for item in evaluation.cases
        if isinstance(item.status, Fresh)
        and item.status.recording.response.finish_reason not in (None, "stop")
    ]
    if not labels:
        return []
    return [_notice(f"replies with a `finish_reason` that is not `stop` {path_list(labels)}")]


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
    form: Callable[[CheckResult], Iterable[str]] = plain_lines,
    annotate: Callable[[CheckResult], None] | None = None,
) -> Findings:
    """Run ``check`` and print each line of ``form`` with ``emit``. Return what the run found.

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
    summary = env.get(report.SUMMARY_VARIABLE, "")
    with report.standard_output() as output:
        files = ReportFiles(config, report_md, report_json, summary, output)
        try:
            files.refuse_own_files()
            ref = baseref.resolve_base_ref(base_ref, env)
            if write_scores:
                paths.refuse_link_to_config(config, "write scores")
            return _check(files, suites, ref, emit, form, annotate, new_scores=write_scores)
        except Exception as exc:
            for warning in files.write_error(exc):
                with contextlib.suppress(Exception):  # the first error can come from emit
                    emit(warning)
            raise


def score_file_name(root: Path) -> str:
    """Return the name of the score file for an error."""
    return f"score file {paths.score_file_path(root).relative_to(root).as_posix()}"


def write_scores(root: Path, new: scorefile.ScoreFile) -> bool:
    """Write the score file if a compared field changed. Return whether it changed."""
    try:
        return scorefile.write_if_changed(paths.score_file_path(root), new)
    except OSError as exc:
        raise paths.cannot_write(score_file_name(root), exc) from None


def _read_scores(project: Project, evaluation: Evaluation, *, replace: bool) -> _Scores:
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
    project: Project, evaluation: Evaluation, committed: _Scores
) -> tuple[_Scores, list[Note]]:
    """Return the file that ``--write-scores`` must write, if it changes, and the notices."""
    if committed is None and not evaluation.metrics:
        return None, []
    new = scorefile.updated(
        committed,
        scorefile.from_metrics(evaluation.metrics),
        config_suites=[suite.name for suite in project.loaded.config.suites],
    )
    notes: list[Note] = []
    scored = set(evaluation.scored_suites)
    kept = [f.suite.name for f in project.suites if f.suite.name in new.suites.keys() - scored]
    if kept:
        reason = "a recording is stale or missing"
        notes.append(
            _notice(f"the score file keeps the old scores, because {reason} {path_list(kept)}")
        )
    if committed is not None and scorefile.compared_fields(committed) == scorefile.compared_fields(
        new
    ):
        return None, notes
    text = "the new scores differ from .evalpin/scores.json"
    notes.append(_notice(f"{text}. The last step of this run writes the file."))
    return new, notes


def _fix(
    evaluation: Evaluation,
    stale: Sequence[StaleRecording],
    missing: Sequence[str],
    differences: Sequence[str],
) -> str | None:
    """Return the next step if the recordings or the score file are not up to date."""
    invalid = [grade.fix for grade in evaluation.grades if grade.problem is not None]
    if invalid:
        return INVALID_GRADE_HINT.format(fix=grade_fix(invalid))
    if stale or missing:
        return RECORD_HINT
    return WRITE_HINT if differences else None


def collect(
    project: Project, suites: Sequence[str], ref: str | None, *, new_scores: bool = False
) -> CheckResult:
    """Compare and score the project, and return all facts. This function prints and writes nothing.

    With ``new_scores``, the result has the score file to write, and no differences from the old one.
    """
    evaluation = evaluate(project)
    committed = _read_scores(project, evaluation, replace=new_scores)
    new, write_notes = _new_scores(project, evaluation, committed) if new_scores else (None, [])
    compared = _compared_suites(project, evaluation, committed, all_suites=not suites)
    differences: tuple[str, ...] = ()
    if compared and not new_scores:
        differences = scorefile.differences(
            committed, scorefile.from_metrics(evaluation.metrics), suites=compared
        )
    base = read_base(project, ref, suites)
    gated = gate_metrics(evaluation.metrics, base)
    compared_grades = grade_changes.compare(
        project.loaded.root,
        base.commit,
        evaluation.grades,
        _changed_grades(project, evaluation, base),
    )
    reply_changes, reply_notes = _reply_changes(
        project, evaluation, base, compared_grades.new_replies
    )
    if compared_grades.problem is not None:
        text = f"the grades on the base are not known: {compared_grades.problem}"
        reply_notes.append(_notice(text))
    stale = tuple(_stale_recording(prepared, status) for prepared, status in evaluation.stale)
    missing = tuple(prepared.label for prepared in evaluation.missing)
    orphans, orphan_notes = _orphans(project, all_suites=not suites)
    not_checked = _not_checked(project)
    weaker, weaker_notes = _weaker(project, base)
    changed_parts = dict(compared_grades.changed_parts)
    limits, same_judge = _new_limits(project, gated, base, compared_grades.old_judges)
    for label, text in limits.items():
        changed_parts[label] = "; ".join(filter(None, (changed_parts.get(label), text)))
    return CheckResult(
        suites=_suite_results(project, evaluation, gated),
        base_ref=ref,
        stale=stale,
        missing=missing,
        differences=differences,
        changed=None if base.ref is None else base.changed,
        notes=(
            *_base_notes(base, gated, changed_parts),
            *_together_notes(project, gated, reply_changes, same_judge),
            *map(_warning, compared_grades.warnings),
            *_cases_notes(base, gated, weaker or ()),
            *reply_notes,
            *weaker_notes,
            *_not_checked_notes(project, not_checked),
            *_fake_judge_notes(project),
            *_finish_reason_notes(evaluation),
            *orphan_notes,
            *write_notes,
        ),
        fix=_fix(evaluation, stale, missing, differences),
        reply_changes=reply_changes,
        orphans=orphans,
        not_checked=not_checked,
        new_scores=new,
        grades=compared_grades.review,
        weaker=weaker,
    )


def _check(
    files: ReportFiles,
    suites: Sequence[str],
    ref: str | None,
    emit: Callable[[str], None],
    form: Callable[[CheckResult], Iterable[str]],
    annotate: Callable[[CheckResult], None] | None,
    *,
    new_scores: bool,
) -> Findings:
    project = load_project(files.config, suites=suites, on_config=files.accept)
    result = collect(project, suites, ref, new_scores=new_scores)
    for line in form(result):
        emit(line)
    # After the console lines, so that a problem with a report does not hide the result.
    warnings: list[str] = []
    root = project.loaded.root
    try:
        if files.markdown is not None or files.summary:
            data = report.render(result)
            warnings += report.deliver(data, files.markdown, files.summary, root, files.output)
    except UsageError:  # the report file cannot be written
        raise
    except Exception as exc:
        warnings.append(report.bug_warning(exc))
    try:
        if files.json is not None:
            report.write_file(json_report.render(result), files.json, root, output=files.output)
    except UsageError:
        raise
    except Exception as exc:
        warnings.append(report.bug_warning(exc))
    for warning in warnings:
        emit(one_line(warning))
    if result.new_scores is not None:
        write_scores(root, result.new_scores)
    if annotate is not None:  # last, because an error above changes the exit code to 2
        try:
            annotate(result)
        except Exception as exc:
            reason = internal_error_line(exc)
            emit(one_line(f"warning: the annotation for GitHub Actions is missing: {reason}"))
    return result.findings
