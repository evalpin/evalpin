"""The Markdown report of ``check``: ``--report-md`` and the GitHub job summary (#29).

A pull request from a fork can control each text that comes from a recording, a case, a prompt,
a file name, or the config. So such a text is only written inside a code span or a fenced code
block. Markdown does not interpret anything there: no HTML, link, mention, or table row. The
fence is always longer than the longest run of backticks in the text, and the text is one line
with no control character. The table has only fixed words, numbers, and validated ids: a ``|`` in a
code span ends the cell of a table on GitHub, so each other text is in a list. The only HTML is the
fixed text of a part that is folded.
"""

import contextlib
import os
import re
import stat
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from evalpin import errors, paths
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
# The sections of a report that is too long share this. The rest is for the titles and the fixed
# text. No section can use all of it: many stale recordings must not hide the changed recordings.
_LISTS_BYTES: Final = MAX_BYTES - 10 * 1024
# 200 characters of at most 4 bytes for each line: always below MAX_BYTES.
_MAX_ERROR_LINES: Final = 500
TRUNCATED: Final = "report truncated"
VISIBLE: Final = 20  # the rest of a longer list is folded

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
    """The stale recordings with one change. ``lines`` are the lines of ``stale.change_lines``."""

    names: str
    count: int
    reason: str
    lines: Sequence[str]


@dataclass(frozen=True, slots=True)
class WrongItem:
    """A wrong reply of a metric that fails. The two texts are in quotes, and short."""

    label: str
    expected: str | None
    reply: str
    word: str


@dataclass(frozen=True, slots=True)
class ReplyItem:
    """A reply that changed from the base. The two texts are in quotes, and short."""

    label: str
    word: str
    before: str
    after: str


@dataclass(frozen=True, slots=True)
class Report:
    """What the report shows. ``changed`` is ``None`` if there is no base ref."""

    result: str
    next_step: str | None
    metrics: Sequence[GatedMetric | UnscoredMetric]
    wrong: Sequence[WrongItem]
    replies: Sequence[ReplyItem]
    reply_counts: str
    stale: Sequence[StaleItem]
    missing: Sequence[str]
    differences: Sequence[str]
    changed: Sequence[_Changed] | None
    notes: Sequence[str]


def _longest_run(text: str) -> int:
    return max((len(run) for run in _BACKTICKS.findall(text)), default=0)


def code_span(text: str) -> str:
    """Return a code span that shows the text as it is, with no GitHub command.

    A report can go to the job log, for example with ``--report-md /dev/stdout``.
    """
    text = errors.escape_commands(one_line(text))
    fence = "`" * (_longest_run(text) + 1)
    # Markdown removes one space from both sides if both sides have one.
    edges = text[:1] + text[-1:]
    pad = " " if not text or "`" in edges or (edges == "  " and text.strip()) else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def code_block(lines: Sequence[str]) -> str:
    """Return a fenced code block that shows the lines as they are, with no GitHub command."""
    text = errors.escape_commands("\n".join(one_line(line) for line in lines))
    fence = "`" * max(3, _longest_run(text) + 1)
    return f"{fence}text\n{text}\n{fence}"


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
    word = f"**{item.result}**" if item.result == "FAIL" else item.result
    return f"{word} ({', '.join(reasons)})" if reasons else word


def _row(item: GatedMetric | UnscoredMetric) -> str:
    if isinstance(item, UnscoredMetric):
        name, gate = f"{item.suite}/{item.grader_id}", item.gate
        numbers = ["-"] * 4
        result = "no score"
    else:
        name, gate = f"{item.metric.suite}/{item.metric.grader_id}", item.metric.gate
        numbers = [
            format_units(item.metric.score_e4),
            units_or_dash(item.base_e4),
            delta_text(item.delta_e4),
            units_or_dash(item.needs_e4),
        ]
        result = _result_text(item)
    limits = (None, None) if gate is None else (gate.min_e4, gate.max_drop_e4)
    return f"| {' | '.join([result, f'`{name}`', *numbers, *map(units_or_dash, limits)])} |"


def _wrong_line(item: WrongItem) -> str:
    expected = "" if item.expected is None else f"expected {code_span(item.expected)}, "
    word = f" (**{item.word}**)" if item.word else ""
    return f"- {code_span(item.label)}: {expected}got {code_span(item.reply)}{word}"


def _reply_line(item: ReplyItem) -> str:
    texts = f"was {code_span(item.before)}, now {code_span(item.after)}"
    return f"- **{item.word}**: {code_span(item.label)} {texts}"


def _stale_block(item: StaleItem) -> str:
    line = f"{code_span(item.names)}: {code_span(crop(item.reason))}"
    return f"{line}\n\n{code_block(item.lines)}\n" if item.lines else f"{line}\n"


def _changed_line(change: _Changed) -> str:
    word = _STATUS_WORDS.get(change.status, "changed")
    return f"- {word}: {code_span(crop(change.path))}"


def _size(block: str) -> int:
    """Return the bytes of a block and its line end."""
    return len(block.encode("utf-8", "backslashreplace")) + 1


def _fit(blocks: Sequence[str], what: str, limit: int | None, visible: int | None = None) -> str:
    """Join the blocks. With a limit, leave out the blocks at the end that do not fit.

    With ``visible``, the blocks after this number are folded. A reader can open them.
    """
    size, kept = 0, 0
    for block in blocks:
        size += _size(block)
        if limit is not None and size > limit:
            break
        kept += 1
    lines = list(blocks[:kept])
    if visible is not None and kept > visible:
        title = f"<details><summary>{kept - visible} more</summary>"
        lines[visible:] = ["", title, "", *lines[visible:], "", "</details>"]
    if kept < len(blocks):
        lines += ["", f"{TRUNCATED}: {len(blocks) - kept} more {what}"]
    return "\n".join(lines)


def _section_limit(sizes: Sequence[int], total: int) -> int:
    """Return the limit for each section, so that all sections together fit in ``total``.

    A section below the limit is complete, and the large sections share what it leaves.
    """
    left = total
    for n, size in enumerate(sorted(sizes)):
        share = left // (len(sizes) - n)
        if size > share:
            return share
        left -= size
    return total


def _lists(report: Report) -> dict[str, list[str]]:
    """Return the blocks of each section. The key is the name in the line of a cut."""
    return {
        "metrics": [_row(item) for item in report.metrics],
        "wrong replies": [_wrong_line(item) for item in report.wrong],
        "changed replies": [_reply_line(item) for item in report.replies],
        "changes of stale recordings": [_stale_block(item) for item in report.stale],
        "missing recordings": [f"- {code_span(crop(label))}" for label in report.missing],
        # Not cropped: the new value is at the end of the line.
        "differences": [f"- {code_span(line)}" for line in report.differences],
        "changed recordings": [_changed_line(change) for change in report.changed or ()],
        "warnings and notices": [f"- {code_span(note)}" for note in report.notes],
    }


def _render(report: Report, lists: Mapping[str, Sequence[str]], limit: int | None) -> str:
    def section(what: str, visible: int | None = VISIBLE) -> str:
        return _fit(lists[what], what, limit, visible)

    header = (
        "| Result | Metric | Score | Base | Change | Needs | min | max_drop |\n"
        "|---|---|---|---|---|---|---|---|\n"
    )
    parts = [f"## evalpin check: {report.result}"]
    if report.next_step is not None:
        parts.append(f"**Next:** {report.next_step}")
    parts.append(header + section("metrics", None))
    if report.wrong:
        parts += [f"### Wrong replies ({len(report.wrong)})", section("wrong replies")]
    if report.replies:
        parts += [
            f"### Changed replies ({len(report.replies)}): {report.reply_counts}",
            section("changed replies"),
        ]
    if report.stale:
        number = sum(item.count for item in report.stale)
        parts += [
            f"### Stale recordings ({number})",
            section("changes of stale recordings", None),
        ]
    if report.missing:
        parts += [f"### Missing recordings ({len(report.missing)})", section("missing recordings")]
    if report.stale or report.missing:
        parts.append(_STALE_POLICY)
    if report.differences:
        parts += ["### The score file does not match the recordings", section("differences")]
    if report.changed is None:
        parts.append("Changed recordings: not known (no base ref)")
    elif report.changed:
        parts += [f"### Changed recordings ({len(report.changed)})", section("changed recordings")]
        parts.append(_CHANGED_POLICY)
    if report.notes:
        parts += ["### Warnings and notices", section("warnings and notices", None)]
    return "\n\n".join(part.rstrip("\n") for part in parts) + "\n"


def _to_bytes(text: str) -> bytes:
    """Redact the text, then encode it. A lone surrogate becomes a visible escape."""
    return errors.redact(text).encode("utf-8", "backslashreplace")


def render(report: Report) -> bytes:
    """Return the report as UTF-8, at most ``MAX_BYTES`` long."""
    lists = _lists(report)
    data = _to_bytes(_render(report, lists, None))
    if len(data) <= MAX_BYTES:
        return data
    sizes = [sum(map(_size, blocks)) for blocks in lists.values()]
    return _to_bytes(_render(report, lists, _section_limit(sizes, _LISTS_BYTES)))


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


def _append(fd: int, data: bytes) -> None:
    # Another command of the step can write to the file first. Do not continue its last line.
    paths.write_output(fd, b"\n" + data if os.fstat(fd).st_size else data)


def _replace(fd: int, data: bytes) -> None:
    if stat.S_ISREG(os.fstat(fd).st_mode):  # not a pipe or a terminal, such as /dev/stdout
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)  # on macOS, /dev/stdout has the position of the output
    paths.write_output(fd, data)


@contextlib.contextmanager
def _opened(path: Path, project: Path) -> Iterator[int]:
    fd = paths.open_output(path, project)
    try:
        yield fd
    finally:
        os.close(fd)


def _is_file(fd: int, path: str) -> bool:
    """Return True if ``path`` names the open file."""
    try:
        return bool(path) and os.path.samestat(os.fstat(fd), os.stat(path))  # noqa: PTH116
    except OSError:  # there is no such file
        return False


def deliver(data: bytes, report_md: Path | None, summary: str, project: Path = Path()) -> list[str]:
    """Write the report file and append to the job summary. Return the warnings to print.

    A report file that cannot be written is exit 2, because the user asked for it. A job summary
    that cannot be written is a warning: the result of the gate does not depend on it.

    With ``--report-md "$GITHUB_STEP_SUMMARY"`` both are one file. Then the report is appended one
    time, so the text of an earlier command of the step stays.

    No write goes through a symbolic link that a pull request can add. ``project`` is the folder
    of the config. See ``paths.open_output``.
    """
    same = False
    if report_md is not None:
        fix = "Use a path in a folder that exists and that you can write to."
        try:
            with _opened(report_md, project) as fd:
                same = _is_file(fd, summary)
                (_append if same else _replace)(fd, data)
        except OSError as exc:
            if isinstance(exc, paths.OutputLinkError):
                fix = "Delete the link, or use a path with no link."
            raise errors.UsageError(
                f"cannot write the report {one_line(str(report_md))}",
                why=one_line(exc.strerror or type(exc).__name__),
                fix=fix,
            ) from None
    if not summary or same:
        return []
    try:
        with _opened(Path(summary), project) as fd:
            _append(fd, data)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        return [f"warning: cannot write the job summary ({SUMMARY_VARIABLE}): {reason}"]
    return []


def bug_warning(exc: Exception) -> str:
    """Return the warning for a bug in the report code. The exit code of the run stays."""
    return f"warning: the report is not complete: {errors.internal_error_line(exc)}"


def deliver_error(
    exc: Exception, report_md: Path | None, summary: str, project: Path = Path()
) -> list[str]:
    """Write the report of a failed run. Return the warnings. A second error never gets out."""
    try:
        data = render_error(exc)
        try:
            return deliver(data, report_md, summary, project)
        except errors.UsageError:  # the report file; the job summary can still show the error
            return deliver(data, None, summary, project)
    except Exception as bug:
        return [bug_warning(bug)]
