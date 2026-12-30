"""``check`` with color: a short form for a terminal, and labels for the log of GitHub Actions.

Both forms have the same last line as ``check_text``. A color never holds a fact: each
result also has its word or its mark.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, TextIO

from rich.cells import cell_len
from rich.text import Text

from evalpin import paint, scorefile
from evalpin.check_result import (
    CheckResult,
    GradeCause,
    GradeChange,
    Move,
    NoteKind,
    ReplyChange,
    SuiteResult,
)
from evalpin.check_text import (
    GRADE_HINT,
    NOT_COMPARED,
    WEAKER_HINT,
    StaleGroup,
    case_names,
    change_text,
    changed_text,
    count,
    grade_move,
    grade_text,
    grade_totals,
    grades_title,
    grades_word,
    move_width,
    moves_text,
    next_step,
    plain_lines,
    quoted,
    reason_text,
    result_text,
    rule_texts,
    stale_groups,
    step_text,
    weaker_text,
    weaker_title,
)
from evalpin.paint import BAD, BOLD, GOOD, NEUTRAL, OLD, SOFT, Tone, style
from evalpin.recordings import EDITED_BY_HAND, KEY_VERSION_CHANGED, REQUEST_CHANGED
from evalpin.scoring import GatedMetric, NotCompared, delta_text, format_units, units_or_dash
from evalpin.stale import DiffLine, DiffMark, crop, diff_lines
from evalpin.styled import (
    COLUMN,
    MARGIN,
    State,
    cut,
    cut_start,
    fill,
    first_rows,
    join,
    log_label,
    next_rows,
    pick_look,
    safe,
    tagged,
    wrap,
)

type Form = Callable[[CheckResult], list[str]]

_TERMINAL_REPLIES: Final = 5
_LOG_REPLIES: Final = 20
_LOG_WIDTH: Final = 100
TONES: Final = {"PASS": GOOD, "FAIL": BAD, "NOT CHECKED": OLD, "no gate": NEUTRAL}
MARKS: Final = {"PASS": "✓", "FAIL": "✕", "NOT CHECKED": "!", "no gate": "·"}
MOVE_TONES: Final = {
    Move.WORSE: BAD,
    Move.WORSE_GRADE: BAD,
    Move.NOT_COMPARED: OLD,
    Move.BETTER_GRADE: GOOD,
    Move.BETTER: GOOD,
}
_BAR: Final = 20
_NUMBERS: Final = 31  # the cells for the numbers of a metric, with the spaces before them


# ---------------------------------------------------------------- which form


def pick_form(stream: TextIO | None, environ: Mapping[str, str]) -> Form:
    """Return the form of the output of ``check`` for this stream."""
    look = pick_look(stream, environ)
    if isinstance(look, int):
        return lambda result: terminal_lines(result, look)
    return log_lines if look == "log" else plain_lines


# ---------------------------------------------------------------- words


_PASS: Final = State("PASS", "✓", GOOD)
_FAIL: Final = State("FAIL", "✕", BAD)
_STALE: Final = State("STALE", "◷", OLD)


def state_of(result: CheckResult) -> State:
    """Return the word of the first line. It agrees with the exit code."""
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
        also = f" Also, {_failed_text([item for _, item in failed])}" if failed else ""
        return title, f"{text}{also}"
    if len(failed) > 1:
        suite, item = failed[0]
        too_high = any(item.above_max for _, item in failed)
        problem = "outside their limits" if too_high else "too low"
        title = f"{len(failed)} of {len(scores)} scores are {problem}."
        return title, f"The first one is {_name(suite, item)}. {_needs(item)}"
    if failed:
        suite, item = failed[0]
        score = format_units(item.metric.score_e4)
        if item.delta_e4 is not None and (
            item.delta_e4 > 0 if item.above_max else item.delta_e4 < 0
        ):
            verb, before = "rose" if item.above_max else "fell", units_or_dash(item.base_e4)
            return f"{_name(suite, item)} {verb} from {before} to {score}.", _needs(item)
        return f"{_name(suite, item)} has the score {score}.", _needs(item)
    checked = sum(item.result == "PASS" for _, item in scores)
    if checked == len(scores):
        title = "Every score is in its limits." if result.has_max else "Every score is high enough."
    elif checked:
        problem = "outside its limits" if result.has_max else "too low"
        title = f"No score is {problem}, but only {checked} of {len(scores)} have a check."
    else:
        title = "No score has a check."
    if worse := result.now_wrong:
        was, now = ("was", "is") if worse == 1 else ("were", "are")
        replies, base = count(worse, "reply", "replies"), safe(str(result.base_ref))
        return title, f"But {replies} that {was} right on {base} {now} wrong now."
    skipped = sum(item.max_drop_skipped for _, item in scores)
    if skipped:
        return title, f"max_drop is not checked for {count(skipped, 'score')}."
    if result.reply_changes or result.grades.files:
        parts = ["replies"] if result.reply_changes else []
        parts += ["grades"] if result.grades.files else []
        return title, f"Read the changed {' and '.join(parts)} before you merge."
    return title, "Read the changed recordings before you merge." if result.changed else ""


def _stale_headline(result: CheckResult) -> tuple[str, str]:
    stale, missing = len(result.stale), len(result.missing)
    if not stale and not missing:
        return "The score file does not agree with the recordings.", "Record again."
    if not stale:
        if any(suite.judges for suite in result.suites):
            title = f"{count(missing, 'recording is', 'recordings are')} missing."
        else:
            title = f"{count(missing, 'case has', 'cases have')} no recording."
        return title, "Record again."
    total = sum(suite.recording_count for suite in result.suites)
    title = f"{stale} of {count(total, 'recording')} {'is' if stale == 1 else 'are'} stale"
    title += f", and {missing} {'is' if missing == 1 else 'are'} missing." if missing else "."
    edited = sum(item.reason == EDITED_BY_HAND for item in result.stale)
    if edited:
        return title, f"Somebody edited {count(edited, 'recording')} by hand. Look at that first."
    if any(item.reason == REQUEST_CHANGED for item in result.stale):
        return title, "The requests changed. Record again."
    return title, "Record again."


def _failed_text(failed: Sequence[GatedMetric]) -> str:
    problem = "outside the limits" if any(item.above_max for item in failed) else "too low"
    return f"{count(len(failed), 'score')} {'is' if len(failed) == 1 else 'are'} {problem}."


def _name(suite: SuiteResult, item: GatedMetric) -> str:
    """Return the name of the suite, and the name of the grader if there is more than one."""
    metric = "" if len(suite.metrics) == 1 else f"/{item.metric.grader_id}"
    return safe(f"{suite.name}{metric}")


def _needs(item: GatedMetric) -> str:
    gate = item.metric.gate
    if item.above_max and gate is not None:
        return f"It must be {units_or_dash(gate.max_e4)} or less."
    return f"It needs {units_or_dash(item.needs_e4)} or more."


def reason_of(group: StaleGroup) -> tuple[str, Tone, str]:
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


def limits_text(item: GatedMetric) -> str:
    """Return the limits of the config and the base score."""
    gate = item.metric.gate
    parts = ["no gate"] if gate is None else []
    if gate is not None and gate.min_e4 is not None:
        parts.append(f"min {format_units(gate.min_e4)}")
    if gate is not None and gate.max_drop_e4 is not None:
        skipped = " (not checked)" if item.max_drop_skipped else ""
        parts.append(f"max_drop {format_units(gate.max_drop_e4)}{skipped}")
    if gate is not None and gate.max_e4 is not None:
        parts.append(f"max {format_units(gate.max_e4)}")
    if item.base_e4 is not None:
        parts.append(f"base {format_units(item.base_e4)}")
    if item.not_compared is not None:
        parts.append(NOT_COMPARED[item.not_compared])
    return ", ".join(parts)


@dataclass(frozen=True, slots=True)
class _Wrong:
    """A wrong reply of a metric that fails. Each text is safe. ``new``: it was right before.

    ``expected`` or ``rules`` is empty if it does not apply.
    """

    label: str
    input: str
    expected: str
    reply: str
    rules: tuple[str, ...]
    new: bool

    @property
    def rule(self) -> str:
        return ", ".join(self.rules)


def _wrong_replies(result: CheckResult) -> list[_Wrong]:
    return [
        _Wrong(
            safe(item.label),
            safe(quoted(item.reply.input)),
            "" if item.expected is None else safe(quoted(item.expected)),
            safe(quoted(item.reply.text)),
            tuple(rule_texts(item)),
            item.now_wrong,
        )
        for item in result.wrong_replies
    ]


# ---------------------------------------------------------------- terminal


def terminal_lines(result: CheckResult, width: int) -> list[str]:
    """Return the rows with color codes, and the last line of ``check``."""
    # As in the plain text, with no style, because scripts look for it.
    last = [Text(f"result: {result_text(result)}")]
    return list(paint.to_ansi(join([terminal_rows(result, width), last])))


def terminal_rows(result: CheckResult, width: int) -> list[Text]:
    """Return the answer in one line, and then the reasons. No row is wider than ``width``."""
    state = state_of(result)
    blocks = [_score_rows(result, width), _stale_rows(result, width)]
    if not result.findings.gate_failed:
        blocks.reverse()
    step = next_step(result)
    parts = [
        first_rows(width, state.symbol, state.word, state.tone, *headline(result)),
        _weaker_rows(result, width),
        *blocks,
        _reply_rows(result, width),
        _low_rows(result, width),
        _change_rows(result, width),
        _grade_rows(result, width),
        [
            row
            for word, tone, text in note_texts(result)
            for row in _note_rows(word, tone, text, width)
        ],
        [] if step is None else next_rows(step, width),
    ]
    return join(parts)


def _weaker_rows(result: CheckResult, width: int) -> list[Text]:
    """Return what makes the gate weaker than on the base, all of it."""
    if not (title := weaker_title(result)):
        return []
    lines = [Text(line, BOLD) for line in wrap(safe(title), width - COLUMN)]
    for item in result.weaker or ():
        text = safe(f"{item.label}: {weaker_text(item)}")
        lines += [Text(line) for line in wrap(text, width - COLUMN)]
    lines += [Text(line, SOFT) for line in wrap(WEAKER_HINT, width - COLUMN)]
    return tagged("weaker", OLD, lines)


def named_scores(result: CheckResult) -> list[tuple[str, GatedMetric]]:
    """Return the metrics with their safe names. The metrics that fail come first."""
    rows = [
        (safe(f"{suite.name}/{item.metric.grader_id}"), item)
        for suite in result.suites
        for item in suite.scored
    ]
    return sorted(rows, key=lambda row: row[1].result != "FAIL")


def _score_rows(result: CheckResult, width: int) -> list[Text]:
    """Return one row for each metric, and its limits if it fails or is not checked."""
    scores = named_scores(result)
    first = MARGIN + 2
    longest = width - first - _NUMBERS
    name_width = max((len(name) for name, _ in scores if len(name) <= longest), default=0)
    has_bar = longest - name_width >= _BAR + 2
    rows: list[Text] = []
    for name, item in scores:
        color = style(TONES[item.result].front, bold=True)
        row = Text.assemble(" " * MARGIN, (MARKS[item.result], color), " ")
        if len(name) > longest:  # it gets a row of its own, so the suite stays legible
            rows.append(row.append(cut_start(name, width - first)))
            row = Text(" " * (first + name_width))
        else:
            row.append(f"{name:<{name_width}}")
        failed = item.result == "FAIL"
        score = format_units(item.metric.score_e4)
        row.append("  ").append(score, style(BAD.front if failed else None, bold=True))
        if has_bar:
            row.append("  ").append(bar_text(item))
        row.append(f"  {needs_text(item):<12}", SOFT)
        if item.delta_e4 is not None:
            row.append(f"  {delta_text(item.delta_e4)}", style(BAD.front) if failed else SOFT)
        rows.append(row)
        if has_more_limits(item):
            rows += [Text(" " * first + x, SOFT) for x in wrap(limits_text(item), width - first)]
        if (step := step_text(item)) is not None:
            rows += [Text(" " * first + x) for x in wrap(step, width - first)]
    return rows


def needs_text(item: GatedMetric) -> str:
    if item.result == "NOT CHECKED":
        return "not checked"
    if item.needs_e4 is not None:
        return f"needs {format_units(item.needs_e4)}"
    gate = item.metric.gate
    return "no limit" if gate is None or gate.max_e4 is None else f"max {format_units(gate.max_e4)}"


def has_more_limits(item: GatedMetric) -> bool:
    """Tell if the limits need a row: it fails, a part is not checked, or it has two sides."""
    gate = item.metric.gate
    return (
        item.result in ("FAIL", "NOT CHECKED")
        or (gate is not None and gate.max_e4 is not None and item.needs_e4 is not None)
        or item.max_drop_skipped
        or item.not_compared not in (None, NotCompared.NO_BASE_REF)
    )


def bar_text(item: GatedMetric, width: int = _BAR) -> Text:
    """Return a thin bar with a mark for the needed score."""
    done, mark = paint.ruler(item.metric.score_e4, item.needs_e4, width)
    color = style(TONES[item.result].front)
    bar = Text()
    for cell in range(width):
        if cell == mark:
            bar.append("┃")
        else:
            bar.append("━" if cell < done else "─", color if cell < done else SOFT)
    return bar


def _stale_rows(result: CheckResult, width: int) -> list[Text]:
    sizes = {suite.name: suite.case_count for suite in result.suites}
    room = width - COLUMN
    blocks: list[list[Text]] = []

    def block(word: str, tone: Tone, name: str, lines: Sequence[str]) -> list[Text]:
        texts = [Text(x, SOFT) for line in lines for x in wrap(safe(line), room)]
        return tagged(word.lower(), tone, [Text(cut(safe(name), room), BOLD), *texts])

    for group in stale_groups(result.stale):
        word, tone, text = reason_of(group)
        rows = block(word, tone, case_names(group.labels, sizes, 3), [text])
        for line in diff_lines(group.changes):
            rows += [Text(" " * COLUMN) + row for row in diff_rows(line, room)]
        blocks.append(rows)
    if result.missing:
        names = case_names(result.missing, sizes, 3)
        blocks.append(block("NEW", NEUTRAL, names, ["There is no recording."]))
    if result.differences:
        blocks.append(block("STALE", OLD, scorefile.MISMATCH, result.differences))
    return join(blocks)


def diff_rows(line: DiffLine, room: int) -> list[Text]:
    text = safe(line.text)
    if line.mark is DiffMark.FIELD:
        return [Text(), Text(cut(text, room))]
    if line.mark not in (DiffMark.OLD, DiffMark.NEW):  # it must not look like an added line
        return [Text(f"! {cut(text, room - 2)}", style(OLD.front))]
    color = style(BAD.front if line.mark is DiffMark.OLD else GOOD.front)
    parts = wrap(text, room - 2)
    return [Text(f"{' ' if i else line.mark} {part}", color) for i, part in enumerate(parts)]


def _reply_rows(result: CheckResult, width: int) -> list[Text]:
    """Return one row for each wrong reply, or three rows if a text is long."""
    wrong = _wrong_replies(result)
    if not wrong:
        return []
    shown = wrong[:_TERMINAL_REPLIES]
    space = " " * (MARGIN + 2)
    room = width - len(space)
    rows = [Text(" " * MARGIN + count(len(wrong), "wrong reply", "wrong replies"), BOLD)]
    good, bad = style(GOOD.front), style(BAD.front)
    name_width = min(max(len(item.label) for item in shown), 24)
    left = max(cell_len(item.expected) for item in shown)
    right = max(cell_len(item.reply) for item in shown)
    tag = f"  {Move.WORSE}" if any(item.new for item in shown) else ""
    rule_width = max(len(item.rule) for item in shown)
    free = room - name_width - left - right - 7 - len(tag) - (rule_width + 2 if rule_width else 0)
    middle = min(max(cell_len(item.input) for item in shown), free)
    for item in shown:
        new = (tag if item.new else "", bad)
        if free >= 14:
            name = f"{cut_start(item.label, name_width):<{name_width}}  "
            row = Text.assemble(space, name, (f"{fill(item.input, middle)}  ", SOFT))
            if left:
                row.append(fill(item.expected or "-", left), good).append(" → ", SOFT)
            row.append(fill(item.reply, right) if item.new or item.rule else item.reply, bad)
            if item.rule:
                row.append(f"  {fill(item.rule, rule_width) if item.new else item.rule}")
            rows.append(row.append(*new))
            continue
        name = cut_start(item.label, room - len(tag))
        rows.append(Text.assemble(space, name, new))
        texts = [("expected", item.expected, good), ("reply", item.reply, bad)]
        texts.extend(("rule", rule, style(None)) for rule in item.rules)
        for word, text, color in texts:
            if text:
                shorter = (cut(text, room - 12), color)
                rows.append(Text.assemble(space, (f"  {word:<10}", SOFT), shorter))
    if len(wrong) > len(shown):
        rows.append(Text(f"{space}and {len(wrong) - len(shown)} more", SOFT))
    return rows


def _shown_changes(result: CheckResult, limit: int) -> tuple[Sequence[ReplyChange], int]:
    """Return the first changed replies that no other list has, and the number of the others."""
    changes = result.other_reply_changes
    return changes[:limit], max(len(changes) - limit, 0)


def _change_rows(result: CheckResult, width: int) -> list[Text]:
    """Return the replies that changed from the base, each with the old and the new text."""
    if not result.reply_changes:
        return []
    title = wrap(safe(moves_text(result)), width - MARGIN)
    rows = [Text(" " * MARGIN + line, BOLD) for line in title]
    space = " " * (MARGIN + 2)
    room = width - len(space)
    shown, more = _shown_changes(result, _TERMINAL_REPLIES)
    for change in shown:
        tone = MOVE_TONES.get(change.move, NEUTRAL)
        color = SOFT if tone is NEUTRAL else style(tone.front)
        tag = f"  {change.move}"
        name = cut_start(safe(change.label), room - len(tag))
        rows.append(Text.assemble(space, name, (tag, color)))
        for word, text, front in (("was", change.before, SOFT), ("now", change.after, color)):
            shorter = (cut(safe(quoted(text)), room - 7), front)
            rows.append(Text.assemble(space, (f"  {word:<5}", SOFT), shorter))
    if more:
        rows.append(Text(f"{space}and {more} more", SOFT))
    return rows


def _low_rows(result: CheckResult, width: int) -> list[Text]:
    """Return the worst grades of the judges that fail, each with the reason and the reply."""
    low = result.bad_grades
    if not low:
        return []
    space = " " * (MARGIN + 2)
    room = width - len(space)
    bad = style(BAD.front)
    rows = [Text(" " * MARGIN + count(len(low), f"{grades_word(low)} grade"), BOLD)]
    for item in low[:_TERMINAL_REPLIES]:
        tag = f"  {grade_text(item.grade)}" + (f"  {Move.WORSE_GRADE}" if item.worse else "")
        rows.append(Text.assemble(space, cut_start(safe(item.label), room - len(tag)), (tag, bad)))
        rows += _text_rows(space, room, "reason", reason_text(item.grade).strip())
        rows += _text_rows(space, room, "reply", quoted(item.reply))
    if len(low) > _TERMINAL_REPLIES:
        rows.append(Text(f"{space}and {len(low) - _TERMINAL_REPLIES} more", SOFT))
    return rows


def _text_rows(space: str, room: int, word: str, text: str) -> list[Text]:
    """Return a row with a word and a text that is cut, or no row for no text."""
    if not text:
        return []
    return [Text.assemble(space, (f"  {word:<8}", SOFT), cut(safe(text), room - 10))]


def _grade_tone(change: GradeChange) -> Tone:
    """Return the color. A change with the same request is never good: nothing explains it."""
    if change.cause is GradeCause.SAME_REQUEST:
        return OLD
    return GOOD if change.helps else BAD


def _grade_rows(result: CheckResult, width: int) -> list[Text]:
    """Return the grades that are not those of the base."""
    if not (title := grades_title(result)):
        return []
    space = " " * (MARGIN + 2)
    room = width - len(space)
    rows = [Text(" " * MARGIN + line, BOLD) for line in wrap(safe(title), width - MARGIN)]
    for text in (*grade_totals(result), GRADE_HINT):
        rows += [Text(space + line, SOFT) for line in wrap(text, room)]
    changes = result.grades.changes
    for change in changes[:_TERMINAL_REPLIES]:
        tag = f"  {grade_move(change)}"
        name = cut_start(safe(change.label), room - len(tag))
        rows.append(Text.assemble(space, name, (tag, style(_grade_tone(change).front))))
        rows += _text_rows(space, room, "points", f"{change_text(change)}  {change.cause}")
        rows += _text_rows(space, room, "reason", reason_text(change.after).strip())
    if len(changes) > _TERMINAL_REPLIES:
        rows.append(Text(f"{space}and {len(changes) - _TERMINAL_REPLIES} more", SOFT))
    return rows


def note_texts(result: CheckResult) -> list[tuple[str, Tone, str]]:
    """Return the label, its color, and the text of each note: the warnings, and then the notices."""
    notes = [
        (str(note.kind), OLD if note.kind is NoteKind.WARNING else NEUTRAL, note.text)
        for note in result.sorted_notes
    ]
    if result.changed:
        text = f"recordings changed from the base: {changed_text(result.changed)}"
        notes.append((str(NoteKind.NOTICE), NEUTRAL, text))
    return [(word, tone, safe(text)) for word, tone, text in notes]


def _note_rows(word: str, tone: Tone, text: str, width: int) -> list[Text]:
    color = SOFT if tone is NEUTRAL else style(None)
    return tagged(word, tone, [Text(line, color) for line in wrap(text, width - COLUMN)])


# ---------------------------------------------------------------- the log of GitHub Actions


def log_lines(result: CheckResult) -> list[str]:
    """Return lines with labels. People search a log, so no name is cut.

    A log shows only colors and bold. A label has its own background, and each other text has the
    color of the page, so it is legible in the light and in the dark theme.
    """
    bold = style(None, bold=True)
    state = state_of(result)
    title, text = headline(result)
    first = Text.assemble(
        log_label(f"{state.symbol} {state.word}", state.tone.log), "  ", (title, bold)
    )
    parts: list[list[Text]] = [[first, *([Text(f"  {text}")] if text else [])]]
    parts.append(_log_weaker(result))
    blocks = [[_log_scores(result)], _log_stale(result)]
    if not result.findings.gate_failed:
        blocks.reverse()
    parts += [part for block in blocks for part in block]
    parts += [_log_replies(result), _log_low(result), _log_changes(result), _log_grades(result)]
    notes = Text("\n").join(
        Text.assemble(log_label(f"{word}:", tone.log), f" {text}")
        for word, tone, text in note_texts(result)
    )
    parts.append(list(notes.split("\n")) if notes.plain else [])
    if (step := next_step(result)) is not None:
        parts.append([Text.assemble(log_label("NEXT", paint.LOG_ACCENT), f" {step}")])
    parts.append([Text(f"result: {result_text(result)}")])  # no style, as in a terminal
    return list(paint.to_ansi([row for part in parts if part for row in (Text(), *part)][1:]))


def _log_weaker(result: CheckResult) -> list[Text]:
    if not (title := weaker_title(result)):
        return []
    bold = style(None, bold=True)
    rows = [
        Text.assemble((f"    {safe(item.label)}", bold), f": {safe(weaker_text(item))}")
        for item in result.weaker or ()
    ]
    first = Text.assemble(log_label("WEAKER", OLD.log), (f" {safe(title)}", bold))
    return [first, *rows, Text(f"    {WEAKER_HINT}")]


def _log_scores(result: CheckResult) -> list[Text]:
    scores = named_scores(result)
    if not scores:
        return []
    first = max(len(item.result) for _, item in scores) + 4
    width = max(len(name) for name, _ in scores) + 2
    bar_width = 20
    head = f"{'':{first + width}}{'score':<8}{'':{bar_width}}  {'needs':<8}{'base':<8}{'min':<8}"
    rows = [Text(f"{head}max_drop  max" if result.has_max else f"{head}max_drop")]
    for name, item in scores:
        gate, color = item.metric.gate, TONES[item.result].log
        row = Text.assemble(log_label(item.result.upper(), color))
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
        if result.has_max:
            row.append(" " * (len(head) + 10 - row.cell_len))
            row.append(units_or_dash(None if gate is None else gate.max_e4))
        if item.max_drop_skipped and item.not_compared is not None:
            row.append(f"  max_drop is not checked: {NOT_COMPARED[item.not_compared]}")
        rows.append(row)
        if (step := step_text(item)) is not None:
            rows.append(Text(" " * first + step))
    return rows


def _log_stale(result: CheckResult) -> list[list[Text]]:
    sizes = {suite.name: suite.case_count for suite in result.suites}
    bold, indent = style(None, bold=True), " " * 8
    parts: list[list[Text]] = []
    for group in stale_groups(result.stale):
        word, tone, text = reason_of(group)
        names = (f" {safe(case_names(group.labels, sizes))}", bold)
        rows = [Text.assemble(log_label(word, tone.log), names, f": {safe(text)}")]
        for line in diff_lines(group.changes):
            shown = safe(line.text)
            if line.mark is DiffMark.FIELD:
                rows.append(Text(f"{indent}{shown}", bold))
                continue
            back = {DiffMark.OLD: BAD.log, DiffMark.NEW: GOOD.log}.get(line.mark, OLD.log)
            sign = str(line.mark) if line.mark in (DiffMark.OLD, DiffMark.NEW) else "!"
            for i, part in enumerate(wrap(shown, _LOG_WIDTH - 12)):
                tag = log_label(" " if i else sign, back)
                rows.append(Text.assemble(indent, tag, f" {part}"))
        parts.append(rows)
    if result.missing:
        names = (f" {safe(case_names(result.missing, sizes))}", bold)
        parts.append([Text.assemble(log_label("NEW", paint.LOG_ACCENT), names, ": no recording")])
    if result.differences:
        title = Text.assemble(log_label("STALE", OLD.log), (f" {scorefile.MISMATCH}", bold))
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
        tag = log_label("✕", BAD.log)
        name = (f" {item.label:<{name_width}}", bold)
        want = f"  expected {fill(item.expected or '-', left)}" if left else ""
        texts = f"{want}  got {item.reply}{f'  {item.rule}' if item.rule else ''}"
        rows.append(Text.assemble(tag, name, texts))
        if item.new:
            rows[-1].append("  ")
            rows[-1].append(*log_label(Move.WORSE, BAD.log))
    if len(wrong) > len(shown):
        rows.append(Text(f"    and {len(wrong) - len(shown)} more"))
    return rows


def _log_changes(result: CheckResult) -> list[Text]:
    if not result.reply_changes:
        return []
    bold = style(None, bold=True)
    rows = [Text(safe(moves_text(result)), bold)]
    shown, more = _shown_changes(result, _LOG_REPLIES)
    moves = move_width(shown)
    width = max((len(change.label) for change in shown), default=0)
    for change in shown:
        back = MOVE_TONES.get(change.move, NEUTRAL).log
        name = (f" {safe(change.label):<{width}}", bold)
        texts = f"  was {safe(quoted(change.before))}  now {safe(quoted(change.after))}"
        rows.append(Text.assemble(log_label(f"{change.move:<{moves}}", back), name, texts))
    if more:
        rows.append(Text(f"    and {more} more"))
    return rows


def _log_low(result: CheckResult) -> list[Text]:
    low = result.bad_grades
    if not low:
        return []
    bold = style(None, bold=True)
    shown = low[:_LOG_REPLIES]
    width = max(len(item.label) for item in shown)
    rows = [Text(count(len(low), f"{grades_word(low)} grade"), bold)]
    for item in shown:
        name = (f" {safe(item.label):<{width}}", bold)
        texts = f"  {grade_text(item.grade)}{reason_text(item.grade)}  got {quoted(item.reply)}"
        rows.append(Text.assemble(log_label("✕", BAD.log), name, safe(texts)))
        if item.worse:
            rows[-1].append("  ")
            rows[-1].append(*log_label(Move.WORSE_GRADE, BAD.log))
    if len(low) > len(shown):
        rows.append(Text(f"    and {len(low) - len(shown)} more"))
    return rows


def _log_grades(result: CheckResult) -> list[Text]:
    if not (title := grades_title(result)):
        return []
    bold = style(None, bold=True)
    rows = [Text(safe(title), bold)]
    rows += [Text(f"  {line}") for line in (*grade_totals(result), GRADE_HINT)]
    changes = result.grades.changes
    shown = changes[:_LOG_REPLIES]
    width = max((len(change.label) for change in shown), default=0)
    for change in shown:
        tag = log_label(f"{grade_move(change):<6}", _grade_tone(change).log)
        name = (f" {safe(change.label):<{width}}", bold)
        texts = f"  {change_text(change)}  {change.cause}{reason_text(change.after)}"
        rows.append(Text.assemble(tag, name, safe(texts)))
    if len(changes) > len(shown):
        rows.append(Text(f"    and {len(changes) - len(shown)} more"))
    return rows
