"""The screen of ``evalpin ui``. This is the only module that imports Textual."""

from __future__ import annotations

import asyncio
import contextlib
import signal
import sys
import time
from typing import TYPE_CHECKING, ClassVar, Final, Protocol

from rich.style import Style
from rich.text import Text
from rich.traceback import Traceback
from textual.app import App
from textual.containers import Container
from textual.geometry import Size
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Static
from textual.worker import WorkerFailed

from evalpin.check_styled import MARKS
from evalpin.errors import EvalpinError, error_lines
from evalpin.paint import BAD, BOLD, GOOD, NEUTRAL, NEXT, OLD, SOFT, style
from evalpin.styled import cut_start, safe, wrap
from evalpin.ui.live import Confirm, RunState
from evalpin.ui.run_view import HIDDEN, rows_of_run, short_rows_of_run
from evalpin.ui.start import terminal_is_gone
from evalpin.ui.view import CaseRow, GroupRow, Row, Title, View

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import FrameType

    from rich.console import RenderableType
    from textual.app import ComposeResult
    from textual.binding import BindingType
    from textual.events import Click, Key, Paste, Resize

    from evalpin.check_result import CheckResult
    from evalpin.ui.live import Status

_MARGIN = 2
_PATIENCE = 2.0  # seconds for the app to close after a signal
_LEAST = (60, 16)  # the smallest window for the list and the details
_BESIDE = 90  # from this width, the details are at the right side of the list
_LOW = 20  # with fewer rows, the scores, the notes, and the details are shorter
_TALL = 30  # with fewer rows, there are fewer scores and notes
_LIST = 34
_GAP = 3  # an empty cell, the line, and an empty cell
_WIDEST = 100  # a longer row of a text is hard to read
_WHEEL = 3  # rows for one step of the mouse wheel
_ALL = 1_000_000
_LOOK_S = 0.02  # how often the app looks if the question is drawn
_TERMINAL_S = 0.5  # how often the app looks if its terminal is still there
_HINT = "Search in names, inputs, and replies. esc: back"
_LONGEST = 200  # characters of a search
_KEY: Final = style(NEXT.front, bold=True)

_KEYS: Final = (
    ("↑ ↓ j k", "Go to the next or the previous item. In a long page, scroll."),
    ("home end", "Go to the first or the last item."),
    ("space pgdn", "Scroll down in the details."),
    ("b pgup", "Scroll up in the details."),
    ("/", "Search in names, inputs, and replies. Then enter keeps the list."),
    ("a", "Show all cases, or only what needs a look."),
    ("n", "Show all scores, all notes, and the next step."),
    ("r", "Record what is stale or missing. The app shows the cost and asks first."),
    ("s esc", "Stop a run after the current call."),
    ("?", "Show this help."),
    ("esc", "Go back."),
    ("q", "Quit."),
)
_MARKS: Final = (
    (MARKS["PASS"], GOOD, "The reply is right, or the score is high enough."),
    (MARKS["FAIL"], BAD, "The reply is wrong, or the score fails."),
    ("◷", OLD, "The case needs a new recording."),
    (MARKS["NOT CHECKED"], OLD, "A limit of the score is not checked."),
    (MARKS["no gate"], NEUTRAL, "The score has no limit, or a judge gave a middle grade."),
    ("┃", NEUTRAL, "The score that is needed."),
    ("›", NEXT, "The selected item."),  # noqa: RUF001
)


class Pane(Widget):
    """Rows of text in a part of the window. It makes only the rows that a person can see."""

    def __init__(self, name: str) -> None:
        super().__init__(id=name)
        self.count = 0
        self.top = 0
        self.drawn = False  # the rows of now were on the screen
        self._row: Callable[[int], Text] = lambda _number: Text()
        self._keep: tuple[int, int] | None = None

    def show(
        self, count: int, row: Callable[[int], Text], keep: tuple[int, int] | None = None
    ) -> None:
        """Take new rows. The rows from ``keep[0]`` to ``keep[1]`` stay in the window."""
        self.count, self._row, self._keep = count, row, keep
        self.drawn = False
        self.refresh(layout=True)

    def scroll_rows(self, rows: int) -> None:
        self.top = self._inside(self.top + rows)
        self.refresh()

    def _inside(self, top: int) -> int:
        return max(min(top, self.count - self.size.height), 0)

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        del container, viewport, width
        return self.count

    def render(self) -> Text:
        self.drawn = True
        height = self.size.height
        if self._keep is not None:
            first, last = self._keep
            self.top = max(min(self.top, first), last - height + 1)
        self.top = self._inside(self.top)
        end = min(self.top + height, self.count)
        rows = [self._row(number) for number in range(self.top, end)]
        if self._keep is None and rows and end < self.count:
            rows[-1] = Text(f"↓ {self.count - end + 1} more rows", SOFT)
        return Text("\n").join(rows)


class ItemList(Pane):
    """The list of the cases."""

    app: ResultApp

    def on_click(self, event: Click) -> None:
        self.app.select(self.top + event.y)

    def on_mouse_scroll_down(self) -> None:
        self.app.action_move(1)

    def on_mouse_scroll_up(self) -> None:
        self.app.action_move(-1)


class Details(Pane):
    """All facts of one case, the notes, or the help."""

    def on_mouse_scroll_down(self) -> None:
        self.scroll_rows(_WHEEL)

    def on_mouse_scroll_up(self) -> None:
        self.scroll_rows(-_WHEEL)


class OpenRun(Protocol):
    """What the app needs of a run. ``live.LiveRun`` is the real one."""

    @property
    def status(self) -> Status: ...
    def start(self) -> None: ...
    def answer(self, *, yes: bool) -> None: ...
    def stop(self) -> None: ...
    def close(self) -> None: ...


class Runs(Protocol):
    """What the app needs of the project. ``start.Runs`` is the real one."""

    def check(self) -> CheckResult: ...
    def new(self, changed: Callable[[], None]) -> OpenRun: ...


class RunChanged(Message):
    """The run has news. The thread of the run sends this."""


class ResultApp(App[None]):
    """The result of ``check``. Each text is a ``Text``, because Textual reads a ``str`` as markup."""

    ENABLE_COMMAND_PALETTE = False  # it can write a picture of the screen to a file
    ALLOW_SELECT = False  # Textual would show the selected text with a background
    BINDINGS: ClassVar[list[BindingType]] = [
        ("down,j", "move(1)", "Next"),
        ("up,k", "move(-1)", "Previous"),
        ("home", "edge(0)", "First"),
        ("end", "edge(-1)", "Last"),
        ("space,pagedown", "scroll_text(1)", "Scroll down"),
        ("b,pageup", "scroll_text(-1)", "Scroll up"),
        ("slash", "search", "Search"),
        ("a", "every", "All cases"),
        ("n", "page('notes')", "Notes"),
        ("r", "record", "Record"),
        ("question_mark", "page('help')", "Help"),
        ("escape", "back", "Back"),
        ("q", "quit", "Quit"),
    ]
    CSS = f"""
    Screen, Container, Static, Pane {{ background: ansi_default; color: ansi_default; }}
    Screen {{ padding: 1 {_MARGIN} 0 {_MARGIN}; overflow: hidden; }}
    Static, Pane {{ width: 100%; text-wrap: nowrap; }}
    #scores, #notes {{ height: auto; margin: 1 0 0 {_MARGIN}; }}
    #body {{ width: 100%; height: 1fr; margin: 1 0 0 0; layout: vertical; }}
    #list {{ height: auto; max-height: 40%; margin: 0 0 1 0; }}
    #text {{ height: 1fr; }}
    #keys {{ height: 1; margin: 1 0 0 0; }}
    .low #notes {{ margin: 0 0 0 {_MARGIN}; }}
    .beside #body {{ layout: horizontal; }}
    .beside #list {{ width: {_LIST}; height: 1fr; max-height: 100%; margin: 0; }}
    #line {{ width: 1; height: 1fr; margin: 0 1; }}
    .beside #text {{ width: 1fr; }}
    """

    def __init__(self, result: CheckResult, runs: Runs | None = None) -> None:
        super().__init__(ansi_color=True)
        self.runs = runs
        self.live: OpenRun | None = None  # the run that is not over
        self.status: Status | None = None  # what the page of the run shows, also after its end
        self.news = False  # a message of the run waits, so the next one is not necessary
        self.confirm: Confirm | None = None  # only while a person can see the complete question
        self.early = False  # the last `y` came too early
        self.hidden = False  # the question has more rows than the window
        self.problem: list[str] = []  # why `check` could not read the new files
        self.view = View(result)
        self.every = False  # all cases, and not only what needs a look
        self.term = ""  # the text of the search
        self.typing = False  # a person writes the text of the search now
        self.items: list[Row | None] = []  # `None` is an empty row
        self.places: list[int] = []  # the items that a person can select
        self.place = 0  # the index in `places`
        self.before: Row | None = None  # selected before the search, until the person selects more
        self._fill()
        self.page = ""  # or `notes`, `help`, `run`: it is in place of the list and the details
        self.window = Size(0, 0)
        self.bug: BaseException | None = None
        self.interrupted_at: float | None = None
        self._own_loop: asyncio.AbstractEventLoop | None = None

    def compose(self) -> ComposeResult:
        yield Static(id="head")
        yield Static(id="scores")
        yield Static(id="notes")
        with Container(id="body"):
            yield ItemList("list")
            yield Pane("line")
            yield Details("text")
        yield Static(id="keys")

    def on_mount(self) -> None:
        self._own_loop = asyncio.get_running_loop()
        self.set_interval(_TERMINAL_S, self._look_at_terminal)
        self.draw(self.size)
        if self.interrupted_at is not None:  # the signal came before the screen
            self.exit()

    @property
    def _terminal_is_gone(self) -> bool:
        """Say if nobody can see the app. Textual does not see it, and there can be no SIGHUP."""
        return not self.is_headless and terminal_is_gone(sys.__stdin__)

    def _look_at_terminal(self) -> None:
        if self._terminal_is_gone:
            self.permit_nothing()
            self.exit()

    def on_resize(self, event: Resize) -> None:
        self.draw(event.size)  # `self.size` is still the old one here

    def _fill(self, wanted: Row | None = None) -> None:
        """Make the list again, and select ``wanted``, or the same item as now."""
        wanted = wanted or self._selected
        self.items = []
        for row in self.view.rows(every=self.every, term=self.term.strip()):
            if self.items and isinstance(row, Title):
                self.items.append(None)
            self.items.append(row)
        self.places = [n for n, row in enumerate(self.items) if isinstance(row, CaseRow | GroupRow)]
        same = (n for n, place in enumerate(self.places) if self.items[place] == wanted)
        self.place = next(same, 0)

    @property
    def _selected(self) -> Row | None:
        return self.items[self.places[self.place]] if self.places else None

    # ---------------------------------------------------------------- the parts of the window

    def draw(self, window: Size) -> None:
        """Write each part for a window of this size."""
        self.window = window
        width, height = self._width, window.height
        self.screen.set_class(window.width >= _BESIDE, "beside")
        self.screen.set_class(height < _LOW, "low")
        most_scores, most_notes = (2, 1) if height < _LOW else (4, 2) if height < _TALL else (6, 3)
        notes = self.view.notes(width - _MARGIN, max(most_notes, 2), "n")[:most_notes]
        self._write("head", [self.view.head(width)])
        self._write("scores", self.view.scores(width - _MARGIN, most_scores, "n"))
        self._write("notes", notes)
        self.confirm, self.hidden = None, False
        self._draw_body()
        if self._asks:
            self._look_at_question()

    @property
    def _width(self) -> int:
        return max(self.window.width - 2 * _MARGIN, 1)

    @property
    def _too_small(self) -> bool:
        return bool(self.window.width < _LEAST[0] or self.window.height < _LEAST[1])

    @property
    def _covered(self) -> bool:
        """Say if the list, the scores, and the notes are not on the screen."""
        return bool(self.page) or self._too_small

    def _write(self, name: str, rows: list[Text]) -> None:
        part = self.query_one(f"#{name}", Static)
        part.update(Text("\n").join(rows))
        part.display = bool(rows) and not (name in ("scores", "notes") and self._covered)

    def _draw_body(self) -> None:
        """Write the parts that change with the selection."""
        beside = self.window.width >= _BESIDE
        list_width = _LIST if beside else self._width
        text_width = self._width
        if beside and not self._covered:
            text_width -= _LIST + _GAP
        chosen = self.places[self.place] if self.places else None
        keep = (0, 0)
        if chosen is not None:  # with its title, if the title is directly above it
            keep = (chosen - isinstance(self.items[chosen - 1], Title), chosen)

        def line(number: int) -> Text:
            row = self.items[number]
            if row is None:
                return Text()
            return self.view.line(row, list_width, selected=number == chosen)

        items = self.query_one(ItemList)
        items.display = bool(self.items) and not self._covered
        items.show(len(self.items), line, keep)
        between = self.query_one("#line", Pane)
        between.display = beside and items.display
        between.show(self.window.height, lambda _number: Text("│", SOFT), (0, 0))
        rows = self._text(min(text_width, _WIDEST))
        few = self.window.height < _TALL and not beside and not self.page
        if few or self.window.height < _LOW:  # so that both replies are in the window
            rows = [row for row in rows if row.plain]
        self.query_one(Details).show(len(rows), rows.__getitem__)
        self._write("keys", [self._field() if self.typing else self._keys_row()])

    def _text(self, width: int) -> list[Text]:
        """Return the rows of the details, or of the page that is open."""
        if self._too_small:
            text = (
                f"The window is too small. The app needs {_LEAST[0]} columns and {_LEAST[1]} rows."
            )
            rows = [Text(line) for line in wrap(text, width)]
            if self.live is not None and self.page == "run" and self.status is not None:
                rows = [*short_rows_of_run(self.status, width), *rows]
            return rows
        if self.page == "help":
            return _help(width)
        if self.page == "run" and self.status is not None:
            if self.hidden:
                return [Text(line) for line in wrap(HIDDEN, width)]
            return rows_of_run(self.status, width, early=self.early, problem=self.problem)
        view = self.view
        if self.page == "notes":
            return _parts(view.scores(width, _ALL), view.all_notes(width), view.next_step(width))
        if self.places:
            row = self.items[self.places[self.place]]
            return [] if row is None else view.detail(row, width)
        term = self.term.strip()
        sentence = view.empty(term=term, key="a")
        empty = [Text(line) for line in wrap(sentence.plain, width)]
        return empty if term else _parts(empty, view.next_step(width))

    def _field(self) -> Text:
        """Return the row with the text of the search. The cell in reverse is the cursor."""
        row = Text.assemble(("/ ", _KEY), cut_start(safe(self.term), max(self._width - 3, 1)))
        row.append(" ", Style(reverse=True))
        if not self.term:
            row.append(f" {_HINT}", SOFT)
        row.truncate(self._width, overflow="crop")
        return row

    def _keys_row(self) -> Text:
        if self.page == "run" and self.live is not None:
            return self._keys_of_run()
        if self._too_small:
            return _keys([("q", "quit")])
        if self.page:
            return _keys([("↑↓", "scroll"), ("esc", "back"), ("q", "quit")])
        keys = [("↑↓", "move"), ("space", "scroll"), ("/", "search")]
        keys += [("esc", "back") if self.every or self.term else ("a", "all")]
        keys += [("n", "next step" if self.view.next_step(self._width) else "notes")]
        if self.runs is not None and (self.view.result.stale or self.view.result.missing):
            keys += [("r", "record")]
        keys += [("?", "help"), ("q", "quit")]
        place = f"{self.place + 1} of {len(self.places)}" if self.places else ""
        for name in ("space", "↑↓"):  # the help has them too
            if _keys(keys).cell_len + 2 + len(place) > self._width:
                keys = [item for item in keys if item[0] != name]
        row = _keys(keys)
        if place and (room := self._width - row.cell_len - len(place)) > 1:
            row.append(" " * room).append(place, SOFT)
        row.truncate(self._width, overflow="ellipsis")
        return row

    # ---------------------------------------------------------------- the run of record

    @property
    def _asks(self) -> bool:
        """Say if the page is the question of the run."""
        status = self.status
        return self.page == "run" and status is not None and status.state is RunState.ASKS

    @property
    def _plans(self) -> bool:
        return self.status is not None and self.status.state is RunState.PLANS

    def action_record(self) -> None:
        """Make the plan of a new run. It asks before the first call. One run at a time."""
        if self.runs is None or self.live is not None:
            return
        self.live = live = self.runs.new(self._send_news)
        self.news, self.early, self.problem = False, False, []
        self.page, self.status = "run", live.status
        self.query_one(Details).top = 0
        self.draw(self.window)
        live.start()

    def _send_news(self) -> None:
        """Send a message to the app, in the thread of the run. An error is a no for the run."""
        if self._terminal_is_gone:  # also directly before each call
            raise RuntimeError("the terminal is gone")
        if self.news:
            return  # the app did not read the status yet
        self.news = True
        if not self.post_message(RunChanged()):
            raise RuntimeError("the app is closed")

    def on_run_changed(self) -> None:
        """Show the new status, or the new result after the end of the run.

        The message can be a late one of an old run. So this always looks at the run of now.
        """
        self.news = False  # before the look at the status, so that no change is lost
        if self.live is None:
            return
        self.status = status = self.live.status
        if status.over:
            self.live = None
            if status.state is RunState.BUG:
                bug = status.bug  # Textual keeps only an `Exception`
                self._handle_exception(bug if isinstance(bug, Exception) else RunError(repr(bug)))
                return
            if status.state is RunState.DECLINED:
                if self.page == "run":
                    self.page = ""
            else:
                self._check_again()
                if status.state is RunState.FAILED:  # also if `esc` closed the page before the plan
                    self.page, self.typing = "run", False
        self.draw(self.window)

    def _check_again(self) -> None:
        """Show the files that are on disk now. If they have an error, the old result stays."""
        if self.runs is None:
            return
        try:
            self.view = View(self.runs.check())
        except EvalpinError as error:
            self.problem = [safe(line) for line in error_lines(error)]
            return
        self._fill()

    def _look_at_question(self) -> None:
        """Permit an answer when the complete question is on the screen.

        ``call_after_refresh`` is not sufficient: Textual can call it before the drawing.
        ``Message().time`` is the clock of the keys too.
        """
        if not self._asks or self.hidden or self.confirm is not None:
            return
        if not self.query_one(Details).drawn:
            self.set_timer(_LOOK_S, self._look_at_question)
        elif self._question_fits:
            self.confirm = Confirm(Message().time)
        else:
            self.hidden = True
            self._draw_body()

    @property
    def _question_fits(self) -> bool:
        text = self.query_one(Details)
        return not self._too_small and text.size.height >= text.count

    def _key_of_run(self, event: Key) -> None:
        """Take a key while a run is open. Only here, a key becomes a yes.

        One case has no protection: a slow connection can cut a pasted text into parts. A ``y`` that
        comes alone after more than one second looks like the ``y`` of a person.
        """
        if self.live is None or event.key == "q":  # `q` also stops the run
            return
        event.prevent_default()
        if self._asks:
            self._answer(self.live, event)
        elif self._plans and event.key == "escape":
            self.live.stop()
            self.page = ""
            self.draw(self.window)
        elif not self._plans and event.key in ("s", "escape"):  # `esc` can be a late cancel
            self.live.stop()
            self.status = self.live.status  # `stop` sends no message
            self._draw_body()

    def _answer(self, live: OpenRun, event: Key) -> None:
        """Give the answer of this key. A ``y`` with no complete question is no answer."""
        if event.key == "y" and not (self.confirm and self._question_fits):
            return
        yes = False if self.confirm is None else self.confirm.key(event.key, event.time)
        if yes is None:
            self.early = True
            self._draw_body()
            return
        live.answer(yes=yes)
        if yes:
            self.status = live.status  # the question is over now, before the message of the run
        else:
            self.page = ""
        self.draw(self.window)

    def _keys_of_run(self) -> Text:
        state = None if self.status is None else self.status.state
        if state is RunState.ASKS:
            start = [] if self.hidden or self._too_small else [("y", "start")]
            return _keys([*start, ("esc", "cancel"), ("q", "quit")])
        if state is RunState.RUNS and self.status is not None and not self.status.stopping:
            return _keys([("s esc", "stop"), ("q", "stop and quit")])
        return _keys([("q", "quit")])

    def permit_nothing(self) -> None:
        """Tell the run that the app is at its end: no new call starts."""
        if self.live is not None:
            self.live.close()

    # ---------------------------------------------------------------- the keys and the mouse

    def select(self, number: int) -> None:
        """Select this row of the list, if it is a case or a change."""
        if number in self.places:
            self._go(self.places.index(number))

    def action_move(self, by: int) -> None:
        """Select the next or the previous item. A page has no selection, so it scrolls."""
        if self.page:
            self.query_one(Details).scroll_rows(by)
        else:
            self._go(self.place + by)

    def action_edge(self, place: int) -> None:
        """Select the first or the last item, or go to the start or the end of a page."""
        if self.page:
            self.query_one(Details).scroll_rows(_ALL if place else -_ALL)
        else:
            self._go(len(self.places) - 1 if place else 0)

    def _go(self, place: int) -> None:
        place = max(min(place, len(self.places) - 1), 0)
        self.before = None
        if place != self.place:
            self.place = place
            self.query_one(Details).top = 0
            self._draw_body()

    def action_scroll_text(self, by: int) -> None:
        """Scroll by the height of the details. Two rows stay: the one with the count is not text."""
        text = self.query_one(Details)
        text.scroll_rows(by * max(text.size.height - 2, 1))

    def action_page(self, name: str) -> None:
        """Open a page, or close it with the same key."""
        name = "" if name == self.page else name
        if name != self.page:
            self.page = name
            self.query_one(Details).top = 0
            self.draw(self.window)

    def action_every(self) -> None:
        """Show all cases, or only what needs a look."""
        self.page, self.term, self.every = "", "", not self.every
        self._show_list()

    def action_search(self) -> None:
        """Open the row for the text. It is at the place of the keys."""
        if not self.term:
            self.before = self._selected
        self.page, self.typing = "", True
        self._show_list()

    def on_key(self, event: Key) -> None:
        """Take each letter for the search, so that it is not a key of the app.

        A text field of Textual gets the focus later, and the letters before that would be keys.
        """
        if self.page == "run" and self.live is not None:
            self._key_of_run(event)
            return
        if not self.typing:
            return
        if event.key == "enter":
            self.typing, self.term = False, self.term.strip()
        elif event.key == "backspace":
            self.term = self.term[:-1]
        elif event.key == "ctrl+u":
            self.term = ""
        elif event.is_printable and event.character is not None:
            self.term = (self.term + event.character)[:_LONGEST]
        else:  # an arrow, for example
            return
        event.prevent_default()
        self._show_list()

    def on_paste(self, event: Paste) -> None:
        """Take the first line of the text. Many terminals send only ``\\r`` between two lines."""
        if self.typing:
            first = next(iter(event.text.splitlines()), "")
            self.term = (self.term + first)[:_LONGEST]
            self._show_list()

    async def action_back(self) -> None:
        """Close one thing: the page, or the search, or the list of all cases."""
        if self.page:
            self.action_page("")
            return
        if self.typing or self.term:
            self.typing, self.term = False, ""
            self._show_list(self.before)
        else:
            self.every = False
            self._show_list()

    def _show_list(self, wanted: Row | None = None) -> None:
        self._fill(wanted)
        self.query_one(Details).top = 0
        self.draw(self.window)

    def action_help_quit(self) -> None:
        """Do nothing for ``Ctrl-C``. Textual would open a message, and the last row has ``q``."""

    async def action_quit(self) -> None:
        """Close the app. ``q`` and the ``ctrl+q`` of Textual both come here."""
        self.permit_nothing()
        self.exit()

    def close_soon(self) -> None:
        """Close the app from a signal handler. Before the start, ``on_mount`` does it."""
        if self._own_loop is not None:
            with contextlib.suppress(RuntimeError):  # the loop is closed: the app is at its end
                self._own_loop.call_soon_threadsafe(self.exit)

    def _handle_exception(self, error: Exception) -> None:
        """Keep the first bug and close the app.

        Textual would print a traceback with the values of local variables, and one of them can be
        an API key. Its ``run`` then returns as if there was no bug.
        """
        self.permit_nothing()
        self._return_code = 1
        if self.bug is None:
            # An error in a thread has a cover, and only the error below it says what happened.
            self.bug = error.error if isinstance(error, WorkerFailed) else error
            # `run_test` raises this one in a test.
            self._exception = error
            self._exception_event.set()
        self._close_messages_no_wait()

    def panic(self, *renderables: RenderableType) -> None:
        """Handle a bug in the thread that reads the keys. Textual gives only its traceback here.

        Textual would print the traceback, and the app would end as if there was no bug.
        """
        stacks = [part.trace.stacks for part in renderables if isinstance(part, Traceback)]
        first = next((stack for found in stacks for stack in found), None)
        if first is None:
            self._handle_exception(TerminalReadError("no details"))
            return
        error = TerminalReadError(f"{first.exc_type}: {first.exc_value}")
        for frame in first.frames:  # for `--verbose`, with no values of local variables
            error.add_note(f"File {frame.filename}, line {frame.lineno}, in {frame.name}")
        self._handle_exception(error)


def _keys(keys: list[tuple[str, str]]) -> Text:
    return Text("  ").join(Text.assemble((key, _KEY), " ", (what, SOFT)) for key, what in keys)


def _parts(*parts: list[Text]) -> list[Text]:
    """Return the rows of each part, with an empty row between two parts."""
    rows: list[Text] = []
    for part in parts:
        if part:
            rows += [*([Text()] if rows else []), *part]
    return rows


def _help(width: int) -> list[Text]:
    column = 14
    rows = [Text("Keys", BOLD)]
    named = [(Text(keys, _KEY), text) for keys, text in _KEYS]
    marks = [(Text(mark, style(tone.front, bold=True)), text) for mark, tone, text in _MARKS]
    for title, items in (("", named), ("Marks", marks)):
        rows += [Text(), Text(title, BOLD)] if title else []
        for name, text in items:
            for number, line in enumerate(wrap(text, width - column)):
                lead = name.copy() if number == 0 else Text()
                lead.pad_right(column - lead.cell_len)
                rows.append(lead + Text(line))
    return rows


class RunError(Exception):
    """The thread of the run has stopped with an error that is not an ``Exception``."""


class TerminalReadError(Exception):
    """The thread of Textual that reads the keys has stopped."""


def show(result: CheckResult, runs: Runs | None = None) -> BaseException | None:
    """Show the result until the user closes the app. Return the bug that stopped it, or None.

    Raise ``KeyboardInterrupt`` for a SIGINT, after the terminal is normal again. ``Ctrl-C`` in the
    app is only a key.
    """
    app = ResultApp(result, runs)
    before = signal.getsignal(signal.SIGINT)

    def close(_signum: int, _frame: FrameType | None) -> None:
        """Close the app, and do not raise: in the middle of a step, asyncio prints a traceback."""
        app.permit_nothing()  # now, because the app can hang
        if app.interrupted_at is None:
            app.interrupted_at = time.monotonic()
            app.close_soon()
        elif time.monotonic() - app.interrupted_at > _PATIENCE:  # the app does not answer
            signal.signal(signal.SIGINT, before)
            signal.raise_signal(signal.SIGINT)

    signal.signal(signal.SIGINT, close)
    try:
        app.run()
    finally:
        app.permit_nothing()
        signal.signal(signal.SIGINT, before)
    if app.interrupted_at is not None and app.bug is None:
        raise KeyboardInterrupt
    return app.bug
