"""Call counter and cost ledger for a live run (02 section 11.1).

This version holds the call cap only. The spend cap comes in EG-036.
All money arithmetic uses ``Decimal``. The ledger raises no ``BudgetExceeded``:
the caller does that.
"""

import enum
from decimal import Decimal


class StopReason(enum.StrEnum):
    """Why the ledger stops an attempt."""

    CALL_CAP = "call_cap"


class Ledger:
    """Counts attempts and adds costs. Decides if the next attempt may go out."""

    def __init__(self, *, max_calls: int) -> None:
        if max_calls < 1:
            msg = "max_calls must be at least 1"
            raise ValueError(msg)
        self._max_calls = max_calls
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

    def stop_reason(self) -> StopReason | None:
        """Return why the next attempt must not go out, or ``None`` if it can."""
        if self._attempts >= self._max_calls:
            return StopReason.CALL_CAP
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
