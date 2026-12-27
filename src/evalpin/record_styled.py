"""``record`` with color: a live line and a short result for a terminal, labels for GitHub Actions.

Both forms have the facts of ``record_text``, and the same last line.
"""

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, TextIO

from rich.text import Text

from evalpin import paint
from evalpin.check_text import count
from evalpin.errors import INTERRUPTED_EXIT_CODE, EvalpinError, ExitCode, error_lines
from evalpin.ledger import usd
from evalpin.paint import BAD, BOLD, GOOD, NEUTRAL, OLD, SOFT, Tone, style
from evalpin.record_events import (
    CallDone,
    CallFailed,
    CallRetried,
    CallStarted,
    GradesPlanned,
    Planned,
    Pruned,
    RecordEvent,
    Warned,
    again_text,
)
from evalpin.record_text import (
    RecordOutput,
    SuiteCalls,
    plan_facts,
    retry_text,
    title_text,
    tokens_text,
    written_text,
)
from evalpin.scoring import format_units
from evalpin.styled import (
    COLUMN,
    MARGIN,
    cut_start,
    first_rows,
    join,
    log_label,
    next_rows,
    pick_look,
    safe,
    tagged,
    wrap,
)

type Write = Callable[[str], None]

ERASE: Final = "\x1b[0J"  # from the cursor to the end of the screen
_LIVE_HEIGHT: Final = 2  # the live line, and the empty row above it
_BAR: Final = 20
_NAME: Final = 24  # the live line has a bar only if a name of this length fits too


def pick_output(
    stdout: TextIO | None, stderr: TextIO | None, environ: Mapping[str, str], write: Write
) -> RecordOutput:
    """Return the output for this stream. A closed stream is ``None``."""
    look = pick_look(stdout, environ)
    if stdout is not None and isinstance(look, int):
        error_width = look if stderr is not None and stderr.isatty() else None
        return TerminalOutput(write, look, error_width, live=_has_room(stdout))
    return LogOutput(write) if look == "log" else RecordOutput(write)


def _has_room(stream: TextIO) -> bool:
    try:
        return os.get_terminal_size(stream.fileno()).lines > _LIVE_HEIGHT + 2
    except (OSError, ValueError):
        return False


# ---------------------------------------------------------------- words


@dataclass(frozen=True, slots=True)
class _State:
    word: str
    symbol: str
    tone: Tone


_DONE: Final = _State("DONE", "✓", GOOD)
_STOPPED: Final = _State("STOP", "◷", OLD)  # a new run continues the work
_FAILED: Final = _State("STOP", "✕", BAD)


def _state_of(code: int) -> _State:
    if code == ExitCode.OK:
        return _DONE
    return _STOPPED if code in (ExitCode.BUDGET_EXCEEDED, INTERRUPTED_EXIT_CODE) else _FAILED


def _sentence(text: str) -> str:
    """Return the text of an error as a sentence. A name at its start keeps its letters."""
    start = text[:1].upper() if text.startswith("the ") else text[:1]
    return f"{start}{text[1:].rstrip('.')}."


def _headline(output: RecordOutput, code: int, error: EvalpinError | None) -> tuple[str, str]:
    """Return what the run did, and why it stopped or what it cost."""
    total = output.progress.total
    plan = output.progress.plan
    verb = "is" if total.planned == 1 else "are"
    if total.planned == 0:
        title = "Each recording is fresh. No call was necessary."
    elif not total.calls:
        title = "The run made no call."
    else:
        title = f"{written_text(total)} {verb} written."
    if error is not None:
        return title, _sentence(safe(error.what))
    if code == INTERRUPTED_EXIT_CODE:
        plan = output.progress.plan
        again = again_text(plan is not None and plan.replace_all)
        return title, f"You stopped the run. {again}"
    if code != ExitCode.OK:
        return title, "An error in evalpin stopped the run."
    if plan is not None and plan.dry_run:
        return title, "This was a dry run. It wrote no file."
    if total.planned == 0:
        return title, ""
    return title, f"The cost is {_money(output)}."


def _money(output: RecordOutput) -> str:
    """Return ``$0.01``, or ``$0.01 of $0.05`` with a spend cap."""
    plan = output.progress.plan
    cap = None if plan is None else plan.cap_usd
    spent = usd(output.progress.spent_usd)
    return spent if cap is None else f"{spent} of {usd(cap)}"


def _suite_mark(calls: SuiteCalls, stop: _State) -> tuple[str, Tone]:
    """Return a mark for the suite. A suite with no call has a point."""
    if calls.written == calls.planned:
        return _DONE.symbol, GOOD
    return (stop.symbol, stop.tone) if calls.calls else ("·", NEUTRAL)


def _failed_text(event: CallFailed, case_usd: Decimal) -> str:
    """Return the cost of all attempts of the case, not only of the last one."""
    name = f"{event.suite}/{event.case_id}"
    if not case_usd:
        return f"{name} has no recording. The provider bills nothing for this case."
    return f"{name} has no recording. The total has {usd(case_usd)} for this case."


# ---------------------------------------------------------------- terminal


def _bar(done: int, planned: int) -> Text:
    """Return a thin bar. It is full only when all is done, and it shows each start."""
    cells = done * _BAR // planned if planned else _BAR
    cells = max(cells, 1) if done else 0
    return Text.assemble(("━" * cells, style(GOOD.front)), ("─" * (_BAR - cells), SOFT))


class TerminalOutput(RecordOutput):
    """The plan, a live line during the calls, and then the result."""

    def __init__(
        self,
        write: Write,
        width: int,
        error_width: int | None,
        *,
        live: bool,
    ) -> None:
        super().__init__(write)
        self._width = width
        self._error_width = error_width
        self._live = live
        self._warnings: list[str] = []
        self._drawn = False

    def lines(self, event: RecordEvent) -> list[str]:
        """Return the plan, or draw the live line again."""
        match event:
            case Planned() if event.cases:
                title = Text(f"evalpin record  {title_text(event)}", BOLD)
                room = self._width - MARGIN
                facts = [line for fact in plan_facts(event) for line in wrap(safe(fact), room)]
                rows = [title, *(Text(" " * MARGIN + line, SOFT) for line in facts)]
                return list(paint.to_ansi(rows))
            case CallStarted() | CallRetried():
                self._draw(event)
            case Warned():
                self._warnings.append(event.text)
            case _:
                pass
        return []

    def _draw(self, event: CallStarted | CallRetried) -> None:
        """Draw the live line again, one time for each attempt and for each wait.

        The cursor stays on the empty row above the line. So a text of another program, or
        ``interrupted``, does not move the line, and the next text goes over it.
        """
        if not self._live:
            return
        total = self.progress.total
        row = Text(f"{' ' * MARGIN}call {total.written + 1} of {total.planned}")
        money = f"  spent {_money(self)}"
        if isinstance(event, CallRetried):
            money += f"  {retry_text(event)}"
        room = self._width - row.cell_len - len(money) - 2
        if room - _BAR - 2 >= min(self.progress.name_width, _NAME):
            row.append("  ").append(_bar(total.written, total.planned))
            room -= _BAR + 2
        name = safe(f"{event.suite}/{event.case_id}")
        row.append(money, SOFT).append(f"  {cut_start(name, max(room, 1))}")
        row.truncate(self._width)  # a second row would stay on the screen
        rows = paint.to_ansi([row])
        self._drawn = True
        # The line end moves the cursor down one row. It also sends the text at once: the output
        # keeps an incomplete line that ends like the first part of a key.
        self._write("\n".join([ERASE, *rows]) + f"\x1b[{len(rows) + 1}A")

    def last_lines(self, code: int, error: EvalpinError | None) -> list[str]:
        """Return the result, the suites, the scores, and the next step."""
        state = _state_of(code)
        title, text = _headline(self, code, error)
        if error is not None and self._error_width is not None:
            text = ""  # the error comes next on the same screen
        step = self.progress.next_step(code)
        parts = [
            first_rows(self._width, state.symbol, state.word, state.tone, title, text),
            self._suite_rows(state),
            self._score_rows(),
            self._pruned_rows(),
            [row for text in self._warnings for row in self._warning_rows(text)],
            [] if step is None else next_rows(step, self._width),
        ]
        has_plan = self.progress.plan is not None and self.progress.plan.cases
        space = [Text()] if has_plan else []
        first, *others = paint.to_ansi([*space, *join(parts), Text()])
        return [f"{ERASE if self._drawn else ''}{first}", *others]

    def _suite_rows(self, state: _State) -> list[Text]:
        """Return the numbers of each suite in columns. A dry run has none."""
        plan = self.progress.plan
        suites = {} if plan is not None and plan.dry_run else self.progress.suites
        table = {name: (written_text(x), x.tokens, usd(x.cost_usd)) for name, x in suites.items()}
        sizes = [max((len(row[i]) for row in table.values()), default=0) for i in range(3)]
        first = MARGIN + 2
        longest = self._width - first - sum(sizes) - 6
        name_width = max((len(name) for name in table if len(name) <= longest), default=0)
        rows: list[Text] = []
        for name, calls in suites.items():
            mark, tone = _suite_mark(calls, state)
            row = Text.assemble(" " * MARGIN, (mark, style(tone.front, bold=True)), " ")
            # A long name gets a row of its own, so the numbers are never cut.
            if len(name) > longest:
                rows.append(row.append(cut_start(name, self._width - first)))
                row = Text(" " * (first + name_width))
            else:
                row.append(f"{name:<{name_width}}")
            written, tokens, cost = table[name]
            row.append(f"  {written:<{sizes[0]}}")
            row.append(f"  {tokens:<{sizes[1]}}  {cost:>{sizes[2]}}", SOFT)
            rows.append(row)
        if (failed := self.progress.failed) is not None:
            room = self._width - first
            text = safe(_failed_text(failed, self.progress.case_usd))
            rows += [Text(" " * first + x, SOFT) for x in wrap(text, room)]
        return rows

    def _score_rows(self) -> list[Text]:
        scored = self.progress.scored
        metrics = () if scored is None else scored.metrics
        room = self._width - COLUMN - 8
        names = [cut_start(f"{metric.suite}/{metric.grader_id}", room) for metric in metrics]
        width = max(map(len, names), default=0)
        lines = [
            Text.assemble(f"{name:<{width}}  ", (format_units(metric.score_e4), BOLD))
            for name, metric in zip(names, metrics, strict=True)
        ]
        return tagged("scores" if len(lines) > 1 else "score", NEUTRAL, lines)

    def _pruned_rows(self) -> list[Text]:
        """Return each deleted file: git shows them, but a user must see them at once."""
        pruned = self.progress.pruned
        names = () if pruned is None else pruned.names
        lines = [Text(x) for name in names for x in wrap(safe(name), self._width - COLUMN)]
        return tagged("deleted" if pruned and pruned.deleted else "orphan", NEUTRAL, lines)

    def _warning_rows(self, text: str) -> list[Text]:
        lines = wrap(safe(text), self._width - COLUMN)
        return tagged("warning", OLD, [Text(line) for line in lines])

    def error_lines(self, error: EvalpinError) -> Sequence[str]:
        """Return the error with a label, if stderr is a terminal too. If not, it is one line."""
        if self._error_width is None:
            return error_lines(error)
        width = self._error_width
        lines: list[Text] = []
        for text, front in ((error.what, BOLD), (error.why, SOFT)):
            if text:
                lines += [Text(x, front) for x in wrap(_sentence(safe(text)), width - COLUMN)]
        parts = [tagged("error", BAD, lines)]
        parts += [next_rows(safe(error.fix), width)] if error.fix else []
        return paint.to_ansi([*join(parts), Text()])


# ---------------------------------------------------------------- the log of GitHub Actions


class LogOutput(RecordOutput):
    """The lines of the plain text, with labels. People search a log, so no name is cut."""

    def lines(self, event: RecordEvent) -> list[str]:
        """Return the lines for one event."""
        bold = style(None, bold=True)
        match event:
            case Planned():
                first, *facts = super().lines(event)
                return [*paint.to_ansi([Text(first, bold)]), *(safe(fact) for fact in facts)]
            case GradesPlanned():
                return super().lines(event)
            case CallDone():
                name = safe(self._name(event.suite, event.case_id))
                texts = f"  {tokens_text(event.usage)}  {usd(event.cost_usd)}"
                row = Text.assemble(log_label("✓", GOOD.log), (f" {name}", bold), texts)
            case CallRetried():
                name = safe(self._name(event.suite, event.case_id))
                texts = f"  {retry_text(event)}  {usd(event.cost_usd)}"
                row = Text.assemble(log_label("RETRY", OLD.log), (f" {name}", bold), texts)
            case CallFailed():
                name = safe(self._name(event.suite, event.case_id))
                texts = f"  no recording  {usd(event.cost_usd)}"
                label = log_label("SKIP", OLD.log) if event.goes_on else log_label("✕", BAD.log)
                row = Text.assemble(label, (f" {name}", bold), texts)
            case Pruned():
                word = "DELETE" if event.deleted else "ORPHAN"
                label = log_label(word, NEUTRAL.log)
                rows = [Text.assemble(label, f" {safe(name)}") for name in event.names]
                return list(paint.to_ansi(rows))
            case Warned():
                row = Text.assemble(log_label("warning:", OLD.log), f" {safe(event.text)}")
            case _:
                return []
        return list(paint.to_ansi([row]))

    def last_lines(self, code: int, error: EvalpinError | None) -> list[str]:
        """Return the headline, the totals, the scores, and the next step."""
        state, bold = _state_of(code), style(None, bold=True)
        title, text = _headline(self, code, error)
        total = self.progress.total
        tag = log_label(f"{state.symbol} {state.word}", state.tone.log)
        rows = [Text.assemble(tag, "  ", (title, bold))]
        rows += [Text(f"  {text}")] if text else []
        if total.calls:
            rows.insert(0, Text())
            rows.append(Text(f"  {count(total.calls, 'call')}, {total.tokens}"))
        rows.append(Text())
        if self.progress.scored is not None:
            metrics = self.progress.scored.metrics
            width = max(len(f"{metric.suite}/{metric.grader_id}") for metric in metrics)
            for metric in metrics:
                name = f" {f'{metric.suite}/{metric.grader_id}':<{width}}  "
                score = format_units(metric.score_e4)
                rows.append(Text.assemble(log_label("SCORE", NEUTRAL.log), (name + score, bold)))
            rows.append(Text())
        if (step := self.progress.next_step(code)) is not None:
            rows += [Text.assemble(log_label("NEXT", paint.LOG_ACCENT), f" {step}"), Text()]
        return list(paint.to_ansi(rows))
