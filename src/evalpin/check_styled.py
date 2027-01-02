"""The layout of the output of ``check``. ``check_text`` has the words, and ``styled`` the look."""

from collections.abc import Iterator, Mapping, Sequence
from typing import Final

from rich.cells import cell_len
from rich.text import Text

from evalpin import scorefile
from evalpin.check_result import CheckResult, NoteKind, SuiteResult
from evalpin.check_text import (
    NOT_COMPARED,
    WEAKER_HINT,
    Entry,
    Listing,
    StaleGroup,
    bad_grades,
    case_names,
    changed_grades,
    changed_replies,
    next_step,
    note_texts,
    quoted,
    result_text,
    stale_groups,
    step_text,
    weaker_text,
    weaker_title,
    wrong_replies,
)
from evalpin.recordings import EDITED_BY_HAND, KEY_VERSION_CHANGED, REQUEST_CHANGED
from evalpin.scoring import (
    GatedMetric,
    NotCompared,
    Result,
    delta_text,
    format_units,
    units_or_dash,
)
from evalpin.stale import DiffLine, DiffMark, crop, diff_lines
from evalpin.styled import (
    BOLD,
    COLUMN,
    MARGIN,
    PLAIN,
    SOFT,
    Look,
    State,
    Tone,
    cut,
    cut_start,
    fill,
    first_rows,
    join,
    next_rows,
    ruler,
    safe,
    tagged,
    wrap,
    wrapped,
)
from evalpin.text import MAX_NAMES, count

_TONES: Final[Mapping[Result, Tone]] = {
    "PASS": Tone.GOOD,
    "FAIL": Tone.BAD,
    "NOT CHECKED": Tone.OLD,
    "no gate": Tone.NEUTRAL,
}
_MARKS: Final[Mapping[Result, str]] = {"PASS": "✓", "FAIL": "✕", "NOT CHECKED": "!", "no gate": "·"}
_BAR: Final = 20
_NUMBERS: Final = 31  # the cells for the numbers of a metric, with the spaces before them
_PASS: Final = State("PASS", "✓", Tone.GOOD)
_FAIL: Final = State("FAIL", "✕", Tone.BAD)
_STALE: Final = State("STALE", "◷", Tone.OLD)
_SIDES: Final = {DiffMark.OLD: Tone.BAD, DiffMark.NEW: Tone.GOOD}


# ---------------------------------------------------------------- words


def state_of(result: CheckResult) -> State:
    """Return the word of the first line. It agrees with the exit code."""
    findings = result.findings
    if findings.stale or findings.score_file_mismatch:
        return _STALE
    return _FAIL if findings.gate_failed else _PASS


def headline(result: CheckResult) -> tuple[str, str]:
    """Return what happened, and what it means. Each sentence is true for each project."""
    failed = result.failed
    outside = any(item.above_max for _, item in failed)
    if state_of(result) is _STALE:
        title, text = _stale_headline(result)
        if failed:
            scores = count(len(failed), "score is", "scores are")
            text += f" Also, {scores} {'outside the limits' if outside else 'too low'}."
        return title, text
    if not failed:
        return _passed_title(result), _passed_text(result)
    suite, item = failed[0]
    name = safe(suite.name if len(suite.metrics) == 1 else item.label)
    if item.above_max:
        needs = f"It must be {units_or_dash(item.limits.max_e4)} or less."
    else:
        needs = f"It needs {units_or_dash(item.needs_e4)} or more."
    if len(failed) > 1:
        problem = "outside their limits" if outside else "too low"
        title = f"{len(failed)} of {len(result.scores)} scores are {problem}."
        return title, f"The first one is {name}. {needs}"
    score, delta = format_units(item.score_e4), item.delta_e4 or 0
    if delta > 0 if item.above_max else delta < 0:
        verb = "rose" if item.above_max else "fell"
        return f"{name} {verb} from {units_or_dash(item.base_e4)} to {score}.", needs
    return f"{name} has the score {score}.", needs


def _passed_title(result: CheckResult) -> str:
    scores = result.scores
    checked = sum(item.result == "PASS" for _, item in scores)
    if not checked and scores:
        return "No score has a check."
    if checked == len(scores):
        return f"Every score is {'in its limits' if result.has_max else 'high enough'}."
    problem = "outside its limits" if result.has_max else "too low"
    return f"No score is {problem}, but only {checked} of {len(scores)} have a check."


def _passed_text(result: CheckResult) -> str:
    """Return what the reader must look at although no gate failed."""
    if worse := result.now_wrong:
        was, now = ("was", "is") if worse == 1 else ("were", "are")
        replies, base = count(worse, "reply", "replies"), safe(str(result.base_ref))
        return f"But {replies} that {was} right on {base} {now} wrong now."
    if skipped := sum(item.max_drop_skipped for _, item in result.scores):
        return f"max_drop is not checked for {count(skipped, 'score')}."
    parts = ["replies"] * bool(result.reply_changes) + ["grades"] * bool(result.grades.files)
    if not parts and result.changed:
        parts = ["recordings"]
    return f"Read the changed {' and '.join(parts)} before you merge." if parts else ""


def _stale_headline(result: CheckResult) -> tuple[str, str]:
    stale, missing = len(result.stale), len(result.missing)
    if not stale and not missing:
        return "The score file does not agree with the recordings.", "Record again."
    if not stale:
        if any(suite.judges for suite in result.suites):
            return f"{count(missing, 'recording is', 'recordings are')} missing.", "Record again."
        return f"{count(missing, 'case has', 'cases have')} no recording.", "Record again."
    of = count(sum(suite.recording_count for suite in result.suites), "recording")
    title = f"{stale} of {of} {'is' if stale == 1 else 'are'} stale"
    title += f", and {missing} {'is' if missing == 1 else 'are'} missing." if missing else "."
    reasons = [item.reason for item in result.stale]
    if edited := reasons.count(EDITED_BY_HAND):
        return title, f"Somebody edited {count(edited, 'recording')} by hand. Look at that first."
    changed = "The requests changed. " if REQUEST_CHANGED in reasons else ""
    return title, f"{changed}Record again."


def reason_of(group: StaleGroup) -> tuple[str, Tone, str]:
    """Return a label, its colors, and a sentence for the reason of ``recordings.py``."""
    if group.reason == EDITED_BY_HAND:
        return "EDITED", Tone.BAD, "Somebody edited this by hand. Read it before you record again."
    if group.reason == KEY_VERSION_CHANGED:
        return (
            "STALE",
            Tone.OLD,
            "A different version of evalpin made this. CHANGELOG has the reason.",
        )
    if group.reason != REQUEST_CHANGED:
        return "STALE", Tone.OLD, crop(group.reason)
    if group.example is not None:
        text = f"The text is different in each case; this is {group.example}."
    else:
        text = "- is in the recording, + is now."
    return "STALE", Tone.OLD, f"The request changed. {text}"


def limits_text(item: GatedMetric) -> str:
    """Return the limits of the config and the base score."""
    limits, skipped = item.limits, " (not checked)" if item.max_drop_skipped else ""
    parts = (
        "no gate" if item.gate is None else "",
        f"min {units_or_dash(limits.min_e4)}" if limits.min_e4 is not None else "",
        f"max_drop {units_or_dash(limits.max_drop_e4)}{skipped}"
        if limits.max_drop_e4 is not None
        else "",
        f"max {units_or_dash(limits.max_e4)}" if limits.max_e4 is not None else "",
        f"base {units_or_dash(item.base_e4)}" if item.base_e4 is not None else "",
        "" if item.not_compared is None else NOT_COMPARED[item.not_compared],
    )
    return ", ".join(filter(None, parts))


# ---------------------------------------------------------------- layout


def check_lines(result: CheckResult, look: Look = PLAIN) -> list[str]:
    """Return the answer in one line, and then the reasons. No row is wider than the terminal.

    The last line is the result line, and scripts can look for it.
    """
    return look.lines(join(_parts(result, look)))


def _parts(result: CheckResult, look: Look) -> Iterator[Sequence[Text]]:
    width = look.width
    yield first_rows(look, state_of(result), *headline(result))
    if result.weaker:
        room = width - COLUMN
        lines = wrapped(weaker_title(result), room, BOLD)
        lines += [x for w in result.weaker for x in wrapped(f"{w.label}: {weaker_text(w)}", room)]
        yield tagged("weaker", Tone.OLD, [*lines, *wrapped(WEAKER_HINT, room, SOFT)])
    blocks = [_score_rows(result.scores, look), join(_stale_blocks(result, look))]
    yield from blocks if result.failed else reversed(blocks)
    yield _wide_replies(wrong_replies(result), result, look)
    for listing in (bad_grades(result), changed_replies(result), changed_grades(result)):
        yield _listing_rows(listing, look)
    yield [
        row
        for kind, text in note_texts(result)
        for row in tagged(kind, *_note_style(kind, text, width - COLUMN))
    ]
    yield next_rows(next_step(result), width)
    yield [Text(f"result: {result_text(result)}")]  # no style, because scripts look for it


def _note_style(kind: NoteKind, text: str, room: int) -> tuple[Tone, list[Text]]:
    if kind is NoteKind.WARNING:
        return Tone.OLD, wrapped(text, room)
    return Tone.NEUTRAL, wrapped(text, room, SOFT)


def _score_rows(scores: Sequence[tuple[SuiteResult, GatedMetric]], look: Look) -> list[Text]:
    """Return one row for each metric, and its limits if it fails or is not checked."""
    first, width = MARGIN + 2, look.width
    longest = width - first - _NUMBERS
    names = [safe(item.label) for _, item in scores]
    name_width = max((len(name) for name in names if len(name) <= longest), default=0)
    has_bar = longest - name_width >= _BAR + 2
    rows: list[Text] = []
    for name, (_, item) in zip(names, scores, strict=True):
        mark = look.draw(_MARKS[item.result]), f"{BOLD} {_TONES[item.result]}"
        row = Text.assemble(" " * MARGIN, mark, " ")
        if len(name) > longest:  # it gets a row of its own, so the suite stays legible
            rows.append(row.append(cut_start(name, width - first)))
            row = Text(" " * (first + name_width))
        else:
            row.append(f"{name:<{name_width}}")
        bad = f" {Tone.BAD}" if item.failed else ""
        row.append("  ").append(format_units(item.score_e4), f"{BOLD}{bad}")
        if has_bar:
            row.append("  ").append(_bar(item, look))
        row.append(f"  {_needs_text(item):<12}", SOFT)
        if item.delta_e4 is not None:
            row.append(f"  {delta_text(item.delta_e4)}", bad.strip() or SOFT)
        row.rstrip()
        rows.append(row)
        if _has_more_limits(item, full=look.full):
            rows += wrapped(limits_text(item), width, SOFT, first)
        rows += wrapped(step, width, indent=first) if (step := step_text(item)) else []
    return rows


def _needs_text(item: GatedMetric) -> str:
    if item.result == "NOT CHECKED":
        return "not checked"
    if item.needs_e4 is not None:
        return f"needs {format_units(item.needs_e4)}"
    high = item.limits.max_e4
    return "no limit" if high is None else f"max {format_units(high)}"


def _has_more_limits(item: GatedMetric, *, full: bool) -> bool:
    """Tell if the limits need a row: it fails, a part is not checked, or it has two sides."""
    return (
        item.result in ("FAIL", "NOT CHECKED")
        or (item.limits.max_e4 is not None and item.needs_e4 is not None)
        or item.max_drop_skipped
        or (full and item.limits.max_drop_e4 is not None)
        or item.not_compared not in (None, NotCompared.NO_BASE_REF)
    )


def _bar(item: GatedMetric, look: Look) -> Text:
    """Return a thin bar with a mark for the needed score."""
    done, mark = ruler(item.score_e4, item.needs_e4, _BAR)
    bar = Text(look.draw("━") * done, str(_TONES[item.result]))
    bar.append(look.draw("─") * (_BAR - done), SOFT)
    return bar if mark is None else Text.assemble(bar[:mark], look.draw("┃"), bar[mark + 1 :])


def _block(word: str, tone: Tone, name: str, lines: Sequence[str], room: int) -> list[Text]:
    texts = [row for line in lines for row in wrapped(line, room, SOFT)]
    return tagged(word.lower(), tone, [Text(cut(safe(name), room), BOLD), *texts])


def _stale_blocks(result: CheckResult, look: Look) -> Iterator[list[Text]]:
    """Yield the names, the reason, and the changed fields of each cause of exit code 3."""
    room, limit = look.width - COLUMN, MAX_NAMES if look.full else 3
    for group in stale_groups(result.stale):
        word, tone, text = reason_of(group)
        names = case_names(group.labels, result.sizes, limit)
        rows = [row for line in diff_lines(group.changes) for row in _diff_rows(line, room)]
        diff = (Text(" " * COLUMN) + row if row else row for row in rows)
        yield [*_block(word, tone, names, [text], room), *diff]
    if result.missing:
        names = case_names(result.missing, result.sizes, limit)
        yield _block("NEW", Tone.NEUTRAL, names, ["There is no recording."], room)
    if result.differences:
        yield _block("STALE", Tone.OLD, scorefile.MISMATCH, result.differences, room)


def _diff_rows(line: DiffLine, room: int) -> list[Text]:
    text = safe(line.text)
    if line.mark is DiffMark.FIELD:
        return [Text(), Text(cut(text, room))]
    if line.mark not in _SIDES:  # it must not look like an added line
        return [Text(f"! {cut(text, room - 2)}", str(Tone.OLD))]
    color, parts = str(_SIDES[line.mark]), wrap(text, room - 2)
    return [Text(f"{' ' if i else line.mark} {part}", color) for i, part in enumerate(parts)]


def _entries(look: Look) -> int:
    return 20 if look.full else 5


def _color(tone: Tone | None) -> str:
    return "" if tone is None else SOFT if tone is Tone.NEUTRAL else str(tone)


def _listing_rows(listing: Listing, look: Look) -> list[Text]:
    """Return a title, facts, and a name with a row for each text of an entry."""
    if not listing.title:
        return []
    shown, more = listing.cut(_entries(look))
    width = look.width
    rows = wrapped(listing.title, width, BOLD, MARGIN)
    for fact in listing.facts:
        rows += wrapped(fact, width, SOFT, MARGIN + 2)
    for entry in shown:
        rows += _entry_rows(entry, width)
    return [*rows, Text(f"{' ' * (MARGIN + 2)}{more}", SOFT)] if more else rows


def _entry_rows(entry: Entry, width: int) -> Iterator[Text]:
    space = " " * (MARGIN + 2)
    room = width - len(space)
    tag = f"  {entry.tag}" if entry.tag else ""
    yield Text.assemble(
        space, cut_start(safe(entry.name), room - len(tag)), (tag, _color(entry.tone))
    )
    words = max((len(row.word) for row in entry.rows), default=0) + 2
    for row in entry.rows:
        text = (cut(safe(row.text), room - words - 2), _color(row.tone))
        yield Text.assemble(space, (f"  {row.word:<{words}}", SOFT), text)


def _wide_replies(listing: Listing, result: CheckResult, look: Look) -> list[Text]:
    """Return a row with columns for each wrong reply, or the usual rows if a text is long."""
    shown, more = listing.cut(_entries(look))
    if not shown:
        return []
    width, names = look.width, max(len(safe(entry.name)) for entry in shown)
    inputs = [safe(quoted(x.reply.input)) for x in result.wrong_replies[: len(shown)]]
    space = " " * (MARGIN + 2)
    names = names if look.full else min(names, 24)
    tag = max(len(entry.tag) for entry in shown)
    columns = [[_cell(entry, word) for entry in shown] for word in ("expected", "reply", "rule")]
    left, right, rule = (max(map(cell_len, cells)) for cells in columns)
    free = width - len(space) - names - left - right - 7
    free -= (tag + 2 if tag else 0) + (rule + 2 if rule else 0)
    if free < 14:
        return _listing_rows(listing, look)
    middle = min(max(map(cell_len, inputs)), free)
    rows = wrapped(listing.title, width, BOLD, MARGIN)
    for entry, text, expected, reply, why in zip(shown, inputs, *columns, strict=True):
        row = Text.assemble(space, f"{cut_start(safe(entry.name), names):<{names}}  ")
        row.append(f"{fill(text, middle)}  ", SOFT)
        if left:
            row.append(fill(expected or "-", left), str(Tone.GOOD)).append(" → ", SOFT)
        row.append(fill(reply, right), str(Tone.BAD))
        row.append(f"  {fill(why, rule)}" if rule else "")
        row.append(f"  {entry.tag}" if entry.tag else "", str(Tone.BAD))
        row.rstrip()
        rows.append(row)
    return [*rows, Text(f"{space}{more}", SOFT)] if more else rows


def _cell(entry: Entry, word: str) -> str:
    return safe(", ".join(row.text for row in entry.rows if row.word == word))
