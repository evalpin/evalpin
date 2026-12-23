"""The plain text of ``check``: the printed lines of a ``CheckResult``. Pure code, no I/O.

The lines are not safe to print as they are: the caller makes each one a single line and removes
the secrets.
"""

from collections.abc import Sequence
from typing import Final

from evalpin import scorefile
from evalpin.check_result import CheckResult, StaleRecording, SuiteResult
from evalpin.errors import exit_code
from evalpin.scoring import (
    GatedMetric,
    MetricScore,
    NotCompared,
    delta_text,
    format_units,
    min_gate_fails,
    units_or_dash,
)
from evalpin.stale import change_lines, crop

MAX_PATHS: Final = 20


def path_list(names: Sequence[str]) -> str:
    """Return the number of names and the first ``MAX_PATHS`` names."""
    text = ", ".join(names[:MAX_PATHS])
    more = len(names) - MAX_PATHS
    return f"({len(names)}): {text}" + (f" and {more} more" if more > 0 else "")


def check_lines(result: CheckResult) -> list[str]:
    """Return all printed lines. The last one is the result line, and scripts can look for it."""
    lines: list[str] = []
    for suite in result.suites:
        lines.extend(_suite_lines(suite))
    for item in result.stale:
        lines.extend(_stale_lines(item))
    lines.extend(f"MISSING {label}" for label in result.missing)
    if result.differences:
        lines.append(scorefile.MISMATCH)
        lines.extend(f"  {difference}" for difference in result.differences)
    if result.fix is not None:
        lines.append(result.fix)
    lines.extend(note.line for note in result.orphans)
    if result.changed:
        lines.append(f"changed recordings {path_list([c.path for c in result.changed])}")
    lines.extend(note.line for note in result.notes)
    lines.append(f"result: {result_text(result)}")
    return lines


def result_text(result: CheckResult) -> str:
    """Return the exit code, its name, and the reasons: ``exit 1 GATE_FAILED (1 below min)``."""
    findings = result.findings
    code = exit_code(findings)
    details: list[str] = []
    if findings.stale:
        details.append(f"{len(result.stale)} stale, {len(result.missing)} missing")
    if findings.score_file_mismatch:
        details.append("score file mismatch")
    if result.below_min:
        details.append(f"{result.below_min} below min")
    if result.over_max_drop:
        details.append(f"{result.over_max_drop} over max_drop")
    text = f"exit {int(code)} {code.name}"
    return f"{text} ({', '.join(details)})" if details else text


def _stale_lines(item: StaleRecording) -> list[str]:
    """Return the reason, and for a changed request each changed field with its diff."""
    return [f"STALE {item.label}: {crop(item.reason)}", *change_lines(item.changes)]


def _suite_lines(suite: SuiteResult) -> list[str]:
    """Return the lines of one suite: a title, then the lines of each metric."""
    lines = [f"suite {suite.name} ({suite.case_count} cases)"]
    width = max((len(item.metric.grader_id) for item in suite.scored), default=0)
    for item in suite.scored:
        if item.not_compared is NotCompared.NO_BASE_REF:
            lines.append(f"  {_short_metric_line(item.metric)}")
        else:
            lines.extend(_metric_lines(item, width))
    if not suite.scored:
        lines.append("  no scores, because a recording is stale or missing")
    return lines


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
    """Return the row of one metric, then one line for each rule that fails."""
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
