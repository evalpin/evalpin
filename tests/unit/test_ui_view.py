"""Tests for the rows of the app. The expected rows are written by hand."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from dataclasses import replace
from fractions import Fraction
from typing import TYPE_CHECKING, Final

import pytest
from rich.cells import cell_len
from rich.style import Style

from evalpin import errors
from evalpin.baseref import ChangedRecording
from evalpin.check_result import (
    CaseFacts,
    CaseState,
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
    WeakerGate,
    WeakerKind,
)
from evalpin.messages import Message
from evalpin.recordings import EDITED_BY_HAND, REQUEST_CHANGED
from evalpin.scoring import GatedMetric, GateUnits, MetricScore, NotCompared
from evalpin.stale import Change
from evalpin.ui.view import MAX_CHARS, MAX_LINES, CaseRow, GroupRow, Row, Title, View

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from rich.text import Text

FRESH, STALE, MISSING = CaseState.FRESH, CaseState.STALE, CaseState.MISSING
KEY: Final = "sk-made-up-0123456789"  # gitleaks:allow


@pytest.fixture
def _key() -> Iterator[None]:
    errors.register_secret(KEY)
    yield
    errors.clear_secrets()


def case(
    name: str,
    state: CaseState = FRESH,
    reply: str | None = "no",
    *,
    expected: str | None = "yes",
    text: str = "Is it?",
) -> CaseFacts:
    messages = (Message("system", "Answer briefly."), Message("user", text))
    return CaseFacts(name, state, messages, expected, reply)


def metric(
    scores: Sequence[float | Fraction],
    gate: GateUnits | None = None,
    base_e4: int | None = None,
    not_compared: NotCompared | None = None,
    *,
    grader: str = "exact",
    suite: str = "qa",
) -> GatedMetric:
    """Return a metric with these scores for c-1, c-2, and so on."""
    each = tuple((f"c-{n}", Fraction(score)) for n, score in enumerate(scores, 1))
    total = round(sum(score for _, score in each) / len(each) * 10000)
    found = MetricScore(suite, grader, total, len(each), "sha256:0", gate, each)
    return GatedMetric(found, base_e4, not_compared)


def suite(
    cases: Sequence[CaseFacts], metrics: Sequence[GatedMetric] = (), name: str = "qa"
) -> SuiteResult:
    replies = {x.id: Reply(x.input, x.expected, x.reply or "") for x in cases if x.state is FRESH}
    return SuiteResult(name, len(cases), tuple(metrics), replies, cases=tuple(cases))


def result(*suites: SuiteResult) -> CheckResult:
    return CheckResult(
        suites=suites,
        base_ref="origin/main",
        stale=(),
        missing=(),
        differences=(),
        changed=(),
        notes=(),
        fix=None,
    )


def changed(*labels: str) -> tuple[ChangedRecording, ...]:
    return tuple(ChangedRecording("M", f"app/.evalpin/recordings/{x}.json") for x in labels)


def plain(rows: Sequence[Text]) -> list[str]:
    return [row.plain.rstrip() for row in rows]


def names(rows: Sequence[Row]) -> list[str]:
    """Return the titles, the labels of the cases, and the first label of each group."""
    found: list[str] = []
    for row in rows:
        match row:
            case Title():
                found.append(f"# {row.text}")
            case CaseRow():
                found.append(row.label)
            case GroupRow():
                found.append(f"group {row.group.labels[0]}")
    return found


FOUR: Final = (case("c-1"), case("c-2"), case("c-3", reply="yes"), case("c-4", reply="yes"))
FAIL: Final = replace(
    result(suite(FOUR, [metric([0, 0, 1, 1], GateUnits(9000, None), 7500)])),
    reply_changes=(ReplyChange("qa/c-2", Move.WORSE, "yes", "no", ("exact",)),),
    changed=changed("qa/c-2"),
)
PASS: Final = result(suite(FOUR[2:], [metric([1, 1], GateUnits(9000, None), 10000)]))


def test_the_failed_score_has_a_headline_a_row_and_its_replies() -> None:
    view = View(FAIL)
    assert view.head(100).plain == (
        "✕ FAIL  qa fell from 0.7500 to 0.5000. It needs 0.9000 or more."
    )
    assert plain(view.scores(100)) == [
        "✕ qa/exact  0.5000  ━━━━━━━━━━────────┃─  needs 0.9000  -0.2500 from origin/main",
    ]
    short = "✕ qa/exact  0.5000  ━━━━━────┃  needs 0.9000  -0.2500"
    assert cell_len(f"{short} from origin/main") == 70
    assert plain(view.scores(70)) == [f"{short} from origin/main"]
    assert plain(view.scores(69)) == [short]  # there is no room for a part of the name
    rows = view.rows()
    assert [view.line(row, 34, selected=n == 1).plain for n, row in enumerate(rows)] == [
        "1 now wrong",
        "› ✕ qa/c-2             no",  # noqa: RUF001
        "1 other wrong reply",
        "  ✕ qa/c-1             no",
    ]
    assert plain(view.detail(rows[1], 60)) == [
        "qa/c-2",
        "changed from origin/main: now wrong",
        "",
        "Is it?",
        "",
        "expected  yes",
        "was       yes",
        "now       no",
        "",
        "prompt    Answer briefly.",
    ]
    assert plain(view.detail(rows[3], 60))[:7] == [
        "qa/c-1",
        "",
        "Is it?",
        "",
        "expected  yes",
        "reply     no",
        "",
    ]


def test_the_headline_keeps_only_whole_sentences() -> None:
    view = View(FAIL)
    assert view.head(63).plain.endswith("It needs 0.9000 or more.")
    short = "✕ FAIL  qa fell from 0.7500 to 0.5000. 1 reply is wrong now."
    assert view.head(62).plain == view.head(60).plain == short
    assert cell_len(short) == 60
    assert view.head(59).plain == "✕ FAIL  qa fell from 0.7500 to 0.5000."
    assert view.head(20).plain == "✕ FAIL  qa fell fro…"


@pytest.mark.parametrize("number", [1, 2])
def test_a_pass_says_in_each_window_that_a_good_reply_is_wrong_now(number: int) -> None:
    changes = tuple(
        ReplyChange(f"qa/c-{n}", move=Move.WORSE, before="yes", after="no")
        for n in range(1, number + 1)
    )
    cases = [case(f"c-{n}") for n in (1, 2, 3)]
    found = result(suite(cases, [metric([0, 0, 1], GateUnits(min_e4=1000), 3333)]))
    view = View(replace(found, reply_changes=changes))
    title = "✓ PASS  Every score is high enough."
    replies = "1 reply is" if number == 1 else "2 replies are"
    was = "1 reply that was" if number == 1 else "2 replies that were"
    now = replies.split()[-1]
    long = f"{title} But {was} right on origin/main {now} wrong now."
    assert view.head(cell_len(long)).plain == long
    short = f"{title} But {replies} wrong now."
    assert view.head(cell_len(long) - 1).plain == view.head(76).plain == short
    assert view.head(cell_len(short) - 1).plain == f"✓ PASS  But {replies} wrong now."


def test_a_good_reply_that_is_wrong_now_does_not_hide_that_a_recording_is_stale() -> None:
    change = ReplyChange("qa/c-4", move=Move.WORSE, before="yes", after="no")
    view = View(replace(OUTDATED, reply_changes=(change,)))
    for width in range(30, 100):
        assert "wrong now" not in view.head(width).plain
    assert "STALE" in view.head(30).plain


def test_a_pass_with_no_change_has_an_empty_list_and_all_cases() -> None:
    view = View(PASS)
    assert view.rows() == []
    assert view.empty().plain == "Nothing needs a look."
    assert [view.line(row, 34).plain for row in view.rows(every=True)] == [
        "all 2 cases",
        "  ✓ qa/c-3             yes",
        "  ✓ qa/c-4             yes",
    ]


def test_an_empty_list_says_why() -> None:
    no_base = replace(PASS, base_ref=None, changed=None)
    assert View(no_base).empty().plain == "There is no base branch, so no reply is compared."
    mismatch = replace(PASS, differences=("qa/exact: score",))
    assert View(mismatch).empty().plain == (
        "Each recording is up to date, but the score file does not agree with them."
    )
    too_high = result(suite(FOUR[2:], [metric([1, 1], GateUnits(1000, None, 9000))]))
    assert View(too_high).rows() == []
    assert View(too_high).empty().plain == "A score fails, but no single reply is the cause."
    assert View(PASS).empty(term="x").plain == "No case has this text."
    assert View(PASS).empty().plain == "Nothing needs a look."


def test_an_empty_list_names_the_key_that_shows_all_cases() -> None:
    no_base = replace(PASS, base_ref=None, changed=None)
    assert View(PASS).empty(key="a").plain == "Nothing needs a look. Press a to see all 2 cases."
    assert View(no_base).empty(key="a").plain == (
        "There is no base branch, so no reply is compared. Press a to see all 2 cases."
    )
    one = result(suite(FOUR[2:3], [metric([1])]))
    assert View(one).empty(key="a").plain == "Nothing needs a look. Press a to see the case."
    assert View(PASS).empty(term="x", key="a").plain == "No case has this text."
    assert View(result()).empty(key="a").plain == "Nothing needs a look."


def test_with_no_base_the_details_do_not_speak_of_one() -> None:
    view = View(replace(PASS, base_ref=None, changed=None))
    assert plain(view.detail(view.cases["qa/c-3"], 60))[:3] == ["qa/c-3", "", "Is it?"]


# ---------------------------------------------------------------- stale and missing

CHANGE: Final = Change("messages[0].content", "Answer.", "Answer briefly.", is_text=True)
OUTDATED: Final = replace(
    result(
        suite(
            [
                case("c-1", STALE, "old"),
                case("c-2", STALE, None),
                case("c-3", MISSING, None),
                case("c-4", reply="yes"),
            ]
        )
    ),
    stale=(
        StaleRecording("qa/c-1", REQUEST_CHANGED, (CHANGE,)),
        StaleRecording("qa/c-2", EDITED_BY_HAND, ()),
        StaleRecording("qa/c-4.tone", REQUEST_CHANGED, (Change("params.seed", "1", "2"),)),
    ),
    missing=("qa/c-3", "qa/c-4.kind"),
)


def test_stale_and_missing_recordings() -> None:
    view = View(OUTDATED)
    rows = view.rows()
    assert plain([view.line(row, 34) for row in rows]) == [
        "3 changes",
        "  qa: edited                     1",
        "  qa: prompt                     1",
        "  qa: seed                       1",
        "2 with no recording",
        "  ◷ qa/c-3",
        "  ◷ qa/c-4             yes",
    ]
    assert plain(view.detail(rows[1], 60)) == [
        "EDITED",
        "qa/c-2",
        "Somebody edited this by hand. Read it before you record",
        "again.",
    ]
    assert plain(view.detail(rows[2], 60)) == [
        "STALE",
        "qa/c-1",
        "The request changed. - is in the recording, + is now.",
        "",
        "messages[0].content",
        "- Answer.",
        "+ Answer briefly.",
    ]
    assert plain(view.detail(rows[5], 60)) == [
        "qa/c-3",
        "There is no recording.",
        "",
        "Is it?",
        "",
        "expected  yes",
        "",
        "prompt    Answer briefly.",
    ]
    assert plain(view.detail(rows[6], 60))[4:8] == [
        "expected  yes",
        "reply     yes",
        "grade     tone: the recording is stale",
        "grade     kind: no recording",
    ]


def test_a_stale_case_shows_the_old_reply_as_recorded() -> None:
    view = View(OUTDATED)
    rows = plain(view.detail(view.cases["qa/c-1"], 60))
    assert rows[1] == "The recording is stale."
    assert "recorded  old" in rows
    assert not any(row.startswith(("recorded", "reply")) for row in _of(view, "qa/c-2"))


def _of(view: View, label: str, width: int = 60) -> list[str]:
    return plain(view.detail(view.cases[label], width))


# ---------------------------------------------------------------- the kinds of a result

HALF: Final = Fraction(1, 2)


def test_the_mark_of_a_case_is_the_score_of_its_graders() -> None:
    both = [metric([1, 1, 1, 0]), metric([1, HALF, 0, 0], grader="tone")]
    view = View(result(suite(FOUR, both)))
    marks = [view.line(row, 34).plain[2] for row in view.rows(every=True)[1:]]
    assert marks == ["✓", "·", "✕", "✕"]
    assert "wrong for tone" in _of(view, "qa/c-3")
    assert not any(row.startswith("wrong for") for row in _of(view, "qa/c-4"))  # for both


def test_a_suite_with_no_score_has_neither_a_right_nor_a_wrong_reply() -> None:
    view = View(result(suite(FOUR)))
    assert {view.line(row, 34).plain[2] for row in view.rows(every=True)[1:]} == {"·"}


def test_if_max_is_the_only_limit_a_high_score_is_wrong() -> None:
    view = View(result(suite(FOUR, [metric([0, 1, 0, 0], GateUnits(max_e4=1000), 0)])))
    assert plain(view.scores(80)) == [
        "✕ qa/exact  0.2500  ━━────────  max 0.1000    +0.2500 from origin/main"
    ]
    assert names(view.rows()) == ["# 1 wrong reply", "qa/c-2"]
    marks = [view.line(row, 34).plain[2] for row in view.rows(every=True)[1:]]
    assert marks == ["✓", "✕", "✓", "✓"]


def test_the_rule_of_a_regex_grader() -> None:
    found = replace(
        suite(FOUR, [metric([0, 1, 1, 1], GateUnits(9000, None))]), patterns=frozenset({"exact"})
    )
    assert "rule      does not match the pattern" in _of(View(result(found)), "qa/c-1")


def test_two_different_rules_name_their_graders() -> None:
    limits = [
        metric([0], GateUnits(9000, None), grader="polite"),
        metric([1], GateUnits(max_e4=0), grader="rude"),
    ]
    found = replace(suite(FOUR[:1], limits), patterns=frozenset({"polite", "rude"}))
    rows = [row for row in _of(View(result(found)), "qa/c-1") if row.startswith("rule")]
    assert rows == [
        "rule      does not match the pattern (polite)",
        "rule      matches the pattern (rude)",
    ]


def test_empty_texts_are_visible() -> None:
    view = View(result(suite([case("c-1", reply="", expected=""), case("c-2", expected=None)])))
    assert _of(view, "qa/c-1")[4:6] == ['expected  ""', 'reply     ""']
    assert _of(view, "qa/c-2")[4:6] == ["reply     no", ""]
    assert view.line(view.cases["qa/c-1"], 34).plain == '  · qa/c-1             ""'


def test_a_long_name_keeps_its_end() -> None:
    view = View(result(suite([case("c-1")], name="a-suite-with-a-long-name")))
    row = view.rows(every=True)[1]
    assert view.line(row, 34).plain == "  · …h-a-long-name/c-1 no"
    assert view.detail(row, 60)[0].plain == "a-suite-with-a-long-name/c-1"


def test_the_grades_of_a_judge() -> None:
    tones = {
        "c-1": JudgeGrade(1, 5, "Rude.\nVery."),
        "c-2": JudgeGrade(2, 5, None),
        "c-3": JudgeGrade(5, 5, "Good."),
        "c-4": JudgeGrade(4, 5, ""),
    }
    scores = [Fraction(n, 4) for n in (0, 1, 4, 3)]
    judged = replace(
        suite(FOUR, [metric(scores, GateUnits(9000, None), grader="tone")]),
        judges=1,
        grades={"tone": tones},
    )
    found = replace(
        result(judged),
        reply_changes=(ReplyChange("qa/c-2", Move.WORSE_GRADE, "yes", "no", ("tone",)),),
        grades=GradeReview(
            (
                GradeChange("qa/c-2.tone", GradeCause.NEW_REPLY, 5, tones["c-2"]),
                GradeChange("qa/c-3.tone", GradeCause.SAME_REQUEST, 1, tones["c-3"]),
            ),
            files=2,
        ),
    )
    view = View(found)
    assert names(view.rows()) == [
        "# 1 worse grade",
        "qa/c-2",
        "# 2 with a bad grade",
        "qa/c-1",
        "qa/c-4",
        "# 1 with a new grade, same request",
        "qa/c-3",
    ]
    assert _of(view, "qa/c-1")[5:9] == [
        "reply     no",
        "grade     tone 1/5",
        "reason    Rude.",
        "          Very.",
    ]
    assert "grade     tone 2/5, was 5/5, new reply" in _of(view, "qa/c-2")
    assert "grade     tone 5/5, was 1/5, same request" in _of(view, "qa/c-3")
    assert 'reason    ""' in _of(view, "qa/c-4")


def test_each_other_move_is_in_the_part_changed() -> None:
    moves = (Move.NOT_COMPARED, Move.OTHER, Move.BETTER_GRADE, Move.BETTER)
    changes = tuple(ReplyChange(f"qa/c-{n}", move, "a", "b") for n, move in enumerate(moves, 1))
    # The new reply explains this grade, so it is not in a part of its own.
    grade = GradeChange("qa/c-2.tone", GradeCause.NEW_REPLY, 5, JudgeGrade(4, 5, None))
    view = View(
        replace(result(suite(FOUR)), reply_changes=changes, grades=GradeReview((grade,), 1))
    )
    assert names(view.rows()) == ["# 4 changed", "qa/c-1", "qa/c-2", "qa/c-3", "qa/c-4"]
    assert _of(view, "qa/c-1")[1] == "changed from origin/main: not compared"


def test_a_case_is_one_time_in_the_list() -> None:
    twice = [
        metric([0, 0, 1, 1], GateUnits(9000, None)),
        metric([0, 1, 1, 1], GateUnits(9000, None), grader="has"),
    ]
    assert names(View(result(suite(FOUR, twice))).rows()) == [
        "# 2 wrong replies",
        "qa/c-1",
        "qa/c-2",
    ]


# ---------------------------------------------------------------- scores and notes


def test_the_score_rows_have_a_limit_and_name_what_fails_below_it() -> None:
    good = [metric([1], GateUnits(5000, None), grader=f"g{n}") for n in range(3)]
    bad = [metric([0], GateUnits(5000, None), grader=f"b{n}") for n in range(4)]
    view = View(result(suite([case("c-1")], [*good, *bad])))
    assert [row[:7] for row in plain(view.scores(80, limit=4))] == [
        "✕ qa/b0",
        "✕ qa/b1",
        "✕ qa/b2",
        "  and 4",
    ]
    assert plain(view.scores(80, limit=4))[-1] == "  and 4 more, 1 FAIL"
    assert plain(view.scores(80, limit=4, key="n"))[-1] == "  and 4 more, 1 FAIL (n)"
    assert len(view.scores(80, limit=7)) == 7


def test_a_name_gets_the_room_that_its_row_does_not_need() -> None:
    no_base = [metric([1], GateUnits(9000, None), grader="exact-answer")]
    view = View(result(suite([case("c-1")], no_base)))
    full = "✓ qa/exact-answer  1.0000  ━━━━━━━━━┃  needs 0.9000"
    assert plain(view.scores(60)) == plain(view.scores(51)) == [full]
    assert plain(view.scores(50)) == ["✓ …/exact-answer  1.0000  ━━━━━━━━━┃  needs 0.9000"]
    # A row with a long text about its limits is cut, and the names stay.
    band = metric([1], GateUnits(1000, None, 9900), 5000, grader="exact-band")
    rows = plain(View(result(suite([case("c-1")], [*no_base, band]))).scores(70))
    assert [row.split("  ")[0] for row in rows] == ["✕ qa/exact-band", "✓ qa/exact-answer"]
    assert rows[0].endswith("…")


def test_a_score_with_no_change_from_the_base_does_not_show_a_zero() -> None:
    cases = [case("c-1")]
    same, new = metric([1], GateUnits(min_e4=9000), 10000), metric([1], GateUnits(min_e4=9000))
    lower = metric([1], GateUnits(min_e4=9000), 9900, grader="other")
    rows = [plain(View(result(suite(cases, [item]))).scores(80)) for item in (same, new)]
    assert rows[0] == rows[1] == ["✓ qa/exact  1.0000  ━━━━━━━━━┃  needs 0.9000"]
    both = plain(View(result(suite(cases, [same, lower]))).scores(80))
    assert [row.partition("needs 0.9000")[2] for row in both] == ["", "  +0.0100 from origin/main"]


def test_a_score_that_is_not_compared_does_not_look_like_one_with_no_change() -> None:
    cases, gate = [case("c-1")], GateUnits(min_e4=9000)
    seen = {}
    for why, base in ((NotCompared.NO_BASE_SCORE, None), (NotCompared.GRADER_CHANGED, 9900)):
        found = View(result(suite(cases, [metric([1], gate, base, why)])))
        [seen[why]] = plain(found.scores(80))
    row = "✓ qa/exact  1.0000  ━━━━━━━━━┃  needs 0.9000"
    assert seen == {
        NotCompared.NO_BASE_SCORE: f"{row}  no base score",
        NotCompared.GRADER_CHANGED: f"{row}  the grader changed",
    }
    # With no base ref, it is the same for all scores, so a notice says it one time.
    alone = metric([1], gate, None, NotCompared.NO_BASE_REF)
    assert plain(View(result(suite(cases, [alone]))).scores(80)) == [row]


def test_the_name_of_the_base_is_clean_and_does_not_take_the_room_of_a_name() -> None:
    cases, name = [case("c-1")], "a-long-name-of-a-grader"
    item = metric([1], GateUnits(min_e4=9000), 9900, grader=name)
    for ref, shown in (("x\x1b[31m", "x\\u001b[31m"), ("b" * 200, None)):
        view = View(replace(result(suite(cases, [item])), base_ref=ref))
        [row] = plain(view.scores(100))
        assert f"qa/{name}  1.0000" in row
        assert row.endswith("+0.0100" if shown is None else f"+0.0100 from {shown}")


def test_a_score_with_two_limits_or_an_unchecked_one_shows_all_limits() -> None:
    band = metric([1, 0], GateUnits(1000, None, 6000), 5000)
    skipped = metric([1, 0], GateUnits(None, 500), 5000, NotCompared.GRADER_CHANGED, grader="has")
    rows = plain(View(result(suite(FOUR[:2], [band, skipped]))).scores(100))
    assert rows[0].endswith("  min 0.1000, max 0.6000, base 0.5000")
    assert "max_drop 0.0500 (not checked), base 0.5000" in rows[1]
    assert rows[1].startswith("! qa/has")


def test_the_notes_have_one_row_for_the_weaker_gate_then_the_warnings() -> None:
    weaker = (
        WeakerGate(WeakerKind.MIN, "qa", "exact", 9000, 5000),
        WeakerGate(WeakerKind.SUITE, "old"),
    )
    notes = (Note(NoteKind.NOTICE, "a notice"), Note(NoteKind.WARNING, "a warning"))
    view = View(replace(PASS, weaker=weaker, notes=notes, changed=changed("qa/c-1")))
    assert plain(view.notes(100)) == [
        "weaker    Gate weakened from origin/main: 2 changes",
        "warning   a warning",
        "and 2 more",
    ]
    assert plain(view.all_notes(100)) == [
        "weaker    qa/exact: min is lower: was 0.9000, now 0.5000",
        "weaker    old: the suite is removed",
        "warning   a warning",
        "notice    a notice",
        "notice    recordings changed from the base: 1 modified (qa/c-1)",
    ]
    one = View(replace(PASS, weaker=weaker[1:]))
    assert plain(one.notes(100)) == ["weaker    old: the suite is removed"]
    assert View(PASS).notes(100) == []


def test_the_notes_say_what_is_different_in_the_score_file() -> None:
    lines = ("qa/exact: score is 0.9000 in the file, 1.0000 from the recordings", "old: x")
    note = Note(NoteKind.WARNING, "a warning")
    view = View(replace(PASS, differences=lines, notes=(note,)))
    mismatch = "score file does not match the recordings"
    assert plain(view.notes(100)) == [
        f"stale     {mismatch}: 2 differences",
        "warning   a warning",
    ]
    assert plain(view.all_notes(130)) == [
        f"stale     {mismatch}: {lines[0]}",
        f"stale     {mismatch}: old: x",
        "warning   a warning",
    ]
    one = View(replace(PASS, differences=lines[1:]))
    assert plain(one.notes(100)) == [f"stale     {mismatch}: old: x"]


def test_the_next_step_is_the_one_of_check() -> None:
    fix = "Run `evalpin record`, then commit the files in .evalpin/."
    view = View(replace(OUTDATED, fix=fix))
    assert plain(view.next_step(100)) == [f"next      {fix}"]
    assert plain(view.next_step(40)) == [
        "next      Run `evalpin record`, then",
        "          commit the files in .evalpin/.",
    ]
    assert colors(view.next_step(100)[0]) == [("next", "blue")]
    assert View(PASS).next_step(100) == []
    hostile = View(replace(OUTDATED, fix="Run \x1b]0;title\x07 it."))
    assert plain(hostile.next_step(100)) == ["next      Run \\u001b]0;title\\u0007 it."]
    assert "Correct the prompt" in View(FAIL).next_step(200)[0].plain


def colors(row: Text) -> list[tuple[str, str]]:
    """Return each colored part of a row with its color."""
    parts = [(row.plain, row.style)]
    parts += [(row.plain[span.start : span.end], span.style) for span in row.spans]
    return [
        (text.strip(), style.color.name)
        for text, style in parts
        if isinstance(style, Style) and style.color is not None
    ]


def test_the_colors() -> None:
    view = View(FAIL)
    assert colors(view.head(100)) == [("✕ FAIL", "red")]
    assert colors(View(PASS).head(100)) == [("✓ PASS", "green")]
    assert colors(View(OUTDATED).head(100)) == [("◷ STALE", "yellow")]
    marks = [colors(view.line(view.cases[f"qa/c-{n}"], 34)) for n in (1, 3)]
    assert marks == [[("✕", "red")], [("✓", "green")]]
    assert colors(View(OUTDATED).line(View(OUTDATED).cases["qa/c-3"], 34)) == [("◷", "yellow")]
    details = {row.plain: colors(row) for row in view.detail(view.cases["qa/c-2"], 60)}
    assert details["changed from origin/main: now wrong"] == [
        ("changed from origin/main: now wrong", "red")
    ]
    assert details["now       no"] == [("no", "red")]
    assert details["was       yes"] == []
    right = {row.plain: colors(row) for row in view.detail(view.cases["qa/c-3"], 60)}
    assert right["reply     yes"] == [("yes", "green")]
    notes = (Note(NoteKind.WARNING, "a warning"), Note(NoteKind.NOTICE, "a notice"))
    rows = View(replace(PASS, notes=notes)).notes(80)
    assert [colors(row) for row in rows] == [[("warning", "yellow")], []]


# ---------------------------------------------------------------- search


@pytest.mark.parametrize(
    ("term", "found"),
    [
        ("C-1", ["qa/c-1"]),
        ("rome", ["qa/c-1"]),
        ("JA", ["qa/c-2"]),
        ("naïve", ["qa/c-2"]),
        ("%", []),
    ],
)
def test_the_search_looks_in_the_name_the_input_the_reply_and_the_expected_text(
    term: str, found: list[str]
) -> None:
    cases = [case("c-1", text="Is it Rome?"), case("c-2", reply="Ja", expected="naïve")]
    view = View(result(suite(cases)))
    title = f"# {len(found)} of 2 cases"
    assert names(view.rows(term=term)) == [title, *found]


# ---------------------------------------------------------------- hostile and large text

HOSTILE: Final = "[@click=app.yes]go[/] \x1b]0;title\x07 \u202eabc ::error::x\r\nsecond\x00 line"


def everything(view: View, width: int) -> list[Text]:
    rows = [view.head(width), *view.scores(width), *view.notes(width), *view.all_notes(width)]
    for row in (*view.rows(), *view.rows(every=True)):
        rows += [view.line(row, width), view.line(row, width, selected=True)]
        rows += view.detail(row, width)
    return [*rows, *view.next_step(width)]


def hostile_result(text: str) -> CheckResult:
    """Return a result with this text at each place that a project or a provider can write."""
    facts = [
        replace(
            case("c-1", reply=text, expected=text, text=text),
            messages=(Message("system", text), Message("assistant", text), Message("user", text)),
        ),
        case("c-2", STALE, text, expected=text, text=text),
    ]
    judged = replace(
        suite(facts[:1], [metric([0], GateUnits(9000, None), grader="tone")]),
        judges=1,
        grades={"tone": {"c-1": JudgeGrade(1, 5, text)}},
        cases=tuple(facts),
    )
    return replace(
        result(judged),
        base_ref=text,
        stale=(
            StaleRecording(
                "qa/c-2", REQUEST_CHANGED, (Change(f"params.{text}", text, text + "."),)
            ),
            StaleRecording("qa/c-2", f"unreadable: {text}", ()),
        ),
        reply_changes=(ReplyChange("qa/c-1", Move.WORSE_GRADE, text, text, ("tone",)),),
        notes=(Note(NoteKind.WARNING, text),),
        weaker=(WeakerGate(WeakerKind.CASES, "qa", None, 2, 1, (text,)),),
        changed=(ChangedRecording("M", text),),
    )


@pytest.mark.parametrize("width", [24, 34, 56, 100])
@pytest.mark.parametrize("text", [HOSTILE, "界" * 300, "x" * 300, "a b " * 90, ""])
def test_no_row_has_a_control_character_or_is_too_wide(text: str, width: int) -> None:
    for row in everything(View(hostile_result(text)), width):
        assert row.plain.isprintable(), row.plain
        assert "\u202e" not in row.plain
        assert cell_len(row.plain) <= width, row.plain


def test_markup_stays_text() -> None:
    view = View(hostile_result(HOSTILE))
    rows = view.detail(view.cases["qa/c-1"], 100)
    assert any("[@click=app.yes]go[/]" in row.plain for row in rows)
    for row in everything(view, 100):
        for span in row.spans:
            assert not getattr(span.style, "meta", None)
            assert "click" not in str(span.style)


@pytest.mark.usefixtures("_key")
@pytest.mark.parametrize("width", [24, 34, 100, 210])  # only 210 shows the end of a cut text
@pytest.mark.parametrize("before", [0, 15, 45, 95, 195, 250, MAX_CHARS - 10])
def test_no_row_has_a_part_of_a_key(before: int, width: int) -> None:
    """The key is at the border of each cut: a name, a row, a line of a diff, and a text."""
    for text in ("x" * before + f"{KEY} end", "x " * (before // 2) + f"\n{KEY}\nend"):
        for row in everything(View(hostile_result(text)), width):
            assert not any(KEY[n : n + 5] in row.plain for n in range(len(KEY) - 4)), row.plain


@pytest.mark.usefixtures("_key")
@pytest.mark.parametrize("side", ["old", "new", "both"])
def test_a_change_near_a_key_does_not_show_a_part_of_it(side: str) -> None:
    """A diff cuts a long line around the change, so their distance decides where the cut is."""
    for distance in range(0, 240, 4):
        for before in (True, False):
            space = "w" * distance
            texts = {}
            for name, mark in (("old", "1"), ("new", "2")):
                key = KEY if side in (name, "both") else "nothing"
                middle = f"{key}{space}{mark}" if before else f"{mark}{space}{key}"
                texts[name] = f"{'x' * 300}{middle}{'z' * 300}"
            change = Change("messages[0].content", texts["old"], texts["new"], is_text=True)
            stale = (StaleRecording("qa/c-1", REQUEST_CHANGED, (change,)),)
            view = View(replace(result(suite([case("c-1", STALE)])), stale=stale))
            shown = "".join(row.plain for row in view.detail(view.rows()[1], 400))
            parts = [KEY[n : n + 5] for n in range(len(KEY) - 4)]
            assert not any(part in shown for part in parts), (distance, before)


@pytest.mark.usefixtures("_key")
def test_a_reason_and_a_field_name_do_not_show_a_part_of_a_key() -> None:
    for before in range(120, 220, 4):
        text = "x" * before + KEY + "x" * 200
        stale = (
            StaleRecording("qa/c-1", f"unreadable: {text}", ()),
            StaleRecording("qa/c-2", REQUEST_CHANGED, (Change(f"params.{text}", "1", "2"),)),
        )
        view = View(replace(result(suite(FOUR)), stale=stale))
        shown = "".join(row.plain for item in view.rows() for row in view.detail(item, 400))
        assert not any(KEY[n : n + 5] in shown for n in range(len(KEY) - 4)), before


@pytest.mark.usefixtures("_key")
def test_the_search_does_not_find_a_part_of_a_key() -> None:
    view = View(result(suite([case("c-1", reply=f"My key is {KEY}.")])))
    assert names(view.rows(term=KEY[3:9])) == ["# 0 of 1 case"]
    assert names(view.rows(term="my key")) == ["# 1 of 1 case", "qa/c-1"]


@pytest.mark.usefixtures("_key")
def test_a_key_as_an_expected_text_does_not_change_the_result() -> None:
    """The scores come from the real texts. Only the shown texts have no key."""
    facts = case("c-1", reply=KEY, expected=KEY)
    view = View(result(suite([facts], [metric([1], GateUnits(9000, None))])))
    assert view.head(80).plain.startswith("✓ PASS")
    assert _of(view, "qa/c-1")[4:6] == ["expected  ***", "reply     ***"]


def test_a_short_key_is_hidden_in_names_too() -> None:
    """The key ``qa`` is the name of the suite. No row shows it, and the result stays the same."""
    errors.register_secret("qa")
    try:
        view = View(FAIL)
        assert view.head(100).plain == (
            "✕ FAIL  *** fell from 0.7500 to 0.5000. It needs 0.9000 or more."
        )
        assert not any("qa" in row.plain for row in everything(view, 100))
    finally:
        errors.clear_secrets()


@pytest.mark.usefixtures("_key")
def test_both_replies_of_a_change_have_no_key() -> None:
    change = ReplyChange("qa/c-1", Move.OTHER, f"a {KEY}", f"b {KEY}")
    view = View(replace(result(suite(FOUR)), reply_changes=(change,)))
    assert view.cases["qa/c-1"].change == replace(change, before="a ***", after="b ***")


def test_a_long_text_says_that_it_is_cut() -> None:
    lines = "\n".join(map(str, range(1000)))
    view = View(result(suite([case("c-1", reply=lines)])))
    rows = [row for row in _of(view, "qa/c-1") if row]
    start = rows.index("reply     0")
    assert rows[start + MAX_LINES - 1] == "          199"
    assert rows[start + MAX_LINES] == "          The text is cut. It has 3889 characters."
    assert rows[start + MAX_LINES + 1] == "prompt    Answer briefly."


def test_a_text_with_too_many_characters_says_that_it_is_cut() -> None:
    for size, cut in ((MAX_CHARS, False), (MAX_CHARS + 1, True)):
        rows = _of(View(result(suite([case("c-1", reply="x" * size)]))), "qa/c-1", 210)
        assert sum(row.count("x") for row in rows if "is cut" not in row) >= MAX_CHARS
        assert ("          The text is cut. It has 20001 characters." in rows) is cut


def test_a_text_with_as_many_lines_as_the_limit_is_not_cut() -> None:
    lines = "\n".join(map(str, range(MAX_LINES)))
    rows = _of(View(result(suite([case("c-1", reply=lines)]))), "qa/c-1")
    assert "          199" in rows
    assert not any("is cut" in row for row in rows)


def test_a_long_line_loses_no_word() -> None:
    words = [f"w{n}" for n in range(900)]
    rows = _of(View(result(suite([case("c-1", reply=" ".join(words))]))), "qa/c-1")
    start = next(n for n, row in enumerate(rows) if row.startswith("reply"))
    end = rows.index("", start)
    assert " ".join(row[10:] for row in rows[start:end]).split() == words


@pytest.mark.parametrize("text", ["x" * 10**6, "界" * 350_000, "\x1b" * 10**6, "a\n" * 500_000])
def test_a_reply_of_one_megabyte_does_not_stop_the_app(text: str) -> None:
    view = View(result(suite([case("c-1", reply=text)])))
    start = time.perf_counter()
    view.line(view.cases["qa/c-1"], 34)
    view.detail(view.cases["qa/c-1"], 60)
    assert time.perf_counter() - start < 5  # it was 27 s before the text had pieces


def test_the_module_does_not_load_textual() -> None:
    code = "import sys, evalpin.ui.view; print('textual' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)  # noqa: S603
    assert done.stdout.strip() == "False"


@pytest.mark.parametrize("width", range(1, 13))
def test_a_very_small_window_does_not_block_the_app(width: int) -> None:
    """``wrap`` never ends if there is no room for a character, so the test has a time limit."""
    results = [hostile_result(HOSTILE), FAIL, OUTDATED]
    results.append(replace(FAIL, differences=(HOSTILE,), fix=HOSTILE * 3))
    done: list[int] = []

    def work() -> None:
        done.extend(len(everything(View(item), width)) for item in results)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(20)
    assert len(done) == len(results)
    assert all(done)
