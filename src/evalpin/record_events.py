"""What ``run_record`` tells its caller during a run. Pure data, so that each output can use it."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from evalpin.messages import Usage
from evalpin.scoring import MetricScore


@dataclass(frozen=True, slots=True)
class LiveProvider:
    """A provider that gets a key. ``key_field`` is the field of the config, never its value."""

    name: str
    host: str
    key_field: str


@dataclass(frozen=True, slots=True)
class Planned:
    """The calls of the run, before the first one. ``cases`` has the suite and the id of each."""

    cases: Sequence[tuple[str, str]]
    fresh: int
    providers: Sequence[LiveProvider]
    worst_case_usd: Decimal
    cap_usd: Decimal | None


@dataclass(frozen=True, slots=True)
class CallStarted:
    """The next call goes out."""

    suite: str
    case_id: str


@dataclass(frozen=True, slots=True)
class CallDone:
    """The reply of one call is in its recording. ``spent_usd`` is the cost of the run until now."""

    suite: str
    case_id: str
    usage: Usage | None
    cost_usd: Decimal
    spent_usd: Decimal


@dataclass(frozen=True, slots=True)
class CallRetried:
    """One attempt failed, and the next one comes after a wait. ``retry`` is its number."""

    suite: str
    case_id: str
    status: int
    retry: int
    retries: int
    wait_s: int
    cost_usd: Decimal
    spent_usd: Decimal


@dataclass(frozen=True, slots=True)
class CallFailed:
    """One call gave no recording. ``cost_usd`` is what the provider can have charged for it."""

    suite: str
    case_id: str
    cost_usd: Decimal
    spent_usd: Decimal


@dataclass(frozen=True, slots=True)
class Warned:
    """A problem that does not stop the run."""

    text: str


@dataclass(frozen=True, slots=True)
class CallsEnded:
    """No more calls: all are done, or the run stops. The recordings on disk stay."""


@dataclass(frozen=True, slots=True)
class Scored:
    """The scores. ``changed``: the run wrote the score file."""

    metrics: Sequence[MetricScore]
    changed: bool


type RecordEvent = (
    Planned | CallStarted | CallDone | CallRetried | CallFailed | Warned | CallsEnded | Scored
)
