"""Exact scoring in units of 0.0001. Pure code, no I/O.

All sums are ``Fraction``. The only rounding is the one in ``to_units``, half up.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Final

from evalpin import keys
from evalpin.config import Case, Gate
from evalpin.errors import UsageError
from evalpin.graders import DeterministicGrader, LlmRubricGrader

UNITS_PER_ONE: Final = 10000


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


def gate_to_units(value: float | int) -> int:
    """Convert a gate value to units. It must be an exact multiple of 0.0001 in 0..1."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        message = f"gate value must be a number, not {type(value).__name__}"
        raise TypeError(message)
    decimal = Decimal(str(value))
    units = decimal * UNITS_PER_ONE
    # A NaN or an infinity is not finite: test it first, a comparison of NaN raises.
    if (
        not decimal.is_finite()
        or units != units.to_integral_value()
        or not 0 <= units <= UNITS_PER_ONE
    ):
        message = f"gate value {value!r} is not a multiple of 0.0001 in 0..1"
        raise ValueError(message)
    return int(units)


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
    sign = "-" if delta < 0 else "+" if delta > 0 else ""
    return f"{sign}{format_units(abs(delta))}"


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


@dataclass(frozen=True, slots=True)
class UnscoredMetric:
    """A metric with no score, because a recording of its suite is stale or missing."""

    suite: str
    grader_id: str
    gate: GateUnits | None


def gate_units(gate: Gate | None) -> GateUnits | None:
    """Convert a gate. Return ``None`` for no gate or a gate with no key set."""
    if gate is None or (gate.min is None and gate.max_drop is None and gate.max is None):
        return None
    return GateUnits(
        min_e4=None if gate.min is None else gate_to_units(gate.min),
        max_drop_e4=None if gate.max_drop is None else gate_to_units(gate.max_drop),
        max_e4=None if gate.max is None else gate_to_units(gate.max),
    )


def score_replies(
    suite: str, grader: DeterministicGrader, replies: Sequence[tuple[Case, str]]
) -> list[Fraction]:
    """Score all replies with one grader. An error names the suite and the grader."""
    try:
        return [result.score for result in grader.scores(replies)]
    except UsageError as exc:
        where = f"{suite}/{grader.grader_id}"
        raise UsageError(exc.what, where=where, why=exc.why, fix=exc.fix) from exc


def score_metric(
    suite: str,
    grader: DeterministicGrader,
    cases: Sequence[Case],
    outputs: Mapping[str, str],
    gate: Gate | None = None,
) -> MetricScore:
    """Score every case and return the metric. ``outputs`` maps case id to output text."""
    scores = score_replies(suite, grader, [(case, outputs[case.id]) for case in cases])
    ids = [case.id for case in cases]
    return metric_score(suite, grader, list(zip(ids, scores, strict=True)), gate)


def metric_score(
    suite: str,
    grader: DeterministicGrader | LlmRubricGrader,
    case_scores: Sequence[tuple[str, Fraction]],
    gate: Gate | None = None,
) -> MetricScore:
    """Return the metric of a grader from the case ids and their scores."""
    return MetricScore(
        suite=suite,
        grader_id=grader.grader_id,
        score_e4=to_units(mean([score for _, score in case_scores])),
        case_count=len(case_scores),
        grader_fingerprint=keys.grader_fingerprint(
            grader.type_name, grader.grader_id, grader.fingerprint_data()
        ),
        gate=gate_units(gate),
        case_scores=tuple(case_scores),
        case_steps=grader.scale - 1
        if isinstance(grader, LlmRubricGrader) and grader.pass_at is None
        else 1,
    )


def min_gate_fails(score_e4: int, gate: GateUnits | None) -> bool:
    """Return True if the gate has a ``min`` and the score is below it."""
    return gate is not None and gate.min_e4 is not None and score_e4 < gate.min_e4


def max_gate_fails(score_e4: int, gate: GateUnits | None) -> bool:
    """Return True if the gate has a ``max`` and the score is above it."""
    return gate is not None and gate.max_e4 is not None and score_e4 > gate.max_e4


def max_drop_gate_fails(score_e4: int, base_e4: int, gate: GateUnits | None) -> bool:
    """Return True if the score dropped more than ``max_drop``. An equal drop passes."""
    return (
        gate is not None and gate.max_drop_e4 is not None and base_e4 - score_e4 > gate.max_drop_e4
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
    def delta_e4(self) -> int | None:
        """Return the score minus the base score, or ``None`` if they are not compared."""
        if self.base_e4 is None or self.not_compared is not None:
            return None
        return self.metric.score_e4 - self.base_e4

    @property
    def below_min(self) -> bool:
        """Return True if the ``min`` rule fails. It does not need a base score."""
        return min_gate_fails(self.metric.score_e4, self.metric.gate)

    @property
    def above_max(self) -> bool:
        """Return True if the ``max`` rule fails. It does not need a base score."""
        return max_gate_fails(self.metric.score_e4, self.metric.gate)

    @property
    def lower_is_better(self) -> bool:
        """Return True if ``max`` is the only limit of the gate."""
        return self.metric.gate is not None and self.metric.gate.lower_is_better

    @property
    def too_low(self) -> bool:
        """Return True if ``min`` or ``max_drop`` fails."""
        return self.below_min or self.over_max_drop

    @property
    def over_max_drop(self) -> bool:
        """Return True if the ``max_drop`` rule fails."""
        if self.base_e4 is None or self.not_compared is not None:
            return False
        return max_drop_gate_fails(self.metric.score_e4, self.base_e4, self.metric.gate)

    @property
    def step_over_max_drop_e4(self) -> int | None:
        """Return one step of one case, rounded up, if ``max_drop`` failed and permits no step.

        A ``max_drop`` of 0 is a clear choice, so it gives ``None``.
        """
        gate, steps = self.metric.gate, self.metric.case_count * self.metric.case_steps
        if not self.over_max_drop or gate is None or not gate.max_drop_e4:
            return None
        return -(-UNITS_PER_ONE // steps) if gate.max_drop_e4 * steps < UNITS_PER_ONE else None

    @property
    def max_drop_skipped(self) -> bool:
        """Return True if the config has ``max_drop`` and nothing checks it."""
        gate = self.metric.gate
        return gate is not None and gate.max_drop_e4 is not None and self.delta_e4 is None

    @property
    def needs_e4(self) -> int | None:
        """Return the lowest score that ``min`` and a checked ``max_drop`` permit, or ``None``."""
        gate = self.metric.gate
        if gate is None:
            return None
        limits = [] if gate.min_e4 is None else [gate.min_e4]
        if gate.max_drop_e4 is not None and self.delta_e4 is not None and self.base_e4 is not None:
            limits.append(max(self.base_e4 - gate.max_drop_e4, 0))
        return max(limits, default=None)

    @property
    def result(self) -> str:
        """Return ``PASS`` only if at least one rule was checked and no rule failed."""
        gate = self.metric.gate
        if gate is None:
            return "no gate"
        if self.too_low or self.above_max:
            return "FAIL"
        if gate.min_e4 is None and gate.max_e4 is None and self.max_drop_skipped:
            return "NOT CHECKED"
        return "PASS"


def apply_gate(
    metric: MetricScore, *, base_e4: int | None, base_fingerprint: str | None
) -> GatedMetric:
    """Compare a metric with its entry in the base score file. ``None`` means no entry."""
    if base_e4 is None or base_fingerprint is None:
        return GatedMetric(metric, None, NotCompared.NO_BASE_SCORE)
    if base_fingerprint != metric.grader_fingerprint:
        return GatedMetric(metric, base_e4, NotCompared.GRADER_CHANGED)
    return GatedMetric(metric, base_e4, None)
