"""The layout of the output of ``record``. ``record_text`` has the words and the totals.

In a terminal, one live line shows the current call. In each other place, each call has a line, so
a log shows that a long run works.
"""

from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from typing import Final, Self, TextIO

from rich.text import Text

from evalpin.errors import INTERRUPTED_EXIT_CODE, EvalpinError, ExitCode, error_lines
from evalpin.ledger import usd
from evalpin.record_events import (
    CallDone,
    CallFailed,
    CallRetried,
    CallStarted,
    GradesPlanned,
    Planned,
    RecordEvent,
    Warned,
    again_text,
)
from evalpin.record_text import (
    Progress,
    SuiteCalls,
    plan_facts,
    result_text,
    retry_text,
    title_text,
    tokens_text,
)
from evalpin.scoring import format_units
from evalpin.styled import (
    BOLD,
    COLUMN,
    MARGIN,
    PLAIN,
    SOFT,
    Look,
    State,
    Tone,
    cut_start,
    first_rows,
    join,
    next_rows,
    pick_look,
    safe,
    tagged,
    terminal_size,
    wrapped,
)
from evalpin.text import count

type Write = Callable[[str], None]

ERASE: Final = "\x1b[0J"  # from the cursor to the end of the screen
_LIVE_HEIGHT: Final = 2  # the live line, with an empty row above it
_BAR: Final = 20
_NAME: Final = 24  # the live line has a bar only if a name of this length fits too
_DONE: Final = State("DONE", "✓", Tone.GOOD)
_STOPPED: Final = State("STOP", "◷", Tone.OLD)  # a new run continues the work
_FAILED: Final = State("STOP", "✕", Tone.BAD)


# ---------------------------------------------------------------- words


def _state_of(code: int) -> State:
    if code == ExitCode.OK:
        return _DONE
    return _STOPPED if code in (ExitCode.BUDGET_EXCEEDED, INTERRUPTED_EXIT_CODE) else _FAILED


def _sentence(text: str) -> str:
    """Return the text of an error as a sentence. A name at its start keeps its letters."""
    text = safe(text)
    start = text[:1].upper() if text.startswith("the ") else text[:1]
    return f"{start}{text[1:].rstrip('.')}."


def _headline(progress: Progress, code: int, error: EvalpinError | None) -> tuple[str, str]:
    """Return what the run did, and why it stopped or what it cost."""
    total, plan = progress.total, progress.plan
    title = f"{total.text} {'is' if total.planned == 1 else 'are'} written."
    if total.planned == 0:
        title = "Each recording is fresh. No call was necessary."
    elif not total.calls:
        title = "The run made no call."
    if error is not None:
        return title, _sentence(error.what)
    if code == INTERRUPTED_EXIT_CODE:
        again = again_text(replace_all=plan is not None and plan.replace_all)
        return title, f"You stopped the run. {again}"
    if code != ExitCode.OK:
        return title, "An error in evalpin stopped the run."
    if plan is not None and plan.dry_run:
        return title, "This was a dry run. It wrote no file."
    return title, f"The cost is {_money(progress)}." if total.planned else ""


def _money(progress: Progress) -> str:
    """Return ``$0.01``, or ``$0.01 of $0.05`` with a spend cap."""
    plan, spent = progress.plan, usd(progress.spent_usd)
    return spent if plan is None or plan.cap_usd is None else f"{spent} of {usd(plan.cap_usd)}"


def _failed_text(event: CallFailed, case_usd: Decimal) -> str:
    """Return the cost of all attempts of the case, not only of the last one."""
    name = f"{event.suite}/{event.case_id}"
    if not case_usd:
        return f"{name} has no recording. The provider bills nothing for this case."
    return f"{name} has no recording. The total has {usd(case_usd)} for this case."


def _call_line(event: RecordEvent) -> tuple[str, Tone, str] | None:
    """Return the mark, its color, and the text for a call that ended."""
    match event:
        case CallDone():
            return "✓", Tone.GOOD, tokens_text(event.usage)
        case CallRetried():
            return "◷", Tone.OLD, retry_text(event)
        case CallFailed():
            return ("!", Tone.OLD, "skipped") if event.goes_on else ("✕", Tone.BAD, "no recording")
        case _:
            return None


# ---------------------------------------------------------------- layout


class RecordOutput:
    """The plan, the calls, and then the result.

    ``finish`` writes what comes after the calls. The caller then writes the error to stderr, and
    ``result`` last. ``live``: one line shows the current call. ``same_screen``: stderr is the same
    terminal, so the error gets the same layout.
    """

    def __init__(
        self, write: Write, look: Look = PLAIN, *, live: bool = False, same_screen: bool = False
    ) -> None:
        self.progress = Progress()
        self._write = write
        self._look = look
        self._live = live
        self._same_screen = same_screen
        self._warnings: list[str] = []
        self._drawn = False

    @classmethod
    def of_streams(
        cls,
        stdout: TextIO | None,
        stderr: TextIO | None,
        environ: Mapping[str, str],
        write: Write,
    ) -> Self:
        """Return the output for these streams. A closed stream is ``None``."""
        look = pick_look(stdout, environ)
        size = None if stdout is None or look.full else terminal_size(stdout)
        return cls(
            write,
            look,
            live=look.color and size is not None and size.lines > _LIVE_HEIGHT + 2,
            same_screen=size is not None and stderr is not None and stderr.isatty(),
        )

    @property
    def started(self) -> bool:
        """Tell if the run has a plan. An error before that prints only its own line."""
        return self.progress.plan is not None

    def show(self, event: RecordEvent) -> None:
        """Write what is new. ``run_record`` calls this for each event."""
        self.progress.add(event)
        match event:
            case Planned() if event.cases:
                facts = [
                    row
                    for fact in plan_facts(event)
                    for row in wrapped(fact, self._look.width, SOFT, MARGIN)
                ]
                self._print([Text(f"evalpin record  {title_text(event)}", BOLD), *facts])
            case CallStarted() | CallRetried() if self._live:
                self._draw(event)
            case Warned():
                self._warnings.append(event.text)
            case GradesPlanned() if not self._live:
                self._print([Text(f"{' ' * MARGIN}{self._grades_text(event)}", SOFT)])
            case CallDone() | CallRetried() | CallFailed() if not self._live:
                self._print_call(event)
            case _:
                pass

    def _print(self, rows: Sequence[Text]) -> None:
        for line in self._look.lines(rows):
            self._write(line)

    def _grades_text(self, event: GradesPlanned) -> str:
        plan, text = self.progress.plan, f"grades: {count(len(event.cases), 'call')}"
        if plan is None or plan.cap_usd is None:
            return text
        return f"{text}, highest possible cost {usd(event.worst_case_usd)} with no retry"

    def _print_call(self, event: CallDone | CallRetried | CallFailed) -> None:
        if (found := _call_line(event)) is None:
            return
        mark, tone, text = found
        text = f"  {text}  {usd(event.cost_usd)}"
        name = safe(f"{event.suite}/{event.case_id}").ljust(self.progress.name_width)
        name = cut_start(name, max(self._look.width - MARGIN - 2 - len(text), 1))
        row = Text.assemble(" " * MARGIN, (self._look.draw(mark), f"{BOLD} {tone}"), f" {name}")
        row.append(text, SOFT)
        self._print([*([Text()] if self.progress.total.calls == 1 else []), row])

    def _bar(self, done: int, planned: int) -> Text:
        """Return a thin bar. It is full only when all is done, and it shows each start."""
        cells = done * _BAR // planned if planned else _BAR
        cells = max(cells, 1) if done else 0
        return Text.assemble(("━" * cells, str(Tone.GOOD)), ("─" * (_BAR - cells), SOFT))

    def _draw(self, event: CallStarted | CallRetried) -> None:
        """Draw the live line again, one time for each attempt and for each wait.

        The cursor stays on the empty row above the line. So a text of another program, or
        ``interrupted``, does not move the line, and the next text goes over it.
        """
        total = self.progress.total
        row = Text(f"{' ' * MARGIN}call {total.written + 1} of {total.planned}")
        money = f"  spent {_money(self.progress)}"
        if isinstance(event, CallRetried):
            money += f"  {retry_text(event)}"
        room = self._look.width - row.cell_len - len(money) - 2
        if room - _BAR - 2 >= min(self.progress.name_width, _NAME):
            row.append("  ").append(self._bar(total.written, total.planned))
            room -= _BAR + 2
        name = cut_start(safe(f"{event.suite}/{event.case_id}"), max(room, 1))
        row.append(money, SOFT).append(f"  {name}")
        row.truncate(self._look.width)  # a second row would stay on the screen
        rows = self._look.lines([row])
        self._drawn = True
        # The line end moves the cursor down one row. It also sends the text at once: the output
        # keeps an incomplete line that ends like the first part of a key.
        self._write("\n".join([ERASE, *rows]) + f"\x1b[{len(rows) + 1}A")

    def finish(self, code: int, error: EvalpinError | None = None) -> None:
        """Write the result, the suites, the scores, and the next step."""
        state, room = _state_of(code), self._look.width - COLUMN
        title, text = _headline(self.progress, code, error)
        if error is not None and self._same_screen:
            text = ""  # the error comes next on the same screen
        metrics = () if self.progress.scored is None else self.progress.scored.metrics
        longest = max((len(metric.label) for metric in metrics), default=0)
        scores = [
            Text.assemble(
                f"{cut_start(x.label.ljust(longest), room - 8)}  ",
                (format_units(x.score_e4), BOLD),
            )
            for x in metrics
        ]
        pruned = self.progress.pruned
        # git shows the deleted files, but a user must see them at once.
        names = [] if pruned is None else [x for name in pruned.names for x in wrapped(name, room)]
        word = "deleted" if pruned and pruned.deleted else "orphan"
        parts = [
            first_rows(self._look, state, title, text),
            self._suite_rows(state),
            tagged("scores" if len(scores) > 1 else "score", Tone.NEUTRAL, scores),
            tagged(word, Tone.NEUTRAL, names),
            [row for x in self._warnings for row in tagged("warning", Tone.OLD, wrapped(x, room))],
            next_rows(self.progress.next_step(code), self._look.width),
        ]
        plan = self.progress.plan
        space = [Text()] if plan is not None and plan.cases else []
        first, *others = self._look.lines([*space, *join(parts), Text()])
        for line in (f"{ERASE if self._drawn else ''}{first}", *others):
            self._write(line)

    def result(self, code: int) -> None:
        """Write the last line. It has no color, because scripts look for it."""
        self._write(f"result: {result_text(self.progress, code)}")

    def _suite_rows(self, state: State) -> list[Text]:
        """Return the numbers of each suite in columns. A dry run has none."""
        plan = self.progress.plan
        suites = {} if plan is not None and plan.dry_run else self.progress.suites
        table = {name: (x.text, x.tokens, usd(x.cost_usd)) for name, x in suites.items()}
        sizes = [max((len(row[i]) for row in table.values()), default=0) for i in range(3)]
        first = MARGIN + 2
        longest = self._look.width - first - sum(sizes) - 6
        name_width = max((len(name) for name in table if len(name) <= longest), default=0)
        rows: list[Text] = []
        for name, (written, tokens, cost) in table.items():
            row = Text.assemble(" " * MARGIN, self._suite_mark(suites[name], state), " ")
            # A long name gets a row of its own, so the numbers are never cut.
            if len(name) > longest:
                rows.append(row.append(cut_start(name, self._look.width - first)))
                row = Text(" " * (first + name_width))
            else:
                row.append(f"{name:<{name_width}}")
            row.append(f"  {written:<{sizes[0]}}")
            row.append(f"  {tokens:<{sizes[1]}}  {cost:>{sizes[2]}}", SOFT)
            rows.append(row)
        if (failed := self.progress.failed) is not None:
            text = _failed_text(failed, self.progress.case_usd)
            rows += wrapped(text, self._look.width, SOFT, first)
        return rows

    def _suite_mark(self, calls: SuiteCalls, stop: State) -> Text:
        """Return a mark for the suite. A suite with no call has a point."""
        state = _DONE if calls.written == calls.planned else stop
        if state is stop and not calls.calls:
            return Text(self._look.draw("·"), BOLD)
        return Text(self._look.draw(state.symbol), f"{BOLD} {state.tone}")

    def error_lines(self, error: EvalpinError) -> Sequence[str]:
        """Return the error for stderr: with a label on the same screen, else as in each command."""
        if not self._same_screen:
            return error_lines(error)
        width = self._look.width
        lines = wrapped(_sentence(error.what), width - COLUMN, BOLD)
        lines += wrapped(_sentence(error.why), width - COLUMN, SOFT) if error.why else []
        parts = [tagged("error", Tone.BAD, lines), next_rows(error.fix or None, width)]
        return self._look.lines([*join(parts), Text()])
