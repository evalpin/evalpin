"""No part of an API key is visible in the rows of the app, also if a text is cut or wrapped."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
from typing import TYPE_CHECKING, Final

import pytest

from evalpin import baseref, scorefile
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
from evalpin.check_styled import terminal_lines
from evalpin.config import Case, OpenAICompatibleProviderConfig
from evalpin.errors import EvalpinError, register_secret
from evalpin.graders.rubric import LlmRubricGrader
from evalpin.messages import Message
from evalpin.recordings import REQUEST_CHANGED
from evalpin.scoring import GatedMetric, GateUnits, MetricScore
from evalpin.stale import Change, crop, diff_lines, find_changes
from evalpin.ui.start import register_keys
from evalpin.ui.view import View

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from evalpin.messages import JsonValue

PART: Final = 6  # so many characters of a key in a row are a leak
WIDTHS: Final = (72, 85, 100)
DIGITS: Final = "".join(sha256(bytes([n])).hexdigest() for n in range(3))
KEYS: Final = {size: f"k{DIGITS[: size - 1]}" for size in (30, 60, 164)}
KEY: Final = KEYS[30]
# These characters have a different form in JSON. The end is the part that can stay visible.
ODD_KEYS: Final = {
    "quote": f'{KEY[:12]}"{KEY[12:]}',
    "backslash": f"{KEY[:12]}\\{KEY[12:]}",
    "all": f"{KEY[:8]}\\\"'{KEY[8:16]}é{KEY[16:]}",
}


def leaks(text: str, key: str) -> list[str]:
    """Return the parts of the key in the text. A wrapped text has a line end in a key."""
    flat = re.sub(r"\s+", "", text)
    parts = {key[i : i + PART] for i in range(len(key) - PART + 1)}
    return sorted(part for part in parts if part.isalnum() and part in flat)


def material(system: str, user: str = "Is it?", **more: JsonValue) -> dict[str, JsonValue]:
    messages: list[JsonValue] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    return {"messages": messages, **more}


def shown(old: Mapping[str, JsonValue], new: Mapping[str, JsonValue]) -> str:
    return "\n".join(line.text for line in diff_lines(find_changes(old, new)))


def rows(result: CheckResult, width: int) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(terminal_lines(result, width)))


def stale(old: Mapping[str, JsonValue], new: Mapping[str, JsonValue]) -> CheckResult:
    item = StaleRecording("qa/c-1", REQUEST_CHANGED, find_changes(old, new))
    return replace(EMPTY, suites=(SuiteResult("qa", 4, (), {}),), stale=(item,))


CASE: Final = Case(id="c-1", vars={}, expected=None)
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


@pytest.mark.parametrize("size", KEYS)
@pytest.mark.parametrize("sides", ["old", "new", "both"])
def test_a_key_at_each_place_of_a_long_changed_line(size: int, sides: str) -> None:
    """The line is cut 40 characters before the change and 154 after it."""
    key = KEYS[size]
    register_secret(key)
    found: dict[str, list[str]] = {}
    for gap in range(0, 201, 1 if size == 30 else 7):
        space = "- " * (gap // 2) + "-" * (gap % 2)
        for name, texts in {
            "key first": [f"{'= ' * 60}{{}}{space}{word}{' =' * 150}" for word in ("OLD", "NEW")],
            "change first": [
                f"{'= ' * 60}{word}{space}{{}}{' =' * 150}" for word in ("OLD", "NEW")
            ],
        }.items():
            old, new = (
                text.replace("{}", key if sides in (side, "both") else "")
                for text, side in zip(texts, ("old", "new"), strict=True)
            )
            if parts := leaks(shown(material(old), material(new)), key):
                found[f"{name}, {gap}"] = parts
    assert found == {}


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("size", KEYS)
def test_a_key_in_a_changed_rubric(size: int, width: int) -> None:
    key = KEYS[size]
    register_secret(key)
    provider = OpenAICompatibleProviderConfig(
        type="openai-compatible", base_url="https://api.example.com/v1", api_key_env="A_KEY"
    )

    def judge(rubric: str) -> dict[str, JsonValue]:
        grader = LlmRubricGrader(
            "tone", rubric=rubric, scale=5, provider=provider, model="judge-1", params={}
        )
        return grader.key_material(grader.messages(CASE, (), "Hello."))

    text = "The reply is polite and it does not have this word: "
    for gap in range(0, 45, 4):
        old, new = (
            judge(f"{text * 4}{key}.{'-' * gap} Be {word}.{' More.' * 40}")
            for word in ("strict", "kind")
        )
        result = rows(stale(old, new), width)
        assert "kind" in result
        assert leaks(result, key) == [], gap


@pytest.mark.parametrize("name", ODD_KEYS)
def test_a_key_that_json_writes_in_a_different_form(name: str) -> None:
    """A message of a judge has JSON in a text, and a new message is JSON as a whole."""
    key = ODD_KEYS[name]
    register_secret(key)
    data = [json.dumps({"reply": f"{word} {key}"}, ensure_ascii=False) for word in ("a", "b")]
    pairs: dict[str, tuple[dict[str, JsonValue], dict[str, JsonValue]]] = {
        "text": (material(f"a {key}"), material(f"b {key}")),
        "json in a text": (material("s", data[0]), material("s", data[1])),
        "param": (material("s", params={"stop": "a"}), material("s", params={"stop": [key]})),
        "new message": ({"messages": []}, material(key, data[0])),
        "name of a param": (material("s", params={}), material("s", params={"p": {key: 1}})),
    }
    for what, pair in pairs.items():
        assert leaks(shown(*pair), key) == [], what


def test_a_key_in_a_change_that_is_already_text() -> None:
    """The path and the order of the keys of a param go to the cut with no change."""
    key = KEYS[60]
    register_secret(key)
    for gap in range(0, 170, 3):
        name = f"{'p' * gap}{key}{'q' * 100}"
        old, new = f'["{name}", "b"]', f'["b", "{name}"]'
        for what, change in {
            "path": Change(f"params.{name}", "1", "2"),
            "old": Change("params.p (order of keys)", old, new),
            "new": Change("params.p (order of keys)", new, old),
        }.items():
            text = "\n".join(line.text for line in diff_lines([change]))
            assert leaks(text, key) == [], (what, gap)


def test_a_hidden_key_does_not_move_the_cut_from_the_change() -> None:
    """Both sides are hidden before the comparison. Else the cut is at a place that is equal."""
    register_secret(KEYS[164])
    same = f"{'- ' * 90}{KEYS[164]}{' -' * 90}"
    for old, new in ((f"{same} OLD", f"{same} NEW"), (f"OLD {same}", f"NEW {same}")):
        assert "OLD" in crop(old, new)
        assert "NEW" in crop(new, old)


@pytest.mark.parametrize("gap", range(0, 45, 4))
def test_a_key_in_a_problem_before_the_screen(
    gap: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git and the score file give texts that evalpin cuts at 200 and at 40 characters."""
    register_secret(KEY)
    version = json.dumps({"format_version": f"{'x' * gap}{KEY}{'y' * 40}"})
    with pytest.raises(EvalpinError) as in_the_file:
        scorefile.parse_base_score_file(version.encode(), where="the base")
    failed = subprocess.CompletedProcess([], 1, b"", f"{'x' * (160 + gap)}{KEY} more".encode())
    monkeypatch.setattr(subprocess, "run", lambda *_args, **_more: failed)
    with pytest.raises(EvalpinError) as in_git:
        baseref._run_git(tmp_path, ["show"], fix="Fix.")

    def broken(*_args: object, **_more: object) -> None:
        raise OSError(f"{'x' * (160 + gap)}{KEY} more")

    monkeypatch.setattr(subprocess, "run", broken)
    with pytest.raises(EvalpinError) as at_the_start:
        baseref._run_git(tmp_path, ["show"], fix="Fix.")
    for caught in (in_the_file, in_git, at_the_start):
        assert leaks(str(caught.value), KEY) == []


@pytest.mark.parametrize(
    "value", [f"{KEY}\n", f" {KEY}\r\n", f"{KEY[:15]}\n{KEY[15:]}", f"{KEY}\n\n{DIGITS[-40:]}"]
)
def test_a_key_with_a_line_break(value: str) -> None:
    """``record`` refuses it, but it is in the environment, so ``ui`` hides each of its parts."""
    provider = OpenAICompatibleProviderConfig(
        type="openai-compatible", base_url="https://api.example.com/v1", api_key_env="A_KEY"
    )
    register_keys([provider], {"A_KEY": value})
    for text in (value, value.strip(), json.dumps({"reply": value})):
        old, new = material(f"Use {text} a"), material(f"Use {text} b.\n{text}")
        for width in WIDTHS:
            result = rows(stale(old, new), width)
            assert "***" in result
            for part in value.split():
                assert leaks(result, part) == []


def test_a_key_with_only_spaces_hides_nothing() -> None:
    provider = OpenAICompatibleProviderConfig(
        type="openai-compatible", base_url="https://api.example.com/v1", api_key_env="A_KEY"
    )
    for value in ("", " ", " \r\n"):
        register_keys([provider], {"A_KEY": value})
    assert shown(material("a b"), material("a  c")) == "messages[0].content\na b\na  c"


def test_two_keys_in_place_of_each_other_leave_a_visible_change() -> None:
    first, second = KEYS[30], DIGITS[-40:]
    for key in (first, second):
        register_secret(key)
    changes = find_changes(material(f"Use {first}"), material(f"Use {second}"))
    assert [line.text for line in diff_lines(changes)] == [
        "messages[0].content",
        "Use ***",
        "Use ***",
    ]


def with_the_key_as_each_name() -> dict[str, CheckResult]:
    long = f"{'The reply is not good. ' * 5}{{}}{KEY} and more text"
    texts = [long.replace("{}", "x" * n) for n in range(0, 14, 3)]
    ids = [f"{'c' * 30}-{KEY}", KEY, "c-3", "c-4", "c-5"]
    gate = GateUnits(9000, 500)
    scores = tuple((case, Fraction(0)) for case in ids)
    replies = {case: Reply(text, text, text) for case, text in zip(ids, texts, strict=True)}

    def suite(name: str, grader: str) -> SuiteResult:
        metric = MetricScore(name, grader, 5000, len(ids), "sha256:0", gate, scores)
        return SuiteResult(name, len(ids), (GatedMetric(metric, 10000, None),), replies)

    failed = replace(EMPTY, suites=(suite(KEY, "exact"),))
    grades = {case: JudgeGrade(1, 5, text) for case, text in zip(ids, texts, strict=True)}
    moves = tuple(
        ReplyChange(f"{KEY}/{case}", Move.OTHER, text, text)
        for case, text in zip(ids, texts, strict=True)
    )
    regraded = tuple(
        GradeChange(f"{KEY}/{case}.tone", GradeCause.SAME_REQUEST, 5, grade)
        for case, grade in grades.items()
    )
    weaker = (
        WeakerGate(WeakerKind.MIN, KEY, KEY, 5000, 4000),
        WeakerGate(WeakerKind.CASES, KEY, None, 9, 4, tuple(ids)),
    )
    passes = replace(EMPTY, suites=(suite("qa", "exact"),))
    return {
        "suite": failed,
        "suite and grader": replace(EMPTY, suites=(suite(KEY, KEY), suite("qa", KEY))),
        "long names": replace(EMPTY, suites=(suite(f"{'s' * 9}-{KEY}", f"{KEY}-{'g' * 9}"),) * 2),
        "grades": replace(EMPTY, suites=(replace(suite(KEY, "tone"), grades={"tone": grades}),)),
        "base": replace(EMPTY, base_ref=KEY, reply_changes=(moves[0], *WORSE)),
        "replies": replace(passes, base_ref=f"origin/{KEY}", reply_changes=moves),
        "regraded": replace(passes, grades=GradeReview(regraded, len(ids), 0)),
        "weaker": replace(passes, base_ref=KEY, weaker=weaker),
        "missing": replace(EMPTY, missing=tuple(f"{KEY}/{case}" for case in ids)),
        "reason": replace(
            EMPTY,
            stale=(StaleRecording(f"{KEY}/c-1", f"{'x' * 140}{KEY}{' more' * 20}", ()),),
        ),
        "differences": replace(EMPTY, differences=tuple(texts)),
        "notes": replace(passes, notes=tuple(Note(NoteKind.WARNING, text) for text in texts)),
        "changed": replace(
            passes, changed=(ChangedRecording("M", f".evalpin/recordings/{KEY}/{KEY}.json"),)
        ),
    }


WORSE: Final = (ReplyChange("qa/c-1", Move.WORSE, "yes", "no"),)


@pytest.mark.parametrize("name", with_the_key_as_each_name())
def test_a_key_in_each_name_and_text_of_a_result(name: str) -> None:
    result = with_the_key_as_each_name()[name]
    assert leaks("\n".join(rows(result, width) for width in WIDTHS), KEY)  # the test is not empty
    register_secret(KEY)
    for width in WIDTHS:
        text = rows(result, width)
        assert "***" in text
        assert leaks(text, KEY) == []


# ---------------------------------------------------------------- the rows of ui/view.py


def with_cases(result: CheckResult) -> CheckResult:
    """Return the result with the facts of each case that has a reply, as ``collect`` does."""

    def facts(suite: SuiteResult) -> tuple[CaseFacts, ...]:
        return tuple(
            CaseFacts(
                name,
                CaseState.FRESH,
                (Message("system", reply.text), Message("user", reply.input)),
                reply.expected,
                reply.text,
            )
            for name, reply in suite.replies.items()
        )

    return replace(result, suites=tuple(replace(x, cases=facts(x)) for x in result.suites))


def view_parts(result: CheckResult, width: int) -> list[str]:
    """Return the text of each part of the app. A key can be divided between two rows of a part."""
    view = View(result)
    parts = [[view.head(width)], view.scores(width), view.notes(width), view.all_notes(width)]
    parts.append(view.next_step(width))
    for row in (*view.rows(), *view.rows(every=True)):
        parts += [[view.line(row, width)], view.detail(row, width)]
    return ["\n".join(row.plain for row in part) for part in parts]


@pytest.mark.parametrize("name", with_the_key_as_each_name())
def test_the_view_hides_a_key_in_each_name_and_text(name: str) -> None:
    result = with_cases(with_the_key_as_each_name()[name])
    if name not in ("missing", "differences"):  # they have no case, so the view has no name
        assert any(leaks(part, KEY) for part in view_parts(result, 210))
    register_secret(KEY)
    for width in (24, 34, 60, 100, 210):
        assert [found for part in view_parts(result, width) if (found := leaks(part, KEY))] == []


@pytest.mark.parametrize("key", [*KEYS.values(), *ODD_KEYS.values()])
def test_the_view_hides_a_key_at_each_place_of_a_diff(key: str) -> None:
    register_secret(key)
    for gap in range(0, 201, 7):
        first, second = (
            [f"{'= ' * 60}{text}{' =' * 150}" for text in texts]
            for texts in (
                (f"{key}{'-' * gap}OLD", f"{key}{'-' * gap}NEW"),
                (f"OLD{'-' * gap}{key}", f"NEW{'-' * gap}{key}"),
            )
        )
        for old, new in (first, second):
            for part in view_parts(stale(material(old), material(new)), 60):
                assert leaks(part, key) == [], gap


def test_the_view_shows_that_a_key_replaces_a_key() -> None:
    first, second = KEYS[30], DIGITS[-40:]
    for key in (first, second):
        register_secret(key)
    view = View(stale(material(f"Use {first}"), material(f"Use {second}")))
    rows = [row.plain for row in view.detail(view.rows()[1], 60)]
    assert rows[-3:] == ["messages[0].content", "- Use ***", "+ Use ***"]
