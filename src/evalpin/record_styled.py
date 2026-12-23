"""``record`` with color: a live panel and a picture for a terminal, labels for GitHub Actions.

Both forms have the facts of ``record_text``, and the same last line.
"""

import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, TextIO

from rich.text import Text

from evalpin import paint
from evalpin.check_text import count
from evalpin.errors import INTERRUPTED_EXIT_CODE, EvalpinError, ExitCode, error_lines
from evalpin.ledger import usd
from evalpin.paint import BAD, GOOD, OLD, SOFT, TEXT, Tone, style
from evalpin.record_events import (
    CallDone,
    CallFailed,
    CallStarted,
    Planned,
    RecordEvent,
    Warned,
)
from evalpin.record_text import (
    RecordOutput,
    SuiteCalls,
    plan_facts,
    title_text,
    tokens_text,
    written_text,
)
from evalpin.scoring import format_units
from evalpin.styled import (
    MARGIN,
    NEUTRAL,
    cut_start,
    label,
    log_label,
    next_rows,
    panel,
    pick_look,
    picture,
    safe,
    wrap,
)

type Write = Callable[[str], None]

_FRAME_SECONDS: Final = 1 / 12
_LIVE_HEIGHT: Final = 6  # the panel, and the empty row above it


def pick_output(
    stdout: TextIO, stderr: TextIO, environ: Mapping[str, str], write: Write, write_part: Write
) -> RecordOutput:
    """Return the output for this stream. ``write_part`` writes with no line end."""
    look = pick_look(stdout, environ)
    if isinstance(look, int):
        error_width = look if stderr.isatty() else None
        return TerminalOutput(write, write_part, look, error_width, live=_has_room(stdout))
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
    mark: str
    tone: Tone


_DONE: Final = _State("DONE", "✓", "check", GOOD)
_STOPPED: Final = _State("STOP", "◷", "clock", OLD)  # a new run continues the work
_FAILED: Final = _State("STOP", "✕", "cross", BAD)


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
    verb = "is" if total.planned == 1 else "are"
    if total.planned == 0:
        title = "Each recording is fresh. No call was necessary."
    elif not total.written and not total.failed:
        title = "The run made no call."
    else:
        title = f"{written_text(total)} {verb} written."
    if error is not None:
        return title, _sentence(safe(error.what))
    if code == INTERRUPTED_EXIT_CODE:
        return title, "You stopped the run. Record again to continue."
    if code != ExitCode.OK:
        return title, "An error in evalpin stopped the run."
    if total.planned == 0:
        return title, ""
    return title, f"The cost is {_money(output)}."


def _money(output: RecordOutput) -> str:
    """Return ``$0.01``, or ``$0.01 of $0.05`` with a spend cap."""
    plan = output.progress.plan
    cap = None if plan is None else plan.cap_usd
    spent = usd(output.progress.spent_usd)
    return spent if cap is None else f"{spent} of {usd(cap)}"


def _suite_state(calls: SuiteCalls, stop: Tone) -> tuple[str, Tone]:
    if calls.written == calls.planned:
        return "DONE", GOOD
    return ("STOP", stop) if calls.written or calls.failed else ("NOT RUN", NEUTRAL)


def _failed_text(event: CallFailed) -> str:
    name = f"{event.suite}/{event.case_id}"
    if not event.cost_usd:
        return f"{name} has no recording. The provider bills nothing for this call."
    return f"{name} has no recording. The total has {usd(event.cost_usd)} for this call."


# ---------------------------------------------------------------- terminal


def _bar(done: int, planned: int, width: int, color: str) -> Text:
    """Return a bar. It is full only when all is done, and it shows each start."""
    cells = done * width // planned if planned else width
    cells = max(cells, 1) if done else 0
    return Text.assemble(("▀" * cells, style(color)), ("▀" * (width - cells), style(paint.LINE)))


class TerminalOutput(RecordOutput):
    """A panel with the plan, a live panel during the calls, and then the picture."""

    def __init__(
        self,
        write: Write,
        write_part: Write,
        width: int,
        error_width: int | None,
        *,
        live: bool,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(write)
        self._write_part = write_part
        self._width = width
        self._room = width - 2 * MARGIN
        self._error_width = error_width
        self._live = live
        self._clock = clock
        self._next_frame = 0.0
        self._warnings: list[str] = []
        self._drawn = False

    def lines(self, event: RecordEvent) -> list[str]:
        """Return the plan, or draw the live panel again."""
        match event:
            case Planned() if event.cases:
                title = Text(f"evalpin record  {title_text(event)}", style(TEXT, bold=True))
                facts = [
                    line for fact in plan_facts(event) for line in wrap(safe(fact), self._room)
                ]
                rows = [title, *(Text(line, style(SOFT)) for line in facts)]
                return [*paint.to_ansi(panel(rows, self._width)), ""]
            case CallStarted():
                self._draw(event)
            case Warned():
                self._warnings.append(event.text)
            case _:
                pass
        return []

    def _draw(self, event: CallStarted) -> None:
        """Draw the live panel, at most 12 times in one second.

        The cursor stays on the empty row above the panel. So a text of another program, or
        ``interrupted``, does not move the panel, and the next text goes over it.
        """
        now = self._clock()
        if not self._live or now < self._next_frame:
            return
        self._next_frame = now + _FRAME_SECONDS
        total = self.progress.total
        tag = f"CALL {total.written + 1} OF {total.planned}"
        first = Text.assemble(label(tag, NEUTRAL), "  ")
        name = cut_start(safe(f"{event.suite}/{event.case_id}"), self._room - first.cell_len)
        first.append(name, style(TEXT, bold=True))
        money = Text(f"spent {_money(self)}", style(SOFT))
        bar = _bar(total.written, total.planned, self._room, paint.ACCENT)
        rows = paint.to_ansi(panel([first, bar, money], self._width))
        self._drawn = True
        self._write_part("\x1b[0J\n" + "\n".join(rows) + f"\x1b[{len(rows)}A\x1b[G")

    def last_lines(self, code: int, error: EvalpinError | None) -> list[str]:
        """Return the picture, the suites, the scores, and the next step."""
        if self._drawn:
            self._write_part("\x1b[0J")
        state = _state_of(code)
        title, text = _headline(self, code, error)
        parts = [picture(self._width, state.tone, state.mark, state.word, title, text)]
        blocks = [self._suite_rows(state.tone), self._score_rows(), self._warning_rows()]
        parts += [panel(block, self._width) for block in blocks if block]
        if (step := self.progress.next_step) is not None:
            parts.append(next_rows(step, self._width))
        return list(paint.to_ansi([row for part in parts for row in (*part, Text())]))

    def _suite_rows(self, stop: Tone) -> list[Text]:
        """Return the numbers and a bar for each suite."""
        rows: list[Text] = []
        states = {name: _suite_state(calls, stop) for name, calls in self.progress.suites.items()}
        first = max((len(word) for word, _ in states.values()), default=0) + 4
        space = self._room - first
        for name, calls in self.progress.suites.items():
            word, tone = states[name]
            rows += [Text()] if rows else []
            cost = usd(calls.cost_usd)
            numbers = f"  {written_text(calls)}  {calls.tokens}"
            row = Text.assemble(label(word, tone))
            row.append(" " * (first - row.cell_len))
            # A long name gets a row of its own, so the numbers are never cut.
            if len(name) > space - len(numbers) - len(cost) - 2:
                row.append(cut_start(name, space), style(TEXT, bold=True))
                rows.append(row)
                row, numbers = Text(" " * first), numbers.lstrip()
            else:
                row.append(name, style(TEXT, bold=True))
            row.append(numbers, style(TEXT))
            row.append(f"{cost:>{self._room - row.cell_len}}", style(TEXT, bold=True))
            fill = SOFT if tone is NEUTRAL else tone.fill
            rows += [row, Text(" " * first) + _bar(calls.written, calls.planned, space, fill)]
        if (failed := self.progress.failed) is not None:
            rows.append(Text())
            rows += [Text(x, style(SOFT)) for x in wrap(safe(_failed_text(failed)), self._room)]
        return rows

    def _score_rows(self) -> list[Text]:
        rows: list[Text] = []
        scored = self.progress.scored
        for metric in () if scored is None else scored.metrics:
            score = format_units(metric.score_e4)
            tag = label("SCORE", NEUTRAL)
            space = self._room - len(tag[0]) - len(score) - 4
            name = cut_start(f"{metric.suite}/{metric.grader_id}", space)
            row = Text.assemble(tag, "  ", (name, style(TEXT, bold=True)))
            row.append(f"{score:>{self._room - row.cell_len}}", style(TEXT, bold=True))
            rows.append(row)
        return rows

    def _warning_rows(self) -> list[Text]:
        rows: list[Text] = []
        for text in self._warnings:
            for i, line in enumerate(wrap(safe(text), self._room - 11)):
                tag = (" " * 11, style(None)) if i else label("warning", OLD)
                rows.append(Text.assemble(tag, " " * (11 - len(tag[0])), line))
        return rows

    def error_lines(self, error: EvalpinError) -> Sequence[str]:
        """Return the error with a label, if stderr is a terminal too. If not, it is one line."""
        if self._error_width is None:
            return error_lines(error)
        width = self._error_width
        indent = 9
        rows: list[Text] = []
        texts = ((error.what, TEXT, True), (error.why, SOFT, False))
        for text, color, bold in texts:
            if text:
                for line in wrap(_sentence(safe(text)), self._room - indent):
                    tag = (" " * indent, style(None)) if rows else label("error", BAD)
                    space = " " * (indent - len(tag[0]))
                    rows.append(Text.assemble(tag, space, (line, style(color, bold=bold))))
        rows = [*panel(rows, width), Text()]
        if error.fix:
            rows += [*next_rows(safe(error.fix), width), Text()]
        return paint.to_ansi(rows)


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
            case CallDone():
                name = safe(self._name(event.suite, event.case_id))
                texts = f"  {tokens_text(event.usage)}  {usd(event.cost_usd)}"
                row = Text.assemble(log_label("✓", GOOD.log), (f" {name}", bold), texts)
            case CallFailed():
                name = safe(self._name(event.suite, event.case_id))
                texts = f"  no recording  {usd(event.cost_usd)}"
                row = Text.assemble(log_label("✕", BAD.log), (f" {name}", bold), texts)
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
        if total.written or total.failed:
            rows.insert(0, Text())
            rows.append(Text(f"  {count(total.written + total.failed, 'call')}, {total.tokens}"))
        rows.append(Text())
        if self.progress.scored is not None:
            metrics = self.progress.scored.metrics
            width = max(len(f"{metric.suite}/{metric.grader_id}") for metric in metrics)
            for metric in metrics:
                name = f" {f'{metric.suite}/{metric.grader_id}':<{width}}  "
                score = format_units(metric.score_e4)
                rows.append(Text.assemble(log_label("SCORE", NEUTRAL.log), (name + score, bold)))
            rows.append(Text())
        if (step := self.progress.next_step) is not None:
            rows += [Text.assemble(log_label("NEXT", paint.LOG_ACCENT), f" {step}"), Text()]
        return list(paint.to_ansi(rows))
