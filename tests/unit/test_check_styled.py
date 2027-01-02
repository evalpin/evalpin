"""Tests for the layout of the output of ``check``. The expected lines are written by hand."""

from __future__ import annotations

import io
import os
import re
from dataclasses import replace
from fractions import Fraction
from typing import TYPE_CHECKING, Final

import pytest
from rich.cells import cell_len
from rich.text import Text

from evalpin import errors, styled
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
    WeakerGate,
    WeakerKind,
)
from evalpin.check_styled import check_lines, headline, state_of
from evalpin.check_text import result_text
from evalpin.recordings import EDITED_BY_HAND, KEY_VERSION_CHANGED, REQUEST_CHANGED
from evalpin.scoring import GatedMetric, GateUnits, MetricScore, NotCompared
from evalpin.stale import Change
from evalpin.styled import NO_LIMIT, Look, pick_look, wrap

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

WIDTHS: Final = (72, 80, 100)


def suite(
    name: str = "qa",
    score_e4: int = 5000,
    gate: GateUnits | None = None,
    base_e4: int | None = None,
    not_compared: NotCompared | None = None,
    *,
    grader_id: str = "exact",
    wrong: int = 2,
    count: int = 4,
    reply: Reply | None = None,
) -> SuiteResult:
    """Return a suite with one metric. The first ``wrong`` cases have the score 0."""
    ids = [f"c-{n}" for n in range(1, count + 1)]
    scores = tuple((case_id, Fraction(n >= wrong)) for n, case_id in enumerate(ids))
    metric = MetricScore(name, grader_id, score_e4, count, "sha256:0", gate, scores)
    replies = dict.fromkeys(ids, reply or Reply("Is it?", "yes", "no"))
    return SuiteResult(name, count, (GatedMetric(metric, base_e4, not_compared),), replies)


EMPTY: Final = CheckResult(
    suites=(),
    base_ref="origin/main",
    stale=(),
    missing=(),
    differences=(),
    changed=(),
    notes=(),
    fix=None,
)
PASS: Final = replace(EMPTY, suites=(suite("qa", 10000, GateUnits(9000, None), 10000, wrong=0),))
FAIL: Final = replace(EMPTY, suites=(suite("qa", 5000, GateUnits(9000, 500), 10000),))
CHANGE: Final = Change("params.temperature", "0", "1")
STALE: Final = replace(
    EMPTY,
    suites=(SuiteResult("qa", 4, (), {}),),
    stale=(
        StaleRecording("qa/c-1", REQUEST_CHANGED, (CHANGE,)),
        StaleRecording("qa/c-2", EDITED_BY_HAND, ()),
    ),
    missing=("qa/c-3",),
    fix="Run `evalpin record`.",
)
MISMATCH: Final = replace(PASS, differences=("qa/exact: score is 0.9 in the file",), fix="Record.")
SKIPPED: Final = replace(
    EMPTY,
    suites=(suite("qa", 9000, GateUnits(None, 500), None, NotCompared.GRADER_CHANGED),),
    notes=(
        Note(NoteKind.NOTICE, "a notice"),
        Note(NoteKind.WARNING, "a warning"),
    ),
)
CHANGES: Final = (
    ReplyChange("qa/c-2", Move.WORSE, "yes", "no", ("exact",)),
    ReplyChange("qa/c-7", Move.OTHER, "a", "b"),
    ReplyChange("qa/c-8", Move.BETTER, "c", "yes"),
)
MOVED: Final = replace(PASS, reply_changes=CHANGES)
LONG: Final = "The reply does not help, and 界界界 it is much too long for one row. " * 9
SAME, NEW = GradeCause.SAME_REQUEST, GradeCause.NEW_REPLY
GRADE_CHANGES: Final = (
    GradeChange("qa/c-9.tone", SAME, 2, JudgeGrade(5, 5, LONG)),
    GradeChange("qa/" + "c" * 90 + ".tone", SAME, 4, JudgeGrade(3, 5, None)),
    GradeChange("qa/c-2.tone", NEW, 1, JudgeGrade(3, 5, "Good.")),
    GradeChange("qa/c-3.tone", NEW, 5, JudgeGrade(1, 5, "Rude.")),
)
REGRADED: Final = replace(
    PASS,
    reply_changes=(
        ReplyChange("qa/c-3", Move.WORSE_GRADE, "yes", "no", ("tone",)),
        ReplyChange("qa/c-2", Move.BETTER_GRADE, "no", "yes"),
    ),
    grades=GradeReview(GRADE_CHANGES, files=9, not_compared=3),
)
LOW: Final = replace(
    EMPTY,
    suites=(
        replace(
            suite("qa", 4375, GateUnits(9000, None), grader_id="tone", wrong=0),
            grades={
                "tone": {
                    "c-1": JudgeGrade(3, 5, None),
                    "c-2": JudgeGrade(5, 5, "Good."),
                    "c-3": JudgeGrade(1, 5, "Rude."),
                    "c-4": JudgeGrade(2, 5, LONG),
                }
            },
        ),
    ),
    reply_changes=(ReplyChange("qa/c-3", Move.WORSE_GRADE, "yes", "no", ("tone",)),),
)
ABOVE: Final = replace(EMPTY, suites=(suite("qa", 5000, GateUnits(max_e4=0), 2500),))
BAND: Final = replace(EMPTY, suites=(suite("qa", 5000, GateUnits(1000, 9500, 6000), 5000),))
WEAKER: Final = replace(
    PASS,
    weaker=(
        WeakerGate(WeakerKind.MIN, "qa", "tone", 5000, 4000),
        WeakerGate(WeakerKind.SUITE, "o" * 40),
        WeakerGate(WeakerKind.CASES, "qa", None, 40, 1, tuple(f"case-{n:02d}" for n in range(39))),
    ),
)
QUESTION: Final = "What is the capital of France, and since which year is it the capital?"
PATTERN: Final = replace(  # each text of a row is too long for a terminal with 72 columns
    EMPTY,
    suites=(
        replace(
            suite(gate=GateUnits(9000, None), reply=Reply(QUESTION, None, "I do not know this.")),
            patterns=frozenset({"exact"}),
        ),
    ),
)
ALL: Final = {
    "weaker": WEAKER,
    "above max": ABOVE,
    "min and max": BAND,
    "regraded": REGRADED,
    "low grades": LOW,
    "moved": MOVED,
    "moved and failed": replace(FAIL, reply_changes=CHANGES),
    "pass": PASS,
    "fail": FAIL,
    "pattern": PATTERN,
    "stale": STALE,
    "mismatch": MISMATCH,
    "skipped": SKIPPED,
    "both": replace(STALE, suites=(*FAIL.suites, SuiteResult("b", 4, (), {}))),
    "empty": EMPTY,
}


LOG: Final = Look(color=True)


def plain(lines: list[str]) -> list[str]:
    """Return the text of the lines with no color and no space at the end."""
    return [Text.from_ansi(line).plain.rstrip() for line in lines]


def terminal_lines(result: CheckResult, width: int) -> list[str]:
    return check_lines(result, Look(width, color=True))


def log_lines(result: CheckResult) -> list[str]:
    return check_lines(result, LOG)


def screen(result: CheckResult, width: int = 100) -> str:
    return "\n".join(plain(terminal_lines(result, width)))


def log(result: CheckResult) -> str:
    return "\n".join(plain(log_lines(result)))


# ---------------------------------------------------------------- rules for a terminal and for a log


@pytest.mark.parametrize("name", ALL)
def test_the_last_line_is_the_result_with_no_color(name: str) -> None:
    result = ALL[name]
    expected = f"result: {result_text(result)}"
    assert [terminal_lines(result, width)[-1] for width in WIDTHS] == [expected] * 3
    assert log_lines(result)[-1] == expected


@pytest.mark.parametrize("name", ALL)
@pytest.mark.parametrize("width", [*WIDTHS, NO_LIMIT])
def test_the_text_is_the_same_with_no_color(name: str, width: int) -> None:
    lines = check_lines(ALL[name], Look(width))
    assert "\x1b" not in "".join(lines)
    assert lines == [
        Text.from_ansi(x).plain for x in check_lines(ALL[name], Look(width, color=True))
    ]


def test_an_encoding_with_no_symbols_gets_ascii() -> None:
    for name, result in ALL.items():
        if name not in ("regraded", "low grades"):  # the text of the judge is not ASCII
            assert "\n".join(check_lines(result, Look(symbols=False))).replace("→", "").isascii(), (
                name
            )
    assert check_lines(PASS, Look(symbols=False))[:3] == [
        "+ PASS  Every score is high enough.",
        "",
        f"  + qa/exact  1.0000  {'=' * 18}|=  needs 0.9000  0.0000",
    ]


def test_a_log_has_all_limits_and_all_names() -> None:
    passed = replace(EMPTY, suites=(suite("qa", 10000, GateUnits(9000, 500), 10000, wrong=0),))
    assert "max_drop" not in screen(passed)
    assert "    min 0.9000, max_drop 0.0500, base 1.0000" in log(passed).split("\n")
    missing = replace(STALE, stale=(), missing=tuple(f"other/c-{n}" for n in range(22)))
    assert "other/c-0, c-1, c-2 and 19 more" in screen(missing)
    assert "c-19 and 2 more" in log(missing)


@pytest.mark.parametrize("name", ALL)
@pytest.mark.parametrize("width", WIDTHS)
def test_no_row_is_wider_than_the_terminal(name: str, width: int) -> None:
    assert max(cell_len(line) for line in plain(terminal_lines(ALL[name], width))) <= width


@pytest.mark.parametrize("form", [screen, log])
def test_each_limit_the_base_and_the_wrong_replies_are_visible(form: object) -> None:
    assert callable(form)
    text = form(FAIL)
    for part in ("0.5000", "0.9500", "0.9000", "0.0500", "1.0000", "2 wrong replies"):
        assert part in text
    for part in ("qa/c-1", "qa/c-2", '"yes"', '"no"'):
        assert part in text
    assert "qa/c-3" not in text


@pytest.mark.parametrize("form", [screen, log])
def test_a_max_drop_that_is_not_checked_is_visible_after_a_pass(form: object) -> None:
    assert callable(form)
    text = form(SKIPPED)
    assert "not checked" in text.lower()
    assert "the grader changed" in text
    assert "max_drop is not checked for 1 score." in text
    assert text.index("a warning") < text.index("a notice") < text.index("result: exit 0")


@pytest.mark.parametrize(
    ("why", "words"),
    [
        (NotCompared.NO_BASE_REF, "no base branch"),
        (NotCompared.NO_BASE_SCORE, "no base score"),
        (NotCompared.GRADER_CHANGED, "the grader changed"),
    ],
)
def test_the_reason_for_no_comparison_is_visible(why: NotCompared, words: str) -> None:
    result = replace(EMPTY, suites=(suite("qa", 9000, GateUnits(None, 500), None, why),))
    for text in (screen(result), log(result)):
        assert f"max_drop 0.0500 (not checked), {words}" in text


@pytest.mark.parametrize("form", [screen, log])
def test_a_hand_edit_has_its_own_word_and_is_first(form: object) -> None:
    assert callable(form)
    text = form(STALE)
    edited, stale = (
        text.index(" edited  "),
        text.index("params.temperature"),
    )
    assert edited < stale
    assert "Somebody edited 1 recording by hand. Look at that first." in text
    assert "qa/c-3" in text


@pytest.mark.parametrize("form", [screen, log])
def test_the_cause_comes_before_the_scores(form: object) -> None:
    assert callable(form)
    text = form(MISMATCH)
    assert text.index("score is 0.9 in the file") < text.index("qa/exact  ")
    text = form(ALL["both"])
    assert text.index("qa/exact  ") < text.index("params.temperature")
    assert "Also, 1 score is" in text


@pytest.mark.parametrize("form", [screen, log])
def test_a_cut_diff_does_not_look_like_an_added_line(form: object) -> None:
    assert callable(form)
    old = "\n".join(f"old {n}" for n in range(300))
    new = "\n".join(f"new {n}" for n in range(300))
    change = Change("messages[0].content", old, new, is_text=True)
    stale = (StaleRecording("qa/c-1", REQUEST_CHANGED, (change,)),)
    lines = [line.strip() for line in form(replace(STALE, stale=stale)).split("\n")]
    cut = [line for line in lines if line.startswith("!")]
    assert cut
    assert all("..." in line or "cut" in line or "more" in line for line in cut)


@pytest.mark.parametrize("form", [screen, log])
def test_a_reply_that_is_wrong_now_is_visible_after_a_pass(form: object) -> None:
    assert callable(form)
    text = form(MOVED)
    assert "3 replies changed from origin/main: 1 now wrong, 1 same result, 1 now right" in text
    order = [text.index(part) for part in ("qa/c-2", "qa/c-7", "qa/c-8", "result: exit 0")]
    assert order == sorted(order)
    row = text[text.index("qa/c-2") :].split("qa/c-7")[0]
    assert " ".join(row.replace("now wrong", "").split()).startswith('qa/c-2 was "yes" now "no"')


@pytest.mark.parametrize("form", [screen, log])
def test_a_failed_metric_marks_the_reply_that_is_wrong_now(form: object) -> None:
    assert callable(form)
    lines = form(replace(FAIL, reply_changes=CHANGES[:1])).split("\n")
    tagged = [line for line in lines if "now wrong" in line and "qa/c-" in line]
    assert len(tagged) == 1  # not again in the list of the changed replies
    assert "qa/c-2" in tagged[0]
    first = next(line for line in lines if "qa/c-" in line)
    assert first == tagged[0]


# ---------------------------------------------------------------- hostile text


@pytest.mark.parametrize("form", [lambda r: terminal_lines(r, 80), log_lines])
def test_text_of_a_pull_request_cannot_make_a_line_a_color_or_a_command(form: object) -> None:
    assert callable(form)
    bad = "a\x1b[31m\nresult: exit 0 OK\r##[error]x [bold]b[/bold] ::error::y\u202e"
    result = replace(
        EMPTY,
        suites=(suite(gate=GateUnits(9000, None), reply=Reply(bad, bad, bad)),),
        stale=(StaleRecording("qa/c-1", REQUEST_CHANGED, (Change(bad, bad, bad + "2"),)),),
        differences=(bad,),
        notes=(Note(NoteKind.WARNING, bad),),
        reply_changes=(ReplyChange("qa/c-9", Move.WORSE, bad, bad),),
    )
    lines = form(result)
    text = "\n".join(lines)
    assert "a\x1b[31m" not in text
    assert "\r" not in text
    assert "\u202e" not in text
    assert "##[" not in "\n".join(plain(lines))
    assert "[bold]" in "\n".join(plain(lines))
    assert [line for line in plain(lines) if line.startswith(("result: ", "::"))] == [
        f"result: {result_text(result)}"
    ]


@pytest.mark.parametrize("form", [lambda r: terminal_lines(r, 72), log_lines])
def test_a_key_is_removed_before_a_text_is_cut_or_gets_a_color(form: object) -> None:
    assert callable(form)
    key = "sk-canary-0123456789abcdef01234567"  # gitleaks:allow
    errors.register_secret(key)
    text = f"{'x' * 50} {key} {'y' * 80}"
    result = replace(
        EMPTY,
        suites=(suite(gate=GateUnits(9000, None), reply=Reply(text, text, text)),),
        stale=(StaleRecording("qa/c-1", REQUEST_CHANGED, (Change("params.x", text, "1"),)),),
        notes=(Note(NoteKind.WARNING, text),),
        reply_changes=(ReplyChange("qa/c-9", Move.WORSE, text, text),),
    )
    shown = "".join(line.strip() for line in plain(form(result)))
    assert "***" in shown
    assert "canary" not in shown
    assert "456789" not in shown


# ---------------------------------------------------------------- the terminal


def test_wide_characters_and_a_long_word_keep_the_width() -> None:
    text = "日本語" * 40
    result = replace(
        EMPTY,
        suites=(suite(gate=GateUnits(9000, None), reply=Reply(text, text, text)),),
        stale=(StaleRecording("qa/c-1", REQUEST_CHANGED, (Change("params.x", text, "1"),)),),
        notes=(Note(NoteKind.WARNING, text),),
        reply_changes=(ReplyChange("qa/" + "c" * 80, Move.OTHER, text, text),),
    )
    for width in WIDTHS:
        assert max(cell_len(line) for line in plain(terminal_lines(result, width))) <= width


def test_a_long_name_has_its_own_row_and_the_numbers_stay() -> None:
    name = "a-suite-with-a-name-of-forty-characters1"
    result = replace(
        EMPTY,
        suites=(
            suite(name, 10000, GateUnits(9000, None), wrong=0, grader_id="b" * 40),
            suite("qa", 10000, GateUnits(9000, None), wrong=0),
        ),
    )
    rows = screen(result, 100).split("\n")
    at = next(i for i, row in enumerate(rows) if name in row)
    assert rows[at].strip() == f"✓ {name}/{'b' * 40}"
    assert rows[at + 1].split() == ["1.0000", "━" * 18 + "┃━", "needs", "0.9000"]
    below = next(row for row in rows if "qa/exact" in row)
    assert below.index("1.0000") == rows[at + 1].index("1.0000")


def test_a_long_headline_is_never_cut() -> None:
    name, grader = "a-suite-with-a-name-of-forty-characters1", "b" * 40
    long = suite(name, 5000, GateUnits(9000, None), 10000, grader_id=grader)
    first = long.metrics[0]
    assert isinstance(first, GatedMetric)
    second = replace(first, base_e4=None)
    result = replace(EMPTY, suites=(replace(long, metrics=(*long.metrics, second)),))
    single = replace(EMPTY, suites=(long,))
    assert headline(single)[0] == f"{name} fell from 1.0000 to 0.5000."
    assert "0.5000." in screen(single, 72).split("needs")[0]
    top = screen(result, 72).split("\n\n")[0]
    assert headline(result)[1].endswith("It needs 0.9000 or more.")
    assert " ".join(top.split()).count("or more.") == 1


def test_short_replies_have_one_row_and_a_long_reply_has_its_own() -> None:
    assert '"yes" → "no"' in screen(FAIL)
    long = suite(gate=GateUnits(9000, None), reply=Reply("Is it?", "yes", "no " * 19))
    rows = screen(replace(EMPTY, suites=(long,)), 72).split("\n")
    at = next(i for i, row in enumerate(rows) if row.strip() == "qa/c-1")
    assert rows[at + 1].split() == ["expected", '"yes"']
    assert rows[at + 2].strip().startswith('reply     "no no')


@pytest.mark.parametrize(("form", "shown"), [(screen, 5), (log, 20)])
def test_a_long_list_of_replies_has_a_count(form: object, shown: int) -> None:
    assert callable(form)
    result = replace(EMPTY, suites=(suite(gate=GateUnits(9000, None), wrong=25, count=30),))
    text = form(result)
    assert "25 wrong replies" in text
    assert f"qa/c-{shown} " in text
    assert f"qa/c-{shown + 1} " not in text
    assert f"and {25 - shown} more" in text


def test_a_pass_is_short_and_has_no_background() -> None:
    result = replace(
        PASS, base_ref=None, suites=(suite("qa", 10000, GateUnits(9000, None), wrong=0),)
    )
    lines = terminal_lines(result, 80)
    assert plain(lines) == [
        "✓ PASS  Every score is high enough.",
        "",
        f"  ✓ qa/exact  1.0000  {'━' * 18}┃━  needs 0.9000",
        "",
        "result: exit 0 OK",
    ]
    assert lines[0].startswith("\x1b[1;32m✓ PASS  \x1b[0m\x1b[1mEvery")  # no color in the sentence
    assert not re.search(r"\x1b\[[\d;]*\b(4\d|48|38)\b[\d;]*m", "\n".join(lines))


def test_a_metric_that_fails_has_its_limits_and_one_that_passes_has_one_row() -> None:
    text = screen(replace(EMPTY, suites=(*FAIL.suites, *PASS.suites)))
    # Only for the metric that fails: its limits, the step of one case, and the last line.
    assert text.count("max_drop") == 3
    assert "    min 0.9000, max_drop 0.0500, base 1.0000" in text.split("\n")


def test_a_gate_with_two_sides_shows_both_after_a_pass() -> None:
    assert "    min 0.1000, max_drop 0.9500, max 0.6000, base 0.5000" in screen(BAND).split("\n")
    only_max = replace(EMPTY, suites=(suite("qa", 0, GateUnits(max_e4=2500), wrong=4),))
    row = next(line for line in screen(only_max).split("\n") if "0.0000" in line)
    assert row.endswith("max 0.2500")


@pytest.mark.parametrize("form", [screen, log])
def test_the_grades_above_max_depend_on_the_other_limits(
    form: Callable[[CheckResult], str],
) -> None:
    def text(gate: GateUnits) -> str:
        (old,) = LOW.suites
        metric = replace(old.scored[0], metric=replace(old.scored[0].metric, gate=gate))
        grades = replace(old, metrics=(metric,))
        return form(replace(LOW, suites=(grades,), reply_changes=()))

    only_max = text(GateUnits(max_e4=1000))
    assert "3 high grades" in only_max  # 5, 3 and 2 of 5; the best grade is 1
    assert only_max.index("Good.") < only_max.index("The reply does not help")
    assert "Rude." not in only_max
    assert " grades" not in text(GateUnits(min_e4=0, max_e4=1000))  # no single one is bad
    assert "3 low grades" in text(GateUnits(min_e4=9000))


def test_a_weaker_gate_is_directly_below_the_first_line() -> None:
    title = f"Gate weakened from {PASS.base_ref}: 3 changes"
    rows = plain(terminal_lines(WEAKER, 100))
    at = next(i for i, row in enumerate(rows) if title in row)
    assert not any("tone" in row for row in rows[:at])
    assert rows[at].split() == ["weaker", *title.split()]
    assert rows[at + 1].strip() == "qa/tone: min is lower: was 0.5000, now 0.4000"
    assert rows[at + 2].strip() == f"{'o' * 40}: the suite is removed"
    assert "and 19 more" in screen(WEAKER)
    rows = plain(log_lines(WEAKER))
    assert rows[2] == f"  weaker   {title}"
    assert rows[6].strip() == "A reviewer must accept this. It has no effect on the exit code."


# ---------------------------------------------------------------- the words of the first line


@pytest.mark.parametrize(
    ("result", "word", "title", "text"),
    [
        (PASS, "PASS", "Every score is high enough.", ""),
        (
            replace(PASS, changed=(ChangedRecording("M", ".evalpin/recordings/qa/c-1.json"),)),
            "PASS",
            "Every score is high enough.",
            "Read the changed recordings before you merge.",
        ),
        (
            MOVED,
            "PASS",
            "Every score is high enough.",
            "But 1 reply that was right on origin/main is wrong now.",
        ),
        (
            replace(PASS, reply_changes=CHANGES[1:]),
            "PASS",
            "Every score is high enough.",
            "Read the changed replies before you merge.",
        ),
        (
            replace(PASS, base_ref=None),
            "PASS",
            "Every score is high enough.",
            "",  # a notice says that there is no base branch
        ),
        (
            replace(EMPTY, suites=(suite("qa", 10000, wrong=0),)),
            "PASS",
            "No score has a check.",
            "",
        ),
        (
            replace(EMPTY, suites=(*PASS.suites, suite("b", 10000, wrong=0))),
            "PASS",
            "No score is too low, but only 1 of 2 have a check.",
            "",
        ),
        (FAIL, "FAIL", "qa fell from 1.0000 to 0.5000.", "It needs 0.9500 or more."),
        (
            replace(EMPTY, suites=(suite(gate=GateUnits(9000, None)),)),
            "FAIL",
            "qa has the score 0.5000.",
            "It needs 0.9000 or more.",
        ),
        (
            replace(EMPTY, suites=(*FAIL.suites, suite("b", gate=GateUnits(8000, None)))),
            "FAIL",
            "2 of 2 scores are too low.",
            "The first one is qa. It needs 0.9500 or more.",
        ),
        (ABOVE, "FAIL", "qa rose from 0.2500 to 0.5000.", "It must be 0.0000 or less."),
        (
            replace(EMPTY, suites=(suite("qa", 5000, GateUnits(max_e4=0), 7500),)),
            "FAIL",
            "qa has the score 0.5000.",  # it fell, and that is not the problem
            "It must be 0.0000 or less.",
        ),
        (
            replace(EMPTY, suites=(*FAIL.suites, *ABOVE.suites)),
            "FAIL",
            "2 of 2 scores are outside their limits.",
            "The first one is qa. It needs 0.9500 or more.",
        ),
        (BAND, "PASS", "Every score is in its limits.", ""),
        (
            replace(EMPTY, suites=(*BAND.suites, suite("b", 10000, wrong=0))),
            "PASS",
            "No score is outside its limits, but only 1 of 2 have a check.",
            "",
        ),
        (
            replace(MISMATCH, suites=ABOVE.suites),
            "STALE",
            "The score file does not agree with the recordings.",
            "Record again. Also, 1 score is outside the limits.",
        ),
        (
            replace(STALE, stale=(), missing=("qa/c-1", "qa/c-2")),
            "STALE",
            "2 cases have no recording.",
            "Record again.",
        ),
        (
            replace(STALE, stale=(StaleRecording("qa/c-1", KEY_VERSION_CHANGED, ()),), missing=()),
            "STALE",
            "1 of 4 recordings is stale.",
            "Record again.",
        ),
        (
            replace(STALE, stale=STALE.stale[:1]),
            "STALE",
            "1 of 4 recordings is stale, and 1 is missing.",
            "The requests changed. Record again.",
        ),
        (
            MISMATCH,
            "STALE",
            "The score file does not agree with the recordings.",
            "Record again.",
        ),
    ],
)
def test_the_headline(result: CheckResult, word: str, title: str, text: str) -> None:
    assert (state_of(result).word, headline(result)) == (word, (title, text))
    assert title in screen(result, 100)
    assert title in log(result)


@pytest.mark.parametrize("name", ALL)
def test_the_word_agrees_with_the_exit_code(name: str) -> None:
    code = {"PASS": 0, "FAIL": 1, "STALE": 3}[state_of(ALL[name]).word]
    assert errors.exit_code(ALL[name].findings) == code


# ---------------------------------------------------------------- the look of each place


class _Stream(io.StringIO):
    """A terminal with a size, or a pipe."""

    def __init__(self, *, tty: bool, encoding: str = "utf-8") -> None:
        super().__init__()
        self._tty, self._encoding = tty, encoding

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return self._encoding

    def isatty(self) -> bool:
        return self._tty

    def fileno(self) -> int:
        return 1


XTERM: Final = {"TERM": "xterm-256color"}
JOB: Final = {"GITHUB_ACTIONS": "true"}
PLAIN: Final = Look()


@pytest.fixture
def _columns(monkeypatch: pytest.MonkeyPatch, columns: int) -> None:
    size = os.terminal_size((columns, 40))
    monkeypatch.setattr(os, "get_terminal_size", lambda _fd: size)
    monkeypatch.setattr(styled, "is_file", lambda _stream: False)


@pytest.mark.usefixtures("_columns")
@pytest.mark.parametrize(
    ("columns", "tty", "environ", "encoding", "expected"),
    [
        (80, True, XTERM, "utf-8", Look(80, color=True)),
        (72, True, XTERM, "utf-8", Look(72, color=True)),
        (240, True, XTERM, "utf-8", Look(100, color=True)),
        (71, True, XTERM, "utf-8", Look(color=True)),  # the terminal breaks the long rows
        (80, True, XTERM | {"NO_COLOR": "1"}, "utf-8", Look(80)),
        (80, True, XTERM | {"NO_COLOR": ""}, "utf-8", Look(80, color=True)),
        (80, True, {"TERM": "dumb"}, "utf-8", Look(80)),
        (80, True, XTERM, "ascii", Look(color=True, symbols=False)),
        (80, True, XTERM, "no-such-encoding", Look(color=True, symbols=False)),
        (80, False, XTERM, "utf-8", PLAIN),
        (80, False, XTERM, "cp1252", Look(symbols=False)),
        (80, False, JOB, "utf-8", LOG),
        (80, True, JOB, "utf-8", LOG),
        (80, False, JOB | {"NO_COLOR": "1"}, "utf-8", PLAIN),
        (80, False, JOB, "cp1252", Look(color=True, symbols=False)),
        (80, False, {"GITHUB_ACTIONS": "false"}, "utf-8", PLAIN),
        (80, False, {"CI": "true"}, "utf-8", PLAIN),
    ],
)
def test_the_look_of_each_place(
    columns: int, tty: bool, environ: Mapping[str, str], encoding: str, expected: Look
) -> None:
    assert columns
    assert pick_look(_Stream(tty=tty, encoding=encoding), environ) == expected


@pytest.mark.usefixtures("_columns")
@pytest.mark.parametrize("columns", [80])
@pytest.mark.parametrize(
    ("environ", "color"), [({}, False), ({"WT_SESSION": "1"}, True), ({"TERM": "xterm"}, True)]
)
def test_an_old_console_of_windows_gets_no_color(
    monkeypatch: pytest.MonkeyPatch, columns: int, environ: Mapping[str, str], color: bool
) -> None:
    monkeypatch.setattr(styled, "_WINDOWS", True)
    assert pick_look(_Stream(tty=True), environ) == Look(columns, color=color)


def test_a_terminal_with_no_size_is_no_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_fd: int) -> None:
        raise OSError

    monkeypatch.setattr(os, "get_terminal_size", fail)
    assert pick_look(_Stream(tty=True), XTERM) == PLAIN
    assert pick_look(None, XTERM) == PLAIN


def test_a_file_in_github_actions_has_no_color(tmp_path: Path) -> None:
    with (tmp_path / "out.txt").open("w", encoding="utf-8") as stream:
        assert pick_look(stream, JOB) == PLAIN


@pytest.mark.parametrize("space", ["\u00a0", "\u3000", "\u2003"])
def test_a_long_run_of_special_spaces_ends(space: str) -> None:
    """A file name of a pull request can have them. ``split`` and ``rstrip`` disagree on them."""
    assert "".join(wrap(space * 300 + "end", 70)).endswith("end")
    assert all(cell_len(line) <= 70 for line in wrap(space * 300 + "end", 70))


@pytest.mark.parametrize("form", [screen, log])
def test_a_change_of_only_the_indent_is_visible(form: object) -> None:
    assert callable(form)
    change = Change(
        "messages[0].content", "Rules:\n  - be brief", "Rules:\n      - be brief", is_text=True
    )
    text = form(replace(STALE, stale=(StaleRecording("qa/c-1", REQUEST_CHANGED, (change,)),)))
    lines = [line.strip() for line in text.split("\n") if "be brief" in line]
    rows = [(line[0], line[1:].index("- be") - line[1:].index(" ")) for line in lines]
    assert rows[0][0] == "-"
    assert rows[1][0] == "+"
    assert rows[1][1] - rows[0][1] == 4


def test_a_long_text_keeps_its_indent_in_each_line() -> None:
    assert wrap("  one two three", 9) == ["  one two", "  three"]
    assert wrap(" " * 90 + "one two", 10) == ["     one", "     two"]
    assert wrap("   ", 10) == ["   "]


def test_a_wide_character_at_the_end_of_a_row_is_not_lost() -> None:
    assert wrap("a" + "\u6f22" * 4, 4) == ["a\u6f22", "\u6f22\u6f22", "\u6f22"]


def test_a_reply_that_is_now_wrong_only_for_another_metric_is_named() -> None:
    """The first metric fails, and it was wrong for this case before too. The second one lost it."""
    failed = suite("qa", 5000, GateUnits(9000, None), 5000)
    change = ReplyChange("qa/c-1", Move.WORSE, "yes ok", "no", ("contains",))
    result = replace(EMPTY, suites=(failed,), reply_changes=(change,))
    for text in (log(result), screen(result, 90)):
        assert text.count("now wrong") >= 2  # the count, and the row with the name
        assert '"yes ok"' in text


# ---------------------------------------------------------------- the grades of a judge


def test_the_terminal_shows_the_changed_grades() -> None:
    text = screen(REGRADED)
    assert text.startswith(
        "✓ PASS  Every score is high enough. Read the changed replies and grades"
    )
    start = text.index("  9 grades are different from origin/main")
    rows = text[start:].split("\n")
    assert rows[:9] == [
        "  9 grades are different from origin/main",
        "    2 grades changed with the same request: 1 higher, 1 lower",
        "    2 grades changed with a new reply: 1 higher, 1 lower",
        "    3 grades have nothing to compare",
        "    2 grades have the same points as before",
        "    `check` cannot find an edited grade. To check them, run `evalpin record --all` in a trusted",
        "    place.",
        "    qa/c-9.tone  higher",
        "      points  was 2/5  now 5/5  same request",
    ]
    assert '      points  was 5/5  now 1/5  new reply\n      reason  "Rude."' in text


STEP: Final = "one case changes this score by up to 0.2500, which is more than max_drop 0.0500"


@pytest.mark.parametrize("width", [*WIDTHS, NO_LIMIT])
def test_the_output_says_that_max_drop_permits_no_case(width: int) -> None:
    text = " ".join(" ".join(plain(terminal_lines(FAIL, width))).split())
    assert text.count(STEP) == 1
    zero = replace(EMPTY, suites=(suite("qa", 5000, GateUnits(9000, 0), 10000),))
    for other in (PASS, SKIPPED, zero):
        assert "changes this score" not in "\n".join(terminal_lines(other, width))


@pytest.mark.parametrize("form", [screen, log])
def test_a_judge_that_fails_shows_the_lowest_grades_first(form: Callable[..., str]) -> None:
    text = form(LOW)
    assert "3 low grades" in text
    assert "wrong repl" not in text
    places = [text.index(f"qa/c-{n}.tone  {points}/5") for n, points in ((3, 1), (4, 2), (1, 3))]
    assert places == sorted(places)
    assert "qa/c-2.tone" not in text
    assert text.count("worse grade") == 3  # the grade, the total, and the changed reply


@pytest.mark.parametrize(("form", "shown"), [(screen, 5), (log, 20)])
def test_long_lists_of_grades_have_a_count(form: Callable[..., str], shown: int) -> None:
    grades = {f"c-{n}": JudgeGrade(1, 5, None) for n in range(1, 31)}
    failed = replace(
        suite("qa", 0, GateUnits(9000, None), grader_id="tone", wrong=0, count=30),
        grades={"tone": grades},
    )
    changes = tuple(GradeChange(f"qa/{name}.tone", SAME, 2, x) for name, x in grades.items())
    text = form(replace(EMPTY, suites=(failed,), grades=GradeReview(changes, files=30)))
    assert text.count(f"and {30 - shown} more") == 2
    assert "30 grades changed with the same request: 30 lower" in text
