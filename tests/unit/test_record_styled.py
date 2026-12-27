"""Tests for the output of ``record`` with color. The expected lines are written by hand."""

from __future__ import annotations

import re
from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING, Final

import pytest
from rich.cells import cell_len
from rich.text import Text

from evalpin.errors import BudgetExceeded, EvalpinError, ProviderFailure, register_secret
from evalpin.messages import Usage
from evalpin.record_events import (
    CallDone,
    CallFailed,
    CallRetried,
    CallsEnded,
    CallStarted,
    GradesPlanned,
    LiveProvider,
    Planned,
    Pruned,
    RecordEvent,
    Scored,
    Warned,
)
from evalpin.record_styled import LogOutput, TerminalOutput
from evalpin.record_text import RecordOutput
from evalpin.scoring import MetricScore

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

D = Decimal
WIDTHS: Final = (72, 80, 100)
CENT: Final = D("0.01")


def plan(*suites: tuple[str, int], fresh: int = 0, cap: str | None = "0.05") -> Planned:
    return Planned(
        cases=[(name, f"c-{n}") for name, count in suites for n in range(1, count + 1)],
        fresh=fresh,
        providers=[LiveProvider("acme", "api.example.com", "providers.acme.api_key_env")],
        worst_case_usd=D("0.04"),
        cap_usd=None if cap is None else D(cap),
    )


def calls(suite: str, start: int, end: int, before: int = 0) -> list[RecordEvent]:
    """Return the events of good calls. Each one costs one cent."""
    events: list[RecordEvent] = []
    for i, n in enumerate(range(start, end + 1), start=before + 1):
        events += [
            CallStarted(suite, f"c-{n}"),
            CallDone(suite, f"c-{n}", Usage(10, 2), CENT, CENT * i),
        ]
    return events


def scored(*names: str) -> Scored:
    metrics = [MetricScore(name, "exact", 7500, 4, "sha256:0", None, ()) for name in names]
    return Scored(metrics, changed=True)


COMPLETE: Final = [plan(("qa", 3)), *calls("qa", 1, 3), CallsEnded(), scored("qa")]
STOPPED: Final = [
    plan(("qa", 3), ("triage", 2)),
    *calls("qa", 1, 1),
    CallStarted("qa", "c-2"),
    CallFailed("qa", "c-2", CENT, CENT * 2),
    CallsEnded(),
]
DOWN: Final = ProviderFailure(
    "qa/c-2: the provider call failed",
    cause=RuntimeError(),
    why="HTTP 503 from api.example.com",
    fix="Run record again to continue with the missing cases.",
)
CAP: Final = BudgetExceeded(
    "the call cap is reached", why="the run made 1 of 1 calls", fix="Go on."
)


def terminal(
    parts: list[str], width: int = 80, *, live: bool = True, stderr: bool = True
) -> TerminalOutput:
    return TerminalOutput(
        lambda text: parts.append(f"{text}\n"), width, width if stderr else None, live=live
    )


def run(
    output: RecordOutput, events: Sequence[RecordEvent], code: int, error: EvalpinError | None
) -> None:
    for event in events:
        output.show(event)
    output.finish(code, error)
    output.result(code)


def plain(text: str) -> list[str]:
    """Return the lines with no color and no space at the end."""
    return [line.rstrip() for line in Text.from_ansi(text).plain.split("\n")]


def words(text: str) -> list[str]:
    """Return the lines that have words: no bar, and no empty line."""
    lines = (re.sub(r"[━─]+ *", "", line).strip() for line in plain(text))
    return [re.sub(r" {3,}", "  ", line) for line in lines if line]


def screen(text: str) -> list[str]:
    """Show the text as a terminal does. It knows the codes that ``record`` uses."""
    rows: list[str] = [""]
    x = y = 0
    for part in re.split(r"(\x1b\[[0-9;]*[A-Za-z]|\n)", text):
        code = re.fullmatch(r"\x1b\[([0-9;]*)([A-Za-z])", part)
        if part == "\n":
            y, x = y + 1, 0
            rows += [""] * (y + 1 - len(rows))
        elif code is None:
            rows[y] = rows[y][:x].ljust(x) + part + rows[y][x + len(part) :]
            x += len(part)
        elif code[2] == "A":
            y -= int(code[1])
        elif code[2] == "G":
            x = 0
        elif code[2] == "J":
            rows[y:] = [rows[y][:x]]
        else:
            assert code[2] == "m"
    return [row.rstrip() for row in rows]


@pytest.mark.parametrize("width", WIDTHS)
def test_a_complete_run_in_a_terminal(width: int) -> None:
    parts: list[str] = []
    run(terminal(parts, width, live=False), COMPLETE, 0, None)
    # A long line wraps at 72 columns.
    assert " ".join(words("".join(parts))) == " ".join(
        [
            "evalpin record  3 calls",
            "highest possible cost $0.04 with no retry, spend cap $0.05",
            "provider acme: host api.example.com, key from providers.acme.api_key_env",
            "✓ DONE  3 of 3 recordings are written. The cost is $0.03 of $0.05.",
            "✓ qa  3 of 3 recordings  30 in, 6 out  $0.03",
            "score  qa/exact  0.7500",
            "next  Run `evalpin check`, then commit the files in .evalpin/.",
            "result: exit 0 OK (3 of 3 recordings written, 3 calls, $0.03)",
        ]
    )


def test_a_stopped_run_shows_each_suite_and_the_cost_of_the_failed_call() -> None:
    parts: list[str] = []
    output = terminal(parts, live=False)
    run(output, STOPPED, 5, DOWN)
    assert words("".join(parts))[3:] == [
        "✕ STOP  1 of 5 recordings are written.",  # the error comes after it
        "✕ qa  1 of 3 recordings  10 in, 2 out  $0.02",
        "· triage  0 of 2 recordings  no usage  $0.00",
        "qa/c-2 has no recording. The total has $0.01 for this case.",
        "result: exit 5 PROVIDER_ERROR (1 of 5 recordings written, 2 calls, $0.02)",
    ]
    assert words("\n".join(output.error_lines(DOWN))) == [
        "error  qa/c-2: the provider call failed.",
        "HTTP 503 from api.example.com.",
        "next  Run record again to continue with the missing cases.",
    ]


def test_the_error_is_one_plain_line_if_stderr_is_not_a_terminal() -> None:
    assert terminal([], stderr=False).error_lines(CAP) == [
        "error: the call cap is reached. the run made 1 of 1 calls. Go on."
    ]


@pytest.mark.parametrize(
    ("events", "code", "error", "title", "text"),
    [
        ([plan(("qa", 3))], 4, CAP, "The run made no call.", "The call cap is reached."),
        (
            [plan(("qa", 1)), *calls("qa", 1, 1), CallsEnded(), scored("qa")],
            0,
            None,
            "1 of 1 recording is written.",
            "The cost is $0.01 of $0.05.",
        ),
        (
            [plan(("qa", 1), cap=None), *calls("qa", 1, 1), CallsEnded(), scored("qa")],
            0,
            None,
            "1 of 1 recording is written.",
            "The cost is $0.01.",
        ),
        (
            STOPPED,
            130,
            None,
            "1 of 5 recordings are written.",
            "You stopped the run. Run record again to continue.",
        ),
        (
            [replace(plan(("qa", 3)), dry_run=True)],
            0,
            None,
            "The run made no call.",
            "This was a dry run. It wrote no file.",
        ),
        (
            STOPPED,
            70,
            None,
            "1 of 5 recordings are written.",
            "An error in evalpin stopped the run.",
        ),
    ],
)
def test_the_two_sentences(
    events: list[RecordEvent], code: int, error: EvalpinError | None, title: str, text: str
) -> None:
    parts: list[str] = []
    run(terminal(parts, 100, live=False, stderr=False), events, code, error)
    assert any(line.endswith(f"  {title} {text}") for line in words("".join(parts)))
    lines: list[str] = []
    run(LogOutput(lines.append), events, code, error)
    log = words("\n".join(lines))
    assert next(line for line in log if line.endswith(title))
    assert text in log


def test_a_dry_run_has_only_the_plan_and_the_result() -> None:
    parts: list[str] = []
    run(terminal(parts, 100), [replace(plan(("qa", 3), cap=None), dry_run=True)], 0, None)
    assert words("".join(parts)) == [
        "evalpin record  3 calls",
        "highest possible cost $0.04 with no retry, no spend cap",
        "provider acme: host api.example.com, key from providers.acme.api_key_env",
        "✓ DONE  The run made no call. This was a dry run. It wrote no file.",
        "result: exit 0 OK (dry run, 3 calls, at most $0.04 with no retry)",
    ]


def test_ctrl_c_with_all_names_both_ways_to_go_on() -> None:
    stopped = [replace(plan(("qa", 2)), replace_all=True), *calls("qa", 1, 1), CallsEnded()]
    parts: list[str] = []
    run(terminal(parts, live=False), stopped, 130, None)
    assert (
        "1 of 2 recordings are written. You stopped the run. Run record to continue with the "
        "stale and missing cases, or record --all to start again. "
    ) in " ".join(words("".join(parts)))


def test_a_run_with_no_call_has_no_plan_and_no_next_step() -> None:
    parts: list[str] = []
    scores = Scored([MetricScore("qa", "exact", 10000, 4, "", None, ())], changed=False)
    events: list[RecordEvent] = [plan(fresh=4), scores]
    run(terminal(parts), events, 0, None)
    assert words("".join(parts)) == [
        "✓ DONE  Each recording is fresh. No call was necessary.",
        "score  qa/exact  1.0000",
        "result: exit 0 OK (0 of 0 recordings written, 0 calls, $0.00)",
    ]


@pytest.mark.parametrize("width", WIDTHS)
def test_no_row_is_wider_than_the_terminal(width: int) -> None:
    long = "a-very-long-name-of-a-suite-" * 5
    parts: list[str] = []
    events = [plan((long, 2), ("qa", 1)), *calls(long, 1, 1), Warned("w " * 90), scored(long)]
    run(terminal(parts, width), events, 5, DOWN)
    rows = screen("".join(parts))
    assert max(cell_len(row) for row in rows[:-2]) <= width
    # The end of a long name is different in each row, and the numbers are never cut.
    text = "\n".join(rows)
    assert "of-a-suite-\n" in text
    assert "1 of 2 recordings  10 in, 2 out" in text


def test_the_live_line_leaves_nothing_on_the_screen() -> None:
    with_line: list[str] = []
    run(terminal(with_line), COMPLETE, 0, None)
    without: list[str] = []
    run(terminal(without, live=False), COMPLETE, 0, None)
    assert "".join(with_line).count("\x1b[0J") == 4  # three calls, and the end
    assert screen("".join(with_line)) == screen("".join(without))


def test_the_live_line_shows_the_call_and_the_cost_until_now() -> None:
    parts: list[str] = []
    output = terminal(parts)
    for event in [plan(("qa", 3)), *calls("qa", 1, 1), CallStarted("qa", "c-2")]:
        output.show(event)
    assert screen_text(parts).split("\n")[-1] == (
        f"  call 2 of 3  {'━' * 6}{'─' * 14}  spent $0.01 of $0.05  qa/c-2"
    )


RETRIED: Final = CallRetried("qa", "c-2", 503, 1, 3, 2, CENT, CENT * 2)


@pytest.mark.parametrize("width", WIDTHS)
def test_the_live_line_shows_the_wait_before_a_retry(width: int) -> None:
    parts: list[str] = []
    output = terminal(parts, width)
    for event in [plan(("qa", 3)), *calls("qa", 1, 1), CallStarted("qa", "c-2"), RETRIED]:
        output.show(event)
    line = re.sub("[━─]+ *", "", screen_text(parts).split("\n")[-1])
    name = "…c-2" if width == 72 else "qa/c-2"
    assert line == f"  call 2 of 3  spent $0.02 of $0.05  HTTP 503, retry 1 of 3 in 2 s  {name}"
    output.show(CallStarted("qa", "c-2"))
    assert "retry" not in screen_text(parts).split("\n")[-1]


@pytest.mark.parametrize(
    ("costs", "money", "text"),
    [
        ([CENT, CENT, D(0)], "$0.04", "The total has $0.02 for this case."),
        ([CENT, CENT], "$0.04", "The total has $0.02 for this case."),
        ([D(0), D(0)], "$0.02", "The provider bills nothing for this case."),
    ],
    ids=["5xx-5xx-429", "5xx-5xx", "429-429"],
)
def test_the_money_of_a_failed_case_has_all_its_attempts(
    costs: list[Decimal], money: str, text: str
) -> None:
    """Case c-1 has a retry with a cost too. The row has this cost, but the text for c-2 has not."""
    events: list[RecordEvent] = [
        plan(("qa", 3)),
        CallStarted("qa", "c-1"),
        CallRetried("qa", "c-1", 503, 1, 3, 2, CENT, CENT),
        CallStarted("qa", "c-1"),
        CallDone("qa", "c-1", Usage(10, 2), CENT, CENT * 2),
    ]
    spent = CENT * 2
    for n, cost in enumerate(costs, start=1):
        spent += cost
        events.append(CallStarted("qa", "c-2"))
        if n < len(costs):
            events.append(CallRetried("qa", "c-2", 503, n, 3, 2, cost, spent))
        else:
            events.append(CallFailed("qa", "c-2", cost, spent))
    parts: list[str] = []
    run(terminal(parts, live=False), [*events, CallsEnded()], 5, DOWN)
    shown = words("".join(parts))
    row = next(line for line in shown if "of 3 recordings" in line and "qa " in line)
    assert row.endswith(money), shown
    assert f"qa/c-2 has no recording. {text}" in shown


def test_a_stop_in_the_first_wait_marks_the_suite() -> None:
    """The suite has a call, so its mark is the one of the stop, and not the point of no call."""
    parts: list[str] = []
    events: list[RecordEvent] = [
        plan(("qa", 2), ("triage", 1)),
        CallStarted("qa", "c-2"),
        RETRIED,
        CallsEnded(),
    ]
    run(terminal(parts, live=False), events, 130, None)
    rows = [line.split()[:2] for line in words("".join(parts))]
    assert [row for row in rows if row[-1] in ("qa", "triage")] == [["◷", "qa"], ["·", "triage"]]


def test_a_retry_counts_as_a_call_and_has_a_line_in_a_log() -> None:
    events = [plan(("qa", 1)), CallStarted("qa", "c-2"), RETRIED, *calls("qa", 1, 1), CallsEnded()]
    lines: list[str] = []
    run(LogOutput(lines.append), events, 0, None)
    assert "RETRY  qa/c-2  HTTP 503, retry 1 of 3 in 2 s  $0.01" in words("\n".join(lines))
    assert plain(lines[-1])[-1].endswith("(1 of 1 recording written, 2 calls, $0.01)")


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("cost", ["0.01", "0.000000075", "12.000000075", "1234567.000000075"])
def test_the_live_line_is_never_wider_than_the_terminal(width: int, cost: str) -> None:
    """If it is wider, the terminal breaks it, and a part of each old line stays."""
    parts: list[str] = []
    output = terminal(parts, width)
    output.show(plan(("a-long-name-of-a-suite", 2000), cap="100"))
    for n in range(1, 4):
        output.show(CallStarted("a-long-name-of-a-suite", f"c-{n}"))
        output.show(CallDone("a-long-name-of-a-suite", f"c-{n}", None, D(cost), D(cost) * n))
    lines = [line for part in parts for line in plain(part) if line.startswith("  call ")]
    assert len(lines) == 3
    assert max(cell_len(line) for line in lines) <= width


def test_a_small_terminal_shows_the_name_in_place_of_the_bar() -> None:
    parts: list[str] = []
    output = terminal(parts, 72)
    output.show(plan(("customer-triage", 32)))
    output.show(CallStarted("customer-triage", "c-1"))
    assert screen_text(parts).split("\n")[-1] == (
        "  call 1 of 32  spent $0.00 of $0.05  customer-triage/c-1"
    )


def screen_text(parts: list[str]) -> str:
    return "\n".join(screen("".join(parts)))


def test_a_text_of_ctrl_c_stays_and_the_live_line_goes() -> None:
    """The handler of Ctrl-C writes at once, when the live line is on the screen."""
    parts: list[str] = []
    output = terminal(parts)
    output.show(plan(("qa", 3)))
    output.show(CallStarted("qa", "c-1"))
    parts.append("^Cinterrupted\n")
    output.show(CallFailed("qa", "c-1", CENT, CENT))
    output.finish(130)
    text = screen_text(parts)
    assert "\n^Cinterrupted\n" in text
    assert "call 1 of 3" not in text
    assert "spent" not in text


def test_each_call_has_its_own_live_line() -> None:
    """A slow call after fast ones must not show the name of an old call."""
    parts: list[str] = []
    output = terminal(parts)
    for event in [plan(("qa", 5)), *calls("qa", 1, 5)]:
        output.show(event)
    names = [line.split()[-1] for part in parts for line in words(part) if "call " in line]
    assert names == ["qa/c-1", "qa/c-2", "qa/c-3", "qa/c-4", "qa/c-5"]


def test_the_live_line_ends_with_a_line_end() -> None:
    """The output keeps the end of a text with no line end if a key can start with it."""
    parts: list[str] = []
    output = terminal(parts)
    output.show(plan(("qa", 1)))
    output.show(CallStarted("qa", "c-1"))
    assert parts[-1].endswith("A\n")


def test_very_large_numbers_do_not_stop_the_output() -> None:
    parts: list[str] = []
    usage = Usage(10**30, 10**30)
    done = CallDone("qa", "c-1", usage, D(10) ** 60, D(10) ** 60)
    events: list[RecordEvent] = [plan(("qa", 1)), done]
    run(terminal(parts, 72), events, 0, None)
    assert "result: exit 0 OK" in parts[-1]
    assert f"{10**30} in, {10**30} out" in "".join(parts)


def test_the_log_has_one_line_for_each_call() -> None:
    lines: list[str] = []
    run(LogOutput(lines.append), [*STOPPED[:-1], Warned("provider acme"), CallsEnded()], 5, DOWN)
    assert plain("\n".join(lines)) == [
        "evalpin record  5 calls",
        "highest possible cost $0.04 with no retry, spend cap $0.05",
        "provider acme: host api.example.com, key from providers.acme.api_key_env",
        "",
        " \u2713  qa/c-1      10 in, 2 out  $0.01",
        " \u2715  qa/c-2      no recording  $0.01",
        " warning:  provider acme",
        "",
        " \u2715 STOP   1 of 5 recordings are written.",
        "  qa/c-2: the provider call failed.",
        "  2 calls, 10 in, 2 out",
        "",
        "result: exit 5 PROVIDER_ERROR (1 of 5 recordings written, 2 calls, $0.02)",
    ]


def test_the_log_of_a_complete_run_has_the_scores_and_the_next_step() -> None:
    lines: list[str] = []
    run(LogOutput(lines.append), COMPLETE, 0, None)
    assert plain("\n".join(lines))[8:] == [
        " \u2713 DONE   3 of 3 recordings are written.",
        "  The cost is $0.03 of $0.05.",
        "  3 calls, 30 in, 6 out",
        "",
        " SCORE  qa/exact  0.7500",
        "",
        " NEXT  Run `evalpin check`, then commit the files in .evalpin/.",
        "",
        "result: exit 0 OK (3 of 3 recordings written, 3 calls, $0.03)",
    ]


def test_an_error_text_has_no_key_and_no_github_command() -> None:
    key = "made-up-key-0123456789"  # gitleaks:allow
    register_secret(key)
    error = ProviderFailure(
        f"qa/c-2: {key}\n::error::x", cause=RuntimeError(), why=f"\x1b[31m{key}", fix="Go on."
    )
    for output in (terminal([]), LogOutput(lambda _text: None)):
        for event in STOPPED:
            output.show(event)
        text = "\n".join([*output.last_lines(5, error), *output.error_lines(error)])
        assert key not in text
        assert "\n::error::" not in text
        assert "\x1b[31m" not in text


@pytest.mark.parametrize(("deleted", "word"), [(True, "deleted"), (False, "orphan")])
def test_each_orphan_has_its_path_and_a_delete_has_a_next_step(deleted: bool, word: str) -> None:
    names = [".evalpin/recordings/qa/old.json", ".evalpin/recordings/qa/older.json"]
    same = Scored(scored("qa").metrics, changed=False)
    events: list[RecordEvent] = [plan(fresh=1), same, Pruned(names, deleted)]
    parts: list[str] = []
    run(terminal(parts), events, 0, None)
    shown = words("".join(parts))
    assert f"{word}  {names[0]}" in shown
    assert names[1] in shown
    assert any(line.startswith("next") for line in shown) == deleted
    lines: list[str] = []
    run(LogOutput(lines.append), events, 0, None)
    log = words("\n".join(lines))
    label = "DELETE" if deleted else "ORPHAN"
    assert [line for line in log if line.startswith(label)] == [
        f"{label}  {name}" for name in names
    ]
    assert any(line.startswith("NEXT") for line in log) == deleted


class _CountedCases(list[tuple[str, str]]):
    """The cases of a plan. It counts how often a caller reads all of them."""

    reads = 0

    def __iter__(self) -> Iterator[tuple[str, str]]:
        self.reads += 1
        return super().__iter__()


@pytest.mark.parametrize("make", [RecordOutput, LogOutput, lambda _write: terminal([])])
def test_a_line_of_a_call_does_not_read_all_cases(
    make: Callable[[Callable[[str], None]], RecordOutput],
) -> None:
    # If each line reads all cases, the time of a run grows with the square of their number.
    cases = _CountedCases(plan(("qa", 4)).cases)
    output = make(lambda _text: None)
    output.show(replace(plan(("qa", 4)), cases=cases))
    after_the_plan = cases.reads
    assert after_the_plan > 0

    for event in [
        *calls("qa", 1, 2),
        CallStarted("qa", "c-3"),
        CallRetried("qa", "c-3", 429, 1, 3, 1, D(0), CENT * 2),
        CallFailed("qa", "c-3", CENT, CENT * 3),
        CallsEnded(),
    ]:
        output.show(event)

    assert cases.reads == after_the_plan


def test_the_real_number_of_grades_replaces_the_upper_limit() -> None:
    """Two replies did not change, so only one of the three possible grades is made."""
    start = replace(
        plan(("qa", 3)),
        cases=[("qa", name) for name in ("a", "b", "c", "a.tone", "b.tone", "c.tone")],
        waiting=3,
    )
    replies = [CallDone("qa", name, None, CENT, CENT) for name in "abc"]
    grade = CallDone("qa", "b.tone", None, CENT, CENT)
    events: list[RecordEvent] = [start, *replies, GradesPlanned([("qa", "b.tone")], CENT), grade]
    for form in (RecordOutput, LogOutput):
        lines: list[str] = []
        output = form(lines.append)
        for event in events:
            output.show(event)
        text = "\n".join(lines)
        assert "up to 6 calls" in text
        assert "estimated cost $0.04 with no retry, spend cap $0.05" in text
        assert "3 grades need a reply that is not known yet" in text
        assert "grades: 1 call, highest possible cost $0.01 with no retry" in text
        assert (output.progress.total.written, output.progress.total.planned) == (4, 4)


def test_a_call_that_does_not_stop_the_run_is_no_stop() -> None:
    start = replace(plan(("qa", 3)), cases=[("qa", "a.tone"), ("qa", "b.tone")])
    events: list[RecordEvent] = [
        start,
        CallFailed("qa", "a.tone", D(0), D(0), goes_on=True),
        CallDone("qa", "b.tone", None, CENT, CENT),
    ]
    for form in (RecordOutput, LogOutput):
        lines: list[str] = []
        output = form(lines.append)
        for event in events:
            output.show(event)
        text = re.sub(r"\x1b\[[\d;]*m", "", "\n".join(lines))
        assert re.search(r"SKIP +qa/a.tone  no recording  \$0.00", text)
        assert "STOP" not in text
        assert "✕" not in text
        assert output.progress.failed is None
        assert (output.progress.total.calls, output.progress.total.written) == (2, 1)
