"""Tests for scoring (#11). The expected values are written by hand."""

from __future__ import annotations

import dataclasses
import socket
from decimal import ROUND_HALF_UP, Decimal, localcontext
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from evalpin.config import Case, ExactGraderConfig, Gate
from evalpin.graders.deterministic import DeterministicGrader, build_grader
from evalpin.scoring import (
    UNITS_PER_ONE,
    GatedMetric,
    GateUnits,
    MetricScore,
    NotCompared,
    apply_gate,
    format_units,
    gate_to_units,
    gate_units,
    mean,
    metric_score,
    score_replies,
    to_units,
)

PROPERTY_SETTINGS = settings(derandomize=True, max_examples=300, database=None)

# The grader fingerprint of the default exact grader with id "exact-answer". The digest comes
# from printf '%s' '<canonical JSON>' | sha256sum on the host (see test_keys.py).
EXACT_ANSWER_FINGERPRINT = "sha256:21468f42b541ae9167c3db020e66b704e5da96f646e60e2fba9c7deb902bd710"


def score_metric(
    suite: str, grader: DeterministicGrader, cases: list[Case], outputs: dict[str, str]
) -> MetricScore:
    """Score each case, in the order of ``cases``."""
    scores = score_replies(suite, grader, [(case, outputs[case.id]) for case in cases])
    return metric_score(
        suite, grader, [(case.id, score) for case, score in zip(cases, scores, strict=True)]
    )


def gated(score: int, base: int | None, gate: GateUnits | None) -> GatedMetric:
    return GatedMetric(MetricScore("qa", "g", score, 1, "sha256:0", gate, ()), base, None)


def min_gate_fails(score: int, gate: GateUnits | None) -> bool:
    return gated(score, None, gate).below_min


def max_drop_gate_fails(score: int, base: int, gate: GateUnits | None) -> bool:
    return gated(score, base, gate).over_max_drop


class NetworkBlockedError(RuntimeError):
    """Raised when a test tries to use the network."""


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise NetworkBlockedError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def oracle(n: int, d: int) -> int:
    """Independent half-up rounding of n/d to units of 0.0001, with Decimal."""
    with localcontext() as ctx:
        ctx.prec = 200
        value = Decimal(n) / Decimal(d) * 10000
        return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def test_units_per_one() -> None:
    assert UNITS_PER_ONE == 10000


@pytest.mark.parametrize(
    ("mean_value", "expected"),
    [
        (Fraction(3, 4), 7500),
        (Fraction(1, 3), 3333),
        (Fraction(2, 3), 6667),
        (Fraction(1, 20000), 1),  # exactly 0.5: half up, not banker's rounding
        (Fraction(3, 20000), 2),  # exactly 1.5
        (Fraction(5, 20000), 3),  # exactly 2.5: banker's rounding would give 2
        (Fraction(9999, 20000), 5000),  # exactly 4999.5
        (Fraction(1, 30000), 0),
        (Fraction(17, 20), 8500),
        (Fraction(0), 0),
        (Fraction(1), 10000),
        (Fraction(1, 7), 1429),  # 1428.57...
        (Fraction(99999, 100000), 10000),  # 9999.9
        (Fraction(99995, 100000), 10000),  # exactly 9999.5
        (Fraction(99994, 100000), 9999),  # 9999.4
    ],
)
def test_to_units_hand_examples(mean_value: Fraction, expected: int) -> None:
    result = to_units(mean_value)
    assert result == expected
    assert type(result) is int


@pytest.mark.parametrize("value", [Fraction(-1, 10000), Fraction(10001, 10000)])
def test_to_units_rejects_a_mean_out_of_range(value: Fraction) -> None:
    with pytest.raises(ValueError, match=r"is not in 0\.\.1$"):
        to_units(value)


def test_acceptance_exact_answer_gives_0_7500() -> None:
    """Criterion 1 of #11: 4 cases, 3 correct, gives 7500 and prints as 0.7500."""
    grader = build_grader(ExactGraderConfig(id="exact-answer", type="exact"))
    cases = [
        Case(id="q-001", vars={}, expected="a"),
        Case(id="q-002", vars={}, expected="b"),
        Case(id="q-003", vars={}, expected="c"),
        Case(id="q-004", vars={}, expected="d"),
    ]
    outputs = {"q-001": "a", "q-002": "b", "q-003": "wrong", "q-004": " d "}
    metric = score_metric("support-qa", grader, cases, outputs)
    assert metric.score_e4 == 7500
    assert format_units(metric.score_e4) == "0.7500"
    assert f"exact-answer {format_units(metric.score_e4)}" == "exact-answer 0.7500"


def test_score_metric_fields() -> None:
    grader = build_grader(ExactGraderConfig(id="exact-answer", type="exact"))
    cases = [
        Case(id="b-2", vars={}, expected="x"),
        Case(id="a-1", vars={}, expected="y"),
        Case(id="c-3", vars={}, expected="z"),
    ]
    # The outputs mapping has another order and an extra key: only the cases count.
    outputs = {"c-3": "z", "a-1": "nope", "b-2": "x", "extra": "ignored"}
    metric = score_metric("qa", grader, cases, outputs)
    assert isinstance(metric, MetricScore)
    assert metric.suite == "qa"
    assert metric.grader_id == "exact-answer"
    assert metric.case_count == 3
    assert metric.score_e4 == 6667  # 2/3
    assert metric.grader_fingerprint == EXACT_ANSWER_FINGERPRINT
    assert metric.case_scores == (
        ("b-2", Fraction(1)),
        ("a-1", Fraction(0)),
        ("c-3", Fraction(1)),
    )


def test_score_metric_one_third_rounds_down_and_two_thirds_rounds_up() -> None:
    grader = build_grader(ExactGraderConfig(id="g", type="exact"))
    cases = [Case(id=f"c-{i}", vars={}, expected="x") for i in range(3)]
    one = score_metric("qa", grader, cases, {"c-0": "x", "c-1": "n", "c-2": "n"})
    two = score_metric("qa", grader, cases, {"c-0": "x", "c-1": "x", "c-2": "n"})
    assert (one.score_e4, two.score_e4) == (3333, 6667)


def test_score_metric_fingerprint_depends_on_options() -> None:
    plain = build_grader(ExactGraderConfig(id="exact-answer", type="exact"))
    folded = build_grader(
        ExactGraderConfig.model_validate(
            {"id": "exact-answer", "type": "exact", "options": {"casefold": True}}
        )
    )
    cases = [Case(id="q", vars={}, expected="paris")]
    a = score_metric("qa", plain, cases, {"q": " Paris "})
    b = score_metric("qa", folded, cases, {"q": " Paris "})
    assert a.grader_fingerprint == EXACT_ANSWER_FINGERPRINT
    assert b.grader_fingerprint != a.grader_fingerprint
    assert (a.score_e4, b.score_e4) == (0, 10000)


def test_score_metric_missing_output_is_key_error() -> None:
    grader = build_grader(ExactGraderConfig(id="g", type="exact"))
    cases = [Case(id="q-1", vars={}, expected="x")]
    with pytest.raises(KeyError):
        score_metric("qa", grader, cases, {})


def test_metric_score_is_frozen() -> None:
    grader = build_grader(ExactGraderConfig(id="g", type="exact"))
    metric = score_metric("qa", grader, [Case(id="q", vars={}, expected="x")], {"q": "x"})
    with pytest.raises(dataclasses.FrozenInstanceError):
        metric.score_e4 = 1  # type: ignore[misc]


def test_mean_is_exact() -> None:
    assert mean([Fraction(1), Fraction(0), Fraction(1), Fraction(1)]) == Fraction(3, 4)
    assert mean([Fraction(1, 3), Fraction(1, 6)]) == Fraction(1, 4)
    assert mean([Fraction(1)]) == Fraction(1)
    assert isinstance(mean([Fraction(1), Fraction(0)]), Fraction)


def test_mean_of_nothing_is_value_error() -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - the spec gives no message text
        mean([])


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0.7, 7000),
        (0.05, 500),
        (0.0001, 1),
        (0.1, 1000),
        (0.29, 2900),  # 0.29 * 10000 in binary floats is 2899.9999999999995
        (0.57, 5700),  # 0.57 * 10000 in binary floats is 5699.999999999999
        (0.0, 0),
        (1.0, 10000),
        (0, 0),
        (1, 10000),
        (0.9999, 9999),
        (0.5, 5000),
    ],
)
def test_gate_to_units_valid(value: float, expected: int) -> None:
    result = gate_to_units(value)
    assert result == expected
    assert type(result) is int


@pytest.mark.parametrize(
    ("units", "expected"),
    [
        (7500, "0.7500"),
        (10000, "1.0000"),
        (5, "0.0005"),
        (0, "0.0000"),
        (1, "0.0001"),
        (10, "0.0010"),
        (100, "0.0100"),
        (1000, "0.1000"),
        (9999, "0.9999"),
        (8500, "0.8500"),
    ],
)
def test_format_units(units: int, expected: str) -> None:
    assert format_units(units) == expected


def test_gate_units_none_and_empty_gate_give_none() -> None:
    assert gate_units(None) is None
    assert gate_units(Gate()) is None


def test_gate_units_min_only() -> None:
    assert gate_units(Gate(min=0.7)) == GateUnits(min_e4=7000, max_drop_e4=None)


def test_gate_units_max_drop_only() -> None:
    assert gate_units(Gate(max_drop=0.05)) == GateUnits(min_e4=None, max_drop_e4=500)


def test_gate_units_both() -> None:
    assert gate_units(Gate(min=0.7, max_drop=0.05)) == GateUnits(min_e4=7000, max_drop_e4=500)


def test_gate_units_zero_is_a_set_value() -> None:
    assert gate_units(Gate(min=0.0)) == GateUnits(min_e4=0, max_drop_e4=None)
    assert gate_units(Gate(max_drop=0.0)) == GateUnits(min_e4=None, max_drop_e4=0)


def test_gate_units_defaults_are_none_and_frozen() -> None:
    units = GateUnits()
    assert units.min_e4 is None
    assert units.max_drop_e4 is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        units.min_e4 = 1  # type: ignore[misc]


def test_min_gate_fails_boundaries() -> None:
    gate = GateUnits(min_e4=7000)
    assert min_gate_fails(6999, gate) is True
    assert min_gate_fails(7000, gate) is False
    assert min_gate_fails(7001, gate) is False


def test_min_gate_fails_without_min_never_fails() -> None:
    assert min_gate_fails(0, None) is False
    assert min_gate_fails(0, GateUnits()) is False
    assert min_gate_fails(0, GateUnits(max_drop_e4=500)) is False


def test_min_gate_fails_min_zero_never_fails() -> None:
    assert min_gate_fails(0, GateUnits(min_e4=0)) is False


@PROPERTY_SETTINGS
@given(d=st.integers(min_value=1, max_value=10**6), data=st.data())
def test_to_units_matches_the_decimal_oracle_small_denominators(
    d: int, data: st.DataObject
) -> None:
    n = data.draw(st.integers(min_value=0, max_value=d))
    assert to_units(Fraction(n, d)) == oracle(n, d)


@PROPERTY_SETTINGS
@given(d=st.integers(min_value=1, max_value=10**30), data=st.data())
def test_to_units_matches_the_decimal_oracle_large_denominators(
    d: int, data: st.DataObject
) -> None:
    n = data.draw(st.integers(min_value=0, max_value=d))
    assert to_units(Fraction(n, d)) == oracle(n, d)


@PROPERTY_SETTINGS
@given(data=st.data())
def test_to_units_matches_the_oracle_on_exact_halves(data: st.DataObject) -> None:
    # Fractions (2k+1)/20000 are exact ties between two units: they must round up.
    n = 2 * data.draw(st.integers(min_value=0, max_value=9999)) + 1
    assert to_units(Fraction(n, 20000)) == (n + 1) // 2
    assert to_units(Fraction(n, 20000)) == oracle(n, 20000)


@PROPERTY_SETTINGS
@given(k=st.integers(min_value=0, max_value=10000), m=st.integers(min_value=1, max_value=10**6))
def test_to_units_of_k_over_10000_is_k(k: int, m: int) -> None:
    assert to_units(Fraction(k * m, 10000 * m)) == k
    assert to_units(Fraction(k, 10000)) == k


@PROPERTY_SETTINGS
@given(d=st.integers(min_value=1, max_value=10**12), data=st.data())
def test_to_units_is_in_range(d: int, data: st.DataObject) -> None:
    n = data.draw(st.integers(min_value=0, max_value=d))
    assert 0 <= to_units(Fraction(n, d)) <= 10000


@PROPERTY_SETTINGS
@given(
    d1=st.integers(min_value=1, max_value=10**9),
    d2=st.integers(min_value=1, max_value=10**9),
    data=st.data(),
)
def test_to_units_is_monotonic(d1: int, d2: int, data: st.DataObject) -> None:
    a = Fraction(data.draw(st.integers(min_value=0, max_value=d1)), d1)
    b = Fraction(data.draw(st.integers(min_value=0, max_value=d2)), d2)
    low, high = sorted((a, b))
    assert to_units(low) <= to_units(high)


@PROPERTY_SETTINGS
@given(units=st.integers(min_value=0, max_value=10000))
def test_format_units_property(units: int) -> None:
    text = format_units(units)
    whole, _, fraction = text.partition(".")
    assert len(fraction) == 4
    assert int(whole) * 10000 + int(fraction) == units


@PROPERTY_SETTINGS
@given(scores=st.lists(st.sampled_from([Fraction(0), Fraction(1)]), min_size=1, max_size=50))
def test_mean_of_0_and_1_scores_is_the_ratio(scores: list[Fraction]) -> None:
    assert mean(scores) == Fraction(sum(scores), len(scores))
    assert to_units(mean(scores)) == oracle(int(sum(scores)), len(scores))


# --- max_drop ---


def metric_with(score_e4: int, gate: GateUnits | None, fingerprint: str = "a") -> MetricScore:
    return MetricScore("qa", "g", score_e4, 20, fingerprint, gate, ())


@pytest.mark.parametrize(
    ("score", "base", "max_drop", "fails"),
    [
        (8500, 9000, 300, True),
        (8500, 9000, 500, False),
        (8000, 9000, 300, True),
        (8000, 9000, 500, True),
        (7143, 8571, 1429, False),
        (8499, 9000, 500, True),
        (9000, 9000, 0, False),
        (8999, 9000, 0, True),
        (10000, 0, 0, False),
    ],
)
def test_max_drop_gate(score: int, base: int, max_drop: int, fails: bool) -> None:
    assert max_drop_gate_fails(score, base, GateUnits(max_drop_e4=max_drop)) is fails


@pytest.mark.parametrize(
    ("cases", "steps", "max_drop", "step"),
    [
        # By hand: 1/20 = 0.05, 1/7 = 0.142857..., 1/(20 * 4) = 0.0125, 1/(20 * 3) = 0.016666...
        (20, 1, 300, 500),
        (20, 1, 499, 500),
        (20, 1, 500, None),
        (7, 1, 1428, 1429),
        (7, 1, 1429, None),
        (20, 4, 124, 125),
        (20, 4, 125, None),  # one point passes: a possible choice for a judge
        (20, 3, 166, 167),
        (20, 3, 167, None),
        (20, 1, 0, None),  # a clear choice: no drop is permitted
        (20, 1, None, None),
    ],
)
def test_a_failed_max_drop_that_permits_no_step(
    cases: int, steps: int, max_drop: int | None, step: int | None
) -> None:
    gate = GateUnits(min_e4=1, max_drop_e4=max_drop)
    metric = MetricScore("qa", "g", 5000, cases, "a", gate, (), steps)
    item = apply_gate(metric, base_e4=9000, base_fingerprint="a")
    assert item.step_over_max_drop_e4 == step


@pytest.mark.parametrize(("base", "fingerprint"), [(5000, "a"), (9000, "b"), (None, None)])
def test_a_max_drop_that_does_not_fail_has_no_step(base: int | None, fingerprint: str) -> None:
    item = apply_gate(
        metric_with(5000, GateUnits(max_drop_e4=100)), base_e4=base, base_fingerprint=fingerprint
    )
    assert item.step_over_max_drop_e4 is None


def test_max_drop_gate_with_no_key_never_fails() -> None:
    assert not max_drop_gate_fails(0, 10000, None)
    assert not max_drop_gate_fails(0, 10000, GateUnits(min_e4=1))


@given(
    st.integers(0, 10000),
    st.integers(0, 10000),
    st.integers(0, 10000),
)
@settings(derandomize=True, database=None)
def test_max_drop_gate_agrees_with_fractions(score: int, base: int, max_drop: int) -> None:
    expected = Fraction(base, 10000) - Fraction(score, 10000) > Fraction(max_drop, 10000)
    assert max_drop_gate_fails(score, base, GateUnits(max_drop_e4=max_drop)) is expected


BOTH = GateUnits(min_e4=5000, max_drop_e4=500)
DROP = GateUnits(max_drop_e4=500)
MIN = GateUnits(min_e4=5000)


@pytest.mark.parametrize(
    ("score", "gate", "base", "base_fingerprint", "result", "not_compared"),
    [
        (9000, BOTH, 9000, "a", "PASS", None),
        (8000, BOTH, 9000, "a", "FAIL", None),
        (4900, BOTH, 5000, "a", "FAIL", None),
        (8000, BOTH, 9000, "b", "PASS", NotCompared.GRADER_CHANGED),
        (4000, BOTH, 9000, "b", "FAIL", NotCompared.GRADER_CHANGED),
        (8000, BOTH, None, None, "PASS", NotCompared.NO_BASE_SCORE),
        (8000, DROP, None, None, "NOT CHECKED", NotCompared.NO_BASE_SCORE),
        (8000, DROP, 9000, "b", "NOT CHECKED", NotCompared.GRADER_CHANGED),
        (8000, MIN, None, None, "PASS", NotCompared.NO_BASE_SCORE),
        (0, None, 9000, "a", "no gate", None),
    ],
)
def test_result_of_a_metric(
    score: int,
    gate: GateUnits | None,
    base: int | None,
    base_fingerprint: str | None,
    result: str,
    not_compared: NotCompared | None,
) -> None:
    item = apply_gate(metric_with(score, gate), base_e4=base, base_fingerprint=base_fingerprint)
    assert (item.result, item.not_compared) == (result, not_compared)
    assert (item.delta_e4 is None) == (not_compared is not None)
