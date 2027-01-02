"""The Markdown report of ``check``: ``--report-md`` and the GitHub job summary (#29).

A pull request from a fork can control each text that comes from a recording, a case, a prompt,
a file name, or the config. So such a text is only written inside a code span or a fenced code
block. Markdown does not interpret anything there: no HTML, link, mention, or table row. The
fence is always longer than the longest run of backticks in the text, and the text is one line
with no control character. The table has only fixed words, numbers, and validated ids: a ``|`` in a
code span ends the cell of a table on GitHub, so each other text is in a list. The only HTML is the
fixed text of a part that is folded.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Final

from evalpin import errors
from evalpin.check_result import BadGrade, CheckResult, GradeChange, Move, WrongReply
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
from evalpin.scoring import GatedMetric, NotCompared, UnscoredMetric, delta_text, units_or_dash
from evalpin.stale import change_lines, crop
from evalpin.text import one_line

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


# ---------------------------------------------------------------- one line for each item


def result_reasons(item: GatedMetric | UnscoredMetric) -> list[str]:
    """Return why the metric fails, or why it is not compared with the base branch."""
    if isinstance(item, UnscoredMetric):
        return []
    rules = (
        (item.below_min, "below min"),
        (item.over_max_drop, "over max_drop"),
        (item.above_max, "above max"),
    )
    reasons = [text for fails, text in rules if fails]
    # With no base ref, a notice says it once for all metrics.
    if item.not_compared and (
        item.not_compared is not NotCompared.NO_BASE_REF or item.max_drop_skipped
    ):
        reasons.append(str(item.not_compared))
    return reasons


def _row(item: GatedMetric | UnscoredMetric, *, with_max: bool) -> str:
    result: str = "**FAIL**" if item.result == "FAIL" else item.result
    if reasons := result_reasons(item):
        result += f" ({', '.join(reasons)})"
    if step := step_text(item):
        result += f"<br>{step}"
    limits = item.limits
    numbers = [
        units_or_dash(item.score_e4),
        units_or_dash(item.base_e4),
        delta_text(item.delta_e4),
        units_or_dash(item.needs_e4),
        units_or_dash(limits.min_e4),
        units_or_dash(limits.max_drop_e4),
        *([units_or_dash(limits.max_e4)] if with_max else []),
    ]
    return f"| {' | '.join([result, f'`{item.label}`', *numbers])} |"


def _wrong_line(item: WrongReply) -> str:
    want = item.expected
    expected = "" if want is None else f"expected {code_span(quoted(want))}, "
    got = ", ".join((f"got {code_span(quoted(item.reply.text))}", *rule_texts(item)))
    word = f" (**{Move.WORSE}**)" if item.now_wrong else ""
    return f"- {code_span(item.label)}: {expected}{got}{word}"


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


def _stale_blocks(result: CheckResult) -> Iterator[str]:
    """Yield a block for each different change of the stale recordings, with all names."""
    for group in stale_groups(result.stale, max_blocks=None):
        names = case_names(group.labels, result.sizes, limit=len(group.labels))
        line = f"{code_span(names)}: {code_span(crop(group.reason))}\n"
        diff = change_lines(group.changes)
        yield f"{line}\n{code_block(diff)}\n" if diff else line


def status_word(status: str) -> str:
    """Return the word for a status letter of git."""
    return _STATUS_WORDS.get(status, "changed")


# ---------------------------------------------------------------- the sections


@dataclass(frozen=True, slots=True)
class _Section:
    """A list with a title. ``what`` is its name in the line of a cut. An empty one is left out."""

    what: str
    title: str
    blocks: Sequence[str]
    intro: str = ""
    after: str = ""
    fold: bool = True

    @property
    def size(self) -> int:
        """Return the bytes of the blocks and their line ends."""
        return sum(map(_size, self.blocks))

    def parts(self, limit: int | None) -> list[str]:
        """Return the parts of the report. ``limit`` is for the bytes of the blocks."""
        if not self.blocks and not self.intro:
            return []
        blocks = _fit(self.blocks, self.what, limit, VISIBLE if self.fold else None)
        return [self.title, self.intro, blocks, self.after]


def _size(block: str) -> int:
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


def _metrics_table(result: CheckResult) -> _Section:
    names = ["Result", "Metric", "Score", "Base", "Change", "Needs", "min", "max_drop"]
    names += ["max"] if result.has_max else []
    header = f"| {' | '.join(names)} |\n|{'---|' * len(names)}"
    rows = [_row(item, with_max=result.has_max) for item in result.metrics]
    rows[:1] = ["\n".join((header, *rows[:1]))]  # a table has no empty line after its header
    return _Section("metrics", "", rows, fold=False)


def _sections(result: CheckResult) -> list[_Section]:
    spans = [f"- {code_span(crop(label))}" for label in result.missing]
    weaker, wrong, low = result.weaker or (), result.wrong_replies, result.bad_grades
    replies, grades, changed = result.reply_changes, result.grades, result.changed or ()
    totals = "\n".join(f"- {line}" for line in grade_totals(result))
    return [
        _Section(
            "weaker gates",
            f"### Gate weakened ({len(weaker)})",
            [f"- {code_span(x.label)}: {code_span(weaker_text(x))}" for x in weaker],
            intro=f"{code_span(weaker_title(result))}. {WEAKER_HINT}" if weaker else "",
            fold=False,
        ),
        _metrics_table(result),
        _Section(
            "wrong replies", f"### Wrong replies ({len(wrong)})", [_wrong_line(x) for x in wrong]
        ),
        _Section(
            "grades of a judge that fails",
            f"### {grades_word(low).capitalize()} grades ({len(low)})",
            [_low_line(x) for x in low],
        ),
        _Section(
            "changed replies",
            f"### Changed replies ({len(replies)}): {move_counts(result)}",
            [
                f"- **{x.move}**: {code_span(x.label)} was {code_span(quoted(x.before))}, "
                f"now {code_span(quoted(x.after))}"
                for x in replies
            ],
        ),
        _Section(
            "changed grades",
            f"### Changed grades ({grades.files})",
            [_grade_line(x) for x in grades.changes],
            # The name of the base ref is a text of the user, so it is in a code span.
            intro=f"{code_span(grades_title(result))}. {GRADE_HINT}\n\n{totals}"
            if grades.files
            else "",
        ),
        _Section(
            "changes of stale recordings",
            f"### Stale recordings ({len(result.stale)})",
            list(_stale_blocks(result)),
            after="" if spans else _STALE_POLICY,
            fold=False,
        ),
        _Section(
            "missing recordings",
            f"### Missing recordings ({len(spans)})",
            spans,
            after=_STALE_POLICY,
        ),
        _Section(
            "differences",
            "### The score file does not match the recordings",
            # Not cropped: the new value is at the end of the line.
            [f"- {code_span(line)}" for line in result.differences],
        ),
        _Section(
            "changed recordings",
            f"### Changed recordings ({len(changed)})" if changed else "",
            [f"- {status_word(x.status)}: {code_span(crop(x.path))}" for x in changed],
            intro="Changed recordings: not known (no base ref)" if result.changed is None else "",
            after=_CHANGED_POLICY if changed else "",
        ),
        _Section(
            "warnings and notices",
            "### Warnings and notices",
            [f"- {code_span(note.line)}" for note in result.sorted_notes],
            fold=False,
        ),
    ]


def _render(result: CheckResult, sections: Sequence[_Section], limit: int | None) -> bytes:
    step = next_step(result)
    parts = [f"{TITLE}{result_text(result)}", f"**Next:** {step}" if step else ""]
    parts += [part for section in sections for part in section.parts(limit)]
    return _to_bytes("\n\n".join(part.rstrip("\n") for part in parts if part) + "\n")


def _to_bytes(text: str) -> bytes:
    """Redact the text, then encode it. A lone surrogate becomes a visible escape."""
    return errors.redact(text).encode("utf-8", "backslashreplace")


def render(result: CheckResult) -> bytes:
    """Return the report as UTF-8, at most ``MAX_BYTES`` long."""
    sections = _sections(result)
    data = _render(result, sections, None)
    if len(data) <= MAX_BYTES:
        return data
    return _render(result, sections, _section_limit([x.size for x in sections], _LISTS_BYTES))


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
