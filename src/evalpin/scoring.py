"""Exact scoring in units of 0.0001 (02 section 9.2). Pure code, no I/O.

All sums are ``Fraction``. The only rounding is the one in ``to_units``, half up.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Final

from evalpin import keys
from evalpin.config import Case, Gate
from evalpin.graders import DeterministicGrader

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


@dataclass(frozen=True, slots=True)
class GateUnits:
    """A gate in units. A key that is not set is ``None``."""

    min_e4: int | None = None
    max_drop_e4: int | None = None


@dataclass(frozen=True, slots=True)
class MetricScore:
    """The score of one grader in one suite."""

    suite: str
    grader_id: str
    score_e4: int
    case_count: int
    grader_fingerprint: str
    gate: GateUnits | None
    case_scores: tuple[tuple[str, Fraction], ...]


def gate_units(gate: Gate | None) -> GateUnits | None:
    """Convert a gate. Return ``None`` for no gate or a gate with no key set."""
    if gate is None or (gate.min is None and gate.max_drop is None):
        return None
    return GateUnits(
        min_e4=None if gate.min is None else gate_to_units(gate.min),
        max_drop_e4=None if gate.max_drop is None else gate_to_units(gate.max_drop),
    )


def score_metric(
    suite: str,
    grader: DeterministicGrader,
    cases: Sequence[Case],
    outputs: Mapping[str, str],
    gate: Gate | None = None,
) -> MetricScore:
    """Score every case and return the metric. ``outputs`` maps case id to output text."""
    case_scores = tuple((case.id, grader.score(case, outputs[case.id]).score) for case in cases)
    return MetricScore(
        suite=suite,
        grader_id=grader.grader_id,
        score_e4=to_units(mean([score for _, score in case_scores])),
        case_count=len(case_scores),
        grader_fingerprint=keys.grader_fingerprint(
            grader.type_name, grader.grader_id, grader.fingerprint_data()
        ),
        gate=gate_units(gate),
        case_scores=case_scores,
    )


def min_gate_fails(score_e4: int, gate: GateUnits | None) -> bool:
    """Return True if the gate has a ``min`` and the score is below it."""
    return gate is not None and gate.min_e4 is not None and score_e4 < gate.min_e4
