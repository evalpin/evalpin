"""One error annotation for GitHub Actions, if ``check`` does not pass.

GitHub shows it on the page of the run and in the tab "Checks" of a pull request. It is a line that
GitHub reads as a command, so ``errors.escape_commands`` does not change it, as it does all other lines.
For this reason, no free text can get into it: only the words of this file, numbers, and the ids of
suites and graders. A pull request can choose an id, so this file checks the rule for ids again.
"""

import re
from typing import Final

from evalpin.check_result import CheckResult
from evalpin.config import GRADER_ID_PATTERN, SUITE_NAME_PATTERN
from evalpin.errors import ExitCode, exit_code
from evalpin.scoring import GatedMetric, format_units

MAX_METRICS: Final = 5


def error_command(result: CheckResult) -> str | None:
    """Return the line for GitHub, or ``None`` if ``check`` passes or an id is not valid."""
    if exit_code(result.findings) is ExitCode.OK:
        return None
    parts = []
    if result.stale or result.missing:
        parts.append(f"Recordings: {len(result.stale)} stale, {len(result.missing)} missing.")
    elif result.findings.score_file_mismatch:
        parts.append("The score file is not up to date.")
    failed = [item for suite in result.suites for item in suite.scored if item.result == "FAIL"]
    if failed:
        texts = [_metric_text(item) for item in failed[:MAX_METRICS]]
        names = [text for text in texts if text is not None]
        if len(names) != len(texts):
            return None
        more = f", and {len(failed) - MAX_METRICS} more" if len(failed) > MAX_METRICS else ""
        parts.append(f"The gate fails: {', '.join(names)}{more}.")
    parts.append("The log and the job summary have the details.")
    return f"::error title=evalpin check::{' '.join(parts)}"


def _metric_text(item: GatedMetric) -> str | None:
    metric, gate, delta = item.metric, item.metric.gate, item.delta_e4
    # Not match(): with it, "$" also accepts a line end after the id.
    if not re.fullmatch(SUITE_NAME_PATTERN, metric.suite) or not re.fullmatch(
        GRADER_ID_PATTERN, metric.grader_id
    ):
        return None
    rules = []
    if gate is not None and gate.min_e4 is not None and item.below_min:
        rules.append(f"min {format_units(gate.min_e4)}")
    if (
        gate is not None
        and gate.max_drop_e4 is not None
        and delta is not None
        and item.over_max_drop
    ):
        rules.append(f"drop {format_units(-delta)}, max_drop {format_units(gate.max_drop_e4)}")
    if gate is not None and gate.max_e4 is not None and item.above_max:
        rules.append(f"max {format_units(gate.max_e4)}")
    return f"{metric.suite}/{metric.grader_id} {format_units(metric.score_e4)} ({', '.join(rules)})"
