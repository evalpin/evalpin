"""Tests of the hard spend cap in the record pipeline, with the local fake HTTP server (#23).

Every request goes to 127.0.0.1. Keys here are fake.
"""

from __future__ import annotations

import json
import os
import sys
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from pydantic import SecretStr

import evalpin.providers
from evalpin.config import ModelPrice, OpenAICompatibleProviderConfig
from evalpin.errors import (
    BudgetExceeded,
    EvalpinError,
    KeyMaterialError,
    LiveRulesError,
    ProviderFailure,
    UsageError,
    error_lines,
)
from evalpin.messages import Usage
from evalpin.paths import recording_path
from evalpin.providers import (
    AuthError,
    BadRequest,
    ConnectionFailed,
    MalformedResponse,
    Provider,
    ProviderError,
    RateLimited,
    RequestTimeout,
    ServerError,
    UnexpectedRedirect,
)
from evalpin.providers.openai_compat import OpenAICompatibleProvider
from evalpin.record_styled import RecordOutput
from evalpin.recordings import read_recording
from evalpin.run_record import _failed_attempt_cost, run_record

from .conftest import FakeOpenAIServer, ScriptedReply, chat_completion

if TYPE_CHECKING:
    from pathlib import Path

D = Decimal
KEY = "fake-key-for-tests"  # gitleaks:allow
ENV = {"TEST_LLM_KEY": KEY}  # gitleaks:allow
PAID = "You can pay for this call again"
NEW_CALLS = {  # what a change of these parts of the request costs
    what: f"A changed {what} makes a new call necessary for each {each}."
    for what, each in {
        "prompt": "case of the suite",
        "param": "case of the suite",
        "prompt or param": "case of the suite",
        "prompt, model, or param": "case of the suite",
        "base_url": "recording that uses it",
        "model or base_url": "recording that uses it",
    }.items()
}
WORST = D("0.0003948")  # 2 messages, 2,400 bytes, max_tokens 300, price 0.10 / 0.50


def _reply(*, usage: bool = True, prompt: int = 1000, completion: int = 100) -> ScriptedReply:
    body = chat_completion(
        "ok",
        prompt_tokens=prompt if usage else None,
        completion_tokens=completion if usage else None,
    )
    return ScriptedReply(json_body=body)


def make_project(
    root: Path,
    base_url: str,
    *,
    cases: int = 1,
    params: str = "{max_tokens: 300}",
    prices: str = "{input_per_mtok: 0.10, output_per_mtok: 0.50}",
    live: str = "",
    api_key_env: str = "TEST_LLM_KEY",
    system: str = "a" * 1000,
    user: str = "b" * 1400,
) -> Path:
    price_text = f"    prices:\n      test-model: {prices}\n" if prices else ""
    text = (
        "version: 1\nproviders:\n  llm:\n    type: openai-compatible\n"
        f"    base_url: {base_url}\n    api_key_env: {api_key_env}\n{price_text}"
    )
    if live:
        text += f"live:\n{live}"
    text += (
        "suites:\n  - name: s1\n    provider: llm\n    model: test-model\n"
        f"    params: {params}\n    prompt: prompts/s1.yaml\n    cases: cases/s1.jsonl\n"
        "    graders:\n      - {id: g, type: exact}\n"
    )
    (root / "prompts").mkdir(parents=True, exist_ok=True)
    (root / "cases").mkdir(parents=True, exist_ok=True)
    (root / "evalpin.yaml").write_text(text, encoding="utf-8")
    (root / "prompts" / "s1.yaml").write_text(
        f"messages:\n  - role: system\n    content: '{system}'\n"
        f"  - role: user\n    content: '{user}'\n",
        encoding="utf-8",
    )
    lines = "".join(
        f'{{"id": "c{i:03d}", "vars": {{}}, "expected": "x"}}\n' for i in range(1, cases + 1)
    )
    (root / "cases" / "s1.jsonl").write_text(lines, encoding="utf-8")
    return root / "evalpin.yaml"


def go(
    config: Path,
    lines: list[str],
    *,
    max_cost: Decimal | None = None,
    environ: dict[str, str] | None = None,
) -> str:
    """Run it as the command does. Return the last line: the result."""
    output = RecordOutput(lines.append)
    code = 70
    try:
        run_record(
            config=config,
            suites=(),
            max_cost=max_cost,
            max_calls=None,
            environ=ENV if environ is None else environ,
            emit=output.show,
        )
    except EvalpinError as exc:
        code = exc.exit_code
        raise
    except KeyboardInterrupt:
        code = 130
        raise
    else:
        code = 0
    finally:  # as in the command
        if output.started:
            output.finish(code)
            output.result(code)
    return lines[-1]


def recordings(root: Path) -> list[Path]:
    """Every JSON file under .evalpin: the recordings and the score file."""
    base = root / ".evalpin"
    return sorted(base.rglob("*.json")) if base.exists() else []


# 1
def test_no_cap_is_refused_before_any_request(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url)
    with pytest.raises(LiveRulesError) as exc_info:
        go(config, [])
    assert exc_info.value.exit_code == 2
    assert exc_info.value.what == "a live run needs a spend cap"
    assert exc_info.value.fix == "Use --max-cost or set live.max_cost_usd."
    assert fake_openai_server.requests == []
    assert recordings(tmp_path) == []


def test_live_max_cost_usd_alone_is_enough_to_run(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, live="  max_cost_usd: 0.01\n")
    fake_openai_server.enqueue(_reply())
    lines: list[str] = []
    result = go(config, lines)
    assert result == "result: exit 0 OK (1 of 1 recording written, 1 call, $0.00015)"
    assert lines[1] == "  highest possible cost $0.0003948 with no retry, spend cap $0.01"
    assert len(fake_openai_server.requests) == 1


def test_max_cost_flag_wins_over_the_config(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, live="  max_cost_usd: 0.01\n")
    lines: list[str] = []
    with pytest.raises(BudgetExceeded):
        go(config, lines, max_cost=D("0.0001"))
    assert "  highest possible cost $0.0003948 with no retry, spend cap $0.0001" in lines
    assert fake_openai_server.requests == []


# 2
def test_estimate_above_the_cap_stops_before_any_request(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, cases=50)
    lines: list[str] = []
    with pytest.raises(BudgetExceeded) as exc_info:
        go(config, lines, max_cost=D("0.019"))
    assert exc_info.value.exit_code == 4
    assert exc_info.value.what == "the worst-case estimate is above the spend cap"
    assert exc_info.value.fix == "Raise --max-cost or record fewer suites."
    assert "  highest possible cost $0.01974 with no retry, spend cap $0.019" in lines
    assert lines[-1] == (
        "result: exit 4 BUDGET_EXCEEDED (0 of 50 recordings written, 0 calls, $0.00)"
    )
    assert fake_openai_server.requests == []
    assert recordings(tmp_path) == []


def test_estimate_within_the_cap_runs_all_calls(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, cases=50)
    fake_openai_server.enqueue(*[_reply(usage=False)] * 50)
    lines: list[str] = []
    result = go(config, lines, max_cost=D("0.02"))
    assert "  highest possible cost $0.01974 with no retry, spend cap $0.02" in lines
    assert ", 50 calls, " in result
    assert result.endswith(", $0.01974)")
    assert len(fake_openai_server.requests) == 50
    assert "  ✓ s1  50 of 50 recordings  no usage  $0.01974" in lines


def test_estimate_equal_to_the_cap_is_within(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, cases=50)
    fake_openai_server.enqueue(*[_reply(usage=False)] * 50)
    result = go(config, [], max_cost=D("0.01974"))
    assert ", 50 calls, " in result


# 3
def test_a_timeout_costs_the_worst_case_of_the_attempt(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(
        tmp_path,
        fake_openai_server.base_url,
        live="  max_cost_usd: 0.01\n  timeout_s: 0.1\n",
    )
    fake_openai_server.enqueue(
        ScriptedReply(
            delay_s=0.3, json_body=chat_completion("x", prompt_tokens=1, completion_tokens=1)
        )
    )
    lines: list[str] = []
    with pytest.raises(ProviderFailure) as exc_info:
        go(config, lines)
    assert exc_info.value.exit_code == 5
    assert isinstance(exc_info.value.cause, RequestTimeout)
    assert "  ✕ s1/c001  no recording  $0.0003948" in lines
    assert lines[-1] == (
        "result: exit 5 PROVIDER_ERROR (0 of 1 recording written, 1 call, $0.0003948)"
    )
    assert recordings(tmp_path) == []
    assert len(fake_openai_server.requests) == 1


@pytest.mark.parametrize(
    ("error", "code"),
    [(KeyboardInterrupt, "130 INTERRUPTED"), (RuntimeError, "70 INTERNAL_ERROR")],
)
def test_an_interrupted_attempt_costs_the_worst_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[BaseException], code: str
) -> None:
    import evalpin.providers

    class Interrupted:
        closed = False

        def complete(self, _request: object) -> object:
            raise error

        def close(self) -> None:
            self.closed = True

    stub = Interrupted()
    monkeypatch.setattr(evalpin.providers, "build_provider", lambda _c, **_kw: stub)
    config = make_project(tmp_path, "http://127.0.0.1:9/v1", live="  max_cost_usd: 0.01\n")
    lines: list[str] = []
    with pytest.raises(error):
        go(config, lines)
    assert stub.closed
    assert lines[-1] == f"result: exit {code} (0 of 1 recording written, 1 call, $0.0003948)"
    assert recordings(tmp_path) == []


# 4
def test_replies_without_usage_cost_the_worst_case(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, cases=126)
    fake_openai_server.enqueue(*[_reply(usage=False)] * 126)
    lines: list[str] = []
    result = go(config, lines, max_cost=D("0.05"))
    assert ", 126 calls, " in result
    assert result.endswith(", $0.0497448)")  # 126 x 0.0003948
    assert len(fake_openai_server.requests) == 126
    written = [p for p in recordings(tmp_path) if p.name != "scores.json"]
    assert len(written) == 126
    assert lines[2].startswith("  provider llm: host 127.0.0.1")
    assert "  ✓ s1/c001  no usage  $0.0003948" in lines
    for path in written:
        assert read_recording(path).cost_usd == WORST


def test_130_cases_with_a_cap_of_0_05_are_refused_by_the_estimate(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    # 130 x 0.0003948 = 0.051324 > 0.05: the estimate rule stops the run before request 1.
    config = make_project(tmp_path, fake_openai_server.base_url, cases=130)
    with pytest.raises(BudgetExceeded) as exc_info:
        go(config, [], max_cost=D("0.05"))
    assert exc_info.value.what == "the worst-case estimate is above the spend cap"
    assert fake_openai_server.requests == []
    assert recordings(tmp_path) == []


def test_the_loop_stops_when_a_real_cost_is_above_the_estimate(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    # The estimate 3 x 0.0003948 = 0.0011844 is within the cap 0.0012. The provider reports
    # more tokens than the bound: 5,000 x 0.10 + 300 x 0.50 = 650 per 1M = 0.00065 each.
    config = make_project(tmp_path, fake_openai_server.base_url, cases=3)
    fake_openai_server.enqueue(*[_reply(prompt=5000, completion=300)] * 3)
    lines: list[str] = []
    with pytest.raises(BudgetExceeded) as exc_info:
        go(config, lines, max_cost=D("0.0012"))
    assert exc_info.value.exit_code == 4
    assert exc_info.value.what == "the spend cap is reached"
    assert exc_info.value.why == (
        "The run spent $0.0013 of $0.0012; the next call can cost up to $0.0003948"
    )
    assert exc_info.value.fix == "Run record again to continue. Use --max-cost to raise the cap."
    assert len(fake_openai_server.requests) == 2
    assert len(recordings(tmp_path)) == 2
    assert lines[-3:] == [
        "  ◷ s1  2 of 3 recordings  10000 in, 600 out  $0.0013",
        "",
        "result: exit 4 BUDGET_EXCEEDED (2 of 3 recordings written, 2 calls, $0.0013)",
    ]


def test_the_loop_stops_below_the_cap_when_the_next_call_can_pass_it(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    # Estimate 2 x 0.0003948 = 0.0007896, cap 0.0008. The first call costs more than its bound:
    # 1,000 x 0.10 + 800 x 0.50 = 0.0005. That is below the cap, but 0.0005 + 0.0003948 is not.
    config = make_project(tmp_path, fake_openai_server.base_url, cases=2)
    fake_openai_server.enqueue(*[_reply(completion=800)] * 2)
    with pytest.raises(BudgetExceeded) as exc_info:
        go(config, [], max_cost=D("0.0008"))
    assert exc_info.value.what == "the spend cap is reached"
    assert exc_info.value.why == (
        "The run spent $0.0005 of $0.0008; the next call can cost up to $0.0003948"
    )
    assert len(fake_openai_server.requests) == 1


def test_a_cap_of_29_digits_runs(tmp_path: Path, fake_openai_server: FakeOpenAIServer) -> None:
    config = make_project(
        tmp_path, fake_openai_server.base_url, live=f"  max_cost_usd: {'9' * 29}\n"
    )
    fake_openai_server.enqueue(_reply())
    lines: list[str] = []
    assert ", 1 call, " in go(config, lines)
    assert lines[1] == f"  highest possible cost $0.0003948 with no retry, spend cap ${'9' * 29}.00"


@pytest.mark.parametrize(
    ("key", "user"),
    [
        (KEY, f"my key is {KEY}"),  # the prompt
        ("test", "hi"),  # a part of the model name test-model
        ("c001", "hi"),  # the case id, which is the name of the file
        ("input_tokens", "hi"),  # a field name of every recording
    ],
)
def test_a_key_that_every_recording_would_hold_costs_no_call(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer, key: str, user: str
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, user=user)
    lines: list[str] = []
    with pytest.raises(LiveRulesError) as exc_info:
        go(config, lines, max_cost=D("0.01"), environ={"TEST_LLM_KEY": key})
    assert exc_info.value.exit_code == 2
    assert key not in str(exc_info.value)
    assert fake_openai_server.requests == []
    assert lines == []
    assert not (tmp_path / ".evalpin").exists()


def test_an_error_in_the_plan_does_not_show_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def bad(_material: object) -> str:
        raise KeyMaterialError(f"'text {KEY}' has a lone surrogate")

    monkeypatch.setattr("evalpin.run_check.request_key", bad)
    with pytest.raises(KeyMaterialError) as exc_info:
        go(make_project(tmp_path, "http://127.0.0.1:9/v1"), [])
    assert "'text ***' has a lone surrogate" in str(exc_info.value)
    assert KEY not in str(exc_info.value)


@pytest.mark.parametrize(
    ("blocker", "is_dir", "what"),
    [
        ("recordings/s1/c002.json", True, "recording .evalpin/recordings/s1/c002.json"),
        ("recordings/s1", False, "recording .evalpin/recordings/s1/c001.json"),
        ("scores.json", True, "score file .evalpin/scores.json"),
    ],
)
def test_a_file_that_cannot_be_written_costs_no_call(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer, blocker: str, is_dir: bool, what: str
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, cases=2)
    path = tmp_path / ".evalpin" / blocker
    path.parent.mkdir(parents=True)
    if is_dir:
        path.mkdir()
    else:
        path.write_text("x", encoding="utf-8")
    with pytest.raises(UsageError) as exc_info:
        go(config, [], max_cost=D("0.01"))
    assert exc_info.value.exit_code == 2
    assert exc_info.value.what == f"cannot write the {what}"
    assert fake_openai_server.requests == []


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="root and Windows can write to a read-only folder",
)
def test_a_read_only_folder_costs_no_call(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url)
    folder = tmp_path / ".evalpin" / "recordings" / "s1"
    folder.mkdir(parents=True)
    folder.chmod(0o500)
    try:
        with pytest.raises(UsageError, match=r"cannot write the recording"):
            go(config, [], max_cost=D("0.01"))
    finally:
        folder.chmod(0o700)
    assert fake_openai_server.requests == []
    assert list(folder.iterdir()) == []


def test_the_call_cap_still_wins(tmp_path: Path, fake_openai_server: FakeOpenAIServer) -> None:
    config = make_project(
        tmp_path, fake_openai_server.base_url, cases=3, live="  max_calls: 1\n  max_cost_usd: 1\n"
    )
    fake_openai_server.enqueue(_reply())
    with pytest.raises(BudgetExceeded) as exc_info:
        go(config, [])
    assert exc_info.value.what == "the call cap is reached"
    assert len(fake_openai_server.requests) == 1


# 5
def test_usage_sets_the_cost_and_maps_prompt_tokens_to_input(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url)
    fake_openai_server.enqueue(_reply(prompt=1000, completion=100))
    lines: list[str] = []
    go(config, lines, max_cost=D("0.01"))
    recording = read_recording(recording_path(tmp_path, "s1", "c001"))
    assert recording.cost_usd == D("0.00015")
    assert recording.usage is not None
    assert (recording.usage.input_tokens, recording.usage.output_tokens) == (1000, 100)
    assert "  ✓ s1/c001  1000 in, 100 out  $0.00015" in lines
    assert "  ✓ s1  1 of 1 recording  1000 in, 100 out  $0.00015" in lines


# 6
def test_http_500_keeps_the_first_recording_and_the_next_run_records_the_rest(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    live = "  retries: 0\n"
    config = make_project(tmp_path, fake_openai_server.base_url, cases=2, live=live)
    fake_openai_server.enqueue(_reply(), ScriptedReply(status=500, json_body={"error": "boom"}))
    lines: list[str] = []
    with pytest.raises(ProviderFailure) as exc_info:
        go(config, lines, max_cost=D("0.01"))
    assert exc_info.value.exit_code == 5
    assert isinstance(exc_info.value.cause, ServerError)
    assert [p.name for p in recordings(tmp_path)] == ["c001.json"]
    # 0.00015 for the first call + 0.0003948 worst case for the 500
    assert "  ✕ s1/c002  no recording  $0.0003948" in lines
    assert lines[-4:] == [
        "  ✕ s1  1 of 2 recordings  1000 in, 100 out  $0.0005448",
        "    s1/c002 has no recording. The total has $0.0003948 for this case.",
        "",
        "result: exit 5 PROVIDER_ERROR (1 of 2 recordings written, 2 calls, $0.0005448)",
    ]
    fake_openai_server.enqueue(_reply())
    lines2: list[str] = []
    result = go(config, lines2, max_cost=D("0.01"))
    assert ", 1 call, " in result
    assert "(1 of 1 recording written, " in result
    assert len(fake_openai_server.requests) == 3
    assert [p.name for p in recordings(tmp_path)] == ["c001.json", "c002.json", "scores.json"]


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, AuthError), (403, AuthError), (404, BadRequest), (429, RateLimited)],
)
def test_auth_and_rate_limit_errors_cost_nothing(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer, status: int, error: type[Exception]
) -> None:
    live = "  retries: 0\n"
    config = make_project(tmp_path, fake_openai_server.base_url, cases=2, live=live)
    fake_openai_server.enqueue(ScriptedReply(status=status, json_body={"error": {"message": "no"}}))
    lines: list[str] = []
    with pytest.raises(ProviderFailure) as exc_info:
        go(config, lines, max_cost=D("0.01"))
    assert exc_info.value.exit_code == 5
    assert isinstance(exc_info.value.cause, error)
    key = "Check the API key in the environment variable that providers.llm.api_key_env names. "
    model = "Correct the model or base_url in the config. "
    first = {401: key, 403: key, 404: model}.get(status, "")
    last = f" {NEW_CALLS['model or base_url']}" if status == 404 else ""
    assert exc_info.value.fix == f"{first}Run record again to continue.{last}"
    assert len(fake_openai_server.requests) == 1
    assert lines[-1] == ("result: exit 5 PROVIDER_ERROR (0 of 2 recordings written, 1 call, $0.00)")
    assert recordings(tmp_path) == []


@pytest.mark.parametrize("status", [302, 402, 413, 422, 501])
def test_every_other_status_costs_the_worst_case(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer, status: int
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url)
    fake_openai_server.enqueue(ScriptedReply(status=status, json_body={"error": {"message": "no"}}))
    lines: list[str] = []
    with pytest.raises(ProviderFailure) as exc_info:
        go(config, lines, max_cost=D("0.01"))
    assert exc_info.value.exit_code == 5
    assert len(fake_openai_server.requests) == 1
    assert lines[-1].endswith("(0 of 1 recording written, 1 call, $0.0003948)")


def _cost_text(*, paid: bool, changed: str) -> str:
    """Return the last sentence of a message, with the cost of a new run."""
    change = NEW_CALLS.get(changed, "")
    if not paid:
        return change
    return f"{PAID}, and a{change[1:]}" if change else f"{PAID}."


REQUEST = "Correct or remove the case, or correct the model, the params, or the prompt. "


@pytest.mark.parametrize(
    ("status", "step", "changed"),
    [
        (302, "Correct base_url in the config. ", "base_url"),
        (405, "Correct the model or base_url in the config. ", "model or base_url"),
        (501, "Correct the model or base_url in the config. ", "model or base_url"),
        (400, REQUEST, "prompt, model, or param"),
        (413, REQUEST, "prompt, model, or param"),
        (422, REQUEST, "prompt, model, or param"),
        (402, "Look for this status in the docs of the provider. ", ""),
        (408, "", ""),
        (500, "", ""),
    ],
)
def test_the_next_step_after_a_status_names_the_step_and_its_cost(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer, status: int, step: str, changed: str
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, live="  retries: 0\n")
    fake_openai_server.enqueue(ScriptedReply(status=status, json_body={"error": {"message": "no"}}))
    with pytest.raises(ProviderFailure) as exc_info:
        go(config, [], max_cost=D("0.01"))
    cost = _cost_text(paid=status != 400, changed=changed)
    assert exc_info.value.fix == f"{step}Run record again to continue. {cost}"


def _choice(message: object, finish_reason: str) -> bytes:
    usage = {"prompt_tokens": 1000, "completion_tokens": 100}
    choice = {"message": message, "finish_reason": finish_reason}
    return json.dumps({"choices": [choice], "usage": usage}).encode()


REFUSED = _choice({"content": None, "refusal": "No."}, "stop")
CUT = _choice({"content": None}, "length")
NOT_THE_CASE = "Remove the case, or change the prompt. "
RAISE = "Raise the output limit (max_tokens or max_completion_tokens) of the suite. "
URL = "Check base_url in the config. "


@pytest.mark.parametrize(
    ("body", "step", "changed", "cost"),
    [
        (REFUSED, NOT_THE_CASE, "prompt", "$0.00015"),
        (_choice({"refusal": "No."}, "stop"), NOT_THE_CASE, "prompt", "$0.00015"),
        (CUT, RAISE, "param", "$0.00015"),
        (_choice({"content": ["a"]}, "stop"), URL, "base_url", "$0.00015"),
        (_choice(None, "stop"), URL, "base_url", "$0.00015"),
        (b"<html>Sign in</html>", URL, "base_url", "$0.0003948"),
        (b'{"error": null}', URL, "base_url", "$0.0003948"),
        (b'{"error": {"message": "model overloaded"}}', "", "", "$0.0003948"),
        (b'{"error": "model overloaded", "choices": []}', "", "", "$0.0003948"),
    ],
)
def test_after_a_reply_with_no_text_the_message_names_the_step_and_its_cost(
    tmp_path: Path,
    fake_openai_server: FakeOpenAIServer,
    body: bytes,
    step: str,
    changed: str,
    cost: str,
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url)
    fake_openai_server.enqueue(ScriptedReply(raw_body=body))
    lines: list[str] = []
    with pytest.raises(ProviderFailure) as exc_info:
        go(config, lines, max_cost=D("0.01"))
    text = _cost_text(paid=True, changed=changed)
    assert exc_info.value.fix == f"{step}Run record again to continue. {text}"
    assert lines[-1].endswith(f"(0 of 1 recording written, 1 call, {cost})")


@pytest.mark.parametrize("bad", [True, False])
def test_the_next_step_after_a_failed_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, bad: bool
) -> None:
    def fail(_self: object, _request: object) -> None:
        raise ConnectionFailed("connection failed to api.openai.com", bad_certificate=bad)

    monkeypatch.setattr(OpenAICompatibleProvider, "complete", fail)
    config = make_project(tmp_path, "https://api.openai.com/v1")
    with pytest.raises(ProviderFailure) as exc_info:
        go(config, [], max_cost=D("0.01"))
    # With a certificate that is not valid, the request did not go out.
    step = "Correct base_url, or the certificate of the host. " if bad else ""
    cost = _cost_text(paid=not bad, changed="base_url" if bad else "")
    assert exc_info.value.fix == f"{step}Run record again to continue. {cost}"


@pytest.mark.parametrize(
    ("bad", "change", "calls"),
    [
        (ScriptedReply(raw_body=REFUSED), {}, 1),
        (ScriptedReply(raw_body=REFUSED), {"cases": 3}, 0),
        (ScriptedReply(raw_body=REFUSED), {"user": "short"}, 4),
        (ScriptedReply(raw_body=CUT), {"params": "{max_tokens: 400}"}, 4),
        (ScriptedReply(raw_body=b"<html>"), {"base_url": "/v2"}, 4),
        (ScriptedReply(status=302), {"base_url": "/v2"}, 4),
        (ScriptedReply(status=404), {"base_url": "/v2"}, 4),
        (ScriptedReply(status=400), {}, 1),
        (ScriptedReply(status=400), {"cases": 3}, 0),
        (ScriptedReply(status=400), {"params": "{max_tokens: 300, top_p: 0.5}"}, 4),
        (ScriptedReply(status=422), {"user": "short"}, 4),
        (ScriptedReply(status=408), {}, 1),
    ],
)
def test_the_message_says_how_many_calls_the_named_step_makes(
    tmp_path: Path,
    fake_openai_server: FakeOpenAIServer,
    bad: ScriptedReply,
    change: dict[str, Any],
    calls: int,
) -> None:
    """Three cases have a recording, and the last one failed. Then a person does what the message says."""
    url = fake_openai_server.base_url
    config = make_project(tmp_path, url, cases=4)
    for reply in (_reply(), _reply(), _reply(), bad):
        fake_openai_server.enqueue(reply)
    with pytest.raises(ProviderFailure) as exc_info:
        go(config, [], max_cost=D("0.01"))
    fix = exc_info.value.fix or ""
    assert len(fake_openai_server.requests) == 4
    # Only a change that is in the request of each case makes all calls again.
    assert calls < 4 or " makes a new call necessary for each " in fix
    if change == {"cases": 3}:
        assert fix.startswith(("Remove the case", "Correct or remove the case"))
    new = {"base_url": url, "cases": 4, **change}
    if "base_url" in change:
        new["base_url"] = url + change["base_url"]
    make_project(tmp_path, new.pop("base_url"), **new)
    for _ in range(calls):
        fake_openai_server.enqueue(_reply())
    go(config, [], max_cost=D("0.01"))
    assert len(fake_openai_server.requests) == 4 + calls


def test_a_long_response_format_is_in_the_estimate(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    schema = "{type: json_schema, json_schema: {name: " + "n" * 5000 + "}}"
    config = make_project(
        tmp_path,
        fake_openai_server.base_url,
        params=f"{{max_tokens: 300, response_format: {schema}}}",
    )
    with pytest.raises(BudgetExceeded) as exc_info:
        go(config, [], max_cost=D("0.0005"))  # the messages alone cost at most 0.0003948
    assert exc_info.value.exit_code == 4
    assert fake_openai_server.requests == []


# 7
def test_a_host_that_is_not_allowed_is_refused_before_any_request(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, "https://llm.example.com/v1", live="  max_cost_usd: 0.01\n")
    with pytest.raises(LiveRulesError) as exc_info:
        go(config, [])
    assert exc_info.value.exit_code == 2
    assert "llm.example.com" in str(exc_info.value)
    assert "EVALPIN_ALLOWED_HOSTS" in str(exc_info.value)
    assert fake_openai_server.requests == []


def test_an_allowed_host_passes_the_host_rule(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, "https://llm.example.com/v1", live="  max_cost_usd: 0.01\n")
    # No key variable: the next rule stops the run, so no network is used.
    with pytest.raises(LiveRulesError) as exc_info:
        go(config, [], environ={"EVALPIN_ALLOWED_HOSTS": "llm.example.com"})
    text = str(exc_info.value)
    assert "providers.llm.api_key_env" in text
    assert "EVALPIN_ALLOWED_HOSTS" not in text
    assert fake_openai_server.requests == []


# 8
@pytest.mark.parametrize(
    ("case", "expected_text"),
    [
        ("no_max_tokens", "max_tokens"),
        ("max_tokens_zero", "max_tokens"),
        ("no_price", "no price"),
        ("missing_key", "providers.llm.api_key_env"),
        ("empty_key", "providers.llm.api_key_env"),
        ("non_ascii_key", "providers.llm.api_key_env"),
        ("space_key", "providers.llm.api_key_env"),
    ],
)
def test_each_other_live_rule_stops_the_run_and_never_shows_the_key(
    tmp_path: Path,
    fake_openai_server: FakeOpenAIServer,
    case: str,
    expected_text: str,
) -> None:
    secret_ascii = "bad key with space"  # gitleaks:allow  # noqa: S105
    secret_utf8 = "clé-secrète-xyz"  # gitleaks:allow  # noqa: S105
    environ = dict(ENV)
    params = "{max_tokens: 300}"
    prices = "{input_per_mtok: 0.10, output_per_mtok: 0.50}"
    secret = ""
    if case == "no_max_tokens":
        params = "{temperature: 0}"
    elif case == "max_tokens_zero":
        params = "{max_tokens: 0}"
    elif case == "no_price":
        prices = ""
    elif case == "missing_key":
        environ = {}
    elif case == "empty_key":
        environ = {"TEST_LLM_KEY": ""}
    elif case == "non_ascii_key":
        environ = {"TEST_LLM_KEY": secret_utf8}
        secret = secret_utf8
    else:
        environ = {"TEST_LLM_KEY": secret_ascii}
        secret = secret_ascii
    config = make_project(
        tmp_path,
        fake_openai_server.base_url,
        params=params,
        prices=prices,
        live="  max_cost_usd: 0.01\n",
    )
    lines: list[str] = []
    with pytest.raises(LiveRulesError) as exc_info:
        go(config, lines, environ=environ)
    assert exc_info.value.exit_code == 2
    text = str(exc_info.value)
    assert expected_text in text
    if secret:
        assert secret not in text
        assert all(secret not in line for line in lines)
    assert fake_openai_server.requests == []
    assert lines == []
    assert recordings(tmp_path) == []


@pytest.mark.parametrize("key", ["!key", "key~"])
def test_a_key_can_have_each_printable_character(
    key: str, tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    """``!`` and ``~`` are the first and the last one."""
    config = make_project(tmp_path, fake_openai_server.base_url)
    fake_openai_server.enqueue(_reply())
    go(config, [], max_cost=D("0.01"), environ={"TEST_LLM_KEY": key})
    assert fake_openai_server.requests[0].headers["authorization"] == f"Bearer {key}"


# Python reads a byte that is not UTF-8 from the environment as a lone surrogate, here 0xFF.
@pytest.mark.parametrize("key", ["key\x7f", " key", "key\udcff"])
def test_a_key_with_a_character_that_is_not_printable_makes_no_request(
    key: str, tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url)
    with pytest.raises(LiveRulesError, match="printable ASCII characters only"):
        go(config, [], max_cost=D("0.01"), environ={"TEST_LLM_KEY": key})
    assert fake_openai_server.requests == []


# 9
def test_the_provider_line_comes_before_the_first_progress_line(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, cases=2)
    fake_openai_server.enqueue(_reply(), _reply())
    lines: list[str] = []
    go(config, lines, max_cost=D("0.01"))
    assert lines[0] == "evalpin record  2 calls"
    assert lines[1].startswith("  highest possible cost ")
    assert lines[2] == "  provider llm: host 127.0.0.1, key from providers.llm.api_key_env"
    assert lines[3] == ""
    assert lines[4].startswith("  ✓ s1/c001  ")
    assert sum(line.startswith("  provider ") for line in lines) == 1
    assert KEY not in "\n".join(lines)


def test_a_value_pasted_into_api_key_env_is_not_shown(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    pasted = "pasted_0123456789"  # looks like the name of a variable
    config = make_project(tmp_path, fake_openai_server.base_url, api_key_env=pasted)
    lines: list[str] = []
    for value in (None, "", "not printable \n"):
        with pytest.raises(LiveRulesError) as info:
            go(config, lines, max_cost=D("0.01"), environ={} if value is None else {pasted: value})
        assert pasted not in "\n".join(error_lines(info.value))
    fake_openai_server.enqueue(_reply())
    go(config, lines, max_cost=D("0.01"), environ={pasted: KEY})
    assert lines
    assert pasted not in "\n".join(lines)


# 10
def _price() -> ModelPrice:
    return ModelPrice.model_construct(input_per_mtok=D("0.10"), output_per_mtok=D("0.50"))


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (ServerError("x", status_code=500), WORST),
        (ServerError("x", status_code=503), WORST),
        (ServerError("x"), WORST),
        (BadRequest("x", status_code=501), WORST),
        (BadRequest("x", status_code=400), D(0)),
        (BadRequest("x", status_code=404), D(0)),
        (BadRequest("x", status_code=402), WORST),
        (BadRequest("x", status_code=413), WORST),
        (BadRequest("x", status_code=422), WORST),
        (BadRequest("x"), WORST),
        (RateLimited("x", status_code=429), D(0)),
        (RateLimited("x"), WORST),
        (RateLimited("x", status_code=503), WORST),
        (AuthError("x", status_code=401), D(0)),
        (AuthError("x", status_code=403), D(0)),
        (AuthError("x"), WORST),
        (UnexpectedRedirect("x", status_code=302), WORST),
        (UnexpectedRedirect("x"), WORST),
        (RequestTimeout("x"), WORST),
        (RequestTimeout("x", status_code=408), WORST),
        (ConnectionFailed("x"), WORST),
        (MalformedResponse("x", usage=Usage(1000, 100), status_code=200), D("0.00015")),
        (MalformedResponse("x", usage=None, status_code=200), WORST),
        (MalformedResponse("x"), WORST),
        (ProviderError("x"), WORST),
    ],
    ids=lambda v: (
        f"{type(v).__name__}-{getattr(v, 'status_code', '')}"
        if isinstance(v, Exception)
        else str(v)
    ),
)
def test_failed_attempt_cost(exc: ProviderError, expected: Decimal) -> None:
    assert _failed_attempt_cost(exc, WORST, _price()) == expected


# 11
def test_the_request_body_is_model_messages_and_exactly_the_config_params(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer
) -> None:
    config = make_project(
        tmp_path,
        fake_openai_server.base_url,
        params="{max_tokens: 300, seed: 7, temperature: 0.5}",
        system="You are terse.",
        user="Say hi.",
    )
    fake_openai_server.enqueue(_reply())
    go(config, [], max_cost=D("0.01"))
    (request,) = fake_openai_server.requests
    assert request.method == "POST"
    assert request.path == "/v1/chat/completions"
    assert request.json() == {
        "model": "test-model",
        "messages": [
            {"role": "system", "content": "You are terse."},
            {"role": "user", "content": "Say hi."},
        ],
        "max_tokens": 300,
        "seed": 7,
        "temperature": 0.5,
    }
    assert json.loads(request.body).keys() == {
        "model",
        "messages",
        "max_tokens",
        "seed",
        "temperature",
    }


def capture_bodies(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """Send each request to a mocked transport. Return the list that gets the bytes of each body."""
    bodies: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        reply = json.dumps(chat_completion("ok", prompt_tokens=5, completion_tokens=1))
        return httpx.Response(200, stream=httpx.ByteStream(reply.encode()))

    def build(config: OpenAICompatibleProviderConfig, *, environ: dict[str, str]) -> Provider:
        return OpenAICompatibleProvider(
            base_url=config.base_url,
            api_key=SecretStr(KEY),
            environ=environ,
            transport=httpx.MockTransport(handler),
        )

    monkeypatch.setattr(evalpin.providers, "build_provider", build)
    return bodies


def test_the_sent_text_is_the_hashed_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two configs with one request key send the same bytes: the normalized form."""
    bodies = capture_bodies(monkeypatch)
    raw: dict[str, Any] = {
        "model": "mode\u0301le",
        "params": {
            "max_tokens": 300,
            "temperature": 1.0,
            "cle\u0301": 2,
            "stop": ["a\r\nb", "e\u0301"],
            "metadata": {"z": "x\r\ny", "cafe\u0301": "1", "a": True},
        },
    }
    normalized: dict[str, Any] = {
        "model": "mod\u00e9le",
        "params": {
            "max_tokens": 300,
            "temperature": 1,
            "cl\u00e9": 2,
            "stop": ["a\nb", "\u00e9"],
            "metadata": {"z": "x\ny", "caf\u00e9": "1", "a": True},
        },
    }
    keys = []
    for name, value in (("raw", raw), ("normalized", normalized)):
        root = tmp_path / name
        config = make_project(root, "http://127.0.0.1:1/v1", params=json.dumps(value["params"]))
        text = config.read_text(encoding="utf-8").replace("test-model", json.dumps(value["model"]))
        config.write_text(text, encoding="utf-8")
        go(config, [], max_cost=D("0.01"))
        keys.append(read_recording(recording_path(root, "s1", "c001")).request_key)
    assert keys[0] == keys[1]
    assert bodies[0] == bodies[1]
    sent = json.loads(bodies[0])
    del sent["messages"]
    assert sent == {"model": normalized["model"], **normalized["params"]}
    assert list(sent["metadata"]) == ["z", "caf\u00e9", "a"]  # the order of the config stays


def test_the_body_has_the_text_of_object_params(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order of keys in the request key is the order of keys that the provider gets (#8)."""
    bodies = capture_bodies(monkeypatch)
    schema = '{"type": "object", "properties": {%s}}'
    reasoning, answer = '"reasoning": {"type": "string"}', '"answer": {"maxLength": 9.0}'
    recordings = []
    for name, order in (("one", (reasoning, answer)), ("two", (answer, reasoning))):
        response_format = (
            '{"type": "json_schema", "json_schema": {"name": "cafe\u0301\\r\\n", "schema": '
            + schema % ", ".join(order)
            + "}}"
        )
        params = (
            '{"zz": [[{"z": 1.0, "a": null}]], "max_tokens": 300, "stop": ["x"], '
            f'"response_format": {response_format}}}'
        )
        config = make_project(tmp_path / name, "http://127.0.0.1:1/v1", params=params)
        go(config, [], max_cost=D("0.01"))
        recordings.append(read_recording(recording_path(tmp_path / name, "s1", "c001")))
    assert recordings[0].request_key != recordings[1].request_key
    assert bodies[0] != bodies[1]
    for body, recording in zip(bodies, recordings, strict=True):
        texts = recording.key_material["object_params"]
        assert isinstance(texts, dict)
        assert list(texts) == ["response_format", "zz"]
        for param, text in texts.items():
            assert body.count(f'"{param}":{text}'.encode()) == 1
    assert (
        b'"response_format":{"type":"json_schema","json_schema":{"name":"caf\xc3\xa9\\n",'
        b'"schema":{"type":"object","properties":{"reasoning":{"type":"string"},'
        b'"answer":{"maxLength":9}}}}}'
    ) in bodies[0]
