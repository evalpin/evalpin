"""Tests for the error annotation of GitHub Actions. The expected lines are written by hand."""

from __future__ import annotations

import io
import re
import sys
from fractions import Fraction
from typing import TextIO, cast

import pytest

from evalpin import cli, errors
from evalpin.annotation import MAX_METRICS, error_command
from evalpin.check_result import CheckResult, StaleRecording, SuiteResult
from evalpin.scoring import GatedMetric, GateUnits, MetricScore

START = "::error title=evalpin check::"
END = " The log and the job summary have the details."
MIN = GateUnits(min_e4=8000)
STALE = StaleRecording("qa/c-1", "::error::request changed", ())


def gated(
    score_e4: int,
    gate: GateUnits | None = MIN,
    base_e4: int | None = None,
    suite: str = "qa",
    grader_id: str = "exact",
) -> GatedMetric:
    metric = MetricScore(suite, grader_id, score_e4, 1, "sha256:0", gate, (("c-1", Fraction(1)),))
    return GatedMetric(metric, base_e4, None)


def result(
    *metrics: GatedMetric,
    stale: tuple[StaleRecording, ...] = (),
    missing: tuple[str, ...] = (),
    differences: tuple[str, ...] = (),
) -> CheckResult:
    return CheckResult(
        suites=(SuiteResult("qa", 1, metrics, {}),),
        base_ref="main",
        stale=stale,
        missing=missing,
        differences=differences,
        changed=(),
        notes=(),
        fix=None,
    )


def test_a_run_that_passes_has_no_annotation() -> None:
    assert error_command(result(gated(9000), gated(0, None))) is None


@pytest.mark.parametrize(
    ("found", "text"),
    [
        (result(gated(7500)), "The gate fails: qa/exact 0.7500 (min 0.8000)."),
        (
            result(gated(7500, GateUnits(min_e4=8000, max_drop_e4=500), 10000)),
            "The gate fails: qa/exact 0.7500 (min 0.8000, drop 0.2500, max_drop 0.0500).",
        ),
        (
            result(gated(3000, GateUnits(max_e4=2000)), gated(9000)),
            "The gate fails: qa/exact 0.3000 (max 0.2000).",
        ),
        (result(stale=(STALE,)), "Recordings: 1 stale, 0 missing."),
        (
            result(gated(7500), missing=("qa/c-2", "qa/c-3")),
            "Recordings: 0 stale, 2 missing. The gate fails: qa/exact 0.7500 (min 0.8000).",
        ),
        (result(gated(9000), differences=("::error::x",)), "The score file is not up to date."),
    ],
)
def test_the_annotation_has_our_words_the_numbers_and_the_ids(
    found: CheckResult, text: str
) -> None:
    assert error_command(found) == START + text + END


def test_a_long_list_of_metrics_has_a_limit() -> None:
    items = [gated(0, grader_id=f"g-{n}") for n in range(MAX_METRICS + 2)]
    line = error_command(result(*items))
    assert line is not None
    assert line.count("qa/g-") == MAX_METRICS
    assert line.endswith(f", and 2 more.{END}")
    exact = error_command(result(*items[:MAX_METRICS]))
    assert exact is not None
    assert "more" not in exact


LONGEST = "a" * 40


@pytest.mark.parametrize("name", ["a", "a-1", LONGEST])
def test_a_valid_id_is_in_the_annotation(name: str) -> None:
    line = error_command(result(gated(0, suite=name, grader_id=name)))
    assert line is not None
    assert f" {name}/{name} 0.0000 " in line


@pytest.mark.parametrize("where", ["suite", "grader_id"])
@pytest.mark.parametrize(
    "name",
    [
        "",
        LONGEST + "a",
        "qa%0A",
        "qa%",
        "q:a",
        "q::a",
        "q,a",
        "qa\n",
        "qa\r",
        "qa\n::error::x",
        "qa\u2028",
        "##[error]x",
        "Qa",
        "1a",
    ],
)
def test_an_id_that_is_not_valid_gives_no_annotation(name: str, where: str) -> None:
    bad = gated(0, suite=name) if where == "suite" else gated(0, grader_id=name)
    assert error_command(result(gated(0), bad)) is None


def test_a_secret_in_an_id_is_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    errors.register_secret("secret-word-1")
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", cli._SafeStream(stream))
    cli._write_annotation(result(gated(0, grader_id="secret-word-1")))
    err = stream.getvalue()
    assert "secret-word-1" not in err
    assert re.fullmatch(r"::error title=evalpin check::The gate fails: qa/\S+ 0\.0000 .*\n", err)


@pytest.mark.parametrize("layers", [1, 2])
def test_the_lines_around_the_annotation_are_still_escaped(layers: int) -> None:
    real = io.StringIO()
    stream = cli._SafeStream(real)
    if layers == 2:
        stream = cli._SafeStream(cast("TextIO", stream))
    stream.write("::error::before\n::error::open")
    stream.write_annotation(result(gated(7500)))
    stream.write("::error::after\n")
    stream.flush()
    assert real.getvalue().splitlines() == [
        r":\:error::before",
        r":\:error::open",
        f"{START}The gate fails: qa/exact 0.7500 (min 0.8000).{END}",
        r":\:error::after",
    ]


def test_a_stream_that_is_not_safe_gets_no_annotation(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    cli._write_annotation(result(gated(7500)))
    assert stream.getvalue() == ""
