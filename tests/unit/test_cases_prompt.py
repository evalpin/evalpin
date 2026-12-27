"""Tests for the cases loader, the prompt loader, and load_project (#7).

Expected values come from the interface spec and from the product spec, not from the code.
"""

from __future__ import annotations

import json
import socket
import textwrap
from typing import TYPE_CHECKING

import pytest

from evalpin.config import (
    load_cases,
    load_project,
    load_prompt,
)
from evalpin.errors import ConfigError

if TYPE_CHECKING:
    from pathlib import Path

    from evalpin.config import Case

LS = chr(0x2028)


class NetworkBlockedError(RuntimeError):
    """Raised when a test tries to use the network."""


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise NetworkBlockedError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


VALID_LINE = '{"id": "q-001", "vars": {"question": "Why?"}, "expected": "Because."}'


def write_bytes(root: Path, data: bytes, name: str = "c.jsonl") -> Path:
    target = root / name
    target.write_bytes(data)
    return target


def cases_lines(root: Path, text: str, *, require_expected: bool = False) -> list[str]:
    """Load a cases file that must fail. Return the rendered issue lines."""
    path = write_bytes(root, text.encode("utf-8"))
    with pytest.raises(ConfigError) as exc_info:
        load_cases(path, "cases/c.jsonl", require_expected=require_expected)
    assert exc_info.value.exit_code == 2
    return exc_info.value.lines()


def one_line(root: Path, text: str, *, require_expected: bool = False) -> str:
    lines = cases_lines(root, text, require_expected=require_expected)
    assert len(lines) == 1
    return lines[0]


def load_one_case(root: Path, text: str) -> Case:
    """Load a valid cases file with one case."""
    (case,) = load_cases(write_bytes(root, text.encode("utf-8")), "c.jsonl", require_expected=False)
    return case


# --- cases: valid files ---


def test_valid_cases_in_file_order(tmp_path: Path) -> None:
    text = (
        VALID_LINE + '\n{"id": "q-002", "vars": {"n": 1, "ok": true, "x": null, "l": [1, "a"]}}\n'
    )
    path = write_bytes(tmp_path, text.encode())
    cases = load_cases(path, "c.jsonl", require_expected=False)
    assert [c.id for c in cases] == ["q-001", "q-002"]
    assert cases[0].vars == {"question": "Why?"}
    assert cases[0].expected == "Because."
    assert cases[1].expected is None
    assert cases[1].vars == {"n": 1, "ok": True, "x": None, "l": [1, "a"]}


def test_id_boundaries_are_accepted(tmp_path: Path) -> None:
    long_id = "a" + "b" * 79
    text = f'{{"id": "0", "vars": {{}}}}\n{{"id": "{long_id}", "vars": {{}}}}\n'
    path = write_bytes(tmp_path, text.encode())
    cases = load_cases(path, "c.jsonl", require_expected=False)
    assert [c.id for c in cases] == ["0", long_id]


def test_crlf_file(tmp_path: Path) -> None:
    text = VALID_LINE + "\r\n" + '{"id": "q-002", "vars": {}}\r\n'
    path = write_bytes(tmp_path, text.encode())
    cases = load_cases(path, "c.jsonl", require_expected=False)
    assert [c.id for c in cases] == ["q-001", "q-002"]


def test_bom_is_accepted(tmp_path: Path) -> None:
    path = write_bytes(tmp_path, b"\xef\xbb\xbf" + VALID_LINE.encode() + b"\n")
    cases = load_cases(path, "c.jsonl", require_expected=False)
    assert [c.id for c in cases] == ["q-001"]


def test_u2028_in_string_is_not_a_line_break(tmp_path: Path) -> None:
    # A raw U+2028 inside a JSON string stays in the string. str.splitlines would split here.
    text = f'{{"id": "q-001", "vars": {{"t": "a{LS}b"}}}}\n'
    path = write_bytes(tmp_path, text.encode())
    cases = load_cases(path, "c.jsonl", require_expected=False)
    assert len(cases) == 1
    assert cases[0].vars == {"t": f"a{LS}b"}


def test_blank_lines_are_skipped(tmp_path: Path) -> None:
    text = "\n  \t \n" + VALID_LINE + "\n\n"
    path = write_bytes(tmp_path, text.encode())
    assert len(load_cases(path, "c.jsonl", require_expected=False)) == 1


def test_line_numbers_count_blank_lines(tmp_path: Path) -> None:
    text = "\n\n" + VALID_LINE + "\n   \nnot json\n"
    line = one_line(tmp_path, text)
    assert line.startswith("error: cases/c.jsonl: line 5: not valid JSON: ")


# --- cases: errors ---


def test_invalid_json(tmp_path: Path) -> None:
    line = one_line(tmp_path, '{"id": "q-001", "vars": }\n')
    assert line == (
        "error: cases/c.jsonl: line 1: not valid JSON: Expecting value (column 25). "
        "Write one JSON object on each line."
    )


def test_duplicate_key(tmp_path: Path) -> None:
    line = one_line(tmp_path, '{"id": "q-001", "vars": {}, "id": "q-002"}\n')
    assert line == 'error: cases/c.jsonl: line 1: duplicate key "id". Use each key once.'


def test_duplicate_key_in_nested_object(tmp_path: Path) -> None:
    line = one_line(tmp_path, '{"id": "q-001", "vars": {"a": 1, "a": 2}}\n')
    assert line == 'error: cases/c.jsonl: line 1: duplicate key "a". Use each key once.'


def test_duplicate_key_with_newline_stays_on_one_line(tmp_path: Path) -> None:
    text = '{"id": "q-001", "vars": {"a\\nb": 1, "a\\nb": 2}}\n'
    line = one_line(tmp_path, text)
    assert line == 'error: cases/c.jsonl: line 1: duplicate key "a\\nb". Use each key once.'
    assert "\n" not in line


@pytest.mark.parametrize("name", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_constants(tmp_path: Path, name: str) -> None:
    line = one_line(tmp_path, f'{{"id": "q-001", "vars": {{"x": {name}}}}}\n')
    assert (
        line == f'error: cases/c.jsonl: line 1: "{name}" is not valid JSON. Write a finite number.'
    )


def test_finite_float_is_accepted(tmp_path: Path) -> None:
    path = write_bytes(tmp_path, b'{"id": "a", "vars": {"k": 1.5}}\n')
    (case,) = load_cases(path, "c.jsonl", require_expected=False)
    assert case.vars == {"k": 1.5}


def test_huge_float_is_not_finite(tmp_path: Path) -> None:
    line = one_line(tmp_path, '{"id":"a","vars":{"k":1e999}}\n')
    assert line == 'error: cases/c.jsonl: line 1: "1e999" is not valid JSON. Write a finite number.'


@pytest.mark.parametrize(
    "text",
    [
        '{"id": "a", "vars": {"k": "\\ud800"}}',
        '{"id": "a", "vars": {}, "expected": "x\\udfffy"}',
        '{"id": "a", "vars": {"\\ud800": 1}}',
        '{"id": "a", "vars": {"k": ["ok", {"z": "\\udc00"}]}}',
    ],
)
def test_lone_surrogate(tmp_path: Path, text: str) -> None:
    line = one_line(tmp_path, text + "\n")
    assert line == (
        "error: cases/c.jsonl: line 1: the line has a lone surrogate "
        "(an escape such as \\ud800). Write valid Unicode text."
    )


def test_a_surrogate_pair_and_the_characters_next_to_the_range_are_accepted(tmp_path: Path) -> None:
    path = write_bytes(tmp_path, b'{"id": "a", "vars": {"k": "\\ud83d\\ude00 \\ud7ff \\ue000"}}\n')
    (case,) = load_cases(path, "c.jsonl", require_expected=False)
    assert case.vars == {"k": "\U0001f600 \ud7ff \ue000"}


@pytest.mark.parametrize("blank", ["\u00a0", "\x0c"])
def test_non_json_whitespace_line_is_a_json_error(tmp_path: Path, blank: str) -> None:
    line = one_line(tmp_path, VALID_LINE + "\n" + blank + "\n")
    assert line.startswith("error: cases/c.jsonl: line 2: not valid JSON: ")


@pytest.mark.parametrize("text", ["[1, 2]", '"text"', "5", "null", "true"])
def test_not_an_object(tmp_path: Path, text: str) -> None:
    line = one_line(tmp_path, text + "\n")
    assert line == "error: cases/c.jsonl: line 1: a case must be a JSON object."


TOO_DEEP = (
    "error: cases/c.jsonl: line 1: the line is nested too deeply. Use at most 64 nested levels."
)


def nested_case(levels: int, opening: str, closing: str) -> str:
    """Return a case line with ``levels`` nested levels. The case and ``vars`` are two of them."""
    inner = opening * (levels - 2) + "1" + closing * (levels - 2)
    return '{"id": "q-001", "vars": {"n": ' + inner + '}, "expected": "x"}\n'


@pytest.mark.parametrize(("opening", "closing"), [("[", "]"), ('{"k":', "}")])
def test_64_nested_levels_are_accepted(tmp_path: Path, opening: str, closing: str) -> None:
    case = load_one_case(tmp_path, nested_case(64, opening, closing))
    assert case.id == "q-001"


# 500 to 3000 levels pass the parser of Python 3.12 and 3.13. A later walk of the value
# raised RecursionError for them.
@pytest.mark.parametrize("levels", [65, 500, 900, 3000, 100000])
@pytest.mark.parametrize(("opening", "closing"), [("[", "]"), ('{"k":', "}")])
def test_more_nested_levels_give_one_issue(
    tmp_path: Path, opening: str, closing: str, levels: int
) -> None:
    assert one_line(tmp_path, nested_case(levels, opening, closing)) == TOO_DEEP


@pytest.mark.parametrize(
    "text",
    ["[" * 65, "[" * 100000, '{"k":' * 100000],
    ids=["65-arrays", "100000-arrays", "100000-objects"],
)
def test_deep_line_with_no_end_is_too_deep(tmp_path: Path, text: str) -> None:
    assert one_line(tmp_path, text + "\n") == TOO_DEEP


def test_64_nested_levels_after_closed_levels_are_accepted(tmp_path: Path) -> None:
    """The 70 closed objects are not a part of the 64 levels: the case, ``vars``, and 62 lists."""
    closed = "[" + ", ".join(["{}"] * 70) + "]"
    line = nested_case(64, "[", "]").replace('"n": ', f'"m": {closed}, "n": ')
    assert load_one_case(tmp_path, line).id == "q-001"


def test_a_closed_level_counts_one_time(tmp_path: Path) -> None:
    """The two closed lists do not make place for a level: 65 are too many."""
    line = nested_case(65, "[", "]").replace('"n": ', '"m": [[]], "n": ')
    assert one_line(tmp_path, line) == TOO_DEEP


@pytest.mark.parametrize(
    "value",
    [
        pytest.param('"' + "[" * 200 + '"', id="brackets-in-a-string"),
        pytest.param('"\\"' + "{" * 200 + '"', id="brackets-after-an-escaped-quote"),
        pytest.param('"\\\\", "m": "' + "[" * 200 + '"', id="string-that-ends-with-a-backslash"),
        pytest.param("[" + ", ".join(["[]"] * 200) + "]", id="many-brackets-side-by-side"),
    ],
)
def test_brackets_that_are_not_nested_are_accepted(tmp_path: Path, value: str) -> None:
    line = '{"id": "q-001", "vars": {"n": ' + value + '}, "expected": "x"}\n'
    assert load_one_case(tmp_path, line).id == "q-001"


def test_many_brackets_in_a_string_with_no_end_is_a_json_error(tmp_path: Path) -> None:
    line = one_line(tmp_path, '{"id": "' + "[" * 200 + "\n")
    assert line.startswith("error: cases/c.jsonl: line 1: not valid JSON: ")


@pytest.mark.parametrize("sign", ["", "-"])
def test_integer_over_4300_digits_is_one_issue(tmp_path: Path, sign: str) -> None:
    number = sign + "9" * 4301
    line = one_line(tmp_path, '{"id": "q-001", "vars": {"n": ' + number + "}}\n")
    assert line == (
        "error: cases/c.jsonl: line 1: the line has a number that is too large."
        " Write a smaller number."
    )


def test_recursion_error_of_the_parser_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def too_deep(*_args: object, **_kwargs: object) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(json, "loads", too_deep)
    line = one_line(tmp_path, VALID_LINE + "\n")
    assert line == (
        "error: cases/c.jsonl: line 1: the line is nested too deeply. Use fewer nested levels."
    )


def test_unknown_key(tmp_path: Path) -> None:
    line = one_line(tmp_path, '{"id": "q-001", "vars": {}, "extra": 1}\n')
    assert line == "error: cases/c.jsonl: line 1: extra: Extra inputs are not permitted"


def test_unknown_key_near_a_valid_key_has_a_hint(tmp_path: Path) -> None:
    line = one_line(tmp_path, '{"id": "q-001", "vars": {}, "expect": "4"}\n')
    assert line == (
        "error: cases/c.jsonl: line 1: expect: "
        "Extra inputs are not permitted; did you mean `expected`?"
    )


BAD_ID_LINE = (
    'error: cases/c.jsonl: line 1: id: Use only a to z, 0 to 9, "_", and "-" '
    "(no capital letters), 80 characters at most. Start with a letter or a digit."
)


@pytest.mark.parametrize("bad_id", ["Q-001", "-q", "_q", "", "q 1", "a" * 81])
def test_bad_id(tmp_path: Path, bad_id: str) -> None:
    line = one_line(tmp_path, f'{{"id": "{bad_id}", "vars": {{}}}}\n')
    assert line == BAD_ID_LINE


def test_id_with_dot(tmp_path: Path) -> None:
    line = one_line(tmp_path, '{"id": "q.001", "vars": {}}\n')
    assert line == BAD_ID_LINE


def test_id_not_a_string(tmp_path: Path) -> None:
    line = one_line(tmp_path, '{"id": 1, "vars": {}}\n')
    assert line == "error: cases/c.jsonl: line 1: id: Input should be a valid string"


def test_missing_vars(tmp_path: Path) -> None:
    line = one_line(tmp_path, '{"id": "q-001"}\n')
    assert line == "error: cases/c.jsonl: line 1: vars: Field required"


def test_missing_id(tmp_path: Path) -> None:
    line = one_line(tmp_path, '{"vars": {}}\n')
    assert line == "error: cases/c.jsonl: line 1: id: Field required"


@pytest.mark.parametrize("value", ["[]", '"x"', "1", "null"])
def test_vars_not_an_object(tmp_path: Path, value: str) -> None:
    line = one_line(tmp_path, f'{{"id": "q-001", "vars": {value}}}\n')
    assert line.startswith("error: cases/c.jsonl: line 1: vars: Input should be a valid dictionary")


def test_expected_not_a_string(tmp_path: Path) -> None:
    line = one_line(tmp_path, '{"id": "q-001", "vars": {}, "expected": 5}\n')
    assert line == "error: cases/c.jsonl: line 1: expected: Input should be a valid string"


def test_duplicate_id(tmp_path: Path) -> None:
    text = (
        '{"id": "q-001", "vars": {}}\n{"id": "q-002", "vars": {}}\n\n{"id": "q-001", "vars": {}}\n'
    )
    line = one_line(tmp_path, text)
    assert line == (
        'error: cases/c.jsonl: line 4: id: duplicate id "q-001", first used in line 1. '
        "Use a unique id."
    )


def test_each_later_duplicate_names_the_first_line(tmp_path: Path) -> None:
    text = (
        '{"id": "q-001", "vars": {}}\n'
        '{"id": "q-002", "vars": {}}\n'
        '{"id": "q-001", "vars": {}}\n'
        '{"id": "q-001", "vars": {}}\n'
    )
    assert cases_lines(tmp_path, text) == [
        'error: cases/c.jsonl: line 3: id: duplicate id "q-001", first used in line 1. '
        "Use a unique id.",
        'error: cases/c.jsonl: line 4: id: duplicate id "q-001", first used in line 1. '
        "Use a unique id.",
    ]


def test_require_expected(tmp_path: Path) -> None:
    text = '{"id": "q-001", "vars": {}}\n' + VALID_LINE.replace("q-001", "q-002") + "\n"
    line = one_line(tmp_path, text, require_expected=True)
    assert line == (
        'error: cases/c.jsonl: line 1: expected: case "q-001" has no "expected". '
        "The exact grader needs it."
    )


def test_expected_is_optional_without_the_exact_grader(tmp_path: Path) -> None:
    path = write_bytes(tmp_path, b'{"id": "q-001", "vars": {}}\n')
    assert len(load_cases(path, "c.jsonl", require_expected=False)) == 1


def test_explicit_null_expected_counts_as_missing(tmp_path: Path) -> None:
    line = one_line(
        tmp_path, '{"id": "q-001", "vars": {}, "expected": null}\n', require_expected=True
    )
    assert line.startswith("error: cases/c.jsonl: line 1: expected: case ")


@pytest.mark.parametrize("text", ["", "\n", "\n  \n\t\n", "\r\n\r\n"])
def test_file_with_no_cases(tmp_path: Path, text: str) -> None:
    line = one_line(tmp_path, text)
    assert line == "error: cases/c.jsonl: the file has no cases. Add at least one case."


def test_all_issues_of_the_file_are_collected(tmp_path: Path) -> None:
    text = 'nope\n{"id": "q-001", "vars": {}}\n{"id": "q-001", "vars": {}}\n[]\n'
    assert cases_lines(tmp_path, text) == [
        "error: cases/c.jsonl: line 1: not valid JSON: Expecting value (column 1). "
        "Write one JSON object on each line.",
        'error: cases/c.jsonl: line 3: id: duplicate id "q-001", first used in line 2. '
        "Use a unique id.",
        "error: cases/c.jsonl: line 4: a case must be a JSON object.",
    ]


def test_two_issues_on_one_line(tmp_path: Path) -> None:
    lines = cases_lines(tmp_path, '{"id": "Q", "vars": 1}\n')
    assert len(lines) == 2
    assert lines[0].startswith("error: cases/c.jsonl: line 1: id: ")
    assert lines[1].startswith("error: cases/c.jsonl: line 1: vars: ")


def test_missing_cases_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc_info:
        load_cases(tmp_path / "none.jsonl", "cases/none.jsonl", require_expected=False)
    assert exc_info.value.lines() == [
        "error: cases/none.jsonl: the file does not exist. Check the path in the config file."
    ]


def test_cases_file_not_utf8(tmp_path: Path) -> None:
    path = write_bytes(tmp_path, b"\xff\xfe\x00")
    with pytest.raises(ConfigError) as exc_info:
        load_cases(path, "c.jsonl", require_expected=False)
    assert exc_info.value.lines() == [
        "error: c.jsonl: the file is not valid UTF-8. Save the file as UTF-8."
    ]


# --- prompt ---

PROMPT = textwrap.dedent(
    """\
    messages:
      - role: system
        content: "You are a support agent. Answer in one sentence."
      - role: user
        content: |
          Question: {{ question }}
    """
)


def prompt_lines(root: Path, text: str) -> list[str]:
    path = root / "p.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        load_prompt(path, "prompts/p.yaml")
    assert exc_info.value.exit_code == 2
    return exc_info.value.lines()


def test_valid_prompt(tmp_path: Path) -> None:
    path = tmp_path / "p.yaml"
    path.write_text(PROMPT, encoding="utf-8")
    prompt = load_prompt(path, "prompts/p.yaml")
    assert [m.role for m in prompt.messages] == ["system", "user"]
    assert prompt.messages[0].content == "You are a support agent. Answer in one sentence."
    assert prompt.messages[1].content == "Question: {{ question }}\n"


def test_prompt_missing_messages(tmp_path: Path) -> None:
    assert prompt_lines(tmp_path, "other: 1\n") == [
        "error: prompts/p.yaml: messages: Field required",
        "error: prompts/p.yaml: other: Extra inputs are not permitted",
    ]


def test_prompt_empty_list(tmp_path: Path) -> None:
    assert prompt_lines(tmp_path, "messages: []\n") == [
        "error: prompts/p.yaml: messages: List should have at least 1 item after validation, not 0"
    ]


def test_prompt_bad_role(tmp_path: Path) -> None:
    text = "messages:\n  - role: tool\n    content: hi\n"
    assert prompt_lines(tmp_path, text) == [
        "error: prompts/p.yaml: messages[0].role: Input should be 'system', 'user' or 'assistant'"
    ]


def test_prompt_content_bool_is_an_error(tmp_path: Path) -> None:
    text = "messages:\n  - role: user\n    content: true\n"
    assert prompt_lines(tmp_path, text) == [
        "error: prompts/p.yaml: messages[0].content: Input should be a valid string"
    ]


def test_prompt_unknown_key(tmp_path: Path) -> None:
    text = "messages:\n  - role: user\n    content: hi\n    name: x\n"
    assert prompt_lines(tmp_path, text) == [
        "error: prompts/p.yaml: messages[0].name: Extra inputs are not permitted"
    ]


def test_prompt_unknown_key_near_a_valid_key_has_a_hint(tmp_path: Path) -> None:
    text = "messages:\n  - role: user\n    content: hi\n    contents: x\n"
    assert prompt_lines(tmp_path, text) == [
        "error: prompts/p.yaml: messages[0].contents: "
        "Extra inputs are not permitted; did you mean `content`?"
    ]


@pytest.mark.parametrize("text", ["- a\n- b\n", "just text\n", "5\n"])
def test_prompt_top_level_not_a_mapping(tmp_path: Path, text: str) -> None:
    lines = prompt_lines(tmp_path, text)
    assert len(lines) == 1
    assert lines[0].startswith("error: prompts/p.yaml: Input should be a valid dictionary")


def test_prompt_invalid_yaml(tmp_path: Path) -> None:
    lines = prompt_lines(tmp_path, "messages: [\n")
    assert len(lines) == 1
    assert lines[0].startswith("error: prompts/p.yaml: the file is not valid YAML: ")


# --- load_project ---

CONFIG = textwrap.dedent(
    """\
    version: 1
    providers:
      demo:
        type: fake
        rules:
          - {match: "2+2", reply: "4"}
        default_reply: "unknown"
      openai:
        type: openai-compatible
        base_url: https://api.openai.com/v1
        api_key_env: OPENAI_API_KEY
        prices:
          gpt-6-luna:
            input_per_mtok: 0.10
            output_per_mtok: 0.50
    live:
      max_cost_usd: 1.00
      max_calls: 1000
      timeout_s: 60
    suites:
      - name: support-qa
        provider: openai
        model: gpt-6-luna
        params:
          temperature: 0
          max_tokens: 300
        prompt: prompts/support-qa.yaml
        cases: cases/support-qa.jsonl
        graders:
          - id: exact-answer
            type: exact
            options: {casefold: true}
            gate: {min: 0.70, max_drop: 0.05}
    """
)

SECOND_SUITE = textwrap.indent(
    textwrap.dedent(
        """\
        - name: second
          provider: demo
          model: fake-1
          prompt: prompts/second.yaml
          cases: cases/second.jsonl
          graders:
            - id: exact-answer
              type: exact
        """
    ),
    "  ",
)

QA_CASE = (
    '{"id": "q-001", "vars": {"question": "How do I reset my password?"}, '
    '"expected": "Use the reset link on the login page."}\n'
)


def write(root: Path, relative: str, text: str) -> None:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def write_qa_project(root: Path, config: str = CONFIG) -> Path:
    write(root, "evalpin.yaml", config)
    write(
        root,
        "prompts/support-qa.yaml",
        "messages:\n"
        "  - role: system\n"
        '    content: "You are a support agent. Answer in one sentence."\n'
        "  - role: user\n"
        "    content: |\n"
        "      Question: {{ question }}\n",
    )
    write(root, "cases/support-qa.jsonl", QA_CASE)
    return root / "evalpin.yaml"


def test_load_project_example(tmp_path: Path) -> None:
    config_path = write_qa_project(tmp_path)
    project = load_project(config_path)
    assert project.loaded.file == config_path
    assert len(project.suites) == 1
    files = project.suites[0]
    assert files.suite.name == "support-qa"
    assert files.prompt_display == "prompts/support-qa.yaml"
    assert [m.role for m in files.prompt.messages] == ["system", "user"]
    assert files.prompt.messages[1].content == "Question: {{ question }}\n"
    assert len(files.cases) == 1
    assert files.cases[0].id == "q-001"
    assert files.cases[0].vars == {"question": "How do I reset my password?"}
    assert files.cases[0].expected == "Use the reset link on the login page."


def test_load_project_keeps_suite_order(tmp_path: Path) -> None:
    config_path = write_qa_project(tmp_path, CONFIG + SECOND_SUITE)
    write(tmp_path, "prompts/second.yaml", "messages:\n  - role: user\n    content: hi\n")
    write(tmp_path, "cases/second.jsonl", '{"id": "s-1", "vars": {}, "expected": "x"}\n')
    project = load_project(config_path)
    assert [s.suite.name for s in project.suites] == ["support-qa", "second"]
    assert project.suites[1].cases[0].id == "s-1"


def test_load_project_reports_issues_of_two_suites_together(tmp_path: Path) -> None:
    config_path = write_qa_project(tmp_path, CONFIG + SECOND_SUITE)
    write(tmp_path, "prompts/support-qa.yaml", "messages: []\n")
    write(tmp_path, "prompts/second.yaml", "messages:\n  - role: user\n    content: hi\n")
    write(tmp_path, "cases/second.jsonl", "oops\n")
    with pytest.raises(ConfigError) as exc_info:
        load_project(config_path)
    assert exc_info.value.exit_code == 2
    assert exc_info.value.lines() == [
        "error: prompts/support-qa.yaml: messages: "
        "List should have at least 1 item after validation, not 0",
        "error: cases/second.jsonl: line 1: not valid JSON: Expecting value (column 1). "
        "Write one JSON object on each line.",
    ]


def test_load_project_reports_prompt_and_cases_issues_of_one_suite(tmp_path: Path) -> None:
    config_path = write_qa_project(tmp_path)
    write(tmp_path, "prompts/support-qa.yaml", "other: 1\n")
    write(tmp_path, "cases/support-qa.jsonl", "")
    with pytest.raises(ConfigError) as exc_info:
        load_project(config_path)
    assert exc_info.value.lines() == [
        "error: prompts/support-qa.yaml: messages: Field required",
        "error: prompts/support-qa.yaml: other: Extra inputs are not permitted",
        "error: cases/support-qa.jsonl: the file has no cases. Add at least one case.",
    ]


def test_load_project_requires_expected_with_the_exact_grader(tmp_path: Path) -> None:
    config_path = write_qa_project(tmp_path)
    write(tmp_path, "cases/support-qa.jsonl", '{"id": "q-001", "vars": {}}\n')
    with pytest.raises(ConfigError) as exc_info:
        load_project(config_path)
    assert exc_info.value.lines() == [
        'error: cases/support-qa.jsonl: line 1: expected: case "q-001" has no "expected". '
        "The exact grader needs it."
    ]


def test_load_project_config_error_is_raised_as_before(tmp_path: Path) -> None:
    config_path = tmp_path / "evalpin.yaml"
    config_path.write_text("version: 2\n", encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        load_project(config_path)
    assert exc_info.value.issues[0].path == "version"
