"""``check`` with color: a picture for a terminal, and labels for the log of GitHub Actions.

Both forms have the facts of ``check_text``, and the same last line. A color never holds a fact: each
result also has its word.

Text of a pull request goes through ``safe`` before it gets a style. A color code in the middle of a
key, or of a GitHub command, would hide it from the check of the finished line.
"""

import os
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, TextIO

from rich.cells import cell_len, set_cell_size
from rich.style import Style
from rich.text import Text

from evalpin import paint, scorefile
from evalpin.check_result import CheckResult, Move, NoteKind, ReplyChange, SuiteResult
from evalpin.check_text import (
    StaleGroup,
    case_names,
    changed_text,
    count,
    moves_text,
    next_step,
    plain_lines,
    quoted,
    result_text,
    stale_groups,
)
from evalpin.config import one_line
from evalpin.errors import escape_commands, redact
from evalpin.paint import BAD, GOOD, OLD, PANEL, SOFT, TEXT, Tone, style
from evalpin.recordings import EDITED_BY_HAND, KEY_VERSION_CHANGED, REQUEST_CHANGED
from evalpin.scoring import GatedMetric, delta_text, format_units, units_or_dash
from evalpin.stale import DiffLine, DiffMark, crop, diff_lines

type Form = Callable[[CheckResult], list[str]]

MIN_WIDTH: Final = 72  # a picture in a smaller terminal has no room for the numbers
MAX_WIDTH: Final = 100
SYMBOLS: Final = "▀█░┃✓✕◷→…"
_MARGIN: Final = 3
_PICTURE_HEIGHT: Final = 11
_TERMINAL_REPLIES: Final = 5
_LOG_REPLIES: Final = 20
_LOG_WIDTH: Final = 100
_NO_GATE: Final = Tone(TEXT, "#2d2a5c", "#2d2a5c", "#2d2a5c", "#5a5687")
_TONES: Final = {"PASS": GOOD, "FAIL": BAD, "NOT CHECKED": OLD, "no gate": _NO_GATE}


# ---------------------------------------------------------------- which form


def pick_form(stream: TextIO, environ: Mapping[str, str]) -> Form:
    """Return the form for the place where the output goes. In doubt, it is the plain text."""
    if environ.get("NO_COLOR") or environ.get("TERM") == "dumb":
        return plain_lines
    try:
        SYMBOLS.encode(stream.encoding or "utf-8")
    except (UnicodeEncodeError, LookupError):
        return plain_lines
    if environ.get("GITHUB_ACTIONS") == "true":
        return plain_lines if _is_file(stream) else log_lines
    if not stream.isatty():
        return plain_lines
    # Windows Terminal has 24-bit color, but it does not set COLORTERM.
    if environ.get("COLORTERM") not in ("truecolor", "24bit") and "WT_SESSION" not in environ:
        return plain_lines
    try:
        width = os.get_terminal_size(stream.fileno()).columns
    except (OSError, ValueError):
        return plain_lines
    if width < MIN_WIDTH:
        return plain_lines
    return lambda result: terminal_lines(result, min(width, MAX_WIDTH))


def _is_file(stream: TextIO) -> bool:
    """Tell if the output goes to a file. The log of a job is a pipe, and so is ``| grep``."""
    try:
        return stat.S_ISREG(os.fstat(stream.fileno()).st_mode)
    except (OSError, ValueError):
        return False


# ---------------------------------------------------------------- words


@dataclass(frozen=True, slots=True)
class _State:
    word: str
    symbol: str
    mark: str
    tone: Tone


_PASS: Final = _State("PASS", "✓", "check", GOOD)
_FAIL: Final = _State("FAIL", "✕", "cross", BAD)
_STALE: Final = _State("STALE", "◷", "clock", OLD)


def state_of(result: CheckResult) -> _State:
    """Return the word of the picture. It agrees with the exit code."""
    findings = result.findings
    if findings.stale or findings.score_file_mismatch:
        return _STALE
    return _FAIL if findings.gate_failed else _PASS


def headline(result: CheckResult) -> tuple[str, str]:
    """Return what happened, and what it means. Each sentence is true for each project."""
    scores = [(suite, item) for suite in result.suites for item in suite.scored]
    failed = [(suite, item) for suite, item in scores if item.result == "FAIL"]
    if result.findings.stale or result.findings.score_file_mismatch:
        title, text = _stale_headline(result)
        return title, f"{text} Also, {_too_low(len(failed))}" if failed else text
    if len(failed) > 1:
        suite, item = failed[0]
        title = f"{len(failed)} of {len(scores)} scores are too low."
        return title, f"The first one is {_name(suite, item)}. {_needs(item)}"
    if failed:
        suite, item = failed[0]
        score = format_units(item.metric.score_e4)
        if item.delta_e4 is not None and item.delta_e4 < 0:
            before = units_or_dash(item.base_e4)
            return f"{_name(suite, item)} fell from {before} to {score}.", _needs(item)
        return f"{_name(suite, item)} has the score {score}.", _needs(item)
    checked = sum(item.result == "PASS" for _, item in scores)
    if checked == len(scores):
        title = "Every score is high enough."
    elif checked:
        title = f"No score is too low, but only {checked} of {len(scores)} have a check."
    else:
        title = "No score has a check."
    if worse := result.now_wrong:
        was, now = ("was", "is") if worse == 1 else ("were", "are")
        replies = count(worse, "reply", "replies")
        return title, f"But {replies} that {was} right on {result.base_ref} {now} wrong now."
    skipped = sum(item.max_drop_skipped for _, item in scores)
    if skipped:
        return title, f"max_drop is not checked for {count(skipped, 'score')}."
    if result.base_ref is None:
        return title, "There is no base branch to compare with."
    if result.reply_changes:
        return title, "Read the changed replies before you merge."
    return title, "Read the changed recordings before you merge." if result.changed else ""


def _stale_headline(result: CheckResult) -> tuple[str, str]:
    stale, missing = len(result.stale), len(result.missing)
    if not stale and not missing:
        return "The score file does not agree with the recordings.", "Record again."
    if not stale:
        return f"{count(missing, 'case has', 'cases have')} no recording.", "Record again."
    cases = sum(suite.case_count for suite in result.suites)
    title = f"{stale} of {count(cases, 'recording')} {'is' if stale == 1 else 'are'} stale"
    title += f", and {missing} {'is' if missing == 1 else 'are'} missing." if missing else "."
    edited = sum(item.reason == EDITED_BY_HAND for item in result.stale)
    if edited:
        return title, f"Somebody edited {count(edited, 'recording')} by hand. Look at that first."
    if any(item.reason == REQUEST_CHANGED for item in result.stale):
        return title, "The requests changed. Record again."
    return title, "Record again."


def _too_low(failed: int) -> str:
    return f"{count(failed, 'score')} {'is' if failed == 1 else 'are'} too low."


def _name(suite: SuiteResult, item: GatedMetric) -> str:
    """Return the name of the suite, and the name of the grader if there is more than one."""
    return suite.name if len(suite.metrics) == 1 else f"{suite.name}/{item.metric.grader_id}"


def _needs(item: GatedMetric) -> str:
    return f"It needs {units_or_dash(item.needs_e4)} or more."


def _reason(group: StaleGroup) -> tuple[str, Tone, str]:
    """Return a label, its colors, and a sentence for the reason of ``recordings.py``."""
    if group.reason == EDITED_BY_HAND:
        return "EDITED", BAD, "Somebody edited this by hand. Read it before you record again."
    if group.reason == KEY_VERSION_CHANGED:
        return "STALE", OLD, "A different version of evalpin made this. CHANGELOG has the reason."
    if group.reason == REQUEST_CHANGED:
        if group.example is not None:
            text = f"The text is different in each case; this is {group.example}."
            return "STALE", OLD, f"The request changed. {text}"
        return "STALE", OLD, "The request changed. - is in the recording, + is now."
    return "STALE", OLD, crop(group.reason)


def _limits(item: GatedMetric) -> str:
    """Return the limits of the config and the base score. They are visible for each metric."""
    gate = item.metric.gate
    parts = ["no gate"] if gate is None else []
    if gate is not None and gate.min_e4 is not None:
        parts.append(f"min {format_units(gate.min_e4)}")
    if gate is not None and gate.max_drop_e4 is not None:
        skipped = " (not checked)" if item.max_drop_skipped else ""
        parts.append(f"max_drop {format_units(gate.max_drop_e4)}{skipped}")
    if item.base_e4 is not None:
        parts.append(f"base {format_units(item.base_e4)}")
    if item.not_compared is not None:
        parts.append(str(item.not_compared))
    return ", ".join(parts)


@dataclass(frozen=True, slots=True)
class _Wrong:
    """A wrong reply of a metric that fails. Each text is safe. ``new``: it was right before."""

    label: str
    input: str
    expected: str
    reply: str
    new: bool


def _wrong_replies(result: CheckResult) -> list[_Wrong]:
    found: dict[str, _Wrong] = {}
    for suite in result.suites:
        for item in suite.scored:
            lost = result.lost_cases(item)
            for case_id in result.wrong_cases(item) if item.result == "FAIL" else ():
                reply = suite.replies[case_id]
                label = safe(f"{suite.name}/{case_id}")
                expected = "-" if reply.expected is None else safe(quoted(reply.expected))
                shown = safe(quoted(reply.text))
                new = case_id in lost or (label in found and found[label].new)
                found[label] = _Wrong(label, safe(quoted(reply.input)), expected, shown, new)
    return sorted(found.values(), key=lambda item: not item.new)


# ---------------------------------------------------------------- text


def safe(text: str) -> str:
    """Return the text as one line with no key and no GitHub command. Do this before a style."""
    return escape_commands(one_line(redact(text)))


def _cut(text: str, width: int) -> str:
    """Make the text fit in ``width`` cells. A cut text ends with ``…``."""
    if cell_len(text) <= width:
        return text
    return set_cell_size(text, max(width - 1, 0)).rstrip() + "…"


def _cut_start(text: str, width: int) -> str:
    """Cut the start of a name, because the end is different in each row."""
    return text if len(text) <= width else "…" + text[len(text) - width + 1 :]


def _fill(text: str, width: int) -> str:
    return set_cell_size(_cut(text, width), width)


def _wrap(text: str, width: int) -> list[str]:
    """Break the text into lines of at most ``width`` cells. A long word is broken too."""
    lines = [""]
    for word in text.split(" "):
        rest = word
        if lines[-1] and cell_len(lines[-1]) + 1 + cell_len(rest) <= width:
            lines[-1] += f" {rest}"
            continue
        if lines[-1]:
            lines.append("")
        while cell_len(rest) > width:
            head = set_cell_size(rest, width).rstrip()
            lines[-1] = head
            lines.append("")
            rest = rest[len(head) :]
        lines[-1] = rest
    return lines


# ---------------------------------------------------------------- terminal


def _label(word: str, tone: Tone) -> tuple[str, Style]:
    front = TEXT if tone is _NO_GATE else paint.ON_FILL
    return f" {word.upper()} ", style(front, tone.fill, bold=True)


def _panel(lines: Sequence[Text], width: int) -> list[Text]:
    """Return the lines on a panel, with an empty row above and below."""
    rows: list[Text] = []
    for line in (Text(), *lines, Text()):
        row = Text(" " * _MARGIN) + line
        row.append(" " * (width - row.cell_len))
        row.stylize_before(style(TEXT, PANEL))
        rows.append(row)
    return rows


def terminal_lines(result: CheckResult, width: int) -> list[str]:
    """Return the picture with the answer, and then the reasons. Each row has ``width`` cells."""
    room = width - 2 * _MARGIN
    parts = [_picture(result, width)]
    blocks = [_score_rows(result, room), _stale_rows(result, room)]
    if not result.findings.gate_failed:
        blocks.reverse()
    blocks += [_reply_rows(result, room), _change_rows(result, room), _note_rows(result, room)]
    parts += [_panel(block, width) for block in blocks if block]
    if (step := next_step(result)) is not None:
        label = (" NEXT ", style(paint.ON_FILL, paint.ACCENT, bold=True))
        lines = _wrap(step, room - 8)
        parts.append([Text.assemble(" " * _MARGIN, label, "  ", lines[0])])
        parts[-1] += [Text(" " * (_MARGIN + 8) + line) for line in lines[1:]]
    # As in the plain text, with no style, because scripts look for it.
    parts.append([Text(f"result: {result_text(result)}")])
    rows = [row for part in parts for row in (Text(), *part)][1:]
    return list(paint.to_ansi(rows))


def _picture(result: CheckResult, width: int) -> list[Text]:
    """Return the pin, the word, and the headline. A long headline makes the picture higher."""
    state = state_of(result)
    left = _MARGIN + 20
    title, text = headline(result)
    lines = [(line, True) for line in _wrap(title, width - left - _MARGIN)]
    lines += [(line, False) for line in _wrap(text, width - left - _MARGIN)]
    canvas = paint.Canvas(width, max(_PICTURE_HEIGHT, 8 + len(lines)))
    canvas.fade(state.tone.back)
    canvas.pin(_MARGIN, 2, 17, state.tone, state.mark)
    canvas.word(left, 3, state.word, state.tone.text)
    for y, (line, bold) in enumerate(lines, start=7):
        canvas.write(left, y, line, TEXT if bold else SOFT, bold=bold)
    return canvas.rows()


def _scores(result: CheckResult) -> list[tuple[str, GatedMetric]]:
    """Return the metrics with their names. The metrics that fail come first."""
    rows = [(f"{s.name}/{item.metric.grader_id}", item) for s in result.suites for item in s.scored]
    return sorted(rows, key=lambda row: row[1].result != "FAIL")


def _score_rows(result: CheckResult, room: int) -> list[Text]:
    """Return three rows for each metric: the numbers, a bar with a mark, and the limits."""
    scores = _scores(result)
    if not scores:
        return []
    first = max(len(item.result) for _, item in scores) + 4
    space = room - first
    longest = space - 38  # the rest of the row has the numbers
    name_width = max((len(name) for name, _ in scores if len(name) <= longest), default=0)
    rows: list[Text] = []
    for name, item in scores:
        rows += [Text()] if rows else []
        row = Text.assemble(_label(item.result, _TONES[item.result]))
        row.append(" " * (first - row.cell_len))
        if len(name) > longest:  # it gets a row of its own, so the suite stays legible
            row.append(_cut_start(name, space), style(TEXT, bold=True))
            rows.append(row)
            row = Text(" " * (first + name_width + (2 if name_width else 0)))
        else:
            row.append(f"{name:<{name_width}}  ", style(TEXT, bold=True))
        rows += [_numbers(item, row, room), Text(" " * first) + _bar(item, space)]
        rows += [Text(" " * first + line, style(SOFT)) for line in _wrap(_limits(item), space)]
    return rows


def _numbers(item: GatedMetric, row: Text, room: int) -> Text:
    """Add the score, the needed score, and at the right side the difference from the base."""
    failed = item.result == "FAIL"
    row.append(format_units(item.metric.score_e4), style(BAD.text if failed else TEXT, bold=True))
    needs = "no limit" if item.needs_e4 is None else f"needs {format_units(item.needs_e4)}"
    row.append(f"   {needs}", style(TEXT))
    change = "" if item.delta_e4 is None else delta_text(item.delta_e4)
    color = style(BAD.text if failed else SOFT, bold=failed)
    row.append(f"{change:>{room - row.cell_len}}", color)
    return row


def _bar(item: GatedMetric, width: int) -> Text:
    tone = _TONES[item.result]
    fill = SOFT if tone is _NO_GATE else tone.fill
    done, mark = paint.ruler(item.metric.score_e4, item.needs_e4, width)
    bar = Text()
    for cell in range(width):
        if cell == mark:
            bar.append("█", style(TEXT))
        else:
            bar.append("▀", style(fill if cell < done else paint.LINE))
    return bar


def _stale_rows(result: CheckResult, room: int) -> list[Text]:
    sizes = {suite.name: suite.case_count for suite in result.suites}
    indent = " " * 10
    blocks: list[list[Text]] = []

    def title(word: str, tone: Tone, name: str) -> Text:
        label = _label(word, tone)
        space = " " * (len(indent) - len(label[0]))
        return Text.assemble(label, space, (_cut(name, room - len(indent)), style(TEXT, bold=True)))

    for group in stale_groups(result.stale):
        word, tone, text = _reason(group)
        block = [title(word, tone, safe(case_names(group.labels, sizes, 3)))]
        block += [Text(indent + x, style(SOFT)) for x in _wrap(safe(text), room - len(indent))]
        for line in diff_lines(group.changes):
            block += _diff_rows(line, indent, room - len(indent))
        blocks.append(block)
    if result.missing:
        blocks.append(
            [
                title("NEW", _NO_GATE, safe(case_names(result.missing, sizes, 3))),
                Text(f"{indent}There is no recording.", style(SOFT)),
            ]
        )
    if result.differences:
        block = [title("STALE", OLD, scorefile.MISMATCH)]
        for difference in result.differences:
            lines = _wrap(safe(difference), room - len(indent))
            block += [Text(indent + line, style(SOFT)) for line in lines]
        blocks.append(block)
    return [row for block in blocks for row in (Text(), *block)][1:]


def _diff_rows(line: DiffLine, indent: str, room: int) -> list[Text]:
    text = safe(line.text)
    if line.mark is DiffMark.FIELD:
        return [Text(), Text(indent + _cut(text, room), style(TEXT, bold=True))]
    if line.mark not in (DiffMark.OLD, DiffMark.NEW):  # it must not look like an added line
        return [Text(f"{indent}! {_cut(text, room - 2)}", style(OLD.text, bold=True))]
    tone = BAD if line.mark is DiffMark.OLD else GOOD
    rows: list[Text] = []
    for i, part in enumerate(_wrap(text, room - 4)):
        mark = (f" {' ' if i else line.mark} ", style(tone.text, tone.back, bold=True))
        rows.append(Text.assemble(indent, mark, (_fill(part, room - 3), style(TEXT, tone.back))))
    return rows


def _reply_rows(result: CheckResult, room: int) -> list[Text]:
    """Return one row for each wrong reply, or three rows if a text is long."""
    wrong = _wrong_replies(result)
    if not wrong:
        return []
    shown = wrong[:_TERMINAL_REPLIES]
    title = f"{count(len(wrong), 'wrong reply', 'wrong replies')}"
    rows = [Text(title, style(TEXT, bold=True)), Text()]
    name_width = min(max(len(item.label) for item in shown), 24)
    left = max(cell_len(item.expected) for item in shown)
    right = max(cell_len(item.reply) for item in shown)
    tag = f"  {Move.WORSE}" if any(item.new for item in shown) else ""
    space = room - name_width - left - right - 7 - len(tag)
    for item in shown:
        reply = (item.reply, style(BAD.text, bold=True))
        name = _cut_start(item.label, name_width if space >= 14 else room)
        if space >= 14:
            rows.append(
                Text.assemble(
                    (f"{name:<{name_width}}  ", style(TEXT, bold=True)),
                    (f"{_fill(item.input, space)}  ", style(SOFT)),
                    (_fill(item.expected, left), style(GOOD.text)),
                    (" → ", style(SOFT)),
                    reply,
                    " " * (right - cell_len(item.reply)),
                    (tag if item.new else " " * len(tag), style(BAD.text)),
                )
            )
            continue
        rows += [] if item is shown[0] else [Text()]
        rows.append(Text(_cut_start(name, room - len(tag)), style(TEXT, bold=True)))
        rows[-1].append(tag if item.new else "", style(BAD.text))
        texts = (("expected", item.expected, GOOD), ("reply", item.reply, BAD))
        for word, text, tone in texts:
            shorter = (_cut(text, room - 10), style(tone.text))
            rows.append(Text.assemble((f"{word:<10}", style(SOFT)), shorter))
    if len(wrong) > len(shown):
        rows += [Text(), Text(f"and {len(wrong) - len(shown)} more", style(SOFT))]
    return rows


def _shown_changes(result: CheckResult, limit: int) -> tuple[Sequence[ReplyChange], int]:
    """Return the first changed replies that no other list has, and the number of the others."""
    changes = result.other_reply_changes
    return changes[:limit], max(len(changes) - limit, 0)


def _change_rows(result: CheckResult, room: int) -> list[Text]:
    """Return the replies that changed from the base, each with the old and the new text."""
    if not result.reply_changes:
        return []
    title = safe(moves_text(result))
    rows = [Text(line, style(TEXT, bold=True)) for line in _wrap(title, room)]
    shown, more = _shown_changes(result, _TERMINAL_REPLIES)
    for change in shown:
        color = {Move.WORSE: BAD.text, Move.BETTER: GOOD.text}.get(change.move, SOFT)
        tag = f"  {change.move}"
        row = Text(_cut_start(safe(change.label), room - len(tag)), style(TEXT, bold=True))
        row.append(tag, style(color, bold=True))
        rows += [Text(), row]
        for word, text, front in (("was", change.before, SOFT), ("now", change.after, color)):
            shorter = (_cut(safe(quoted(text)), room - 5), style(front))
            rows.append(Text.assemble((f"{word:<5}", style(SOFT)), shorter))
    if more:
        rows += [Text(), Text(f"and {more} more", style(SOFT))]
    return rows


def _notes(result: CheckResult) -> list[tuple[str, Tone, str]]:
    """Return the label and the text of each note: the warnings, and then the notices."""
    notes = [
        (str(note.kind), OLD if note.kind is NoteKind.WARNING else _NO_GATE, note.text)
        for note in result.sorted_notes
    ]
    if result.changed:
        text = f"recordings changed from the base: {changed_text(result.changed)}"
        notes.append((str(NoteKind.NOTICE), _NO_GATE, text))
    return [(word, tone, safe(text)) for word, tone, text in notes]


def _note_rows(result: CheckResult, room: int) -> list[Text]:
    rows: list[Text] = []
    for word, tone, text in _notes(result):
        for i, line in enumerate(_wrap(text, room - 11)):
            label = ("", style(None)) if i else _label(word, tone)
            rows.append(Text.assemble(label, " " * (11 - len(label[0])), line))
    return rows


# ---------------------------------------------------------------- the log of GitHub Actions


def _log_label(word: str, back: str) -> tuple[str, Style]:
    return f" {word} ", style(paint.WHITE, back, bold=True)


def log_lines(result: CheckResult) -> list[str]:
    """Return lines with labels. People search a log, so no name is cut.

    A log shows only colors and bold. A label has its own background, and each other text has the
    color of the page, so it is legible in the light and in the dark theme.
    """
    bold = style(None, bold=True)
    state = state_of(result)
    title, text = headline(result)
    first = Text.assemble(
        _log_label(f"{state.symbol} {state.word}", state.tone.log), "  ", (title, bold)
    )
    parts: list[list[Text]] = [[first, *([Text(f"  {text}")] if text else [])]]
    blocks = [[_log_scores(result)], _log_stale(result)]
    if not result.findings.gate_failed:
        blocks.reverse()
    parts += [part for block in blocks for part in block]
    parts += [_log_replies(result), _log_changes(result)]
    notes = Text("\n").join(
        Text.assemble(_log_label(f"{word}:", tone.log), f" {text}")
        for word, tone, text in _notes(result)
    )
    parts.append(list(notes.split("\n")) if notes.plain else [])
    if (step := next_step(result)) is not None:
        parts.append([Text.assemble(_log_label("NEXT", paint.LOG_ACCENT), f" {step}")])
    parts.append([Text(f"result: {result_text(result)}")])  # no style, as in a terminal
    return list(paint.to_ansi([row for part in parts if part for row in (Text(), *part)][1:]))


def _log_scores(result: CheckResult) -> list[Text]:
    scores = _scores(result)
    if not scores:
        return []
    first = max(len(item.result) for _, item in scores) + 4
    width = max(len(name) for name, _ in scores) + 2
    bar_width = 20
    head = f"{'':{first + width}}{'score':<8}{'':{bar_width}}  {'needs':<8}{'base':<8}{'min':<8}"
    rows = [Text(f"{head}max_drop")]
    for name, item in scores:
        gate, color = item.metric.gate, _TONES[item.result].log
        row = Text.assemble(_log_label(item.result.upper(), color))
        row.append(" " * (first - row.cell_len))
        row.append(
            f"{name:<{width}}{format_units(item.metric.score_e4):<8}", style(None, bold=True)
        )
        done, mark = paint.ruler(item.metric.score_e4, item.needs_e4, bar_width)
        for cell in range(bar_width):
            if cell == mark:
                row.append("┃", style(None, bold=True))
            elif cell < done:
                row.append("█", style(color))
            else:
                row.append("░", style(paint.LOG_REST))
        row.append(f"  {units_or_dash(item.needs_e4):<8}{units_or_dash(item.base_e4):<8}")
        row.append(f"{units_or_dash(None if gate is None else gate.min_e4):<8}")
        row.append(units_or_dash(None if gate is None else gate.max_drop_e4))
        if item.max_drop_skipped:
            row.append(f"  max_drop is not checked: {item.not_compared}")
        rows.append(row)
    return rows


def _log_stale(result: CheckResult) -> list[list[Text]]:
    sizes = {suite.name: suite.case_count for suite in result.suites}
    bold, indent = style(None, bold=True), " " * 8
    parts: list[list[Text]] = []
    for group in stale_groups(result.stale):
        word, tone, text = _reason(group)
        names = (f" {safe(case_names(group.labels, sizes))}", bold)
        rows = [Text.assemble(_log_label(word, tone.log), names, f": {safe(text)}")]
        for line in diff_lines(group.changes):
            shown = safe(line.text)
            if line.mark is DiffMark.FIELD:
                rows.append(Text(f"{indent}{shown}", bold))
                continue
            back = {DiffMark.OLD: BAD.log, DiffMark.NEW: GOOD.log}.get(line.mark, OLD.log)
            sign = str(line.mark) if line.mark in (DiffMark.OLD, DiffMark.NEW) else "!"
            for i, part in enumerate(_wrap(shown, _LOG_WIDTH - 12)):
                label = _log_label(" " if i else sign, back)
                rows.append(Text.assemble(indent, label, f" {part}"))
        parts.append(rows)
    if result.missing:
        names = (f" {safe(case_names(result.missing, sizes))}", bold)
        parts.append([Text.assemble(_log_label("NEW", paint.LOG_ACCENT), names, ": no recording")])
    if result.differences:
        title = Text.assemble(_log_label("STALE", OLD.log), (f" {scorefile.MISMATCH}", bold))
        parts.append([title, *(Text(indent + safe(text)) for text in result.differences)])
    return parts


def _log_replies(result: CheckResult) -> list[Text]:
    wrong = _wrong_replies(result)
    if not wrong:
        return []
    shown = wrong[:_LOG_REPLIES]
    bold = style(None, bold=True)
    rows = [Text(count(len(wrong), "wrong reply", "wrong replies"), bold)]
    name_width = max(len(item.label) for item in shown)
    left = max(cell_len(item.expected) for item in shown)
    for item in shown:
        label = _log_label("✕", BAD.log)
        name = (f" {item.label:<{name_width}}", bold)
        texts = f"  expected {_fill(item.expected, left)}  got {item.reply}"
        rows.append(Text.assemble(label, name, texts))
        if item.new:
            rows[-1].append("  ")
            rows[-1].append(*_log_label(Move.WORSE, BAD.log))
    if len(wrong) > len(shown):
        rows.append(Text(f"    and {len(wrong) - len(shown)} more"))
    return rows


def _log_changes(result: CheckResult) -> list[Text]:
    if not result.reply_changes:
        return []
    bold = style(None, bold=True)
    rows = [Text(safe(moves_text(result)), bold)]
    shown, more = _shown_changes(result, _LOG_REPLIES)
    width = max((len(change.label) for change in shown), default=0)
    for change in shown:
        back = {Move.WORSE: BAD.log, Move.BETTER: GOOD.log}.get(change.move, _NO_GATE.log)
        name = (f" {safe(change.label):<{width}}", bold)
        texts = f"  was {safe(quoted(change.before))}  now {safe(quoted(change.after))}"
        rows.append(Text.assemble(_log_label(f"{change.move:<11}", back), name, texts))
    if more:
        rows.append(Text(f"    and {more} more"))
    return rows
