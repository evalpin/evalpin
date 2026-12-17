"""Tests for the call-cap ledger (EG-026 part 1)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from evalpin.ledger import Ledger, StopReason


def test_stop_reason_value() -> None:
    assert StopReason.CALL_CAP.value == "call_cap"
    assert [m.value for m in StopReason] == ["call_cap"]


def test_new_ledger_is_empty() -> None:
    ledger = Ledger(max_calls=2)
    assert ledger.attempts == 0
    assert ledger.spent_usd == Decimal(0)
    assert ledger.max_calls == 2
    assert ledger.stop_reason() is None


@pytest.mark.parametrize("bad", [0, -1])
def test_max_calls_below_one_is_rejected(bad: int) -> None:
    with pytest.raises(ValueError, match="max_calls"):
        Ledger(max_calls=bad)


def test_call_cap_stops_at_the_cap() -> None:
    ledger = Ledger(max_calls=2)
    ledger.count_attempt()
    assert ledger.stop_reason() is None
    ledger.count_attempt()
    assert ledger.attempts == 2
    assert ledger.stop_reason() is StopReason.CALL_CAP


def test_add_cost_sums_decimals() -> None:
    ledger = Ledger(max_calls=1)
    ledger.add_cost(Decimal("0.1"))
    ledger.add_cost(Decimal("0.2"))
    ledger.add_cost(Decimal(0))
    assert ledger.spent_usd == Decimal("0.3")


@pytest.mark.parametrize("bad", [Decimal(-1), Decimal("NaN"), Decimal("Infinity")])
def test_add_cost_rejects_negative_and_not_finite(bad: Decimal) -> None:
    ledger = Ledger(max_calls=1)
    with pytest.raises(ValueError, match="cost"):
        ledger.add_cost(bad)
    assert ledger.spent_usd == Decimal(0)
