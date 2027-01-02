"""Exact scoring in units of 0.0001. Pure code, no I/O.

All sums are ``Fraction``. The only rounding is the one in ``to_units``, half up.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import ClassVar, Final, Literal

from evalpin import keys
from evalpin.config import Case, Gate
from evalpin.errors import UsageError
from evalpin.graders.deterministic import DeterministicGrader, fingerprint_data
from evalpin.graders.rubric import LlmRubricGrader

UNITS_PER_ONE: Final = 10000

type Result = Literal["PASS", "FAIL", "NOT CHECKED", "no gate", "no score"]


def to_units(mean: Fraction) -> int:
    """Round a mean in [0, 1] to units of 0.0001, half up."""
    if not 0 <= mean <= 1:
        message = f"mean {mean} is not in 0..1"
        raise ValueError(message)
    n, d = mean.numerator, mean.denominator
    return (2 * n * UNITS_PER_ONE + d) // (2 * d)


def mean(scores: Sequence[Fraction]) -> Fraction:
    """Return the exact mean of the scores."""
    if not scores:
        message = "cannot take the mean of no scores"
        raise ValueError(message)
    return sum(scores, Fraction(0)) / len(scores)


def gate_to_units(value: float) -> int:
    """Convert a gate value to units. The config permits only a multiple of 0.0001 in 0..1."""
    return int(Decimal(str(value)) * UNITS_PER_ONE)


def format_units(units: int) -> str:
    """Return the text of a score in units: 7500 is ``0.7500``."""
    whole, part = divmod(units, UNITS_PER_ONE)
    return f"{whole}.{part:04d}"


def units_or_dash(units: int | None) -> str:
    """Return the text of a score, or ``-`` for no score."""
    return "-" if units is None else format_units(units)


def delta_text(delta: int | None) -> str:
    """Return the text of a difference of scores with its sign, or ``-`` for no difference."""
    if delta is None:
        return "-"
    return f"{'-' if delta < 0 else '+' if delta else ''}{format_units(abs(delta))}"


@dataclass(frozen=True, slots=True)
class GateUnits:
    """A gate in units. A key that is not set is ``None``."""

    min_e4: int | None = None
    max_drop_e4: int | None = None
    max_e4: int | None = None

    @property
    def lower_is_better(self) -> bool:
        """Return True if ``max`` is the only limit. Then a high score is the bad one."""
        return self.max_e4 is not None and self.min_e4 is None and self.max_drop_e4 is None


@dataclass(frozen=True, slots=True)
class MetricScore:
    """The score of one grader in one suite.

    ``case_steps`` is the number of steps from the worst to the best score of a case: 1 for a
    grader that gives 0 or 1, and ``scale - 1`` for a judge with no ``pass_at``.
    """

    suite: str
    grader_id: str
    score_e4: int
    case_count: int
    grader_fingerprint: str
    gate: GateUnits | None
    case_scores: tuple[tuple[str, Fraction], ...]
    case_steps: int = 1

    @property
    def label(self) -> str:
        """Return ``<suite>/<grader>``."""
        return f"{self.suite}/{self.grader_id}"


@dataclass(frozen=True, slots=True)
class UnscoredMetric:
    """A metric with no score, because a recording of its suite is stale or missing."""

    suite: str
    grader_id: str
    gate: GateUnits | None
    result: ClassVar[Result] = "no score"
    score_e4: ClassVar[None] = None
    base_e4: ClassVar[None] = None
    delta_e4: ClassVar[None] = None
    needs_e4: ClassVar[None] = None

    @property
    def label(self) -> str:
        """Return ``<suite>/<grader>``."""
        return f"{self.suite}/{self.grader_id}"

    @property
    def limits(self) -> GateUnits:
        """Return the gate, or a gate with no limit."""
        return self.gate or GateUnits()


def gate_units(gate: Gate | None) -> GateUnits | None:
    """Convert a gate. Return ``None`` for no gate or a gate with no key set."""
    limits = [None if x is None else gate_to_units(x) for _, x in gate or ()]
    return GateUnits(*limits) if any(limit is not None for limit in limits) else None


def score_replies(
    suite: str, grader: DeterministicGrader, replies: Sequence[tuple[Case, str]]
) -> list[Fraction]:
    """Score all replies with one grader. An error names the suite and the grader."""
    try:
        return grader.scores(replies)
    except UsageError as exc:
        where = f"{suite}/{grader.grader_id}"
        raise UsageError(exc.what, where=where, why=exc.why, fix=exc.fix) from exc


def metric_score(
    suite: str,
    grader: DeterministicGrader | LlmRubricGrader,
    case_scores: Sequence[tuple[str, Fraction]],
    gate: Gate | None = None,
) -> MetricScore:
    """Return the metric of a grader from the case ids and their scores."""
    steps = 1
    if isinstance(grader, LlmRubricGrader):
        options = grader.fingerprint_data()
        steps = grader.limit.scale - 1 if grader.limit.pass_at is None else 1
    else:
        options = fingerprint_data(grader.options)
    return MetricScore(
        suite=suite,
        grader_id=grader.grader_id,
        score_e4=to_units(mean([score for _, score in case_scores])),
        case_count=len(case_scores),
        grader_fingerprint=keys.grader_fingerprint(grader.type_name, grader.grader_id, options),
        gate=gate_units(gate),
        case_scores=tuple(case_scores),
        case_steps=steps,
    )


class NotCompared(StrEnum):
    """Why a metric is not compared with the base branch.

    The value is the text of the notes and the report. ``check_text.NOT_COMPARED`` has the words
    for a person at a terminal.
    """

    NO_BASE_REF = "no base ref"
    NO_BASE_SCORE = "no base score"
    GRADER_CHANGED = "grader changed"


@dataclass(frozen=True, slots=True)
class GatedMetric:
    """One metric, its base score, and the result of each gate rule.

    ``delta_e4`` is set if, and only if, the score is compared with the base score.
    """

    metric: MetricScore
    base_e4: int | None
    not_compared: NotCompared | None

    @property
    def label(self) -> str:
        """Return ``<suite>/<grader>``."""
        return f"{self.metric.suite}/{self.metric.grader_id}"

    @property
    def gate(self) -> GateUnits | None:
        """Return the gate of the config."""
        return self.metric.gate

    @property
    def limits(self) -> GateUnits:
        """Return the gate, or a gate with no limit."""
        return self.metric.gate or GateUnits()

    @property
    def grader_id(self) -> str:
        """Return the id of the grader."""
        return self.metric.grader_id

    @property
    def score_e4(self) -> int:
        """Return the score."""
        return self.metric.score_e4

    @property
    def delta_e4(self) -> int | None:
        """Return the score minus the base score, or ``None`` if they are not compared."""
        if self.base_e4 is None or self.not_compared is not None:
            return None
        return self.metric.score_e4 - self.base_e4

    @property
    def below_min(self) -> bool:
        """Return True if the ``min`` rule fails. It does not need a base score."""
        return self.limits.min_e4 is not None and self.metric.score_e4 < self.limits.min_e4

    @property
    def above_max(self) -> bool:
        """Return True if the ``max`` rule fails. It does not need a base score."""
        return self.limits.max_e4 is not None and self.metric.score_e4 > self.limits.max_e4

    @property
    def over_max_drop(self) -> bool:
        """Return True if the score dropped more than ``max_drop``. An equal drop passes."""
        limit, delta = self.limits.max_drop_e4, self.delta_e4
        return limit is not None and delta is not None and -delta > limit

    @property
    def lower_is_better(self) -> bool:
        """Return True if ``max`` is the only limit of the gate."""
        return self.limits.lower_is_better

    @property
    def failed(self) -> bool:
        """Return True if a rule fails."""
        return self.result == "FAIL"

    @property
    def step_over_max_drop_e4(self) -> int | None:
        """Return one step of one case, rounded up, if ``max_drop`` failed and permits no step.

        A ``max_drop`` of 0 is a clear choice, so it gives ``None``.
        """
        limit, steps = self.limits.max_drop_e4, self.metric.case_count * self.metric.case_steps
        if not self.over_max_drop or not limit or limit * steps >= UNITS_PER_ONE:
            return None
        return -(-UNITS_PER_ONE // steps)

    @property
    def max_drop_skipped(self) -> bool:
        """Return True if the config has ``max_drop`` and nothing checks it."""
        return self.limits.max_drop_e4 is not None and self.delta_e4 is None

    @property
    def needs_e4(self) -> int | None:
        """Return the lowest score that ``min`` and a checked ``max_drop`` permit, or ``None``."""
        limits = [] if self.limits.min_e4 is None else [self.limits.min_e4]
        if self.limits.max_drop_e4 is not None and self.delta_e4 is not None:
            limits.append(max((self.base_e4 or 0) - self.limits.max_drop_e4, 0))
        return max(limits, default=None)

    @property
    def result(self) -> Result:
        """Return ``PASS`` only if at least one rule was checked and no rule failed."""
        if self.metric.gate is None:
            return "no gate"
        if self.below_min or self.over_max_drop or self.above_max:
            return "FAIL"
        unchecked = (
            self.limits.min_e4 is None and self.limits.max_e4 is None and self.max_drop_skipped
        )
        return "NOT CHECKED" if unchecked else "PASS"


def apply_gate(
    metric: MetricScore, *, base_e4: int | None, base_fingerprint: str | None
) -> GatedMetric:
    """Compare a metric with its entry in the base score file. ``None`` means no entry."""
    if base_e4 is None or base_fingerprint is None:
        return GatedMetric(metric, None, NotCompared.NO_BASE_SCORE)
    if base_fingerprint != metric.grader_fingerprint:
        return GatedMetric(metric, base_e4, NotCompared.GRADER_CHANGED)
    return GatedMetric(metric, base_e4, None)
