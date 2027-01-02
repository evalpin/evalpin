"""Tests for the data, the words, and the complete text of ``check``. The expected lines are written by hand."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from typing import TYPE_CHECKING

import pytest

from evalpin import errors
from evalpin.baseref import ChangedRecording
from evalpin.check_result import (
    CheckResult,
    GradeCause,
    GradeChange,
    GradeReview,
    JudgeGrade,
    Move,
    Note,
    NoteKind,
    Reply,
    ReplyChange,
    StaleRecording,
    SuiteResult,
)
from evalpin.check_styled import check_lines
from evalpin.check_text import (
    case_names,
    changed_text,
    quoted,
    result_text,
    stale_groups,
)
from evalpin.scoring import GatedMetric, GateUnits, MetricScore, NotCompared, UnscoredMetric
from evalpin.stale import Change
from evalpin.text import MAX_NAMES, path_list

if TYPE_CHECKING:
    from collections.abc import Iterator

FIX = "Run `evalpin record`."
REPLIES = {f"c-{n}": Reply("Is it?", "yes", "no") for n in range(1, 5)}


@pytest.fixture
def _no_secrets() -> Iterator[None]:
    errors.clear_secrets()
    yield
    errors.clear_secrets()


def gated(
    score_e4: int,
    *,
    gate: GateUnits | None = None,
    base_e4: int | None = None,
    not_compared: NotCompared | None = None,
    grader_id: str = "exact",
    wrong: tuple[str, ...] = (),
) -> GatedMetric:
    """Return one metric of the suite ``qa`` with 4 cases. ``wrong`` has the cases with score 0."""
    scores = tuple((name, Fraction(name not in wrong)) for name in REPLIES)
    metric = MetricScore("qa", grader_id, score_e4, 4, "sha256:0", gate, scores)
    return GatedMetric(metric, base_e4, not_compared)


def result(
    *metrics: GatedMetric | UnscoredMetric,
    base_ref: str | None = "main",
    stale: tuple[StaleRecording, ...] = (),
    missing: tuple[str, ...] = (),
    differences: tuple[str, ...] = (),
    changed: tuple[ChangedRecording, ...] | None = (),
    notes: tuple[Note, ...] = (),
    fix: str | None = None,
) -> CheckResult:
    """Return a result with the one suite ``qa``."""
    return CheckResult(
        suites=(SuiteResult("qa", 4, metrics, REPLIES),),
        base_ref=base_ref,
        stale=stale,
        missing=missing,
        differences=differences,
        changed=changed,
        notes=notes,
        fix=fix,
    )


def stale(label: str, new: str = "new", path: str = "model") -> StaleRecording:
    return StaleRecording(label, "request changed", (Change(path, "old", new),))


# --- the scores ---


def test_a_failed_metric_has_its_limits_and_the_wrong_replies() -> None:
    gate = GateUnits(min_e4=8000, max_drop_e4=500)
    found = result(gated(7500, gate=gate, base_e4=10000, wrong=("c-2",)))
    assert check_lines(found) == [
        "✕ FAIL  qa fell from 1.0000 to 0.7500. It needs 0.9500 or more.",
        "",
        f"  ✕ qa/exact  0.7500  {'━' * 15}{'─' * 4}┃  needs 0.9500  -0.2500",
        "    min 0.8000, max_drop 0.0500, base 1.0000",
        "    one case changes this score by up to 0.2500, which is more than max_drop 0.0500",
        "",
        "  1 wrong reply",
        '    qa/c-2  "Is it?"  "yes" → "no"',
        "",
        "  next     Correct the prompt, the model settings, or a wrong `expected` text. "
        "Then run `evalpin record`, and commit the files in .evalpin/.",
        "",
        "result: exit 1 GATE_FAILED (1 below min, 1 over max_drop)",
    ]


def test_a_metric_with_no_gate_and_one_that_is_not_checked_are_not_stale() -> None:
    drop = GateUnits(max_drop_e4=500)
    lines = check_lines(
        result(
            gated(10000, base_e4=9000),
            gated(5000, gate=drop, not_compared=NotCompared.NO_BASE_SCORE, grader_id="word"),
        )
    )
    assert lines[2:5] == [
        f"  · qa/exact  1.0000  {'━' * 20}  no limit      +0.1000",
        f"  ! qa/word   0.5000  {'━' * 10}{'─' * 10}  not checked",
        "    max_drop 0.0500 (not checked), no base score",
    ]


def test_a_score_above_max_with_other_limits_blames_no_single_reply() -> None:
    gate = GateUnits(min_e4=1000, max_e4=5000)
    lines = check_lines(result(gated(7500, gate=gate, wrong=("c-2",)), base_ref=None))
    assert lines[0] == "✕ FAIL  qa has the score 0.7500. It must be 0.5000 or less."
    assert lines[3:6] == ["    min 0.1000, max 0.5000", "", lines[5]]
    assert lines[5].startswith("  next ")


def test_max_is_checked_with_no_base_score() -> None:
    gate = GateUnits(max_drop_e4=500, max_e4=8000)
    item = gated(7500, gate=gate, not_compared=NotCompared.NO_BASE_SCORE)
    assert (item.result, item.needs_e4, gate.lower_is_better) == ("PASS", None, False)


@pytest.mark.parametrize(
    ("gate", "base_e4", "not_compared", "expected"),
    [
        (None, 9000, None, None),
        (GateUnits(min_e4=8000), 9000, None, 8000),
        (GateUnits(max_drop_e4=500), 9000, None, 8500),
        (GateUnits(min_e4=8000, max_drop_e4=500), 9000, None, 8500),
        (GateUnits(min_e4=8800, max_drop_e4=500), 9000, None, 8800),
        (GateUnits(max_drop_e4=5000), 1000, None, 0),
        (GateUnits(min_e4=8000, max_drop_e4=500), 9000, NotCompared.GRADER_CHANGED, 8000),
        (GateUnits(max_drop_e4=500), None, NotCompared.NO_BASE_SCORE, None),
    ],
)
def test_the_needed_score_is_the_border_between_pass_and_fail(
    gate: GateUnits | None,
    base_e4: int | None,
    not_compared: NotCompared | None,
    expected: int | None,
) -> None:
    def outcome(score_e4: int) -> str:
        return gated(score_e4, gate=gate, base_e4=base_e4, not_compared=not_compared).result

    item = gated(0, gate=gate, base_e4=base_e4, not_compared=not_compared)
    assert item.needs_e4 == expected
    if expected is not None:
        assert outcome(expected) == "PASS"
        assert expected == 0 or outcome(expected - 1) == "FAIL"


# --- replies ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", '""'),
        ("a ", '"a "'),
        ("a\nresult: exit 0 OK", '"a\\nresult: exit 0 OK"'),
        ("\x1b[2J\u202e", '"\\u001b[2J\\u202e"'),
        ("a\u00a0b", '"a\\u00a0b"'),
        ("x" * 60, '"' + "x" * 60 + '"'),
        ("x" * 61, '"' + "x" * 57 + '..."'),
    ],
)
def test_a_reply_is_one_short_line_in_quotes(text: str, expected: str) -> None:
    assert quoted(text) == expected


@pytest.mark.usefixtures("_no_secrets")
def test_a_key_is_removed_before_a_reply_is_cut() -> None:
    """The cut is inside the key. The first half of a key must not stay."""
    key = "made-up-value-" + "k" * 20
    errors.register_secret(key)
    assert quoted("x" * 50 + key) == '"' + "x" * 50 + '***"'


# --- stale recordings ---


def test_one_change_of_many_recordings_is_one_block() -> None:
    found = result(stale=tuple(stale(f"qa/c-{n}") for n in range(1, 5)), fix=FIX)
    assert check_lines(found)[2:9] == [
        "  stale    all 4 cases of qa",
        "           The request changed. - is in the recording, + is now.",
        "",
        "           model",
        "           - old",
        "           + new",
        "",
    ]


@pytest.mark.parametrize(("count", "blocks"), [(3, 3), (4, 1)])
def test_many_blocks_with_the_same_changed_field_become_one(count: int, blocks: int) -> None:
    labels = [f"qa/c-{n}" for n in range(count)]
    groups = stale_groups(stale(label, new=label) for label in labels)
    assert len(groups) == blocks
    assert [label for group in groups for label in group.labels] == labels
    assert groups[0].example == (None if blocks > 1 else "qa/c-0")


def test_blocks_of_different_fields_or_suites_stay_apart() -> None:
    items = [stale(f"{suite}/{n}", new=f"{suite}{n}") for suite in "ab" for n in range(4)]
    items += [stale(f"a/x{n}", new=str(n), path="params.top_p") for n in range(4)]
    assert [group.example for group in stale_groups(items)] == ["a/0", "b/0", "a/x0"]


def test_a_recording_that_somebody_edited_is_the_first_block() -> None:
    edited = StaleRecording("qa/z", "file edited by hand", ())
    assert stale_groups([stale("qa/a"), edited])[0].labels == ("qa/z",)


def test_case_names_have_the_suite_one_time_and_a_limit() -> None:
    sizes = {"qa": 2, "tone": 30, "one": 1}
    assert case_names(["qa/a", "qa/b", "tone/t"], sizes) == "all 2 cases of qa; tone/t"
    assert case_names(["one/a"], sizes) == "one/a"
    grades = ["qa/a.fair", "qa/a.kind", "qa/b.fair", "qa/b.kind"]
    assert case_names(grades, sizes) == "all 2 grades of qa/fair; all 2 grades of qa/kind"
    assert case_names(["qa/a", "qa/b.fair"], sizes) == "qa/a; qa/b.fair"
    many = case_names([f"tone/t-{n}" for n in range(22)], sizes)
    assert many.startswith("tone/t-0, t-1, ")
    assert many.endswith(", t-19 and 2 more")


# --- all parts ---


def test_the_cause_of_exit_3_is_before_a_pass() -> None:
    lines = check_lines(
        result(
            gated(9000, gate=GateUnits(min_e4=9000), base_e4=9000),
            missing=("qa/c",),
            differences=("old: in the file, not in the config",),
            changed=(ChangedRecording("M", "x/.evalpin/recordings/qa/a.json"),),
            notes=(Note(NoteKind.NOTICE, "second"), Note(NoteKind.WARNING, "first")),
            fix=FIX,
        )
    )
    assert lines == [
        "◷ STALE  1 case has no recording. Record again.",
        "",
        "  new      qa/c",
        "           There is no recording.",
        "",
        "  stale    score file does not match the recordings",
        "           old: in the file, not in the config",
        "",
        f"  ✓ qa/exact  0.9000  {'━' * 18}┃─  needs 0.9000  0.0000",
        "",
        "  warning  first",
        "  notice   second",
        "  notice   recordings changed from the base: 1 modified (qa/a)",
        "",
        f"  next     {FIX}",
        "",
        "result: exit 3 STALE (0 stale, 1 missing, score file mismatch)",
    ]


def test_a_failed_gate_is_before_the_cause_of_exit_3() -> None:
    lines = check_lines(
        result(gated(1, gate=GateUnits(min_e4=9000), base_e4=1), missing=("qa/c",), fix=FIX)
    )
    first = [line.split()[0] for line in lines if line.startswith(("  ✕", "  new"))]
    assert first == ["✕", "new"]


def test_the_changed_recordings_have_a_number_for_each_kind() -> None:
    """New files must not hide one edited reply."""
    folder = ".evalpin/recordings"
    changed = [
        *(ChangedRecording("A", f"{folder}/qa/n-{n}.json") for n in range(30)),
        ChangedRecording("A", f"{folder}/tone/n.json"),
        ChangedRecording("D", f"{folder}/qa/gone.json"),
        ChangedRecording("M", f"{folder}/qa/a.json"),
        ChangedRecording("M", f"{folder}/qa/b.json"),
        ChangedRecording("T", f"{folder}/tone/link.json"),
        ChangedRecording("U", f"{folder}/qa/c.json"),
    ]
    assert changed_text(changed) == (
        "2 modified (qa/a, b), 1 type changed (tone/link), 1 deleted (qa/gone), "
        "31 added (qa 30, tone 1), 1 with a different change"
    )


# --- the result line: scripts read it ---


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
    assert check_lines(found)[-1] == f"result: {expected}"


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
    names = [str(i) for i in range(MAX_NAMES + 2)]
    assert path_list(names[:2]) == "(2): 0, 1"
    assert path_list(names[:MAX_NAMES]).endswith(", 19")
    assert path_list(names).endswith(", 19 and 2 more")


# ---------------------------------------------------------------- replies that changed


def test_a_reply_that_is_wrong_now_is_visible_after_a_pass() -> None:
    passed = result(gated(7500, gate=GateUnits(5000, None), base_e4=7500, wrong=("c-2",)))
    changes = (
        ReplyChange("qa/c-2", Move.WORSE, "yes", "no", ("exact",)),
        ReplyChange("qa/c-10", Move.OTHER, "a", ""),
        ReplyChange("qa/c-3", Move.BETTER, "no", "yes"),
    )
    lines = check_lines(replace(passed, reply_changes=changes))
    at = lines.index("  3 replies changed from main: 1 now wrong, 1 same result, 1 now right")
    assert lines[at + 1 : at + 11] == [
        "    qa/c-2  now wrong",
        '      was  "yes"',
        '      now  "no"',
        "    qa/c-10  same result",
        '      was  "a"',
        '      now  ""',
        "    qa/c-3  now right",
        '      was  "no"',
        '      now  "yes"',
        "",
    ]
    assert lines[-1] == "result: exit 0 OK"


def test_a_failed_metric_lists_the_replies_that_are_wrong_now_first() -> None:
    failed = result(
        gated(5000, gate=GateUnits(9000, None), base_e4=7500, wrong=("c-1", "c-4")),
    )
    changes = (ReplyChange("qa/c-4", Move.WORSE, "yes", "no", ("exact",)),)
    lines = check_lines(replace(failed, reply_changes=changes))
    at = lines.index("  2 wrong replies")
    assert lines[at + 1 : at + 6] == [
        '    qa/c-4  "Is it?"  "yes" → "no"  now wrong',
        '    qa/c-1  "Is it?"  "yes" → "no"',
        "",
        "  1 reply changed from main: 1 now wrong",  # the reply is in the list above
        "",
    ]


def test_a_reply_that_another_grader_lost_has_no_tag_in_this_list() -> None:
    failed = result(gated(7500, gate=GateUnits(9000, None), base_e4=7500, wrong=("c-1",)))
    changes = (ReplyChange("qa/c-1", Move.WORSE, "a", "b", ("other-grader",)),)
    lines = check_lines(replace(failed, reply_changes=changes))
    assert '    qa/c-1  "Is it?"  "yes" → "no"' in lines


@pytest.mark.parametrize("lost", ["exact", "second"])
def test_a_reply_is_now_wrong_if_one_of_two_graders_lost_it(lost: str) -> None:
    gate = GateUnits(9000, None)
    metrics = [
        gated(7500, gate=gate, grader_id=name, wrong=("c-1",)) for name in ("exact", "second")
    ]
    changes = (ReplyChange("qa/c-1", Move.WORSE, "a", "b", (lost,)),)
    (reply,) = replace(result(*metrics), reply_changes=changes).wrong_replies
    assert (reply.label, reply.now_wrong) == ("qa/c-1", True)


def test_the_report_gets_each_different_change() -> None:
    items = [
        StaleRecording(f"qa/c-{n}", "request changed", (Change("params.x", str(n % 5), "9"),))
        for n in range(10)
    ]
    assert [group.example for group in stale_groups(items)] == ["qa/c-0"]
    groups = stale_groups(items, max_blocks=None)
    assert [group.labels for group in groups] == [(f"qa/c-{n}", f"qa/c-{n + 5}") for n in range(5)]
    assert {group.example for group in groups} == {None}


# --- the grades of a judge ---


def test_the_changed_grades_have_all_totals_and_a_short_list() -> None:
    same, new = GradeCause.SAME_REQUEST, GradeCause.NEW_REPLY
    changes = (
        *(GradeChange(f"qa/c-{n}.tone", same, 1, JudgeGrade(3, 5, "Good.")) for n in range(1, 5)),
        GradeChange("qa/c-10.tone", new, 5, JudgeGrade(4, 5, None)),
        GradeChange("qa/c-11.tone", new, 5, JudgeGrade(1, 5, "Rude.")),
    )
    lines = check_lines(replace(result(), grades=GradeReview(changes, files=8, not_compared=1)))
    at = lines.index("  8 grades are different from main")
    assert lines[at + 1 : at + 9] == [
        "    4 grades changed with the same request: 4 higher",
        "    2 grades changed with a new reply: 2 lower",
        "    1 grade has nothing to compare",
        "    1 grade has the same points as before",
        "    `check` cannot find an edited grade. To check them, run `evalpin record --all` "
        "in a trusted place.",
        "    qa/c-1.tone  higher",
        "      points  was 1/5  now 3/5  same request",
        '      reason  "Good."',
    ]


def test_a_judge_that_fails_has_its_lowest_grades() -> None:
    failed = gated(5000, gate=GateUnits(9000, None), grader_id="tone")
    points = {"c-1": 4, "c-2": 1, "c-3": 5, "c-4": 1}
    grades = {name: JudgeGrade(n, 5, "Why." if n == 4 else None) for name, n in points.items()}
    found = replace(
        result(failed),
        suites=(SuiteResult("qa", 4, (failed,), REPLIES, 1, {"tone": grades}),),
        reply_changes=(ReplyChange("qa/c-4", Move.WORSE_GRADE, "yes", "no", ("tone",)),),
    )
    lines = check_lines(found)
    at = lines.index("  3 low grades")
    assert lines[at + 1 : at + 8] == [
        "    qa/c-4.tone  1/5  worse grade",
        '      reply  "no"',
        "    qa/c-2.tone  1/5",
        '      reply  "no"',
        "    qa/c-1.tone  4/5",
        '      reason  "Why."',
        '      reply   "no"',
    ]
    best = {"c-1": JudgeGrade(5, 5, None)}
    none = replace(found, suites=(SuiteResult("qa", 4, (failed,), REPLIES, 1, {"tone": best}),))
    assert not [line for line in check_lines(none) if " low grade" in line]
