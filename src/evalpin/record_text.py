"""The totals and the plain text of ``record``. No I/O: the caller gives a function that writes."""

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final

from evalpin.check_text import count
from evalpin.errors import INTERRUPTED_EXIT_CODE, EvalpinError, ExitCode, error_lines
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
    Warned,
)
from evalpin.scoring import format_units

NEXT_STEP: Final = "Run `evalpin check`, then commit the files in .evalpin/."


@dataclass(slots=True)
class SuiteCalls:
    """The calls of one suite until now."""

    planned: int = 0
    written: int = 0
    failed: int = 0
    retried: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    has_usage: bool = False
    cost_usd: Decimal = Decimal(0)

    @property
    def calls(self) -> int:
        """Return the number of attempts, as the call cap counts them."""
        return self.written + self.failed + self.retried

    @property
    def tokens(self) -> str:
        """Return the tokens that the provider reported."""
        usage = Usage(self.tokens_in, self.tokens_out) if self.has_usage else None
        return tokens_text(usage)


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
            case CallDone():
                calls = self.suites[event.suite]
                calls.written += 1
                calls.cost_usd += event.cost_usd
                self.case_usd = Decimal(0)
                if event.usage is not None:
                    calls.has_usage = True
                    calls.tokens_in += event.usage.input_tokens
                    calls.tokens_out += event.usage.output_tokens
                self.spent_usd = event.spent_usd
            case CallRetried():
                calls = self.suites[event.suite]
                calls.retried += 1
                calls.cost_usd += event.cost_usd
                self.case_usd += event.cost_usd
                self.spent_usd = event.spent_usd
            case CallFailed():
                calls = self.suites[event.suite]
                calls.failed += 1
                calls.cost_usd += event.cost_usd
                self.case_usd = Decimal(0) if event.goes_on else self.case_usd + event.cost_usd
                self.failed = None if event.goes_on else event
                self.spent_usd = event.spent_usd
            case Scored():
                self.scored = event
            case Pruned():
                self.pruned = event
            case _:
                pass

    @property
    def total(self) -> SuiteCalls:
        """Return the sum of all suites. The cost is the one of the ledger."""
        total = SuiteCalls(cost_usd=self.spent_usd)
        for calls in self.suites.values():
            total.planned += calls.planned
            total.written += calls.written
            total.failed += calls.failed
            total.retried += calls.retried
            total.tokens_in += calls.tokens_in
            total.tokens_out += calls.tokens_out
            total.has_usage = total.has_usage or calls.has_usage
        return total

    def next_step(self, code: int) -> str | None:
        """Return what to do after a complete run that changed a file. An error has its own fix."""
        if code != ExitCode.OK:
            return None
        pruned = self.pruned is not None and self.pruned.deleted and bool(self.pruned.names)
        changed = self.scored is not None and (
            self.scored.changed or self.total.written > 0 or pruned
        )
        return NEXT_STEP if changed else None


def tokens_text(usage: Usage | None) -> str:
    """Return ``10 in, 1 out``."""
    if usage is None:
        return "no usage"
    return f"{usage.input_tokens} in, {usage.output_tokens} out"


def retry_text(event: CallRetried) -> str:
    """Return ``HTTP 429, retry 1 of 3 in 2 s``."""
    return f"HTTP {event.status}, retry {event.retry} of {event.retries} in {event.wait_s} s"


def title_text(plan: Planned) -> str:
    """Return ``4 calls, 46 recordings are fresh``."""
    text = f"{'up to ' if plan.waiting else ''}{count(len(plan.cases), 'call')}"
    if plan.fresh:
        text += f", {count(plan.fresh, 'recording is', 'recordings are')} fresh"
    return text


def grades_text(event: GradesPlanned, plan: Planned | None) -> str:
    """Return the calls that are left, when each reply is known. With a spend cap, also the cost."""
    text = f"grades: {count(len(event.cases), 'call')}"
    if plan is None or plan.cap_usd is None:
        return text
    return f"{text}, highest possible cost {usd(event.worst_case_usd)} with no retry"


def written_text(total: SuiteCalls) -> str:
    """Return ``3 of 4 recordings``."""
    return f"{total.written} of {count(total.planned, 'recording')}"


def result_text(progress: Progress, code: int) -> str:
    """Return the text after ``result:``, which is the last line of each form."""
    name = "INTERRUPTED" if code == INTERRUPTED_EXIT_CODE else ExitCode(code).name
    plan = progress.plan
    if plan is not None and plan.dry_run:
        calls, cost = count(len(plan.cases), "call"), usd(plan.worst_case_usd)
        if plan.waiting:
            return f"exit {code} {name} (dry run, up to {calls}, about {cost} with no retry)"
        return f"exit {code} {name} (dry run, {calls}, at most {cost} with no retry)"
    return f"exit {code} {name} ({done_text(progress)})"


def done_text(progress: Progress) -> str:
    """Return ``3 of 4 recordings written, 4 calls, $0.01``."""
    plan, total = progress.plan, progress.total
    calls = count(total.calls, "call")
    done = f"{written_text(total)} written"
    if plan is not None and not total.planned:
        done = f"{count(plan.fresh, 'recording is', 'recordings are')} fresh"
    return f"{done}, {calls}, {usd(total.cost_usd)}"


class RecordOutput:
    """The plain text. It has one line for each call, so a log shows that a long run works.

    ``finish`` writes what comes after the calls. The caller then writes the error to stderr, and
    ``result`` last.
    """

    def __init__(self, write: Callable[[str], None]) -> None:
        self._write = write
        self.progress = Progress()

    @property
    def started(self) -> bool:
        """Tell if the run has a plan. An error before that prints only its own line."""
        return self.progress.plan is not None

    def show(self, event: RecordEvent) -> None:
        """Write what is new. ``run_record`` calls this for each event."""
        self.progress.add(event)
        for line in self.lines(event):
            self._write(line)

    def lines(self, event: RecordEvent) -> list[str]:
        """Return the lines for one event."""
        match event:
            case Planned():
                return self._plan_lines(event)
            case GradesPlanned():
                return [grades_text(event, self.progress.plan)]
            case CallDone():
                name = self._name(event.suite, event.case_id)
                return [f"DONE   {name}  {tokens_text(event.usage)}  {usd(event.cost_usd)}"]
            case CallRetried():
                name = self._name(event.suite, event.case_id)
                return [f"RETRY  {name}  {retry_text(event)}  {usd(event.cost_usd)}"]
            case CallFailed():
                name = self._name(event.suite, event.case_id)
                word = "SKIP" if event.goes_on else "STOP"
                return [f"{word}   {name}  no recording  {usd(event.cost_usd)}"]
            case Pruned():
                word = "DELETE" if event.deleted else "ORPHAN"
                return [f"{word} {name}" for name in event.names]
            case Warned():
                return [f"warning: {event.text}"]
            case _:
                return []

    def _plan_lines(self, plan: Planned) -> list[str]:
        return [f"evalpin record  {title_text(plan)}", *plan_facts(plan), ""]

    def _name(self, suite: str, case_id: str) -> str:
        """Return the label of the case, as wide as the longest one of the run."""
        return f"{suite}/{case_id}".ljust(self.progress.name_width)

    def finish(self, code: int, error: EvalpinError | None = None) -> None:
        """Write the totals, the scores, and the next step."""
        for line in self.last_lines(code, error):
            self._write(line)

    def last_lines(self, code: int, error: EvalpinError | None) -> list[str]:
        """Return the lines of ``finish``."""
        del error  # the plain text has it in the lines that come after this
        total = self.progress.total
        lines: list[str] = []
        if total.calls:
            lines += [f"total  {written_text(total)}  {total.tokens}  {usd(total.cost_usd)}", ""]
        if self.progress.scored is not None:
            metrics = self.progress.scored.metrics
            names = [f"{metric.suite}/{metric.grader_id}" for metric in metrics]
            width = max(map(len, names))
            for name, metric in zip(names, metrics, strict=True):
                lines.append(f"score  {name:<{width}}  {format_units(metric.score_e4)}")
            lines.append("")
        if (step := self.progress.next_step(code)) is not None:
            lines += [f"next: {step}", ""]
        return lines

    def error_lines(self, error: EvalpinError) -> Sequence[str]:
        """Return the lines of the error for stderr."""
        return error_lines(error)

    def result(self, code: int) -> None:
        """Write the last line."""
        self._write(f"result: {result_text(self.progress, code)}")


def plan_facts(plan: Planned, *, always_cap: bool = False) -> list[str]:
    """Return the possible cost, and one line for each provider that gets a key.

    With no spend cap, the cost is there only in a dry run or with ``always_cap``.
    """
    lines: list[str] = []
    if plan.cases and (always_cap or plan.dry_run or plan.cap_usd is not None):
        cap = "no spend cap" if plan.cap_usd is None else f"spend cap {usd(plan.cap_usd)}"
        kind = "estimated cost" if plan.waiting else "highest possible cost"
        lines.append(f"{kind} {usd(plan.worst_case_usd)} with no retry, {cap}")
    if plan.waiting:
        grades = count(plan.waiting, "grade needs", "grades need")
        lines.append(f"{grades} a reply that is not known yet")
    return lines + [
        f"provider {provider.name}: host {provider.host}, key from {provider.key_field}"
        for provider in plan.providers
    ]
