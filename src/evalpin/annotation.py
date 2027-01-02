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
from evalpin.scoring import GatedMetric, format_units, units_or_dash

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
    if failed := [item for _, item in result.failed]:
        if not all(map(_has_valid_ids, failed[:MAX_METRICS])):
            return None
        names = ", ".join(map(_metric_text, failed[:MAX_METRICS]))
        more = f", and {len(failed) - MAX_METRICS} more" if len(failed) > MAX_METRICS else ""
        parts.append(f"The gate fails: {names}{more}.")
    parts.append("The log and the job summary have the details.")
    return f"::error title=evalpin check::{' '.join(parts)}"


def _has_valid_ids(item: GatedMetric) -> bool:
    # Not match(): with it, "$" also accepts a line end after the id.
    suite = re.fullmatch(SUITE_NAME_PATTERN, item.metric.suite)
    return bool(suite and re.fullmatch(GRADER_ID_PATTERN, item.metric.grader_id))


def _metric_text(item: GatedMetric) -> str:
    gate, rules = item.limits, []
    if item.below_min:
        rules.append(f"min {units_or_dash(gate.min_e4)}")
    if item.over_max_drop:
        drop, limit = format_units(-(item.delta_e4 or 0)), units_or_dash(gate.max_drop_e4)
        rules.append(f"drop {drop}, max_drop {limit}")
    if item.above_max:
        rules.append(f"max {units_or_dash(gate.max_e4)}")
    return f"{item.label} {format_units(item.metric.score_e4)} ({', '.join(rules)})"
