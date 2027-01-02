"""The totals and the words of ``record``. No layout, no I/O."""

from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final

from evalpin.errors import INTERRUPTED_EXIT_CODE, ExitCode
from evalpin.ledger import usd
from evalpin.messages import Usage
from evalpin.record_events import (
    CallDone,
    CallFailed,
    CallRetried,
    GradesPlanned,
    Planned,
    Pruned,
    RecordEvent,
    Scored,
)
from evalpin.text import count

NEXT_STEP: Final = "Run `evalpin check`, then commit the files in .evalpin/."


@dataclass(slots=True)
class SuiteCalls:
    """The calls of one suite until now. ``calls`` has each attempt, as the call cap counts them."""

    planned: int = 0
    written: int = 0
    calls: int = 0
    usage: Usage | None = None
    cost_usd: Decimal = Decimal(0)

    @property
    def tokens(self) -> str:
        """Return the tokens that the provider reported."""
        return tokens_text(self.usage)

    @property
    def text(self) -> str:
        """Return ``3 of 4 recordings``."""
        return f"{self.written} of {count(self.planned, 'recording')}"


def _add(one: Usage | None, two: Usage | None) -> Usage | None:
    if one is None or two is None:
        return one or two
    return Usage(one.input_tokens + two.input_tokens, one.output_tokens + two.output_tokens)


@dataclass(slots=True)
class Progress:
    """The state of a run. ``add`` takes each event."""

    plan: Planned | None = None
    suites: dict[str, SuiteCalls] = field(default_factory=dict)
    name_width: int = 0  # of the longest ``suite/case``
    spent_usd: Decimal = Decimal(0)
    failed: CallFailed | None = None
    case_usd: Decimal = Decimal(0)  # the failed attempts of the current case
    scored: Scored | None = None
    pruned: Pruned | None = None

    def add(self, event: RecordEvent) -> None:
        """Add one event to the totals."""
        match event:
            case Planned():
                self.plan = event
                for suite, case_id in event.cases:
                    self.suites.setdefault(suite, SuiteCalls()).planned += 1
                    self.name_width = max(self.name_width, len(f"{suite}/{case_id}"))
            case GradesPlanned():
                left = Counter(suite for suite, _ in event.cases)
                for suite, calls in self.suites.items():
                    calls.planned = calls.written + left[suite]
            case CallDone() | CallRetried() | CallFailed():
                self._add_call(event)
            case Scored():
                self.scored = event
            case Pruned():
                self.pruned = event
            case _:
                pass

    def _add_call(self, event: CallDone | CallRetried | CallFailed) -> None:
        calls = self.suites[event.suite]
        calls.calls += 1
        calls.cost_usd += event.cost_usd
        self.spent_usd = event.spent_usd
        self.case_usd += event.cost_usd
        if isinstance(event, CallDone):
            calls.written += 1
            calls.usage = _add(calls.usage, event.usage)
            self.case_usd = Decimal(0)
        elif isinstance(event, CallFailed):
            if event.goes_on:
                self.case_usd = Decimal(0)
            else:
                self.failed = event

    @property
    def total(self) -> SuiteCalls:
        """Return the sum of all suites. The cost is the one of the ledger."""
        total = SuiteCalls(cost_usd=self.spent_usd)
        for calls in self.suites.values():
            total.planned += calls.planned
            total.written += calls.written
            total.calls += calls.calls
            total.usage = _add(total.usage, calls.usage)
        return total

    def next_step(self, code: int) -> str | None:
        """Return what to do after a complete run that changed a file. An error has its own fix."""
        if code != ExitCode.OK or self.scored is None:
            return None
        deleted = self.pruned is not None and self.pruned.deleted and bool(self.pruned.names)
        changed = self.scored.changed or self.total.written > 0 or deleted
        return NEXT_STEP if changed else None


# ---------------------------------------------------------------- words


def tokens_text(usage: Usage | None) -> str:
    """Return ``10 in, 1 out``."""
    return "no usage" if usage is None else f"{usage.input_tokens} in, {usage.output_tokens} out"


def retry_text(event: CallRetried) -> str:
    """Return ``HTTP 429, retry 1 of 3 in 2 s``."""
    return f"HTTP {event.status}, retry {event.retry} of {event.retries} in {event.wait_s} s"


def title_text(plan: Planned) -> str:
    """Return ``4 calls, 46 recordings are fresh``."""
    text = f"{'up to ' if plan.waiting else ''}{count(len(plan.cases), 'call')}"
    return f"{text}, {fresh_text(plan)}" if plan.fresh else text


def fresh_text(plan: Planned) -> str:
    """Return ``46 recordings are fresh``."""
    return f"{count(plan.fresh, 'recording is', 'recordings are')} fresh"


def plan_facts(plan: Planned) -> list[str]:
    """Return the possible cost, and one line for each provider that gets a key.

    With no spend cap, the cost is there only in a dry run.
    """
    lines: list[str] = []
    if plan.cases and (plan.dry_run or plan.cap_usd is not None):
        cap = "no spend cap" if plan.cap_usd is None else f"spend cap {usd(plan.cap_usd)}"
        kind = "estimated cost" if plan.waiting else "highest possible cost"
        lines.append(f"{kind} {usd(plan.worst_case_usd)} with no retry, {cap}")
    if plan.waiting:
        grades = count(plan.waiting, "grade needs", "grades need")
        lines.append(f"{grades} a reply that is not known yet")
    return lines + [
        f"provider {x.name}: host {x.host}, key from {x.key_field}" for x in plan.providers
    ]


def result_text(progress: Progress, code: int) -> str:
    """Return the text after ``result:``, which is the last line."""
    name = "INTERRUPTED" if code == INTERRUPTED_EXIT_CODE else ExitCode(code).name
    plan = progress.plan
    if plan is None or not plan.dry_run:
        return f"exit {code} {name} ({done_text(progress)})"
    calls, cost = count(len(plan.cases), "call"), usd(plan.worst_case_usd)
    limit = f"up to {calls}, about {cost}" if plan.waiting else f"{calls}, at most {cost}"
    return f"exit {code} {name} (dry run, {limit} with no retry)"


def done_text(progress: Progress) -> str:
    """Return ``3 of 4 recordings written, 4 calls, $0.01``."""
    plan, total = progress.plan, progress.total
    done = f"{total.text} written" if plan is None or total.planned else fresh_text(plan)
    return f"{done}, {count(total.calls, 'call')}, {usd(total.cost_usd)}"
