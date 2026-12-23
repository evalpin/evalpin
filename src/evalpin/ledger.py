"""Worst-case estimator, call counter, and spend ledger for a live run.

All money arithmetic uses ``Decimal``. Never use ``float`` here. The ledger raises
no ``BudgetExceeded`` and knows no provider error class: the caller does both.
"""

import enum
import json
from collections.abc import Mapping, Sequence
from decimal import Decimal

from evalpin.config import ModelPrice
from evalpin.messages import JsonValue, Message, ProviderRequest, Usage

TOKENS_PER_MESSAGE = 16
TOKENS_PER_REQUEST = 16

_MILLION = Decimal(1_000_000)


def usd(value: Decimal) -> str:
    """Format money: at least two decimals, and more only when they are not zero.

    The text is exact for every size. ``quantize`` raises for a value of 27 or more digits.
    """
    whole, _, part = f"{value:f}".partition(".")
    return f"${whole}.{part.rstrip('0').ljust(2, '0')}"


def worst_case_input_tokens(messages: Sequence[Message]) -> int:
    """Upper bound of input tokens: UTF-8 bytes + 16 for each message + 16."""
    total_bytes = sum(len(m.content.encode("utf-8")) for m in messages)
    return total_bytes + TOKENS_PER_MESSAGE * len(messages) + TOKENS_PER_REQUEST


def response_format_tokens(params: Mapping[str, JsonValue]) -> int:
    """Upper bound of the input tokens of ``response_format``: its UTF-8 bytes in the request.

    A provider can bill a JSON schema as input.
    """
    if "response_format" not in params:
        return 0
    text = json.dumps(params["response_format"], ensure_ascii=False, separators=(",", ":"))
    return len(text.encode("utf-8"))


def output_token_bound(params: Mapping[str, JsonValue]) -> int | None:
    """Return the larger valid ``max_tokens`` or ``max_completion_tokens``, else ``None``.

    A bool is not an int. A value below 1 counts as missing.
    """
    valid = [
        value
        for name in ("max_tokens", "max_completion_tokens")
        if isinstance(value := params.get(name), int) and not isinstance(value, bool) and value >= 1
    ]
    return max(valid) if valid else None


def cost_usd(input_tokens: int, output_tokens: int, price: ModelPrice) -> Decimal:
    """Exact cost in USD of the given token counts."""
    return (input_tokens * price.input_per_mtok + output_tokens * price.output_per_mtok) / _MILLION


def worst_case_cost(request: ProviderRequest, price: ModelPrice) -> Decimal:
    """Worst-case cost in USD of one attempt of ``request``.

    It covers the messages, ``response_format``, and the output limit. It cannot cover another
    param that a provider bills separately.
    """
    bound = output_token_bound(request.params)
    if bound is None:
        msg = "a priced call needs max_tokens or max_completion_tokens"
        raise ValueError(msg)
    input_tokens = worst_case_input_tokens(request.messages)
    input_tokens += response_format_tokens(request.params)
    return cost_usd(input_tokens, bound, price)


def usage_cost(usage: Usage, price: ModelPrice) -> Decimal:
    """Real cost in USD from the usage that the provider reports."""
    return cost_usd(usage.input_tokens, usage.output_tokens, price)


class StopReason(enum.StrEnum):
    """Why the ledger stops an attempt."""

    CALL_CAP = "call_cap"
    SPEND_CAP = "spend_cap"


class Ledger:
    """Counts attempts and adds costs. Decides if the next attempt may go out."""

    def __init__(self, *, max_calls: int, max_cost_usd: Decimal | None = None) -> None:
        if max_calls < 1:
            msg = "max_calls must be at least 1"
            raise ValueError(msg)
        if max_cost_usd is not None and not (max_cost_usd.is_finite() and max_cost_usd > 0):
            msg = "max_cost_usd must be finite and more than 0"
            raise ValueError(msg)
        self._max_calls = max_calls
        self._max_cost_usd = max_cost_usd
        self._attempts = 0
        self._spent_usd = Decimal(0)

    @property
    def attempts(self) -> int:
        """Number of attempts counted."""
        return self._attempts

    @property
    def spent_usd(self) -> Decimal:
        """Cost added so far."""
        return self._spent_usd

    @property
    def max_calls(self) -> int:
        """The call cap."""
        return self._max_calls

    @property
    def max_cost_usd(self) -> Decimal | None:
        """The spend cap, or ``None`` for no cap."""
        return self._max_cost_usd

    def stop_reason(self, attempt_worst_case_usd: Decimal) -> StopReason | None:
        """Return why the next attempt must not go out, or ``None`` if it can.

        The call cap is checked first. A total equal to the spend cap is allowed.
        """
        if self._attempts >= self._max_calls:
            return StopReason.CALL_CAP
        if (
            self._max_cost_usd is not None
            and self._spent_usd + attempt_worst_case_usd > self._max_cost_usd
        ):
            return StopReason.SPEND_CAP
        return None

    def count_attempt(self) -> None:
        """Count one attempt."""
        self._attempts += 1

    def add_cost(self, usd: Decimal) -> None:
        """Add the cost of one finished attempt."""
        if not usd.is_finite() or usd < 0:
            msg = "cost must be finite and not negative"
            raise ValueError(msg)
        self._spent_usd += usd
