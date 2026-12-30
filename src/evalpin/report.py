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
import sys
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Final

from evalpin import errors, paths
from evalpin.baseref import ChangedRecording
from evalpin.check_result import BadGrade, CheckResult, GradeChange, Move, ReplyChange, WrongReply
from evalpin.check_text import (
    GRADE_HINT,
    MAX_REASON,
    WEAKER_HINT,
    case_names,
    grade_move,
    grade_text,
    grade_totals,
    grades_title,
    grades_word,
    move_counts,
    next_step,
    quoted,
    result_text,
    rule_texts,
    stale_groups,
    step_text,
    weaker_text,
    weaker_title,
)
from evalpin.config import one_line
from evalpin.scoring import (
    GatedMetric,
    NotCompared,
    UnscoredMetric,
    delta_text,
    format_units,
    units_or_dash,
)
from evalpin.stale import change_lines, crop

SUMMARY_VARIABLE: Final = "GITHUB_STEP_SUMMARY"
# GitHub refuses a job summary of more than 1 MiB for one step.
TITLE: Final = "## evalpin check: "  # each report starts with it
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


def result_reasons(item: GatedMetric) -> list[str]:
    """Return why the metric fails, or why it is not compared with the base branch."""
    reasons = []
    if item.below_min:
        reasons.append("below min")
    if item.over_max_drop:
        reasons.append("over max_drop")
    if item.above_max:
        reasons.append("above max")
    # With no base ref, a notice says it once for all metrics.
    if item.not_compared is not None and (
        item.not_compared is not NotCompared.NO_BASE_REF or item.max_drop_skipped
    ):
        reasons.append(str(item.not_compared))
    return reasons


def _result_text(item: GatedMetric) -> str:
    reasons = result_reasons(item)
    word = f"**{item.result}**" if item.result == "FAIL" else item.result
    step = step_text(item)
    more = "" if step is None else f"<br>{step}"
    return f"{word} ({', '.join(reasons)}){more}" if reasons else word


def _row(item: GatedMetric | UnscoredMetric, *, with_max: bool) -> str:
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
    limits = [None] * 3 if gate is None else [gate.min_e4, gate.max_drop_e4, gate.max_e4]
    if not with_max:
        limits.pop()
    return f"| {' | '.join([result, f'`{name}`', *numbers, *map(units_or_dash, limits)])} |"


def _wrong_line(item: WrongReply) -> str:
    want = item.expected
    expected = "" if want is None else f"expected {code_span(quoted(want))}, "
    got = ", ".join((f"got {code_span(quoted(item.reply.text))}", *rule_texts(item)))
    word = f" (**{Move.WORSE}**)" if item.now_wrong else ""
    return f"- {code_span(item.label)}: {expected}{got}{word}"


def _reply_line(item: ReplyChange) -> str:
    texts = f"was {code_span(quoted(item.before))}, now {code_span(quoted(item.after))}"
    return f"- **{item.move}**: {code_span(item.label)} {texts}"


def _reason(reason: str | None) -> str:
    return "" if reason is None else f", reason {code_span(quoted(reason, MAX_REASON))}"


def _low_line(item: BadGrade) -> str:
    word = f" (**{Move.WORSE_GRADE}**)" if item.worse else ""
    texts = f"{grade_text(item.grade)}{_reason(item.grade.reason)}"
    return f"- {code_span(item.label)}: {texts}, got {code_span(quoted(item.reply))}{word}"


def _grade_line(item: GradeChange) -> str:
    before = f"was {item.before}/{item.after.scale}, now {grade_text(item.after)}"
    texts = f"{code_span(item.label)} {before}, {item.cause}{_reason(item.after.reason)}"
    return f"- **{grade_move(item)}**: {texts}"


def _stale_blocks(result: CheckResult) -> list[str]:
    """Return a block for each different change of the stale recordings, with all names."""
    sizes = {suite.name: suite.case_count for suite in result.suites}
    blocks: list[str] = []
    for group in stale_groups(result.stale, max_blocks=None):
        names = case_names(group.labels, sizes, limit=len(group.labels))
        line = f"{code_span(names)}: {code_span(crop(group.reason))}\n"
        diff = change_lines(group.changes)
        blocks.append(f"{line}\n{code_block(diff)}\n" if diff else line)
    return blocks


def status_word(status: str) -> str:
    """Return the word for a status letter of git."""
    return _STATUS_WORDS.get(status, "changed")


def _changed_line(change: ChangedRecording) -> str:
    return f"- {status_word(change.status)}: {code_span(crop(change.path))}"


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


def _lists(result: CheckResult) -> dict[str, list[str]]:
    """Return the blocks of each section. The key is the name in the line of a cut."""
    return {
        "weaker gates": [
            f"- {code_span(item.label)}: {code_span(weaker_text(item))}"
            for item in result.weaker or ()
        ],
        "metrics": [_row(item, with_max=result.has_max) for item in result.metrics],
        "wrong replies": [_wrong_line(item) for item in result.wrong_replies],
        "grades of a judge that fails": [_low_line(item) for item in result.bad_grades],
        "changed replies": [_reply_line(item) for item in result.reply_changes],
        "changed grades": [_grade_line(item) for item in result.grades.changes],
        "changes of stale recordings": _stale_blocks(result),
        "missing recordings": [f"- {code_span(crop(label))}" for label in result.missing],
        # Not cropped: the new value is at the end of the line.
        "differences": [f"- {code_span(line)}" for line in result.differences],
        "changed recordings": [_changed_line(change) for change in result.changed or ()],
        "warnings and notices": [f"- {code_span(note.line)}" for note in result.sorted_notes],
    }


def _render(result: CheckResult, lists: Mapping[str, Sequence[str]], limit: int | None) -> str:
    def section(what: str, visible: int | None = VISIBLE) -> str:
        return _fit(lists[what], what, limit, visible)

    names = ["Result", "Metric", "Score", "Base", "Change", "Needs", "min", "max_drop"]
    names += ["max"] if result.has_max else []
    header = f"| {' | '.join(names)} |\n|{'---|' * len(names)}\n"
    parts = [f"{TITLE}{result_text(result)}"]
    if (step := next_step(result)) is not None:
        parts.append(f"**Next:** {step}")
    if title := weaker_title(result):
        count = len(result.weaker or ())
        parts += [f"### Gate weakened ({count})", f"{code_span(title)}. {WEAKER_HINT}"]
        parts.append(section("weaker gates", None))
    parts.append(header + section("metrics", None))
    if wrong := lists["wrong replies"]:
        parts += [f"### Wrong replies ({len(wrong)})", section("wrong replies")]
    if low := lists["grades of a judge that fails"]:
        title = f"### {grades_word(result.bad_grades).capitalize()} grades ({len(low)})"
        parts += [title, section("grades of a judge that fails")]
    if result.reply_changes:
        parts += [
            f"### Changed replies ({len(result.reply_changes)}): {move_counts(result)}",
            section("changed replies"),
        ]
    if result.grades.files:
        parts += [
            f"### Changed grades ({result.grades.files})",
            # The name of the base ref is a text of the user, so it is in a code span.
            f"{code_span(grades_title(result))}. {GRADE_HINT}",
            "\n".join(f"- {line}" for line in grade_totals(result)),
        ]
        if result.grades.changes:
            parts.append(section("changed grades"))
    if result.stale:
        parts += [
            f"### Stale recordings ({len(result.stale)})",
            section("changes of stale recordings", None),
        ]
    if result.missing:
        parts += [f"### Missing recordings ({len(result.missing)})", section("missing recordings")]
    if result.stale or result.missing:
        parts.append(_STALE_POLICY)
    if result.differences:
        parts += ["### The score file does not match the recordings", section("differences")]
    if result.changed is None:
        parts.append("Changed recordings: not known (no base ref)")
    elif result.changed:
        parts += [f"### Changed recordings ({len(result.changed)})", section("changed recordings")]
        parts.append(_CHANGED_POLICY)
    if result.notes:
        parts += ["### Warnings and notices", section("warnings and notices", None)]
    return "\n\n".join(part.rstrip("\n") for part in parts) + "\n"


def _to_bytes(text: str) -> bytes:
    """Redact the text, then encode it. A lone surrogate becomes a visible escape."""
    return errors.redact(text).encode("utf-8", "backslashreplace")


def render(result: CheckResult) -> bytes:
    """Return the report as UTF-8, at most ``MAX_BYTES`` long."""
    lists = _lists(result)
    data = _to_bytes(_render(result, lists, None))
    if len(data) <= MAX_BYTES:
        return data
    sizes = [sum(map(_size, blocks)) for blocks in lists.values()]
    return _to_bytes(_render(result, lists, _section_limit(sizes, _LISTS_BYTES)))


def error_facts(exc: Exception) -> tuple[errors.ExitCode, list[str]]:
    """Return the exit code and the error lines of a run that stopped with an error."""
    if isinstance(exc, errors.EvalpinError) and exc.exit_code != errors.ExitCode.INTERNAL_ERROR:
        return exc.exit_code, errors.error_lines(exc)
    return errors.ExitCode.INTERNAL_ERROR, [errors.internal_error_line(exc)]


def render_error(exc: Exception) -> bytes:
    """Return the report of a run that stopped with an error: the code and the error lines."""
    code, lines = error_facts(exc)
    title = f"{TITLE}exit {int(code)} {code.name}"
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


def _is_output(info: os.stat_result, output: int | None) -> bool:
    """Return whether ``info`` is of the file of the standard output.

    On Windows a pipe, a console, and NUL all have the file number 0, so it proves nothing.
    """
    return output is not None and info.st_ino != 0 and os.path.samestat(info, os.fstat(output))


def _is_summary(info: os.stat_result, path: Path, summary: str) -> bool:
    """Return whether ``path``, an open file with ``info``, is the job summary."""
    if not summary:
        return False
    try:
        if os.path.realpath(path) == os.path.realpath(summary):
            return True
        return info.st_ino != 0 and os.path.samestat(info, Path(summary).stat())
    except (OSError, ValueError):  # there is no such file
        return False


@contextlib.contextmanager
def standard_output() -> Iterator[int | None]:
    """Give a second descriptor of the standard output for the run, or None if there is none.

    It has the same position in the file. It still names the file after a write error, when the
    command puts the null device on the output.
    """
    output = None
    with contextlib.suppress(OSError, ValueError):  # the output has no descriptor
        if sys.__stdout__ is not None:  # None if the caller closed it
            output = os.dup(sys.__stdout__.fileno())
    try:
        yield output
    finally:
        if output is not None:
            os.close(output)


def _write(fd: int, data: bytes, output: int | None, *, append: bool) -> None:
    """Write to the file of ``fd``. If it is the file of the output, its text always stays.

    The data then goes through the descriptor of the output. ``fd`` has its own position, so the
    next line of the output would replace a part of the data.
    """
    if output is not None and _is_output(os.fstat(fd), output):
        paths.write_output(output, data)
    elif append:
        _append(fd, data)
    else:
        _replace(fd, data)


def write_file(
    data: bytes, path: Path, project: Path, summary: str = "", output: int | None = None
) -> bool:
    """Write a report file. Return True if it is the job summary, and then append to it.

    ``output`` is the descriptor of ``standard_output``.

    A file that cannot be written is exit 2, because the user asked for it.
    """
    fix = "Use a path in a folder that exists and that you can write to."
    try:
        with _opened(path, project) as fd:
            same = _is_summary(os.fstat(fd), path, summary)
            _write(fd, data, output, append=same)
            return same
    except OSError as exc:
        if isinstance(exc, paths.RefusedOutputError):
            fix = exc.fix
        raise errors.UsageError(
            f"cannot write the report {one_line(path.as_posix())}",
            why=one_line(exc.strerror or type(exc).__name__),
            fix=fix,
        ) from None


def keeps_text(path: Path, summary: str, output: int | None) -> bool:
    """Return whether a report at ``path`` replaces no text of the file.

    This opens the file, because on macOS ``stat`` of ``/dev/stdout`` does not give the numbers of
    the open file. It does not open a pipe: the reader would see an end.
    """
    try:
        if not path.is_file():
            return False
        fd = os.open(path, os.O_WRONLY)
    except (OSError, ValueError):
        return False
    try:
        info = os.fstat(fd)
        return _is_output(info, output) or _is_summary(info, path, summary)
    finally:
        os.close(fd)


def deliver(
    data: bytes,
    report_md: Path | None,
    summary: str,
    project: Path = Path(),
    output: int | None = None,
) -> list[str]:
    """Write the report file and append to the job summary. Return the warnings to print.

    A report file that cannot be written is exit 2, because the user asked for it. A job summary
    that cannot be written is a warning: the result of the gate does not depend on it.

    With ``--report-md "$GITHUB_STEP_SUMMARY"`` both are one file. Then the report is appended one
    time, so the text of an earlier command of the step stays.

    No write goes through a symbolic link that a pull request can add. ``project`` is the folder
    of the config. See ``paths.open_output``.
    """
    same = report_md is not None and write_file(data, report_md, project, summary, output)
    if not summary or same:
        return []
    try:
        with _opened(Path(summary), project) as fd:
            _write(fd, data, output, append=True)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        return [f"warning: cannot write the job summary ({SUMMARY_VARIABLE}): {reason}"]
    return []


def bug_warning(exc: Exception) -> str:
    """Return the warning for a bug in the report code. The exit code of the run stays."""
    return f"warning: the report is not complete: {errors.internal_error_line(exc)}"


def deliver_error(
    exc: Exception,
    report_md: Path | None,
    summary: str,
    project: Path = Path(),
    output: int | None = None,
) -> list[str]:
    """Write the report of a failed run. Return the warnings. A second error never gets out."""
    try:
        data = render_error(exc)
        try:
            return deliver(data, report_md, summary, project, output)
        except errors.UsageError:  # the report file; the job summary can still show the error
            return deliver(data, None, summary, project, output)
    except Exception as bug:
        return [bug_warning(bug)]
