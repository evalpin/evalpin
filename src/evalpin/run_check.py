"""The ``check`` pipeline: replay the recordings, score them, and apply the gate (#13).

``evaluate`` is the one scoring path. ``check`` and ``record`` both call it, so a score that
``record`` writes is the score that ``check`` calculates. Nothing here opens a socket or calls a
provider. The reports are the only files that ``check`` writes.
"""

import contextlib
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from evalpin import baseref, json_report, paths, report, scorefile
from evalpin.check_result import (
    CheckResult,
    Move,
    Note,
    NoteKind,
    Reply,
    ReplyChange,
    StaleRecording,
    SuiteResult,
)
from evalpin.check_text import path_list, plain_lines
from evalpin.config import (
    Case,
    Project,
    ProviderConfig,
    SuiteConfig,
    SuiteFiles,
    load_project,
    one_line,
)
from evalpin.errors import (
    BaseRefError,
    CliUsageError,
    ConfigError,
    ConfigIssue,
    Findings,
    KeyMaterialError,
    UsageError,
)
from evalpin.graders import build_grader
from evalpin.keys import build_key_material, request_key
from evalpin.messages import JsonValue, Message
from evalpin.recordings import (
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
from evalpin.scoring import (
    GatedMetric,
    MetricScore,
    NotCompared,
    UnscoredMetric,
    apply_gate,
    gate_units,
    score_metric,
)
from evalpin.stale import Change, find_changes

RECORD_HINT = "Run `evalpin record`, then commit the files in .evalpin/."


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
class Evaluation:
    """The status of every case, and the metrics of each suite that has only fresh cases."""

    cases: tuple[EvaluatedCase, ...]
    metrics: tuple[MetricScore, ...]

    @property
    def stale(self) -> tuple[tuple[PreparedCase, Stale], ...]:
        """Return the stale cases in config order."""
        return tuple((c.prepared, c.status) for c in self.cases if isinstance(c.status, Stale))

    @property
    def missing(self) -> tuple[PreparedCase, ...]:
        """Return the cases with no recording, in config order."""
        return tuple(c.prepared for c in self.cases if isinstance(c.status, Missing))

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


def evaluate(project: Project) -> Evaluation:
    """Compare every case with its recording, and score each suite that has only fresh cases.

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
    metrics: list[MetricScore] = []
    for files in project.suites:
        name = files.suite.name
        if len(outputs[name]) != len(files.cases):
            continue
        metrics.extend(
            score_metric(name, build_grader(grader), files.cases, outputs[name], gate=grader.gate)
            for grader in files.suite.graders
        )
    return Evaluation(cases=evaluated, metrics=tuple(metrics))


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
        f"{folder}{paths.recording_path(Path(), files.suite.name, case.id).as_posix()}"
        for files in project.suites
        for case in files.cases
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


def _reply_changes(
    project: Project, evaluation: Evaluation, base: Base
) -> tuple[tuple[ReplyChange, ...], list[Note]]:
    """Compare each reply with the reply on the base. The graders and cases of this run score both.

    This is information, and it has no effect on the gate. So a base recording that cannot be read
    is a notice, and not an error.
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
    changes: list[ReplyChange] = []
    unknown: list[str] = []
    for file, (prepared, after) in cases.items():
        try:
            before = parse_recording(contents[file]).response.text
        except (KeyError, RecordingReadError):
            unknown.append(prepared.label)
            continue
        if before != after:
            changes.append(_reply_change(prepared, before, after))
    order = list(Move)
    changes.sort(key=lambda change: order.index(change.move))
    notes = [_notice(f"the replies on the base are not known {path_list(unknown)}")]
    return tuple(changes), notes if unknown else []


def _reply_change(prepared: PreparedCase, before: str, after: str) -> ReplyChange:
    lost: list[str] = []
    better = False
    for config in prepared.suite.graders:
        grader = build_grader(config)
        old = grader.score(prepared.case, before).score
        new = grader.score(prepared.case, after).score
        better = better or new > old
        if new < old:
            lost.append(config.id)
    move = Move.WORSE if lost else Move.BETTER if better else Move.OTHER
    return ReplyChange(prepared.label, move, before, after, tuple(lost))


def _stale_recording(prepared: PreparedCase, status: Stale) -> StaleRecording:
    """Return the reason, and for a changed request also the changed fields."""
    changes: tuple[Change, ...] = ()
    if status.reason == REQUEST_CHANGED and status.recording is not None:
        changes = find_changes(status.recording.key_material, prepared.material)
    stored = None if status.recording is None else status.recording.request_key
    return StaleRecording(prepared.label, status.reason, changes, stored, prepared.request_key)


def _suite_results(
    project: Project, evaluation: Evaluation, gated: Sequence[GatedMetric]
) -> tuple[SuiteResult, ...]:
    """Return the selected suites with every metric in config order, also those with no score."""
    replies: dict[str, dict[str, Reply]] = {files.suite.name: {} for files in project.suites}
    for item in evaluation.cases:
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


def _removed_suite_dirs(project: Project) -> list[Path]:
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


def _orphans(project: Project, *, all_suites: bool) -> tuple[tuple[str, ...] | None, list[Note]]:
    """Return the recordings that no case of the config uses, and a notice with them.

    Orphans do not change the exit code. So a folder that cannot be listed gives a notice too,
    and not an error. The list is then ``None``. With ``--suite``, only the folders of the selected
    suites are listed.
    """
    root = project.loaded.root
    try:
        orphans = [
            path
            for files in project.suites
            for path in find_orphans(
                paths.recordings_root(root) / files.suite.name, {case.id for case in files.cases}
            )
        ]
        if all_suites:
            for folder in _removed_suite_dirs(project):
                orphans.extend(find_orphans(folder, ()))
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        text = f"the orphan recordings are not known; a folder cannot be read: {reason}"
        return None, [_notice(text)]
    names = tuple(path.relative_to(root).as_posix() for path in orphans)
    return names, [_notice(f"orphan recordings {path_list(names)}")] if names else []


def _removed(project: Project, base: Base) -> list[str]:
    """Return the ids that the base score file has and the config does not have.

    With ``--suite``, the graders of the suites that are not selected are not reported.
    """
    if base.scores is None:
        return []
    graders = {
        files.suite.name: {grader.id for grader in files.suite.graders} for files in project.suites
    }
    config_names = {suite.name for suite in project.loaded.config.suites}
    removed: list[str] = []
    for name, entry in sorted(base.scores.suites.items()):
        if name in graders:
            removed.extend(f"{name}/{g}" for g in sorted(entry.metrics) if g not in graders[name])
        elif name not in config_names:
            removed.append(name)
    return removed


def _base_notes(base: Base, gated: Sequence[GatedMetric]) -> list[Note]:
    """Return a visible note for each comparison with the base that does not or cannot occur."""
    if base.ref is None:
        return [_notice(baseref.NO_BASE_REF_NOTICE)]
    notes = [_notice(baseref.same_commit_notice(base.ref))] if base.is_head else []
    if base.scores is None:
        return [*notes, _warning(baseref.missing_base_file_warning(base.path, base.ref))]
    for item in gated:
        label = f"{item.metric.suite}/{item.metric.grader_id}"
        skipped = "; `max_drop` is not checked" if item.max_drop_skipped else ""
        if item.not_compared is NotCompared.GRADER_CHANGED:
            notes.append(
                _warning(f"{label}: grader changed; the scores are not comparable{skipped}")
            )
        elif skipped:
            notes.append(_warning(f"{label}: {item.not_compared}{skipped}"))
    return notes


def _cases_notes(base: Base, gated: Sequence[GatedMetric]) -> list[Note]:
    """Return a note for each sign that the cases are not those of the base score.

    Removed cases, easy new cases, and a changed ``expected`` value can all increase a score.
    """
    notes: list[Note] = []
    suites = {} if base.scores is None else base.scores.suites
    for metric in (item.metric for item in gated):
        suite = suites.get(metric.suite)
        entry = None if suite is None else suite.metrics.get(metric.grader_id)
        if entry is not None and entry.case_count != metric.case_count:
            notes.append(
                _warning(
                    f"{metric.suite}/{metric.grader_id}: the number of cases changed: "
                    f"base {entry.case_count}, now {metric.case_count}"
                )
            )
    # One note for each file. A list with a limit can hide a file behind new files.
    notes.extend(_notice(f"cases file changed: {path}") for path in base.changed_cases)
    return notes


def _not_checked_notes(project: Project) -> list[Note]:
    """Return a notice with the suites that ``--suite`` leaves out."""
    selected = {files.suite.name for files in project.suites}
    names = [suite.name for suite in project.loaded.config.suites]
    left_out = [name for name in names if name not in selected]
    if not left_out:
        return []
    count = f"{len(selected)} of {len(names)} suites checked"
    return [_notice(f"{count}; not checked {path_list(left_out)}")]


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
    emit: Callable[[str], None],
    environ: Mapping[str, str] | None = None,
    form: Callable[[CheckResult], Iterable[str]] = plain_lines,
) -> Findings:
    """Run ``check`` and print each line of ``form`` with ``emit``. Return what the run found.

    The base ref is ``base_ref``, else ``origin/$GITHUB_BASE_REF`` from ``environ`` (default:
    the process environment). Raise an ``EvalpinError`` with exit code 2 for a problem in the
    config, the files, the score file, or the base ref.

    The Markdown report goes to ``report_md`` and to the file that ``GITHUB_STEP_SUMMARY`` names.
    The JSON report goes to ``report_json``.
    A run that stops with an error writes a report with the error. A report file that cannot be
    written is exit code 2. A bug in the report code is only a warning.
    """
    env = os.environ if environ is None else environ
    summary = env.get(report.SUMMARY_VARIABLE, "")
    # A path of the project gets no report, not even the one with this error.
    wrong = ""
    if report_md is not None and _is_project_file(report_md, config):
        wrong, report_md = "--report-md", None
    if report_json is not None and _is_project_file(report_json, config):
        wrong, report_json = "--report-json", None
    if report_json is not None:
        _prepare_json(report_json, (report_md, summary), config.parent)
    try:
        if wrong:
            _refuse_project_file(wrong)
        ref = baseref.resolve_base_ref(base_ref, env)
        return _check(config, suites, ref, report_md, report_json, summary, emit, form)
    except Exception as exc:
        warnings = report.deliver_error(exc, report_md, summary, config.parent)
        if report_json is not None:
            warnings += json_report.deliver_error(exc, report_json, config.parent)
        for warning in warnings:
            with contextlib.suppress(Exception):  # the first error can come from emit
                emit(warning)
        raise


def _is_project_file(path: Path, config: Path) -> bool:
    """Return whether a report at ``path`` would replace the config or a file in ``.evalpin/``."""
    real = Path(os.path.realpath(path))
    if real == Path(os.path.realpath(config)):  # also if there is no config yet
        return True
    data = config.parent / paths.DATA_DIR
    for part, own in ((real, config), *((folder, data) for folder in real.parents)):
        with contextlib.suppress(OSError, ValueError):  # one of them does not exist
            if part.samefile(own):  # also true for a hard link, and for a name in upper case
                return True
    return False


def _refuse_project_file(flag: str) -> NoReturn:
    raise CliUsageError(
        f"the file of {flag} is the config or a file in {paths.DATA_DIR}/",
        fix="Use a different path for the report.",
    )


def _prepare_json(path: Path, others: Iterable[Path | str | None], project: Path) -> None:
    """Refuse the path of another report, and make an old report empty.

    A run that is killed writes no report. An empty file is not JSON, so nobody can read the result
    of an earlier run as the result of this run.
    """
    if any(other and os.path.realpath(other) == os.path.realpath(path) for other in others):
        raise CliUsageError(
            "the file of --report-json is also the file of the Markdown report",
            fix="Use a different path for each report.",
        )
    # If this write fails, the write at the end fails too, and it reports the error.
    with contextlib.suppress(OSError, UsageError):
        if path.is_file():  # not a pipe: its reader would see an end here
            report.write_file(b"", path, project)


def collect(project: Project, suites: Sequence[str], ref: str | None) -> CheckResult:
    """Compare and score the project, and return all facts. This function prints nothing."""
    evaluation = evaluate(project)
    committed = scorefile.read_score_file(paths.score_file_path(project.loaded.root))
    compared = _compared_suites(project, evaluation, committed, all_suites=not suites)
    differences: tuple[str, ...] = ()
    if compared:
        differences = scorefile.differences(
            committed, scorefile.from_metrics(evaluation.metrics), suites=compared
        )
    base = read_base(project, ref, suites)
    gated = gate_metrics(evaluation.metrics, base)
    reply_changes, reply_notes = _reply_changes(project, evaluation, base)
    stale = tuple(_stale_recording(prepared, status) for prepared, status in evaluation.stale)
    missing = tuple(prepared.label for prepared in evaluation.missing)
    orphans, orphan_notes = _orphans(project, all_suites=not suites)
    return CheckResult(
        suites=_suite_results(project, evaluation, gated),
        base_ref=ref,
        stale=stale,
        missing=missing,
        differences=differences,
        changed=None if base.ref is None else base.changed,
        notes=(
            *_base_notes(base, gated),
            *_cases_notes(base, gated),
            *reply_notes,
            *(_notice(f"removed: {name}") for name in _removed(project, base)),
            *_not_checked_notes(project),
            *_finish_reason_notes(evaluation),
            *orphan_notes,
        ),
        fix=RECORD_HINT if stale or missing or differences else None,
        reply_changes=reply_changes,
        orphans=orphans,
    )


def _check(
    config: Path,
    suites: Sequence[str],
    ref: str | None,
    report_md: Path | None,
    report_json: Path | None,
    summary: str,
    emit: Callable[[str], None],
    form: Callable[[CheckResult], Iterable[str]],
) -> Findings:
    project = load_project(config, suites=suites)
    result = collect(project, suites, ref)
    for line in form(result):
        emit(line)
    # After the console lines, so that a problem with a report does not hide the result.
    warnings: list[str] = []
    root = project.loaded.root
    try:
        if report_md is not None or summary:
            warnings += report.deliver(report.render(result), report_md, summary, root)
    except UsageError:  # the report file cannot be written
        raise
    except Exception as exc:
        warnings.append(report.bug_warning(exc))
    try:
        if report_json is not None:
            report.write_file(json_report.render(result), report_json, root)
    except UsageError:
        raise
    except Exception as exc:
        warnings.append(report.bug_warning(exc))
    for warning in warnings:
        emit(one_line(warning))
    return result.findings
