"""What the app shows, as rows of text. Pure code: no I/O, and no import of Textual.

The words, marks, and colors are those of ``check``. ``_case_rows`` removes the keys from each text
of a case first: after a cut or a search, a half of a key could be left, and it is still a secret.
``stale.diff_lines`` does the same for a diff. ``safe`` then removes each code for the terminal. The
rows are ``Text`` and not ``str``, because Textual can read a ``str`` as markup.
"""

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import Final

from rich.cells import cell_len
from rich.text import Text

from evalpin import scorefile
from evalpin.check_result import (
    CaseFacts,
    CaseState,
    CheckResult,
    GradeCause,
    GradeChange,
    JudgeGrade,
    Move,
    NoteKind,
    ReplyChange,
    SuiteResult,
)
from evalpin.check_styled import (
    MARKS,
    MOVE_TONES,
    TONES,
    bar_text,
    diff_rows,
    headline,
    limits_text,
    named_scores,
    needs_text,
    reason_of,
    state_of,
)
from evalpin.check_text import (
    StaleGroup,
    case_names,
    changed_text,
    count,
    grade_text,
    next_step,
    stale_groups,
    weaker_text,
    weaker_title,
)
from evalpin.errors import redact
from evalpin.paint import BAD, BOLD, GOOD, NEUTRAL, NEXT, OLD, SOFT, Tone, style
from evalpin.scoring import GatedMetric, NotCompared, delta_text, format_units
from evalpin.stale import DiffMark, diff_lines
from evalpin.styled import cut, cut_start, fill, safe, wrap

MAX_LINES: Final = 200  # of one text in the details
MAX_CHARS: Final = 20_000
_PIECE_ROWS: Final = 20
_NAME: Final = 10  # the cells for the name of a text in the details
_LEAST: Final = _NAME + 10  # with fewer cells, a wrapped text has rows that are too wide
_WIDE: Final = 84  # from this width, the bar of a score is long
_POINTER: Final = "› "  # noqa: RUF001
_PATHS: Final = {"messages[0].content": "prompt", "messages[1].content": "input"}


@dataclass(frozen=True, slots=True)
class Title:
    """The title of a part of the list. Nobody can select it."""

    text: str


@dataclass(frozen=True, slots=True)
class CaseRow:
    """One case with all facts of the result about it. ``wrong`` has the graders with the score 0.

    ``right`` is true if each grader gives the best score. If ``wrong`` is empty and ``right`` is
    false, a judge gave a grade between the two, or the suite has no score. ``rules`` says what is
    wrong for a ``regex`` grader.
    ``no_grade`` has the judges with a stale or missing recording for this case, and which it is.
    """

    label: str
    facts: CaseFacts
    wrong: tuple[str, ...] = ()
    right: bool = False
    rules: tuple[str, ...] = ()
    change: ReplyChange | None = None
    grades: tuple[tuple[str, JudgeGrade], ...] = ()
    grade_changes: tuple[GradeChange, ...] = ()
    no_grade: tuple[tuple[str, CaseState], ...] = ()


@dataclass(frozen=True, slots=True)
class GroupRow:
    """The recordings that are stale because of one change."""

    group: StaleGroup


type Row = Title | CaseRow | GroupRow


@dataclass(slots=True)
class View:
    """The rows for one result. ``width`` is the number of cells that a row can have.

    With under 20 cells, a row can be wider: there is no room for the marks and the names.
    """

    result: CheckResult
    cases: dict[str, CaseRow] = field(init=False)
    _sizes: dict[str, int] = field(init=False)

    def __post_init__(self) -> None:
        self._sizes = {suite.name: suite.case_count for suite in self.result.suites}
        self.cases = _case_rows(self.result)

    # ---------------------------------------------------------------- above the list

    def head(self, width: int) -> Text:
        """Return the result and what it means, in one row.

        If the second sentence has no room, a short one says how many good replies are wrong now.
        With a ``PASS``, this is more important than the title.
        """
        state = state_of(self.result)
        title, text = headline(self.result)
        lead = f"{state.symbol} {state.word}  "
        room = width - len(lead)
        worse, findings = self.result.now_wrong, self.result.findings
        if worse and not findings.stale and cell_len(title) + 1 + cell_len(text) > room:
            text = f"{count(worse, 'reply is', 'replies are')} wrong now."
            if not findings.gate_failed:
                text = f"But {text}"
                if cell_len(title) + 1 + cell_len(text) > room:
                    title, text = text, ""
        row = Text.assemble((lead, style(state.tone.front, bold=True)), (cut(title, room), BOLD))
        if text and row.cell_len + 1 + cell_len(text) <= width:
            row.append(f" {text}")
        return row

    def scores(self, width: int, limit: int = 6, key: str = "") -> list[Text]:
        """Return a row for each score, at most ``limit`` rows. The scores that fail are first.

        ``key`` is the key that shows all of them. The last row names it if there are more.
        """
        items = named_scores(self.result)
        shown = items if len(items) <= limit else items[: max(limit - 1, 0)]
        bar = 20 if width >= _WIDE else 10
        base = f" from {safe(str(self.result.base_ref))}"
        facts = [_score_facts(item, bar, base) for _, item in shown]
        name_width = max((cell_len(x) for x, _ in shown), default=0)
        if 4 + name_width + max((x.cell_len for x in facts), default=0) > width:
            facts = [_score_facts(item, bar) for _, item in shown]
        # A long text about two limits must not take the room of all names. It is cut at its end.
        used = 4 + min(max((x.cell_len for x in facts), default=0), bar + 34)
        name_width = min(name_width, max(width - used, 8))
        rows = [
            _score_row(name, item, name_width, fact, width)
            for (name, item), fact in zip(shown, facts, strict=True)
        ]
        if len(items) > len(shown):
            failed = sum(item.result == "FAIL" for _, item in items[len(shown) :])
            more = f"  and {len(items) - len(shown)} more" + (f", {failed} FAIL" if failed else "")
            more += f" ({key})" if key else ""
            rows.append(Text(cut(more, width), SOFT))
        return rows

    def notes(self, width: int, limit: int = 3, key: str = "") -> list[Text]:
        """Return what makes the gate weaker, the warnings, and the notices, one row for each.

        There are at most ``limit`` rows. The last one says how many notes it leaves out, and which
        ``key`` shows them.
        """
        found = self._notes(short=True)
        shown = found if len(found) <= limit else found[: max(limit - 1, 0)]
        rows = [_note_row(word, tone, text, width) for word, tone, text in shown]
        if len(found) > len(shown):
            more = f"and {len(found) - len(shown)} more" + (f" ({key})" if key else "")
            rows.append(Text(cut(more, width), SOFT))
        return rows

    def all_notes(self, width: int) -> list[Text]:
        """Return each note with its full text."""
        width = max(width, _LEAST)
        rows: list[Text] = []
        for word, tone, text in self._notes():
            rows += _named(word, [Text(line) for line in wrap(text, width - _NAME)], tone)
        return rows

    def next_step(self, width: int) -> list[Text]:
        """Return what the author of the change must do. It is empty if there is nothing to do."""
        step = next_step(self.result)
        if step is None:
            return []
        rows = [Text(line) for line in wrap(safe(step), max(width, _LEAST) - _NAME)]
        return _named("next", rows, NEXT)

    def _notes(self, *, short: bool = False) -> list[tuple[str, Tone, str]]:
        """Return a word, its color, and a safe text.

        ``short``: one text for the weaker gate and one for the score file, or they hide the
        warnings.
        """
        weaker = [f"{item.label}: {weaker_text(item)}" for item in self.result.weaker or ()]
        if short and len(weaker) > 1:
            weaker = [weaker_title(self.result)]
        different = [f"{scorefile.MISMATCH}: {text}" for text in self.result.differences]
        if short and len(different) > 1:
            different = [f"{scorefile.MISMATCH}: {count(len(different), 'difference')}"]
        found: list[tuple[str, Tone, str]] = [("weaker", OLD, text) for text in weaker]
        found += [("stale", OLD, text) for text in different]
        found += [
            (str(note.kind), OLD if note.kind is NoteKind.WARNING else NEUTRAL, note.text)
            for note in self.result.sorted_notes
        ]
        if self.result.changed:
            text = f"recordings changed from the base: {changed_text(self.result.changed)}"
            found.append((str(NoteKind.NOTICE), NEUTRAL, text))
        return [(word, tone, safe(text)) for word, tone, text in found]

    # ---------------------------------------------------------------- the list

    def rows(self, *, every: bool = False, term: str = "") -> list[Row]:
        """Return what a person must look at, or each case, or the cases with the text ``term``."""
        if term:
            found = [case for case in self.cases.values() if _has(case, term)]
            return [Title(f"{len(found)} of {count(len(self.cases), 'case')}"), *found]
        if every:
            return [Title(f"all {count(len(self.cases), 'case')}"), *self.cases.values()]
        rows: list[Row] = []
        for title, items in self._parts():
            if items:
                rows += [Title(title), *items]
        return rows

    def _parts(self) -> list[tuple[str, Sequence[Row]]]:
        result = self.result
        groups = [GroupRow(group) for group in stale_groups(result.stale)]
        missing = self._pick(result.missing, set())
        seen: set[str] = set()  # a case is in the first part of the list that it fits in
        moves = {move: [x.label for x in result.reply_changes if x.move is move] for move in Move}
        worse = self._pick(moves.pop(Move.WORSE), seen)
        graded = self._pick(moves.pop(Move.WORSE_GRADE), seen)
        wrong = self._pick([item.label for item in result.wrong_replies], seen)
        low = self._pick([item.label for item in result.bad_grades], seen)
        same = [x.label for x in result.grades.changes if x.cause is GradeCause.SAME_REQUEST]
        edited = self._pick(same, seen)
        rest = self._pick([label for labels in moves.values() for label in labels], seen)
        other = "other " if worse else ""
        return [
            (count(len(groups), "change"), groups),
            (f"{len(missing)} with no recording", missing),
            (f"{len(worse)} {Move.WORSE}", worse),
            (f"{len(graded)} {Move.WORSE_GRADE}", graded),
            (count(len(wrong), f"{other}wrong reply", f"{other}wrong replies"), wrong),
            (f"{len(low)} with a bad grade", low),
            (f"{len(edited)} with a new grade, {GradeCause.SAME_REQUEST}", edited),
            (f"{len(rest)} changed", rest),
        ]

    def _pick(self, labels: Iterable[str], seen: set[str]) -> list[CaseRow]:
        """Return the cases of the labels that are not in ``seen``, each one time."""
        found: list[CaseRow] = []
        for label in map(_case_label, labels):
            if label not in seen and label in self.cases:
                seen.add(label)
                found.append(self.cases[label])
        return found

    def line(self, row: Row, width: int, *, selected: bool = False) -> Text:
        """Return the row of the list. A mark shows the selected row, not only a color."""
        if isinstance(row, Title):
            return Text(cut(row.text, width), SOFT)
        lead = (_POINTER, style(NEXT.front, bold=True)) if selected else ("  ", "")
        front = BOLD if selected else ""
        if isinstance(row, GroupRow):
            number = str(len(row.group.labels))
            text = fill(self._group_name(row.group), max(width - 3 - len(number), 1))
            return Text.assemble(lead, (text, front), " ", (number, SOFT))
        mark, tone = _mark(row)
        room = max(width - 5, 2)
        name_width = min(18, room)
        name = fill(cut_start(safe(row.label), name_width), name_width)
        line = Text.assemble(lead, (mark, style(tone.front)), " ", (name, front))
        reply = "" if row.facts.reply is None else _short(row.facts.reply)
        return line.append(f" {cut(reply, room - name_width)}" if room > name_width else "", SOFT)

    def _group_name(self, group: StaleGroup) -> str:
        suites = list(dict.fromkeys(label.partition("/")[0] for label in group.labels))
        names = [_PATHS.get(x.path, x.path.removeprefix("params.")) for x in group.changes]
        what = ", ".join(dict.fromkeys(names)) or reason_of(group)[0].lower()
        return safe(f"{suites[0] if len(suites) == 1 else f'{len(suites)} suites'}: {what}")

    def empty(self, *, term: str = "", key: str = "") -> Text:
        """Return the sentence for a list with no case. ``key`` is the key that shows all cases."""
        if term:
            text = "No case has this text."
        elif self.result.differences:
            text = "Each recording is up to date, but the score file does not agree with them."
        elif self.result.findings.gate_failed:
            text = "A score fails, but no single reply is the cause."
        elif self.result.base_ref is None:
            text = "There is no base branch, so no reply is compared."
        else:
            text = "Nothing needs a look."
        if key and self.cases and not term:
            many = len(self.cases) > 1
            text += f" Press {key} to see {f'all {len(self.cases)} cases' if many else 'the case'}."
        return Text(text)

    # ---------------------------------------------------------------- the details

    def detail(self, row: Row, width: int) -> list[Text]:
        """Return all facts of the selected row. With under 20 cells, the rows are too wide."""
        width = max(width, _LEAST)
        if isinstance(row, CaseRow):
            return self._case_detail(row, width)
        return self._group_detail(row.group, width) if isinstance(row, GroupRow) else []

    def _case_detail(self, case: CaseRow, width: int) -> list[Text]:
        facts, change = case.facts, case.change
        rows = [Text(line, BOLD) for line in wrap(safe(case.label), width)]
        word, tone = self._word(case)
        if word:
            rows += [Text(line, style(tone.front)) for line in wrap(safe(word), width)]
        rows += [Text(), *_body(facts.input, width), Text()]
        if facts.expected is not None:
            rows += _pair("expected", facts.expected, width)
        for rule in case.rules:
            rows += _pair("rule", rule, width)
        if len(case.wrong) and len(case.wrong) < self._graders(case):
            rows += _pair("wrong for", ", ".join(case.wrong), width)
        if change is not None:
            rows += _pair("was", change.before, width)
        if facts.reply is not None:
            name = "recorded" if facts.state is CaseState.STALE else "now" if change else "reply"
            front = BAD if case.wrong else GOOD if case.right else NEUTRAL
            rows += _pair(name, facts.reply, width, front)
        for judge, grade in case.grades:
            rows += self._grade_rows(case, judge, grade, width)
        for judge, state in case.no_grade:
            text = "no recording" if state is CaseState.MISSING else "the recording is stale"
            rows += _pair("grade", f"{judge}: {text}", width, OLD)
        for message in facts.messages[:-1]:
            name = "prompt" if message.role == "system" else message.role
            rows += [Text(), *_pair(name, message.content, width, soft=True)]
        return rows

    def _graders(self, case: CaseRow) -> int:
        name = case.label.partition("/")[0]
        return sum(len(suite.metrics) for suite in self.result.suites if suite.name == name)

    def _word(self, case: CaseRow) -> tuple[str, Tone]:
        """Return what happened to the case, or an empty text.

        ``CheckResult.changed`` does not have a new recording that git does not track. So a case
        that is not in it can be new, and nothing here says that it is the same as on the base.
        """
        if case.facts.state is CaseState.MISSING:
            return "There is no recording.", OLD
        if case.facts.state is CaseState.STALE:
            return "The recording is stale.", OLD
        if case.change is None:
            return "", NEUTRAL
        word = f"changed from {self.result.base_ref}: {case.change.move}"
        return word, MOVE_TONES.get(case.change.move, NEUTRAL)

    def _grade_rows(self, case: CaseRow, judge: str, grade: JudgeGrade, width: int) -> list[Text]:
        text = f"{judge} {grade_text(grade)}"
        for change in case.grade_changes:
            if change.label == f"{case.label}.{judge}":
                text += f", was {change.before}/{change.after.scale}, {change.cause}"
        rows = _pair("grade", text, width)
        if grade.reason is not None:
            rows += _pair("reason", grade.reason, width)
        return rows

    def _group_detail(self, group: StaleGroup, width: int) -> list[Text]:
        """Return the reason, the names, and the changed fields of the recordings."""
        word, tone, text = reason_of(group)
        names = safe(case_names(group.labels, self._sizes))
        rows = [Text(word, style(tone.front, bold=True))]
        rows += [Text(line, BOLD) for line in wrap(names, width)]
        rows += [Text(line) for line in wrap(safe(text), width)]
        for line in diff_lines(group.changes):
            rows += (
                diff_rows(line, width)
                if line.mark is not DiffMark.FIELD
                else [
                    Text(),
                    *(Text(part, BOLD) for part in wrap(safe(line.text), width)),
                ]
            )
        return rows


# ---------------------------------------------------------------- facts


def _case_rows(result: CheckResult) -> dict[str, CaseRow]:
    """Return all facts about each case, with no key in a text."""
    changes = {
        x.label: replace(x, before=redact(x.before), after=redact(x.after))
        for x in result.reply_changes
    }
    graded: dict[str, list[GradeChange]] = {}
    for change in result.grades.changes:
        graded.setdefault(_case_label(change.label), []).append(change)
    no_grade: dict[str, list[tuple[str, CaseState]]] = {}
    lost = [(item.label, CaseState.STALE) for item in result.stale]
    lost += [(label, CaseState.MISSING) for label in result.missing]
    for label, state in lost:
        name, _, judge = label.partition(".")
        if judge:
            no_grade.setdefault(name, []).append((judge, state))
    rows: dict[str, CaseRow] = {}
    for suite in result.suites:
        wrong, below = _wrong(suite)
        for facts in suite.cases:
            label = f"{suite.name}/{facts.id}"
            bad = tuple(item.metric.grader_id for item in wrong.get(facts.id, ()))
            rows[label] = CaseRow(
                label=label,
                facts=_clean_facts(facts),
                wrong=bad,
                right=bool(suite.scored) and facts.id not in below,
                rules=_rules(suite, wrong.get(facts.id, ())),
                change=changes.get(label),
                grades=tuple(
                    (judge, _clean_grade(found[facts.id]))
                    for judge, found in suite.grades.items()
                    if facts.id in found
                ),
                grade_changes=tuple(graded.get(label, ())),
                no_grade=tuple(no_grade.get(label, ())),
            )
    return rows


def _rules(suite: SuiteResult, wrong: Iterable[GatedMetric]) -> tuple[str, ...]:
    """Return what is wrong for the ``regex`` graders. Two different texts name their graders."""
    found: dict[str, list[str]] = {}
    for item in wrong:
        if (rule := suite.rule(item)) is not None:
            found.setdefault(rule, []).append(item.metric.grader_id)
    if len(found) < 2:
        return tuple(found)
    return tuple(f"{rule} ({', '.join(graders)})" for rule, graders in found.items())


def _hidden(text: str | None) -> str | None:
    return None if text is None else redact(text)


def _clean_facts(facts: CaseFacts) -> CaseFacts:
    messages = tuple(replace(x, content=redact(x.content)) for x in facts.messages)
    expected, reply = _hidden(facts.expected), _hidden(facts.reply)
    return replace(facts, messages=messages, expected=expected, reply=reply)


def _clean_grade(grade: JudgeGrade) -> JudgeGrade:
    return replace(grade, reason=_hidden(grade.reason))


def _wrong(suite: SuiteResult) -> tuple[dict[str, list[GatedMetric]], set[str]]:
    """Return the metrics that give a case the worst score, and the cases below the best score."""
    wrong: dict[str, list[GatedMetric]] = {}
    below: set[str] = set()
    for item in suite.scored:
        worst, best = (1, 0) if item.lower_is_better else (0, 1)
        for case_id, score in item.metric.case_scores:
            if score == worst:
                wrong.setdefault(case_id, []).append(item)
            if score != best:
                below.add(case_id)
    return wrong, below


def _case_label(label: str) -> str:
    """Return ``qa/q-1`` for the grade ``qa/q-1.tone``. A name of a case has no dot."""
    return label.partition(".")[0]


def _has(case: CaseRow, term: str) -> bool:
    texts = (case.label, case.facts.input, case.facts.reply, case.facts.expected)
    return any(term.casefold() in text.casefold() for text in texts if text)


# ---------------------------------------------------------------- text


def _mark(case: CaseRow) -> tuple[str, Tone]:
    if case.facts.state is not CaseState.FRESH or case.no_grade:
        return "◷", OLD
    if case.wrong:
        return MARKS["FAIL"], BAD
    return (MARKS["PASS"], GOOD) if case.right else (MARKS["no gate"], NEUTRAL)


def _score_row(name: str, item: GatedMetric, name_width: int, facts: Text, width: int) -> Text:
    row = Text.assemble((MARKS[item.result], style(TONES[item.result].front, bold=True)), " ")
    row.append(fill(cut_start(name, name_width), name_width)).append("  ").append(facts)
    row.truncate(width, overflow="ellipsis")
    return row


def _score_facts(item: GatedMetric, bar: int, base: str = "") -> Text:
    """Return the score, its bar, what it needs, and the change from the base if there is one."""
    failed = item.result == "FAIL"
    score = format_units(item.metric.score_e4)
    row = Text.assemble((score, style(BAD.front if failed else None, bold=True)), "  ")
    row.append(bar_text(item, bar))
    delta = f"  {delta_text(item.delta_e4)}{base}" if item.delta_e4 else ""
    if item.not_compared not in (None, NotCompared.NO_BASE_REF):  # a notice says "no base ref"
        delta = f"  {item.not_compared}"
    needs = f"  {needs_text(item):<12}{delta}"
    gate = item.metric.gate
    two_sides = gate is not None and gate.max_e4 is not None and item.needs_e4 is not None
    if two_sides or item.max_drop_skipped:
        needs = f"  {limits_text(item)}"  # the short text has only one limit
    return row.append(needs.rstrip(), style(BAD.front) if failed else SOFT)


def _note_row(word: str, tone: Tone, text: str, width: int) -> Text:
    front = SOFT if tone is NEUTRAL else style(tone.front)
    return Text.assemble((f"{word:<{_NAME}}", front), (cut(text, max(width - _NAME, 1)), SOFT))


def _short(text: str) -> str:
    """Return the start of a reply in one row. An empty reply is visible."""
    return safe(" ".join(text[:MAX_CHARS].split())) or '""'


def _body(text: str, width: int) -> list[Text]:
    """Return a text with its own line breaks. A text that is too long says that it is cut."""
    rows: list[Text] = []
    for line in text[:MAX_CHARS].split("\n"):
        for piece in _pieces(safe(line), _PIECE_ROWS * width):
            rows += [Text(part) for part in wrap(piece, width)]
            if len(rows) > MAX_LINES:
                break
        if len(rows) > MAX_LINES:
            break
    if len(text) > MAX_CHARS or len(rows) > MAX_LINES:
        note = f"The text is cut. It has {count(len(text), 'character')}."
        rows = [*rows[:MAX_LINES], *(Text(x, style(OLD.front)) for x in wrap(note, width))]
    return rows


def _pieces(line: str, size: int) -> Iterator[str]:
    """Divide a long line, at a space if there is one: ``wrap`` is slow for a very long word."""
    while len(line) > size:
        end = line.rfind(" ", 1, size)
        yield line[: size if end < 0 else end]
        line = line[size if end < 0 else end + 1 :]
    yield line


def _named(name: str, rows: Sequence[Text], tone: Tone = NEUTRAL) -> list[Text]:
    """Return the rows with a name before the first one. Each row starts in the same column."""
    front = SOFT if tone is NEUTRAL else style(tone.front)
    return [
        Text.assemble((f"{'' if i else name:<{_NAME}}", front), row) for i, row in enumerate(rows)
    ]


def _pair(
    name: str, text: str, width: int, tone: Tone = NEUTRAL, *, soft: bool = False
) -> list[Text]:
    """Return a name and a text. An empty text is visible as two quotes."""
    rows = _body(text or '""', width - _NAME)
    for row in rows:
        if soft or tone is not NEUTRAL:
            row.stylize(SOFT if soft else style(tone.front))
    return _named(name, rows)
