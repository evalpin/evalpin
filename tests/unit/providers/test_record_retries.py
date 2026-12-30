"""Tests for the retries of ``record`` and their cost (#94). The server is local, and no test waits.

The worst case of one attempt is $0.0003948 (WORST), and a good reply costs $0.00015.
"""

from __future__ import annotations

import signal
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from evalpin import cli
from evalpin.errors import BudgetExceeded, ProviderFailure
from evalpin.ledger import usd

from .conftest import ScriptedReply
from .test_record_live import KEY, WORST, _reply, go, make_project

if TYPE_CHECKING:
    from pathlib import Path

    from .conftest import FakeOpenAIServer

D = Decimal
CAP = "  max_cost_usd: 1\n"


def status(code: int) -> ScriptedReply:
    return ScriptedReply(status=code, json_body={"error": {"message": "no"}})


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Return the waits of the run, in seconds."""
    seconds: list[float] = []
    monkeypatch.setattr("evalpin.run_record._sleep", seconds.append)
    return seconds


def test_two_times_429_and_then_a_reply_gives_a_recording(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer, waits: list[float]
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, live=CAP)
    fake_openai_server.enqueue(status(429), status(429), _reply())
    lines: list[str] = []
    go(config, lines)
    assert waits == [2, 4]
    assert len(fake_openai_server.requests) == 3
    assert lines[4:7] == [
        "RETRY  s1/c001  HTTP 429, retry 1 of 3 in 2 s  $0.00",
        "RETRY  s1/c001  HTTP 429, retry 2 of 3 in 4 s  $0.00",
        "DONE   s1/c001  1000 in, 100 out  $0.00015",
    ]
    assert lines[-1] == "result: exit 0 OK (1 of 1 recording written, 3 calls, $0.00015)"


@pytest.mark.parametrize("code", [500, 502, 503, 504, 529])
def test_each_failed_attempt_with_5xx_adds_its_worst_case(
    code: int, tmp_path: Path, fake_openai_server: FakeOpenAIServer, waits: list[float]
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, live=CAP)
    fake_openai_server.enqueue(status(code), status(code), _reply())
    result = go(config, [])
    assert result.endswith(f", 3 calls, {usd(2 * WORST + D('0.00015'))})")
    assert waits == [2, 4]


@pytest.mark.parametrize("code", [302, 400, 401, 403, 404, 408, 422, 501])
def test_each_other_status_stops_the_run(
    code: int, tmp_path: Path, fake_openai_server: FakeOpenAIServer, waits: list[float]
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, live=CAP)
    fake_openai_server.enqueue(status(code))
    with pytest.raises(ProviderFailure):
        go(config, [])
    assert len(fake_openai_server.requests) == 1
    assert waits == []


@pytest.mark.parametrize(
    "reply",
    [
        ScriptedReply(drop_connection=True),
        ScriptedReply(delay_s=5),
        ScriptedReply(raw_body=b"not JSON"),
    ],
    ids=["connection", "timeout", "body"],
)
def test_an_attempt_with_no_usable_answer_is_not_made_again(
    reply: ScriptedReply, tmp_path: Path, fake_openai_server: FakeOpenAIServer, waits: list[float]
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, live=CAP + "  timeout_s: 0.5\n")
    fake_openai_server.enqueue(reply)
    lines: list[str] = []
    with pytest.raises(ProviderFailure):
        go(config, lines)
    assert len(fake_openai_server.requests) == 1
    assert waits == []
    assert lines[-1].endswith("(0 of 1 recording written, 1 call, $0.0003948)")


@pytest.mark.parametrize(
    ("reply", "max_cost", "max_calls"),
    [
        (ScriptedReply(drop_connection=True), WORST, 100),  # it adds the worst case to the cost
        (status(401), D(1), 1),
    ],
    ids=["spend cap", "call cap"],
)
def test_a_failure_at_the_cap_is_still_the_error_of_the_provider(
    reply: ScriptedReply,
    max_cost: Decimal,
    max_calls: int,
    tmp_path: Path,
    fake_openai_server: FakeOpenAIServer,
) -> None:
    """A higher cap does not help here, so exit 4 would send the user the wrong way."""
    live = f"  max_calls: {max_calls}\n"
    config = make_project(tmp_path, fake_openai_server.base_url, live=live)
    fake_openai_server.enqueue(reply)
    lines: list[str] = []
    with pytest.raises(ProviderFailure):
        go(config, lines, max_cost=max_cost)
    assert lines[-1].startswith("result: exit 5 PROVIDER_ERROR (0 of 1 recording written, 1 call, ")


def test_each_retry_line_has_only_the_cost_of_its_attempt(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, live=CAP)
    fake_openai_server.enqueue(status(500), status(500), _reply())
    lines: list[str] = []
    go(config, lines)
    assert lines[4:6] == [
        "RETRY  s1/c001  HTTP 500, retry 1 of 3 in 2 s  $0.0003948",
        "RETRY  s1/c001  HTTP 500, retry 2 of 3 in 4 s  $0.0003948",
    ]


@pytest.mark.parametrize(
    ("retries", "expected"),
    [(None, [2, 4, 8]), (0, []), (1, [2]), (10, [2, 4, 8, 16, 30, 30, 30, 30, 30, 30])],
)
def test_the_run_stops_after_the_last_retry(
    retries: int | None,
    expected: list[float],
    tmp_path: Path,
    fake_openai_server: FakeOpenAIServer,
    waits: list[float],
) -> None:
    live = CAP if retries is None else f"{CAP}  retries: {retries}\n"
    config = make_project(tmp_path, fake_openai_server.base_url, cases=2, live=live)
    fake_openai_server.enqueue(*[status(503)] * 20)
    lines: list[str] = []
    with pytest.raises(ProviderFailure) as info:
        go(config, lines)
    attempts = len(expected) + 1
    assert waits == expected
    assert len(fake_openai_server.requests) == attempts
    assert info.value.why == "HTTP 503 from 127.0.0.1: no"
    assert sum(line.startswith("RETRY ") for line in lines) == len(expected)
    assert "STOP   s1/c001  no recording  $0.0003948" in lines
    calls = "1 call" if attempts == 1 else f"{attempts} calls"
    assert lines[-1] == (
        "result: exit 5 PROVIDER_ERROR "
        f"(0 of 2 recordings written, {calls}, ${(attempts * WORST).normalize():f})"
    )


@pytest.mark.parametrize(
    ("cap", "attempts"),
    [("0.0003948", 1), ("0.0007895", 1), ("0.0007896", 2), ("0.0011843", 2), ("0.0011844", 3)],
)
def test_the_spend_cap_holds_for_all_attempts_together(
    cap: str,
    attempts: int,
    tmp_path: Path,
    fake_openai_server: FakeOpenAIServer,
    waits: list[float],
) -> None:
    """The caps are 1, 2, and 3 times the worst case, and one ten-millionth below 2 and 3."""
    config = make_project(tmp_path, fake_openai_server.base_url, live="  retries: 10\n")
    fake_openai_server.enqueue(*[status(500)] * 20)
    lines: list[str] = []
    with pytest.raises(BudgetExceeded) as info:
        go(config, lines, max_cost=D(cap))
    assert len(fake_openai_server.requests) == attempts
    assert attempts * WORST <= D(cap)
    assert len(waits) == attempts - 1  # no wait before a stop
    assert info.value.what == "the spend cap is reached"
    assert info.value.why is not None
    assert info.value.why.startswith("HTTP 500 from 127.0.0.1: no; the run spent $")
    calls = "1 call" if attempts == 1 else f"{attempts} calls"
    assert f"(0 of 1 recording written, {calls}, " in lines[-1]


def test_the_retries_of_one_case_take_from_the_cap_of_the_next_cases(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    """The cap is the estimate of 3 cases. 2 failures and 1 reply leave no room for case 2."""
    config = make_project(tmp_path, fake_openai_server.base_url, cases=3)
    fake_openai_server.enqueue(status(500), status(500), _reply(usage=False), _reply())
    with pytest.raises(BudgetExceeded):
        go(config, [], max_cost=3 * WORST)
    assert len(fake_openai_server.requests) == 3


def test_the_call_cap_counts_each_attempt(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer, waits: list[float]
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, live=CAP + "  max_calls: 2\n")
    fake_openai_server.enqueue(*[status(429)] * 5)
    with pytest.raises(BudgetExceeded) as info:
        go(config, [])
    assert info.value.what == "the call cap is reached"
    assert info.value.why == "HTTP 429 from 127.0.0.1: no; the run made 2 of 2 calls"
    assert len(fake_openai_server.requests) == 2
    assert waits == [2]


def test_ctrl_c_in_a_wait_stops_the_run_and_keeps_the_recordings(
    tmp_path: Path,
    fake_openai_server: FakeOpenAIServer,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("TEST_LLM_KEY", KEY)
    monkeypatch.setattr(
        "evalpin.run_record._sleep", lambda _seconds: signal.raise_signal(signal.SIGINT)
    )
    config = make_project(tmp_path, fake_openai_server.base_url, cases=2, live=CAP)
    fake_openai_server.enqueue(_reply(), status(500), _reply())
    assert cli.main(["record", "--config", str(config)]) == 130
    captured = capsys.readouterr()
    assert captured.err == "interrupted\n"
    assert captured.out.splitlines()[-1] == (  # 0.00015 + 0.0003948, and no third call
        "result: exit 130 INTERRUPTED (1 of 2 recordings written, 2 calls, $0.0005448)"
    )
    assert len(fake_openai_server.requests) == 2
    assert (tmp_path / ".evalpin/recordings/s1/c001.json").is_file()
