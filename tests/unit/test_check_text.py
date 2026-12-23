"""Tests for the data and the plain text of ``check``. The expected lines are written by hand."""

from __future__ import annotations

import pytest

from evalpin.baseref import ChangedRecording
from evalpin.check_result import CheckResult, Note, NoteKind, StaleRecording, SuiteResult
from evalpin.check_text import MAX_PATHS, check_lines, path_list, result_text
from evalpin.report import UnscoredMetric
from evalpin.scoring import GatedMetric, GateUnits, MetricScore, NotCompared
from evalpin.stale import Change

FIX = "Run `evalpin record`."


def gated(
    score_e4: int,
    *,
    gate: GateUnits | None = None,
    base_e4: int | None = None,
    not_compared: NotCompared | None = None,
    grader_id: str = "exact",
) -> GatedMetric:
    """Return one metric of the suite ``qa`` with 4 cases."""
    metric = MetricScore("qa", grader_id, score_e4, 4, "sha256:0", gate, ())
    return GatedMetric(metric, base_e4, not_compared)


def result(
    *metrics: GatedMetric | UnscoredMetric,
    stale: tuple[StaleRecording, ...] = (),
    missing: tuple[str, ...] = (),
    differences: tuple[str, ...] = (),
    changed: tuple[ChangedRecording, ...] | None = (),
    orphans: tuple[Note, ...] = (),
    notes: tuple[Note, ...] = (),
    fix: str | None = None,
) -> CheckResult:
    """Return a result with the one suite ``qa``."""
    return CheckResult(
        suites=(SuiteResult("qa", 4, metrics),),
        stale=stale,
        missing=missing,
        differences=differences,
        changed=changed,
        orphans=orphans,
        notes=notes,
        fix=fix,
    )


def test_a_metric_with_a_base_shows_each_number_and_each_failed_rule() -> None:
    gate = GateUnits(min_e4=9000, max_drop_e4=500)
    assert check_lines(result(gated(7500, gate=gate, base_e4=10000))) == [
        "suite qa (4 cases)",
        "  exact   0.7500  base 1.0000  delta -0.2500  min 0.9000  max_drop 0.0500  FAIL",
        "    0.7500 < min 0.9000 FAIL",
        "    drop 0.2500 > max_drop 0.0500 FAIL",
        "result: exit 1 GATE_FAILED (1 below min, 1 over max_drop)",
    ]


def test_the_names_of_the_metrics_have_one_width() -> None:
    lines = check_lines(
        result(gated(10000, base_e4=10000), gated(5000, base_e4=2500, grader_id="has-word"))
    )
    assert lines[1:3] == [
        "  exact      1.0000  base 1.0000  delta 0.0000   min -       max_drop -       no gate",
        "  has-word   0.5000  base 0.2500  delta +0.2500  min -       max_drop -       no gate",
    ]


@pytest.mark.parametrize(
    ("score_e4", "gate", "expected"),
    [
        (7500, None, "  exact 0.7500 (no gate)"),
        (7500, GateUnits(min_e4=9000), "  exact 0.7500 < min 0.9000 FAIL"),
        (9000, GateUnits(min_e4=9000), "  exact 0.9000 >= min 0.9000 PASS"),
        (
            7500,
            GateUnits(max_drop_e4=500),
            "  exact 0.7500 (max_drop 0.0500 is not checked)",
        ),
        (
            9000,
            GateUnits(min_e4=9000, max_drop_e4=500),
            "  exact 0.9000 >= min 0.9000 PASS (max_drop 0.0500 is not checked)",
        ),
    ],
)
def test_a_metric_with_no_base_ref_has_a_short_line(
    score_e4: int, gate: GateUnits | None, expected: str
) -> None:
    item = gated(score_e4, gate=gate, not_compared=NotCompared.NO_BASE_REF)
    assert check_lines(result(item, changed=None))[1] == expected


def test_a_metric_that_is_not_compared_says_why() -> None:
    item = gated(
        9000,
        gate=GateUnits(max_drop_e4=500),
        base_e4=9500,
        not_compared=NotCompared.GRADER_CHANGED,
    )
    assert check_lines(result(item))[1] == (
        "  exact   0.9000  base 0.9500  delta -        min -       max_drop 0.0500"
        "  NOT CHECKED (grader changed)"
    )


def test_all_parts_have_a_fixed_order() -> None:
    lines = check_lines(
        result(
            UnscoredMetric("qa", "exact", None),
            stale=(
                StaleRecording("qa/a", "request changed", (Change("model", '"old"', '"new"'),)),
                StaleRecording("qa/b", "file edited by hand", ()),
            ),
            missing=("qa/c",),
            differences=("old: in the file, not in the config",),
            changed=(ChangedRecording("M", "r/a.json"),),
            orphans=(Note(NoteKind.NOTICE, "orphan"),),
            notes=(Note(NoteKind.WARNING, "first"), Note(NoteKind.NOTICE, "second")),
            fix=FIX,
        )
    )
    assert lines == [
        "suite qa (4 cases)",
        "  no scores, because a recording is stale or missing",
        "STALE qa/a: request changed",
        "  changed: model",
        '    - "old"',
        '    + "new"',
        "STALE qa/b: file edited by hand",
        "MISSING qa/c",
        "score file does not match the recordings",
        "  old: in the file, not in the config",
        FIX,
        "notice: orphan",
        "changed recordings (1): r/a.json",
        "warning: first",
        "notice: second",
        "result: exit 3 STALE (2 stale, 1 missing, score file mismatch)",
    ]


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        (result(gated(10000, base_e4=10000)), "exit 0 OK"),
        (result(missing=("qa/a",)), "exit 3 STALE (0 stale, 1 missing)"),
        (result(differences=("x",)), "exit 3 STALE (score file mismatch)"),
    ],
)
def test_the_result_text_has_the_exit_code_and_the_reasons(
    found: CheckResult, expected: str
) -> None:
    assert result_text(found) == expected


def test_a_stale_recording_and_a_failed_gate_are_both_in_the_result() -> None:
    """The exit code has one reason, but a person must see both."""
    found = result(
        gated(1, gate=GateUnits(min_e4=9000), not_compared=NotCompared.NO_BASE_REF),
        missing=("other/a",),
    )
    assert found.findings.stale
    assert found.findings.gate_failed
    assert result_text(found) == "exit 3 STALE (0 stale, 1 missing, 1 below min)"


def test_a_long_list_of_paths_says_how_many_are_not_shown() -> None:
    names = [str(i) for i in range(MAX_PATHS + 2)]
    assert path_list(names[:2]) == "(2): 0, 1"
    assert path_list(names[:MAX_PATHS]).endswith(", 19")
    assert path_list(names).endswith(", 19 and 2 more")
