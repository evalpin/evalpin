"""The rows of the page of a run. The run is made up, so there is no project and no call."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from rich.cells import cell_len

from evalpin.errors import UsageError
from evalpin.record_events import CallDone, CallRetried, Planned
from evalpin.record_text import Progress
from evalpin.ui.live import Question, RunState, Status
from evalpin.ui.run_view import rows_of_run


def progress(*suites: str, cap: Decimal | None = Decimal(20)) -> Progress:
    found = Progress()
    cases = [(suite, f"q-{n}") for suite in suites for n in (1, 2)]
    found.add(Planned(cases, 1, (), Decimal("12.50"), cap))
    return found


def text(status: Status, width: int = 80, **more: Any) -> list[str]:
    return [row.plain for row in rows_of_run(status, width, **more)]


def test_the_question_has_its_facts_and_the_key() -> None:
    question = Question("Record? 2 calls", ("highest possible cost $12.50", "host a.example"))
    status = Status(RunState.ASKS, progress("qa"), question=question, warnings=("w",) * 2)
    facts = ["Record? 2 calls", "highest possible cost $12.50", "host a.example", ""]
    warnings = ["2 warnings. The next page shows them.", ""]
    assert text(status) == [*facts, *warnings, "Press y to start. Each other key is a no."]
    early = "This y was too early. Press y after one second with no key."
    assert text(status, early=True) == [*facts, *warnings, early]


def test_with_no_calls_the_question_is_about_the_scores() -> None:
    status = Status(RunState.ASKS, progress(), question=Question("0 calls. Write the scores?", ()))
    assert text(status)[-1] == "Press y to write them. Each other key is a no."


def test_no_number_and_no_host_is_cut_in_a_small_window() -> None:
    facts = (
        "highest possible cost $1234567.50 with no retry, spend cap $1234568.00",
        "provider a-long-name-of-a-provider: host a-long-name.of-a-host.example.invalid, key from x",
    )
    status = Status(RunState.ASKS, progress("qa"), question=Question("Record? 2 calls", facts))
    for width in range(56, 101):
        rows = text(status, width)
        assert max(map(cell_len, rows)) <= width
        for word in " ".join(facts).split():
            assert any(word in row.split() for row in rows), (width, word)


def test_a_run_shows_the_money_the_suites_and_the_open_call() -> None:
    now = progress("qa", "tone")
    now.add(CallDone("qa", "q-1", None, Decimal("0.25"), Decimal("0.25")))
    status = Status(RunState.RUNS, now, calling=True, current="qa/q-2")
    before = [
        "Recording.",
        "1 of 4 recordings written, 1 call, $0.25",
        "spend cap $20.00",
        "",
        "qa: 1 of 2 recordings",
        "tone: 0 of 2 recordings",
        "",
    ]
    assert text(status) == [*before, "The call for qa/q-2 is open."]
    now.add(CallRetried("qa", "q-2", 503, 1, 3, 2, Decimal("0.25"), Decimal("0.50")))
    waits = replace(status, calling=False, stopping=True)
    assert text(waits)[1] == "1 of 4 recordings written, 2 calls, $0.50"
    assert text(waits)[-3:] == [
        "qa/q-2: waits before the next try.",
        "",
        "Stops now. No new call starts.",
    ]


def test_with_no_spend_cap_the_run_has_no_line_for_it() -> None:
    status = Status(RunState.RUNS, progress("qa", cap=None))
    assert text(status) == ["Recording.", "0 of 2 recordings written, 0 calls, $0.00"]


@pytest.mark.parametrize(
    ("state", "title", "again"),
    [
        (RunState.DONE, "The run is complete.", False),
        (RunState.STOPPED, "You stopped the run. The recordings until now stay.", True),
        (RunState.FAILED, "The run stopped with an error.", True),
    ],
)
def test_the_end_has_the_money_and_the_error(state: RunState, title: str, again: bool) -> None:
    error = UsageError("no key", why="LLM_KEY is not set", fix="Set it.")
    status = Status(state, progress("qa"), warnings=("w",), error=error)
    rows = text(status)
    assert rows[:2] == [title, "record: 0 of 2 recordings written, 0 calls, $0.00"]
    assert "warning: w" in rows
    assert any("LLM_KEY is not set" in row for row in rows)
    assert ("Press r to ask again, with the new cost." in rows) == again
    old = text(status, problem=("evalpin: error: broken",))
    assert "The result above is old, because the check of the new files stopped:" in old
    assert "evalpin: error: broken" in old
