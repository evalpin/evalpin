"""Tests for the worst-case estimator and the ledger (EG-026 part 1, EG-036)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from evalpin.config import ModelPrice
from evalpin.ledger import (
    TOKENS_PER_MESSAGE,
    TOKENS_PER_REQUEST,
    Ledger,
    StopReason,
    cost_usd,
    output_token_bound,
    response_format_tokens,
    usage_cost,
    worst_case_cost,
    worst_case_input_tokens,
)
from evalpin.messages import JsonValue, Message, ProviderRequest, Usage

D = Decimal
PRICE = ModelPrice.model_construct(input_per_mtok=D("0.10"), output_per_mtok=D("0.50"))


def _req(params: dict[str, JsonValue]) -> ProviderRequest:
    # 2 messages, 2,400 UTF-8 bytes in total
    messages = (Message("system", "a" * 1000), Message("user", "b" * 1400))
    return ProviderRequest("m", messages, params, 30.0)


def test_constants() -> None:
    assert TOKENS_PER_MESSAGE == 16
    assert TOKENS_PER_REQUEST == 16


def test_input_tokens_golden() -> None:
    assert worst_case_input_tokens(_req({}).messages) == 2400 + 2 * 16 + 16 == 2448
    assert worst_case_input_tokens([]) == 16


@pytest.mark.parametrize(
    ("text", "n_bytes"),
    [("abc", 3), ("\u00e9\u00e9", 4), ("\u20ac\u20ac", 6), ("\U0001f600\U0001f600", 8)],
)
def test_input_tokens_count_utf8_bytes(text: str, n_bytes: int) -> None:
    assert worst_case_input_tokens([Message("user", text)]) == n_bytes + 32


def test_input_tokens_several_messages() -> None:
    msgs = [Message("system", "ab"), Message("user", "\u20ac"), Message("assistant", "")]
    assert worst_case_input_tokens(msgs) == 2 + 3 + 0 + 3 * 16 + 16


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"max_tokens": 300}, 300),
        ({"max_completion_tokens": 7}, 7),
        ({"max_tokens": 300, "max_completion_tokens": 900}, 900),
        ({"max_tokens": 900, "max_completion_tokens": 300}, 900),
        ({"max_tokens": 1}, 1),
        ({"max_tokens": True}, None),
        ({"max_tokens": True, "max_completion_tokens": 5}, 5),
        ({"max_tokens": 0}, None),
        ({"max_tokens": -4}, None),
        ({"max_tokens": 0, "max_completion_tokens": 8}, 8),
        ({"max_tokens": -1, "max_completion_tokens": -2}, None),
        ({"max_tokens": 3.0}, None),
        ({"max_tokens": "300"}, None),
        ({"temperature": 0.0}, None),
        ({}, None),
    ],
)
def test_output_token_bound(params: dict[str, JsonValue], expected: int | None) -> None:
    assert output_token_bound(params) == expected


def test_worst_case_cost_golden() -> None:
    # 2,448 x 0.10 + 300 x 0.50 = 244.8 + 150 = 394.8 per 1M tokens
    assert worst_case_cost(_req({"max_tokens": 300}), PRICE) == D("0.0003948")


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({}, 0),
        ({"seed": 1}, 0),
        ({"response_format": {"type": "json_object"}}, len('{"type":"json_object"}')),
        ({"response_format": {"a": ["\u20ac", 1]}}, len('{"a":["E",1]}') + 2),  # 3 bytes
        ({"response_format": None}, len("null")),
    ],
)
def test_response_format_tokens(params: dict[str, JsonValue], expected: int) -> None:
    assert response_format_tokens(params) == expected


def test_response_format_counts_as_input() -> None:
    schema: JsonValue = {"type": "json_schema", "json_schema": {"name": "n" * 5000}}
    size = len('{"type":"json_schema","json_schema":{"name":""}}') + 5000
    request = _req({"max_tokens": 300, "response_format": schema})
    assert worst_case_cost(request, PRICE) == D("0.0003948") + size * D("0.10") / 1_000_000


def test_worst_case_cost_without_a_bound_is_a_value_error() -> None:
    with pytest.raises(ValueError, match="max_tokens"):
        worst_case_cost(_req({"max_tokens": 0}), PRICE)


def test_fifty_calls_golden() -> None:
    one = worst_case_cost(_req({"max_tokens": 300}), PRICE)
    assert sum([one] * 50, D(0)) == D("0.01974")


def test_cost_usd_is_exact() -> None:
    assert cost_usd(0, 0, PRICE) == D(0)
    assert cost_usd(
        1, 0, ModelPrice.model_construct(input_per_mtok=D("0.1"), output_per_mtok=D(0))
    ) == D("1E-7")
    assert cost_usd(
        3, 7, ModelPrice.model_construct(input_per_mtok=D("1.5"), output_per_mtok=D("2.5"))
    ) == D("0.000022")


def test_usage_cost() -> None:
    # 1,000 x 0.10 + 100 x 0.50 = 150 per 1M tokens
    assert usage_cost(Usage(1000, 100), PRICE) == D("0.00015")


def test_stop_reason_value() -> None:
    assert StopReason.CALL_CAP.value == "call_cap"
    assert StopReason.SPEND_CAP.value == "spend_cap"
    assert [m.value for m in StopReason] == ["call_cap", "spend_cap"]


def test_new_ledger_is_empty() -> None:
    ledger = Ledger(max_calls=2)
    assert ledger.attempts == 0
    assert ledger.spent_usd == D(0)
    assert ledger.max_calls == 2
    assert ledger.max_cost_usd is None
    assert ledger.stop_reason(D(10**9)) is None


@pytest.mark.parametrize("bad", [0, -1])
def test_max_calls_below_one_is_rejected(bad: int) -> None:
    with pytest.raises(ValueError, match="max_calls"):
        Ledger(max_calls=bad)


@pytest.mark.parametrize("bad", [D(0), D(-1), D("NaN"), D("Infinity"), D("-Infinity")])
def test_a_bad_spend_cap_is_rejected(bad: Decimal) -> None:
    with pytest.raises(ValueError, match="max_cost_usd"):
        Ledger(max_calls=1, max_cost_usd=bad)


def test_call_cap_stops_at_the_cap() -> None:
    ledger = Ledger(max_calls=2)
    ledger.count_attempt()
    assert ledger.stop_reason(D(0)) is None
    ledger.count_attempt()
    assert ledger.attempts == 2
    assert ledger.stop_reason(D(0)) is StopReason.CALL_CAP


def test_spend_cap_allows_a_total_equal_to_the_cap_and_stops_above_it() -> None:
    ledger = Ledger(max_calls=10, max_cost_usd=D("0.001"))
    ledger.add_cost(D("0.0006"))
    assert ledger.max_cost_usd == D("0.001")
    assert ledger.stop_reason(D("0.0004")) is None
    assert ledger.stop_reason(D("0.0004000001")) is StopReason.SPEND_CAP


def test_call_cap_wins_over_spend_cap() -> None:
    ledger = Ledger(max_calls=1, max_cost_usd=D("0.001"))
    ledger.count_attempt()
    ledger.add_cost(D("0.002"))
    assert ledger.stop_reason(D("1")) is StopReason.CALL_CAP


def test_always_times_out_stops_at_126_attempts() -> None:
    # 126 x 0.0003948 = 0.0497448 <= 0.05; 127 x 0.0003948 = 0.0501396 > 0.05
    wc = worst_case_cost(_req({"max_tokens": 300}), PRICE)
    ledger = Ledger(max_calls=1000, max_cost_usd=D("0.05"))
    allowed = 0
    while (reason := ledger.stop_reason(wc)) is None:
        ledger.count_attempt()
        ledger.add_cost(wc)
        allowed += 1
    assert allowed == 126
    assert reason is StopReason.SPEND_CAP
    assert ledger.spent_usd == D("0.0497448")


def test_add_cost_sums_decimals() -> None:
    ledger = Ledger(max_calls=1)
    ledger.add_cost(D("0.1"))
    ledger.add_cost(D("0.2"))
    ledger.add_cost(D(0))
    assert ledger.spent_usd == D("0.3")


@pytest.mark.parametrize("bad", [D(-1), D("NaN"), D("Infinity")])
def test_add_cost_rejects_negative_and_not_finite(bad: Decimal) -> None:
    ledger = Ledger(max_calls=1)
    with pytest.raises(ValueError, match="cost"):
        ledger.add_cost(bad)
    assert ledger.spent_usd == D(0)
