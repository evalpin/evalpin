"""The ``check`` pipeline: replay the recordings, score them, and apply the gate (#13).

``evaluate`` is the one scoring path. ``check`` and ``record`` both call it, so a score that
``record`` writes is the score that ``check`` calculates. Nothing here opens a socket, calls a
provider, or writes a file.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from evalpin import paths, scorefile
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
    exit_code,
)
from evalpin.graders import build_grader
from evalpin.keys import build_key_material, request_key
from evalpin.messages import JsonValue, Message
from evalpin.recordings import REQUEST_CHANGED, Fresh, Missing, Stale, Status, classify
from evalpin.render import make_environment, render_suite
from evalpin.scoring import MetricScore, format_units, min_gate_fails, score_metric
from evalpin.stale import change_lines, crop, find_changes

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


def _metric_line(metric: MetricScore) -> str:
    """Return the line of one metric, for example ``exact-answer 0.7500 < min 0.9000 FAIL``."""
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


def suite_lines(files: SuiteFiles, evaluation: Evaluation) -> list[str]:
    """Return the printed lines of one suite: a title, then one line for each metric."""
    name = files.suite.name
    lines = [f"suite {name} ({len(files.cases)} cases)"]
    metrics = [metric for metric in evaluation.metrics if metric.suite == name]
    if metrics:
        lines.extend(f"  {_metric_line(metric)}" for metric in metrics)
    else:
        lines.append("  no scores, because a recording is stale or missing")
    return lines


def _stale_lines(prepared: PreparedCase, status: Stale) -> list[str]:
    """Return the reason, and for a changed request each changed field with its diff."""
    lines = [f"STALE {prepared.label}: {crop(status.reason)}"]
    if status.reason == REQUEST_CHANGED and status.recording is not None:
        changes = find_changes(status.recording.key_material, prepared.material)
        lines.extend(change_lines(changes))
    return lines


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


def _notices(base_ref: str | None, report_md: Path | None) -> list[str]:
    lines: list[str] = []
    if base_ref is None:
        lines.append("notice: no base ref; only `min` is checked")
    else:
        lines.append("notice: this version does not use --base-ref; only `min` is checked")
    if report_md is not None:
        lines.append("notice: this version does not write the --report-md file")
    return lines


def run_check(
    *,
    config: Path,
    suites: Sequence[str],
    base_ref: str | None,
    report_md: Path | None,
    emit: Callable[[str], None],
) -> Findings:
    """Run ``check`` and print each line with ``emit``. Return what the run found.

    Raise an ``EvalpinError`` with exit code 2 for a problem in the config, the files, or the
    score file. ``base_ref`` and ``report_md`` have no effect yet, and a notice says so.
    """
    project = load_project(config, suites=suites)
    evaluation = evaluate(project)
    committed = scorefile.read_score_file(paths.score_file_path(project.loaded.root))
    compared = _compared_suites(project, evaluation, committed, all_suites=not suites)
    differences: tuple[str, ...] = ()
    if compared:
        differences = scorefile.differences(
            committed, scorefile.from_metrics(evaluation.metrics), suites=compared
        )
    failed = sum(min_gate_fails(metric.score_e4, metric.gate) for metric in evaluation.metrics)
    stale, missing = evaluation.stale, evaluation.missing
    findings = Findings(
        stale=bool(stale or missing),
        score_file_mismatch=bool(differences),
        gate_failed=failed > 0,
    )

    lines: list[str] = []
    for files in project.suites:
        lines.extend(suite_lines(files, evaluation))
    for prepared, status in stale:
        lines.extend(_stale_lines(prepared, status))
    lines.extend(f"MISSING {prepared.label}" for prepared in missing)
    if differences:
        lines.append(scorefile.MISMATCH)
        lines.extend(f"  {difference}" for difference in differences)
    if findings.stale or findings.score_file_mismatch:
        lines.append(RECORD_HINT)
    lines.extend(_notices(base_ref, report_md))
    lines.append(_result_line(findings, len(stale), len(missing), failed))
    for line in lines:
        emit(one_line(line))
    return findings


def _result_line(findings: Findings, stale: int, missing: int, failed: int) -> str:
    code = exit_code(findings)
    details: list[str] = []
    if findings.stale:
        details.append(f"{stale} stale, {missing} missing")
    if findings.score_file_mismatch:
        details.append("score file mismatch")
    if findings.gate_failed:
        details.append(f"{failed} below min")
    text = f"result: exit {int(code)} {code.name}"
    return f"{text} ({', '.join(details)})" if details else text
