"""The rows of the page of a run: the question, the calls, and the end. No Textual, no I/O.

The money and the facts come from the status of the run. This module calculates no money.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from rich.text import Text

from evalpin.check_text import count
from evalpin.ledger import usd
from evalpin.paint import BOLD, OLD, SOFT, style
from evalpin.record_text import done_text, written_text
from evalpin.styled import safe, wrap
from evalpin.ui.live import RunState

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from rich.style import Style

    from evalpin.ui.live import Status

HIDDEN = (
    "The window is too small for the complete question. Make it larger, or press esc to cancel."
)
_EARLY = "Too early. Wait one second, then press y."
_ASK = "Press y to start. Any other key cancels."
_ASK_SCORES = "Press y to write them. Any other key cancels."


def rows_of_run(
    status: Status, width: int, *, early: bool = False, problem: Sequence[str] = ()
) -> list[Text]:
    """Return the page for this status. No text is cut.

    ``early``: somebody pressed ``y`` too early. ``problem``: the lines of the error if ``check``
    could not read the new files.
    """
    if status.state is RunState.PLANS:
        return _rows(width, [("Making the plan.", BOLD), ("No call starts before your y.", "")])
    if status.state is RunState.ASKS:
        return _question(status, width, early=early)
    if status.over:
        return _end(status, width, problem)
    return _calls(status, width)


def short_rows_of_run(status: Status, width: int) -> list[Text]:
    """Return what a window that is too small must show too: a run that costs money is open."""
    if status.state is not RunState.RUNS:
        return []
    text = "The run stops." if status.stopping else "A run is open. s: stop"
    return _rows(width, [(text, BOLD), (done_text(status.progress), "")])


def _question(status: Status, width: int, *, early: bool) -> list[Text]:
    question = status.question
    if question is None:  # it is there in this state
        return []
    ask = _ASK if status.progress.total.planned else _ASK_SCORES
    parts = [
        _rows(width, [(question.title, BOLD), *((fact, "") for fact in question.facts)]),
        _warnings(status, width),
        _rows(width, [(_EARLY, style(OLD.front, bold=True)) if early else (ask, BOLD)]),
    ]
    return _join(parts)


def _calls(status: Status, width: int) -> list[Text]:
    progress = status.progress
    plan = progress.plan
    lines: list[tuple[str, str | Style]] = [("Recording.", BOLD), (done_text(progress), "")]
    if plan is not None and plan.cap_usd is not None:
        lines.append((f"spend cap {usd(plan.cap_usd)}", SOFT))
    suites: list[tuple[str, str | Style]] = []
    if len(progress.suites) > 1:
        suites += [(f"{safe(name)}: {written_text(x)}", "") for name, x in progress.suites.items()]
    if status.calling:
        now = f"Waiting for the reply to {status.current}."
    elif status.current:
        now = f"{status.current}: waits before the next try."
    else:
        now = ""
    stop: list[tuple[str, str | Style]] = []
    if status.stopping:
        text = "Stops after this call." if status.calling else "Stops now. No new call starts."
        stop = [(text, style(OLD.front, bold=True))]
    return _join(
        [
            _rows(width, lines),
            _rows(width, suites),
            _rows(width, [(now, "")] if now else []),
            _rows(width, stop),
            _warnings(status, width),
        ]
    )


def _end(status: Status, width: int, problem: Sequence[str]) -> list[Text]:
    title = {
        RunState.DONE: "The run is complete.",
        RunState.STOPPED: "You stopped the run. The recordings until now stay.",
        RunState.FAILED: "The run stopped with an error.",
    }.get(status.state, "The run is over.")
    again = "" if status.state is RunState.DONE else "Press r to ask again, with the new cost."
    step = "The result above is new. Press esc to see it."
    scored = status.progress.scored
    if not status.progress.total.written and not (scored and scored.changed):
        step = "The run changed no file. Press esc to go back."
    if problem:
        step = "The result above is old, because the check of the new files stopped:"
    return _join(
        [
            _rows(width, [(title, BOLD), *((line, "") for line in status.last_lines())]),
            _warnings(status, width),
            _rows(width, [(step, ""), *((line, "") for line in problem)]),
            _rows(width, [(again, "")] if again else []),
        ]
    )


def _warnings(status: Status, width: int) -> list[Text]:
    """Return the warnings. In the question, only their number: it must fit in the window."""
    found = status.warnings
    if status.state is RunState.ASKS and found:
        return _rows(width, [(f"{count(len(found), 'warning')}. The next page shows them.", "")])
    return _rows(width, [(f"warning: {text}", "") for text in found])


def _rows(width: int, lines: Iterable[tuple[str, str | Style]]) -> list[Text]:
    return [Text(row, look) for text, look in lines for row in wrap(text, width)]


def _join(parts: Iterable[list[Text]]) -> list[Text]:
    """Return the rows of each part, with an empty row between two parts."""
    rows: list[Text] = []
    for part in parts:
        if part:
            rows += [*([Text()] if rows else []), *part]
    return rows
