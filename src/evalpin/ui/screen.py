"""The screen of ``evalpin ui``. This is the only module that imports Textual."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from rich.traceback import Traceback
from textual.app import App
from textual.containers import VerticalScroll
from textual.widgets import Static
from textual.worker import WorkerFailed

from evalpin.check_styled import terminal_rows
from evalpin.styled import MAX_WIDTH, MIN_WIDTH

if TYPE_CHECKING:
    from rich.console import RenderableType
    from textual.app import ComposeResult
    from textual.binding import BindingType
    from textual.events import Resize

    from evalpin.check_result import CheckResult

_MARGIN = 2


class ResultApp(App[None]):
    """The result of ``check``. Each text is a ``Text``, because Textual reads a ``str`` as markup."""

    ENABLE_COMMAND_PALETTE = False  # it can write a picture of the screen to a file
    BINDINGS: ClassVar[list[BindingType]] = [("q", "quit", "Quit")]
    CSS = f"""
    Screen, VerticalScroll, Static {{ background: ansi_default; color: ansi_default; }}
    Screen {{ padding: 1 {_MARGIN} 0 {_MARGIN}; }}
    VerticalScroll {{ height: 1fr; scrollbar-size-vertical: 0; }}
    #result {{ width: 100%; text-wrap: nowrap; }}
    #keys {{ height: 1; margin: 1 0; }}
    """

    def __init__(self, result: CheckResult) -> None:
        super().__init__(ansi_color=True)
        self.check_result = result
        self.bug: BaseException | None = None

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static(id="result")
        yield Static(Text.assemble(("q", "bold"), " quit"), id="keys")

    def on_mount(self) -> None:
        self.draw(self.size.width)

    def on_resize(self, event: Resize) -> None:
        self.draw(event.size.width)  # `self.size` is still the old one here

    def draw(self, window: int) -> None:
        """Write the rows for a window of this width."""
        width = min(max(window - 2 * _MARGIN, MIN_WIDTH), MAX_WIDTH)
        rows = terminal_rows(self.check_result, width)
        self.query_one("#result", Static).update(Text("\n").join(rows))

    async def action_quit(self) -> None:
        """Close the app. ``q`` and the ``ctrl+q`` of Textual both come here."""
        self.exit()

    def _handle_exception(self, error: Exception) -> None:
        """Keep the first bug and close the app.

        Textual would print a traceback with the values of local variables, and one of them can be
        an API key. Its ``run`` then returns as if there was no bug.
        """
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


class TerminalReadError(Exception):
    """The thread of Textual that reads the keys has stopped."""


def show(result: CheckResult) -> BaseException | None:
    """Show the result until the user closes the app. Return the bug that stopped it, or None."""
    app = ResultApp(result)
    app.run()
    return app.bug
