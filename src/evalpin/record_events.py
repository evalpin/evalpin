"""What ``run_record`` tells its caller during a run. Pure data, so that each output can use it."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from evalpin.messages import Usage
from evalpin.scoring import MetricScore


def again_text(replace_all: bool) -> str:
    """Return what to do after a run that stopped.

    With ``--all`` a new run cannot know which fresh recordings are new. So both ways are there: the
    first one is cheaper, and it is sufficient if all recordings were stale.
    """
    if replace_all:
        return (
            "Run record to continue with the stale and missing cases, "
            "or record --all to start again."
        )
    return "Run record again to continue."


@dataclass(frozen=True, slots=True)
class LiveProvider:
    """A provider that gets a key. ``key_field`` is the field of the config, never its value."""

    name: str
    host: str
    key_field: str


@dataclass(frozen=True, slots=True)
class Planned:
    """The calls of the run, before the first one. ``cases`` has the suite and the id of each.

    The id of a grade is ``<case id>.<grader id>``. ``waiting`` of the calls are grades of replies
    that are not known yet. So their number is an upper limit, and the cost is an estimate.

    ``replace_all``: a new run starts from the first case and does not continue.
    ``max_calls`` is the call cap. The output of the command does not show it here.
    """

    cases: Sequence[tuple[str, str]]
    fresh: int
    providers: Sequence[LiveProvider]
    worst_case_usd: Decimal
    cap_usd: Decimal | None
    replace_all: bool = False
    dry_run: bool = False  # the run stops here
    waiting: int = 0
    max_calls: int | None = None


@dataclass(frozen=True, slots=True)
class GradesPlanned:
    """Each reply is known now. These calls are left, with their real upper limit."""

    cases: Sequence[tuple[str, str]]
    worst_case_usd: Decimal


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
    """One call gave no recording. ``cost_usd`` is what the provider can have charged for it.

    ``goes_on``: the run continues with the next call.
    """

    suite: str
    case_id: str
    cost_usd: Decimal
    spent_usd: Decimal
    goes_on: bool = False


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


@dataclass(frozen=True, slots=True)
class Pruned:
    """The orphan recordings. ``deleted`` is False in a dry run."""

    names: Sequence[str]
    deleted: bool


type RecordEvent = (
    Planned
    | GradesPlanned
    | CallStarted
    | CallDone
    | CallRetried
    | CallFailed
    | Warned
    | CallsEnded
    | Scored
    | Pruned
)
