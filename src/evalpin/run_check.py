"""The ``check`` pipeline: replay the recordings, score them, and apply the gate (#13).

``evaluate`` is the one scoring path. ``check`` and ``record`` both call it, so a score that
``record`` writes is the score that ``check`` calculates. Nothing here opens a socket or calls a
provider. The Markdown report is the only file that ``check`` writes.
"""

import contextlib
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from evalpin import baseref, paths, report, scorefile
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
    ConfigError,
    ConfigIssue,
    Findings,
    KeyMaterialError,
    UsageError,
    exit_code,
)
from evalpin.graders import build_grader
from evalpin.keys import build_key_material, request_key
from evalpin.messages import JsonValue, Message
from evalpin.recordings import (
    REQUEST_CHANGED,
    Fresh,
    Missing,
    Stale,
    Status,
    classify,
    find_orphans,
)
from evalpin.render import make_environment, render_suite
from evalpin.scoring import (
    GatedMetric,
    MetricScore,
    NotCompared,
    apply_gate,
    delta_text,
    format_units,
    gate_units,
    min_gate_fails,
    score_metric,
    units_or_dash,
)
from evalpin.stale import change_lines, crop, find_changes

RECORD_HINT = "Run `evalpin record`, then commit the files in .evalpin/."
MAX_PATHS: Final = 20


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
    metrics: list[MetricScore] = []
    for files in project.suites:
        name = files.suite.name
        outputs: dict[str, str] = {}
        for item in evaluated:
            if item.prepared.suite.name == name and isinstance(item.status, Fresh):
                outputs[item.prepared.case.id] = item.status.recording.response.text
        if len(outputs) != len(files.cases):
            continue
        metrics.extend(
            score_metric(name, build_grader(grader), files.cases, outputs, gate=grader.gate)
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


def _short_metric_line(metric: MetricScore) -> str:
    """Return the line for a run with no base ref: ``exact-answer 0.7500 < min 0.9000 FAIL``."""
    line = f"{metric.grader_id} {format_units(metric.score_e4)}"
    gate = metric.gate
    if gate is None:
        return f"{line} (no gate)"
    if gate.min_e4 is not None:
        failed = min_gate_fails(metric.score_e4, gate)
        sign, result = ("<", "FAIL") if failed else (">=", "PASS")
        line = f"{line} {sign} min {format_units(gate.min_e4)} {result}"
    if gate.max_drop_e4 is not None:
        line = f"{line} (max_drop {format_units(gate.max_drop_e4)} is not checked)"
    return line


def _metric_lines(item: GatedMetric, width: int) -> list[str]:
    """Return the row of one metric (02 section 5.3), then one line for each rule that fails."""
    metric, gate = item.metric, item.metric.gate
    min_e4 = None if gate is None else gate.min_e4
    max_drop_e4 = None if gate is None else gate.max_drop_e4
    row = (
        f"  {metric.grader_id:<{width}}   {format_units(metric.score_e4)}"
        f"  base {units_or_dash(item.base_e4):<6}  delta {delta_text(item.delta_e4):<7}"
        f"  min {units_or_dash(min_e4):<6}  max_drop {units_or_dash(max_drop_e4):<6}"
        f"  {item.result}"
    )
    lines = [row if item.not_compared is None else f"{row} ({item.not_compared})"]
    if item.below_min and min_e4 is not None:
        lines.append(f"    {format_units(metric.score_e4)} < min {format_units(min_e4)} FAIL")
    if item.over_max_drop and item.delta_e4 is not None and max_drop_e4 is not None:
        lines.append(
            f"    drop {format_units(-item.delta_e4)} > max_drop {format_units(max_drop_e4)} FAIL"
        )
    return lines


def suite_lines(files: SuiteFiles, gated: Sequence[GatedMetric]) -> list[str]:
    """Return the printed lines of one suite: a title, then the lines of each metric."""
    name = files.suite.name
    lines = [f"suite {name} ({len(files.cases)} cases)"]
    items = [item for item in gated if item.metric.suite == name]
    width = max((len(item.metric.grader_id) for item in items), default=0)
    for item in items:
        if item.not_compared is NotCompared.NO_BASE_REF:
            lines.append(f"  {_short_metric_line(item.metric)}")
        else:
            lines.extend(_metric_lines(item, width))
    if not items:
        lines.append("  no scores, because a recording is stale or missing")
    return lines


def _stale_item(prepared: PreparedCase, status: Stale) -> report.StaleItem:
    """Return the reason, and for a changed request each changed field with its diff."""
    lines: list[str] = []
    if status.reason == REQUEST_CHANGED and status.recording is not None:
        lines = change_lines(find_changes(status.recording.key_material, prepared.material))
    return report.StaleItem(prepared.label, status.reason, lines)


def _report_metrics(
    project: Project, gated: Sequence[GatedMetric]
) -> list[GatedMetric | report.UnscoredMetric]:
    """Return every metric of the selected suites in config order, also those with no score."""
    scored = {(item.metric.suite, item.metric.grader_id): item for item in gated}
    return [
        scored.get((files.suite.name, grader.id))
        or report.UnscoredMetric(files.suite.name, grader.id, gate_units(grader.gate))
        for files in project.suites
        for grader in files.suite.graders
    ]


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


def _path_list(names: Sequence[str]) -> str:
    """Return the number of names and the first ``MAX_PATHS`` names."""
    text = ", ".join(names[:MAX_PATHS])
    more = len(names) - MAX_PATHS
    return f"({len(names)}): {text}" + (f" and {more} more" if more > 0 else "")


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


def orphan_lines(project: Project, *, all_suites: bool) -> list[str]:
    """Return a notice with the recordings that no case of the config uses.

    Orphans do not change the exit code. So a folder that cannot be listed gives a notice too,
    and not an error. With ``--suite``, only the folders of the selected suites are listed.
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
        return [f"notice: the orphan recordings are not known; a folder cannot be read: {reason}"]
    if not orphans:
        return []
    names = [path.relative_to(root).as_posix() for path in orphans]
    return [f"notice: orphan recordings {_path_list(names)}"]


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


def _base_lines(base: Base, gated: Sequence[GatedMetric]) -> list[str]:
    """Return a visible line for each comparison with the base that does not or cannot occur."""
    if base.ref is None:
        return [f"notice: {baseref.NO_BASE_REF_NOTICE}"]
    lines = [f"notice: {baseref.same_commit_notice(base.ref)}"] if base.is_head else []
    if base.scores is None:
        return [*lines, f"warning: {baseref.missing_base_file_warning(base.path, base.ref)}"]
    for item in gated:
        label = f"{item.metric.suite}/{item.metric.grader_id}"
        skipped = "; `max_drop` is not checked" if item.max_drop_skipped else ""
        if item.not_compared is NotCompared.GRADER_CHANGED:
            lines.append(
                f"warning: {label}: grader changed; the scores are not comparable{skipped}"
            )
        elif skipped:
            lines.append(f"warning: {label}: {item.not_compared}{skipped}")
    return lines


def _cases_lines(base: Base, gated: Sequence[GatedMetric]) -> list[str]:
    """Return a line for each sign that the cases are not those of the base score.

    Removed cases, easy new cases, and a changed ``expected`` value can all increase a score.
    """
    lines: list[str] = []
    suites = {} if base.scores is None else base.scores.suites
    for metric in (item.metric for item in gated):
        suite = suites.get(metric.suite)
        entry = None if suite is None else suite.metrics.get(metric.grader_id)
        if entry is not None and entry.case_count != metric.case_count:
            lines.append(
                f"warning: {metric.suite}/{metric.grader_id}: the number of cases changed: "
                f"base {entry.case_count}, now {metric.case_count}"
            )
    # One line for each file. A list with a limit can hide a file behind new files.
    lines.extend(f"notice: cases file changed: {path}" for path in base.changed_cases)
    return lines


def _not_checked_lines(project: Project) -> list[str]:
    """Return a notice with the suites that ``--suite`` leaves out."""
    selected = {files.suite.name for files in project.suites}
    names = [suite.name for suite in project.loaded.config.suites]
    left_out = [name for name in names if name not in selected]
    if not left_out:
        return []
    count = f"{len(selected)} of {len(names)} suites checked"
    return [f"notice: {count}; not checked {_path_list(left_out)}"]


def _finish_reason_lines(evaluation: Evaluation) -> list[str]:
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
    return [f"notice: replies with a `finish_reason` that is not `stop` {_path_list(labels)}"]


def run_check(
    *,
    config: Path,
    suites: Sequence[str],
    base_ref: str | None,
    report_md: Path | None,
    emit: Callable[[str], None],
    environ: Mapping[str, str] | None = None,
) -> Findings:
    """Run ``check`` and print each line with ``emit``. Return what the run found.

    The base ref is ``base_ref``, else ``origin/$GITHUB_BASE_REF`` from ``environ`` (default:
    the process environment). Raise an ``EvalpinError`` with exit code 2 for a problem in the
    config, the files, the score file, or the base ref.

    The Markdown report goes to ``report_md`` and to the file that ``GITHUB_STEP_SUMMARY`` names.
    A run that stops with an error writes a report with the error. A report file that cannot be
    written is exit code 2. A bug in the report code is only a warning.
    """
    env = os.environ if environ is None else environ
    summary = env.get(report.SUMMARY_VARIABLE, "")
    try:
        ref = baseref.resolve_base_ref(base_ref, env)
        return _check(config, suites, ref, report_md, summary, emit)
    except Exception as exc:
        for warning in report.deliver_error(exc, report_md, summary, config.parent):
            with contextlib.suppress(Exception):  # the first error can come from emit
                emit(warning)
        raise


def _check(
    config: Path,
    suites: Sequence[str],
    ref: str | None,
    report_md: Path | None,
    summary: str,
    emit: Callable[[str], None],
) -> Findings:
    project = load_project(config, suites=suites)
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
    below_min = sum(item.below_min for item in gated)
    over_max_drop = sum(item.over_max_drop for item in gated)
    stale = [_stale_item(prepared, status) for prepared, status in evaluation.stale]
    missing = [prepared.label for prepared in evaluation.missing]
    findings = Findings(
        stale=bool(stale or missing),
        score_file_mismatch=bool(differences),
        gate_failed=below_min + over_max_drop > 0,
    )

    lines: list[str] = []
    for files in project.suites:
        lines.extend(suite_lines(files, gated))
    for item in stale:
        lines.append(f"STALE {item.label}: {crop(item.reason)}")
        lines.extend(item.lines)
    lines.extend(f"MISSING {label}" for label in missing)
    if differences:
        lines.append(scorefile.MISMATCH)
        lines.extend(f"  {difference}" for difference in differences)
    fix = RECORD_HINT if findings.stale or findings.score_file_mismatch else None
    if fix is not None:
        lines.append(fix)
    orphans = orphan_lines(project, all_suites=not suites)
    lines.extend(orphans)
    if base.changed:
        lines.append(f"changed recordings {_path_list([c.path for c in base.changed])}")
    notes = _base_lines(base, gated)
    notes.extend(_cases_lines(base, gated))
    notes.extend(f"notice: removed: {name}" for name in _removed(project, base))
    notes.extend(_not_checked_lines(project))
    notes.extend(_finish_reason_lines(evaluation))
    lines.extend(notes)
    result = _result_line(findings, len(stale), len(missing), below_min, over_max_drop)
    lines.append(result)
    for line in lines:
        emit(one_line(line))
    if report_md is None and not summary:
        return findings
    # After the console lines, so that a problem with the report does not hide the result.
    try:
        data = report.render(
            report.Report(
                result=result.removeprefix("result: "),
                metrics=_report_metrics(project, gated),
                stale=stale,
                missing=missing,
                differences=differences,
                changed=None if base.ref is None else base.changed,
                notes=[*orphans, *notes],
                fix=fix,
            )
        )
        warnings = report.deliver(data, report_md, summary, project.loaded.root)
    except UsageError:  # the report file cannot be written
        raise
    except Exception as exc:
        warnings = [report.bug_warning(exc)]
    for warning in warnings:
        emit(one_line(warning))
    return findings


def _result_line(
    findings: Findings, stale: int, missing: int, below_min: int, over_max_drop: int
) -> str:
    code = exit_code(findings)
    details: list[str] = []
    if findings.stale:
        details.append(f"{stale} stale, {missing} missing")
    if findings.score_file_mismatch:
        details.append("score file mismatch")
    if below_min:
        details.append(f"{below_min} below min")
    if over_max_drop:
        details.append(f"{over_max_drop} over max_drop")
    text = f"result: exit {int(code)} {code.name}"
    return f"{text} ({', '.join(details)})" if details else text
