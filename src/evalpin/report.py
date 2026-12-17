"""The Markdown report of ``check``: ``--report-md`` and the GitHub job summary (#29).

A pull request from a fork can control each text that comes from a recording, a case, a prompt,
a file name, or the config. So such a text is only written inside a code span or a fenced code
block. Markdown does not interpret anything there: no HTML, link, mention, or table row. The
fence is always longer than the longest run of backticks in the text, and the text is one line
with no control character. The table has only fixed words, numbers, and validated ids.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from evalpin import errors
from evalpin.config import one_line
from evalpin.scoring import (
    GatedMetric,
    GateUnits,
    NotCompared,
    delta_text,
    format_units,
    units_or_dash,
)
from evalpin.stale import crop

SUMMARY_VARIABLE: Final = "GITHUB_STEP_SUMMARY"
# GitHub refuses a job summary of more than 1 MiB for one step.
MAX_BYTES: Final = 500 * 1024
# Each of the six sections gets a part of a report that is too long. One limit for the whole text
# is not enough: many stale recordings could then hide the list of changed recordings.
_SECTION_BYTES: Final = 80 * 1024
# 200 characters of at most 4 bytes for each line: always below MAX_BYTES.
_MAX_ERROR_LINES: Final = 500
TRUNCATED: Final = "report truncated"

_BACKTICKS: Final = re.compile("`+")
_STATUS_WORDS: Final = {"A": "added", "D": "deleted", "M": "modified", "T": "type changed"}
_STALE_POLICY: Final = (
    "If you have no API key, for example on a fork: you do not need to do more. "
    "A maintainer records these cases."
)
_CHANGED_POLICY: Final = (
    "Maintainer: read the diff of each changed recording, or record it again, before you merge. "
    "A recording has no signature, so `check` cannot find a changed reply if the scores match."
)


class _Changed(Protocol):
    """A changed recording file, see ``baseref.ChangedRecording``."""

    @property
    def status(self) -> str: ...
    @property
    def path(self) -> str: ...


@dataclass(frozen=True, slots=True)
class UnscoredMetric:
    """A metric with no score, because a recording of its suite is stale or missing."""

    suite: str
    grader_id: str
    gate: GateUnits | None


@dataclass(frozen=True, slots=True)
class StaleItem:
    """A stale recording. ``lines`` are the lines of ``stale.change_lines``."""

    label: str
    reason: str
    lines: Sequence[str]


@dataclass(frozen=True, slots=True)
class Report:
    """What the report shows. ``changed`` is ``None`` if there is no base ref."""

    result: str
    metrics: Sequence[GatedMetric | UnscoredMetric]
    stale: Sequence[StaleItem]
    missing: Sequence[str]
    differences: Sequence[str]
    changed: Sequence[_Changed] | None
    notes: Sequence[str]
    fix: str | None


def _longest_run(text: str) -> int:
    return max((len(run) for run in _BACKTICKS.findall(text)), default=0)


def code_span(text: str) -> str:
    """Return a code span that shows the text as it is."""
    text = one_line(text)
    fence = "`" * (_longest_run(text) + 1)
    # Markdown removes one space from both sides if both sides have one.
    edges = text[:1] + text[-1:]
    pad = " " if not text or "`" in edges or (edges == "  " and text.strip()) else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def code_block(lines: Sequence[str]) -> str:
    """Return a fenced code block that shows the lines as they are."""
    text = "\n".join(one_line(line) for line in lines)
    fence = "`" * max(3, _longest_run(text) + 1)
    return f"{fence}text\n{text}\n{fence}"


def _gate_text(gate: GateUnits | None) -> str:
    if gate is None:
        return "none"
    rules = (("min", gate.min_e4), ("max_drop", gate.max_drop_e4))
    return ", ".join(f"{name} {format_units(e4)}" for name, e4 in rules if e4 is not None)


def _result_text(item: GatedMetric) -> str:
    reasons = []
    if item.below_min:
        reasons.append("below min")
    if item.over_max_drop:
        reasons.append("over max_drop")
    # With no base ref, a notice says it once for all metrics.
    if item.not_compared is not None and (
        item.not_compared is not NotCompared.NO_BASE_REF or item.max_drop_skipped
    ):
        reasons.append(str(item.not_compared))
    return f"{item.result} ({', '.join(reasons)})" if reasons else item.result


def _row(item: GatedMetric | UnscoredMetric) -> str:
    if isinstance(item, UnscoredMetric):
        name, gate = f"{item.suite}/{item.grader_id}", _gate_text(item.gate)
        return f"| `{name}` | - | - | - | {gate} | no score |"
    metric = item.metric
    cells = (
        f"`{metric.suite}/{metric.grader_id}`",
        format_units(metric.score_e4),
        units_or_dash(item.base_e4),
        delta_text(item.delta_e4),
        _gate_text(metric.gate),
        _result_text(item),
    )
    return f"| {' | '.join(cells)} |"


def _stale_block(item: StaleItem) -> str:
    line = f"{code_span(item.label)}: {code_span(crop(item.reason))}"
    return f"{line}\n\n{code_block(item.lines)}\n" if item.lines else f"{line}\n"


def _changed_line(change: _Changed) -> str:
    word = _STATUS_WORDS.get(change.status, "changed")
    return f"- {word}: {code_span(crop(change.path))}"


def _fit(blocks: Sequence[str], what: str, limit: int | None) -> str:
    """Join the blocks. With a limit, leave out the blocks at the end that do not fit."""
    if limit is None:
        return "\n".join(blocks)
    size, kept = 0, 0
    for block in blocks:
        size += len(block.encode("utf-8", "backslashreplace")) + 1
        if size > limit:
            break
        kept += 1
    if kept == len(blocks):
        return "\n".join(blocks)
    cut = f"{TRUNCATED}: {len(blocks) - kept} more {what}"
    return "\n".join([*blocks[:kept], "", cut])


def _render(report: Report, limit: int | None) -> str:
    parts = [f"## evalpin check: {report.result}"]
    header = "| Metric | Score | Base | Delta | Gate | Result |\n|---|---|---|---|---|---|\n"
    parts.append(header + _fit([_row(item) for item in report.metrics], "metrics", limit))
    if report.stale:
        blocks = [_stale_block(item) for item in report.stale]
        parts.append(f"### Stale recordings ({len(blocks)})")
        parts.append(_fit(blocks, "stale recordings", limit))
    if report.missing:
        parts.append(f"### Missing recordings ({len(report.missing)})")
        items = [f"- {code_span(crop(label))}" for label in report.missing]
        parts.append(_fit(items, "missing recordings", limit))
    if report.stale or report.missing:
        parts.append(_STALE_POLICY)
    if report.differences:
        parts.append("### The score file does not match the recordings")
        # Not cropped: the new value is at the end of the line.
        items = [f"- {code_span(line)}" for line in report.differences]
        parts.append(_fit(items, "differences", limit))
    if report.changed is None:
        parts.append("Changed recordings: not known (no base ref)")
    elif report.changed:
        parts.append(f"### Changed recordings ({len(report.changed)})")
        items = [_changed_line(change) for change in report.changed]
        parts.append(_fit(items, "changed recordings", limit))
        parts.append(_CHANGED_POLICY)
    if report.notes:
        parts.append("### Warnings and notices")
        items = [f"- {code_span(note)}" for note in report.notes]
        parts.append(_fit(items, "warnings and notices", limit))
    if report.fix is not None:
        parts.append(report.fix)
    return "\n\n".join(part.rstrip("\n") for part in parts) + "\n"


def _to_bytes(text: str) -> bytes:
    """Redact the text, then encode it. A lone surrogate becomes a visible escape."""
    return errors.redact(text).encode("utf-8", "backslashreplace")


def render(report: Report) -> bytes:
    """Return the report as UTF-8, at most ``MAX_BYTES`` long."""
    data = _to_bytes(_render(report, None))
    return data if len(data) <= MAX_BYTES else _to_bytes(_render(report, _SECTION_BYTES))


def render_error(exc: Exception) -> bytes:
    """Return the report of a run that stopped with an error: the code and the error lines."""
    code, lines = errors.ExitCode.INTERNAL_ERROR, [errors.internal_error_line(exc)]
    if isinstance(exc, errors.EvalpinError) and exc.exit_code != code:
        code, lines = exc.exit_code, errors.error_lines(exc)
    title = f"## evalpin check: exit {int(code)} {code.name}"
    data = _to_bytes(f"{title}\n\n{code_block(lines)}\n")
    if len(data) <= MAX_BYTES:
        return data
    kept = lines[:_MAX_ERROR_LINES]
    block = code_block([crop(line) for line in kept])
    return _to_bytes(f"{title}\n\n{block}\n\n{TRUNCATED}: {len(lines) - len(kept)} more errors\n")


def _append(path: Path, data: bytes) -> None:
    with path.open("ab") as file:
        # Another command of the step can write to the file first. Do not continue its last line.
        file.write(b"\n" + data if file.tell() else data)


def deliver(data: bytes, report_md: Path | None, summary: str) -> list[str]:
    """Write the report file and append to the job summary. Return the warnings to print.

    A report file that cannot be written is exit 2, because the user asked for it. A job summary
    that cannot be written is a warning: the result of the gate does not depend on it.
    """
    if report_md is not None:
        try:
            report_md.write_bytes(data)
        except OSError as exc:
            raise errors.UsageError(
                f"cannot write the report {one_line(str(report_md))}",
                why=exc.strerror or type(exc).__name__,
                fix="Use a path in a folder that exists and that you can write to.",
            ) from None
    if not summary:
        return []
    try:
        # `--report-md "$GITHUB_STEP_SUMMARY"` must not give the report two times.
        if report_md is None or not _same_file(report_md, Path(summary)):
            _append(Path(summary), data)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        return [f"warning: cannot write the job summary ({SUMMARY_VARIABLE}): {reason}"]
    return []


def _same_file(first: Path, second: Path) -> bool:
    return second.exists() and first.samefile(second)


def deliver_error(exc: Exception, report_md: Path | None, summary: str) -> None:
    """Write the report of a failed run. A second error must not hide the first one."""
    data = render_error(exc)
    for path, name in ((report_md, ""), (None, summary)):
        try:
            deliver(data, path, name)
        except errors.UsageError:
            continue
