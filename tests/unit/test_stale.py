"""Tests for the reasons of a stale recording (#17).

The expected lines come from the issue and from 02 sections US-06 and 8.5, written by hand.
"""

from __future__ import annotations

import copy
import time
import unicodedata
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from evalpin.keys import request_key
from evalpin.stale import MAX_TEXT, Change, change_lines, crop, find_changes

MATERIAL: dict[str, Any] = {
    "key_version": 1,
    "kind": "completion",
    "provider_type": "openai-compatible",
    "base_url": "https://api.openai.com/v1",
    "model": "gpt-6-luna",
    "params": {"max_tokens": 300, "temperature": 0},
    "messages": [
        {"role": "system", "content": "You are a support agent."},
        {"role": "user", "content": "Line one.\nHow do I reset my password?\nLine three."},
    ],
}


def edited(**fields: object) -> dict[str, Any]:
    result = copy.deepcopy(MATERIAL)
    result.update(fields)
    return result


def lines_of(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    return change_lines(find_changes(old, new))


def user_text(content: str) -> dict[str, Any]:
    return edited(messages=[MATERIAL["messages"][0], {"role": "user", "content": content}])


def diff_lines(old: str, new: str) -> list[str]:
    """Return the lines after ``changed: messages[1].content``."""
    lines = lines_of(user_text(old), user_text(new))
    assert lines[0] == "  changed: messages[1].content"
    return lines[1:]


# --- fields ---


def test_no_change_gives_no_lines() -> None:
    assert find_changes(MATERIAL, copy.deepcopy(MATERIAL)) == ()
    assert change_lines(()) == []


@pytest.mark.parametrize(
    ("new", "expected"),
    [
        pytest.param(
            edited(model="gpt-6-terra"),
            ["  changed: model", '    - "gpt-6-luna"', '    + "gpt-6-terra"'],
            id="model",
        ),
        pytest.param(
            edited(base_url="http://localhost:11434/v1"),
            [
                "  changed: base_url",
                '    - "https://api.openai.com/v1"',
                '    + "http://localhost:11434/v1"',
            ],
            id="base-url",
        ),
        pytest.param(
            edited(params={"max_tokens": 300, "temperature": 0.7}),
            ["  changed: params.temperature", "    - 0", "    + 0.7"],
            id="param-value",
        ),
        pytest.param(
            edited(params={"max_tokens": 300}),
            ["  changed: params.temperature", "    - 0", "    + (not set)"],
            id="param-removed",
        ),
        pytest.param(
            edited(params={"max_tokens": 300, "temperature": 0, "seed": None}),
            ["  changed: params.seed", "    - (not set)", "    + null"],
            id="param-added-as-null",
        ),
        pytest.param(
            edited(params={"max_tokens": 300, "temperature": False}),
            ["  changed: params.temperature", "    - 0", "    + false"],
            id="false-is-not-0",
        ),
        pytest.param(
            edited(messages=[MATERIAL["messages"][0]]),
            [
                "  changed: messages[1]",
                '    - {"content": "Line one.\\nHow do I reset my password?\\nLine three.", '
                '"role": "user"}',
                "    + (not set)",
            ],
            id="message-removed",
        ),
        pytest.param(
            edited(messages=[{**MATERIAL["messages"][0], "role": "user"}, MATERIAL["messages"][1]]),
            ["  changed: messages[0].role", '    - "system"', '    + "user"'],
            id="role",
        ),
    ],
)
def test_one_changed_field(new: dict[str, Any], expected: list[str]) -> None:
    assert lines_of(MATERIAL, new) == expected


def test_fake_rules_and_reply() -> None:
    old = edited(fake={"default_reply": "a", "rules": [{"match": "x", "reply": "y"}]})
    new = edited(fake={"default_reply": "b", "rules": []})
    assert lines_of(old, new) == [
        "  changed: fake.default_reply",
        '    - "a"',
        '    + "b"',
        "  changed: fake.rules",
        '    - [{"match": "x", "reply": "y"}]',
        "    + []",
    ]


def test_changes_print_in_a_fixed_order() -> None:
    old = edited(zeta=1)
    new = edited(
        model="m",
        base_url=None,
        params={},
        messages=[{"role": "user", "content": "x"}],
    )
    assert [change.path for change in find_changes(old, new)] == [
        "base_url",
        "model",
        "params.max_tokens",
        "params.temperature",
        "messages[0].role",
        "messages[0].content",
        "messages[1]",
        "zeta",
    ]


@pytest.mark.parametrize(
    "new",
    [
        pytest.param(edited(params={"temperature": 0.0, "max_tokens": 300.0}), id="0.0-is-0"),
        pytest.param(
            user_text("Line one.\r\nHow do I reset my password?\r\nLine three."), id="crlf"
        ),
    ],
)
def test_an_edit_that_keeps_the_key_is_no_change(new: dict[str, Any]) -> None:
    assert request_key(new) == request_key(MATERIAL)
    assert find_changes(MATERIAL, new) == ()


@pytest.mark.parametrize("value", [None, 5, "text", [], [1, "a"], {"a": 1}, [[]], [{"role": 1}]])
@pytest.mark.parametrize("field", ["params", "messages", "fake", "model", "kind"])
def test_a_field_of_a_wrong_type_in_the_recording_is_a_change(field: str, value: object) -> None:
    changes = find_changes(edited(**{field: value}), MATERIAL)
    assert changes
    assert all(change.path.startswith(field) for change in changes)


def test_too_deep_value_gives_no_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    def too_deep(*_args: object, **_kwargs: object) -> str:
        raise RecursionError

    monkeypatch.setattr("evalpin.stale.json.loads", too_deep)
    assert find_changes(MATERIAL, edited(model="x")) == ()


def ordered(text: object, value: object = None, **fields: object) -> dict[str, Any]:
    """Return material with the param ``f``: the same value, and the given ``object_params``."""
    params = {"f": {"a": 1, "b": 2} if value is None else value}
    return edited(params=params, object_params={"f": text}, **fields)


def test_another_order_of_keys_shows_both_texts_in_send_order() -> None:
    assert lines_of(ordered('{"b":2,"a":1}'), ordered('{"a":1,"b":2}')) == [
        "  changed: params.f (order of keys)",
        '    - {"b":2,"a":1}',
        '    + {"a":1,"b":2}',
    ]


def test_a_recording_without_object_params_shows_that_the_order_is_not_set() -> None:
    old = edited(params={"f": {"a": 1, "b": 2}})
    assert lines_of(old, ordered('{"a":1,"b":2}')) == [
        "  changed: params.f (order of keys)",
        "    - (not set)",
        '    + {"a":1,"b":2}',
    ]


def test_a_param_with_a_changed_value_prints_one_time() -> None:
    old = ordered('{"a":1}', value={"a": 1})
    assert lines_of(old, ordered('{"a":2}', value={"a": 2})) == [
        "  changed: params.f",
        '    - {"a": 1}',
        '    + {"a": 2}',
    ]
    assert lines_of(old, edited(params={"f": 5})) == [
        "  changed: params.f",
        '    - {"a": 1}',
        "    + 5",
    ]


@pytest.mark.parametrize(
    ("object_params", "path"),
    [
        ({}, "object_params"),
        ([], "object_params"),
        ("x", "object_params"),
        ({"max_tokens": None}, "object_params.max_tokens"),
        ({"zeta": 5}, "object_params.zeta"),
        ({"zeta": "5"}, "params.zeta (order of keys)"),
    ],
)
def test_hostile_object_params_are_a_change(object_params: object, path: str) -> None:
    old = edited(object_params=object_params)
    assert [change.path for change in find_changes(old, MATERIAL)] == [path]


SCALARS = st.sampled_from([None, True, False, 0, 1, 0.0, 1.0, 0.5, "", "a", "a\r\nb", "a\nb", "1"])
VALUES = SCALARS | st.lists(SCALARS, max_size=2) | st.dictionaries(st.sampled_from("ab"), SCALARS)
MESSAGES = st.lists(
    VALUES | st.fixed_dictionaries({"role": SCALARS, "content": SCALARS}), max_size=2
)
FIELDS = st.fixed_dictionaries(
    {},
    optional={
        "model": VALUES,
        "params": VALUES,
        "object_params": VALUES,
        "messages": MESSAGES,
        "fake": VALUES,
    },
)


@given(FIELDS, FIELDS)
@settings(derandomize=True, database=None)
def test_changes_exist_if_and_only_if_the_key_differs(
    old: dict[str, Any], new: dict[str, Any]
) -> None:
    same = request_key(old) == request_key(new)
    changes = find_changes(old, new)
    assert (changes == ()) == same
    assert (change_lines(changes) == []) == same


# --- line diff ---


def test_one_word_edit_shows_only_the_changed_line() -> None:
    assert lines_of(
        MATERIAL, user_text("Line one.\nHow can I reset my password?\nLine three.")
    ) == [
        "  changed: messages[1].content",
        "    - How do I reset my password?",
        "    + How can I reset my password?",
    ]


def test_one_edit_in_a_long_prompt_shows_only_the_changed_line() -> None:
    before, after = numbered("a", 500), numbered("b", 500)
    assert diff_lines(f"{before}\nold\n{after}", f"{before}\nnew\n{after}") == [
        "    - old",
        "    + new",
    ]


def test_two_edits_do_not_show_the_equal_lines_between_them() -> None:
    assert diff_lines("a\nb\nc\nd\ne", "a\nB\nc\nD\ne") == [
        "    - b",
        "    + B",
        "    - d",
        "    + D",
    ]


def test_added_and_removed_lines() -> None:
    assert diff_lines("a\nb", "a\nnew\nb") == ["    + new"]
    assert diff_lines("a\nold\nb", "a\nb") == ["    - old"]


def test_white_space_changes_are_visible() -> None:
    assert diff_lines("a", "a ") == ["    - a", "    + a\\u0020"]
    assert diff_lines("a b", "a\N{NO-BREAK SPACE}b") == ["    - a b", "    + a\\u00a0b"]
    assert diff_lines("a", "a\n") == ["    + (empty line)"]
    assert diff_lines("a\tb", "a b") == ["    - a\\tb", "    + a b"]


def test_literal_escape_and_real_character_print_different_lines() -> None:
    assert diff_lines("a\\tb", "a\tb") == ["    - a\\\\tb", "    + a\\tb"]


def numbered(prefix: str, count: int) -> str:
    return "\n".join(f"{prefix}{n}" for n in range(count))


def test_diff_of_20_lines_is_whole() -> None:
    lines = diff_lines(numbered("a", 10), numbered("b", 10))
    assert lines == [f"    - a{n}" for n in range(10)] + [f"    + b{n}" for n in range(10)]


def test_diff_of_21_lines_is_cut_to_20_with_lines_of_both_sides() -> None:
    lines = diff_lines(numbered("a", 10), numbered("b", 11))
    assert len(lines) == 20
    assert lines == [
        *[f"    - a{n}" for n in range(9)],
        *[f"    + b{n}" for n in range(10)],
        "    ... the diff is cut at 20 lines",
    ]


def test_long_old_side_leaves_room_for_the_one_new_line() -> None:
    lines = diff_lines(numbered("a", 500), "b")
    assert lines[:18] == [f"    - a{n}" for n in range(18)]
    assert lines[18:] == ["    + b", "    ... the diff is cut at 20 lines"]


def test_the_limit_is_for_all_changes_together() -> None:
    old = edited(
        messages=[
            {"role": "system", "content": numbered("a", 15)},
            {"role": "user", "content": "x"},
        ]
    )
    new = edited(
        messages=[
            {"role": "system", "content": numbered("b", 15)},
            {"role": "user", "content": "y"},
        ]
    )
    lines = lines_of(old, new)
    assert "  changed: messages[0].content" in lines
    assert "  changed: messages[1].content" in lines
    assert len([line for line in lines if line.startswith("    ")]) == 20
    assert lines[-1] == "    ... the diff is cut at 20 lines"


def test_at_most_20_fields_are_listed() -> None:
    changes = [Change(f"params.p{n:02d}", "1", "2") for n in range(23)]
    lines = change_lines(changes)
    assert [line for line in lines if line.startswith("  changed: ")] == [
        f"  changed: params.p{n:02d}" for n in range(20)
    ]
    assert lines[-2:] == ["    ... the diff is cut at 20 lines", "  ... 3 more changed fields"]


# --- one line ---


def test_text_of_200_characters_is_whole_and_201_is_cropped() -> None:
    assert crop("a" * 200) == "a" * 200
    assert crop("a" * 201) == "a" * 154 + "..."


def test_long_line_is_cropped_around_the_first_difference() -> None:
    same = "0123456789" * 100
    old, new = diff_lines(same + "OLD" + same, same + "NEW" + same)
    assert old.startswith("    - ..." + "0123456789" * 4 + "OLD0123")
    assert new.startswith("    + ..." + "0123456789" * 4 + "NEW0123")
    assert len(old) == len(new) == 206
    assert old.endswith("...")


def test_difference_stays_visible_after_text_that_needs_long_escapes() -> None:
    same = "\x1b" * 1000
    old, new = diff_lines(same + "OLD", same + "NEW")
    assert old.endswith("\\u001bOLD")
    assert new.endswith("\\u001bNEW")


def test_text_added_at_the_end_of_a_long_line() -> None:
    old, new = diff_lines("a" * 300, "a" * 300 + " b")
    assert old == "    - ..." + "a" * 40
    assert new == "    + ..." + "a" * 40 + " b"


def test_space_added_at_the_end_of_a_long_line() -> None:
    _, new = diff_lines("a" * 300, "a" * 300 + " ")
    assert new == "    + ..." + "a" * 40 + "\\u0020"


@given(st.text(max_size=600), st.none() | st.text(max_size=600))
@settings(derandomize=True, database=None)
def test_a_line_is_bounded_and_has_no_control_or_format_character(
    text: str, other: str | None
) -> None:
    shown = crop(text, other)
    assert len(shown) <= MAX_TEXT
    # Not ``isprintable``: it is false for a character that this Python version does not know.
    assert not {unicodedata.category(ch) for ch in shown} & {"Cc", "Cf", "Cs", "Zl", "Zp"}
    assert "\N{NO-BREAK SPACE}" not in shown


def test_short_text_with_long_escapes_is_bounded() -> None:
    assert crop("\x1b" * 100) == ("\\u001b" * 26)[:154] + "..."


def test_diff_of_a_hostile_text_is_fast() -> None:
    """Two symbols in a long pattern are the slow case of ``SequenceMatcher``."""
    old = "\n".join("ab"[(n * n // 7) % 2] for n in range(20000))
    new = "\n".join("ab"[(n * n // 5) % 2] for n in range(20000))
    start = time.perf_counter()
    lines = diff_lines(old, new)
    assert time.perf_counter() - start < 5
    assert len(lines) == 20
