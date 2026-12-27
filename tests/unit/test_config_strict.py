"""Tests for the strict YAML loader and the config rules (#21).

Expected values come from the binding spec (eg034-spec.md), not from the code.
Every expected line is written by hand. Line and column numbers are counted by hand
from the YAML text of each test.
"""

from __future__ import annotations

import ast
import json
import re
import socket
import textwrap
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from evalpin import keys, urls
from evalpin.config import (
    ExactGraderConfig,
    Gate,
    load_cases,
    load_project,
    load_prompt,
)
from evalpin.errors import ConfigError, KeyMaterialError
from evalpin.scoring import GateUnits, gate_units

CONTROL = re.compile("[\x00-\x1f\x7f\x85\u2028\u2029]")


class NetworkBlockedError(RuntimeError):
    """Raised when a test tries to use the network."""


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise NetworkBlockedError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


# Line numbers of BASE: 1 version, 2 providers, 3 demo, 4 type, 5 suites, 6 name,
# 7 provider, 8 model, 9 prompt, 10 cases, 11 graders, 12 id, 13 type.
BASE = textwrap.dedent(
    """\
    version: 1
    providers:
      demo:
        type: fake
    suites:
      - name: smoke
        provider: demo
        model: m1
        prompt: prompts/p.yaml
        cases: cases/c.jsonl
        graders:
          - id: g1
            type: exact
    """
)
MODEL_LINE = "    model: m1\n"
PROMPT_LINE = "    prompt: prompts/p.yaml\n"
CASES_LINE = "    cases: cases/c.jsonl\n"
TYPE_EXACT_LINE = "        type: exact\n"
# The value of "model" starts at line 8, column 12 ("    model: " has 11 characters).
MODEL_POS = "line 8, column 12"

# Line numbers of OPENAI: 1 version, 2 providers, 3 oa, 4 type, 5 base_url, 6 api_key_env,
# 7 suites, 8 name, 9 provider, 10 model, 11 prompt, 12 cases, 13 graders, 14 id, 15 type.
OPENAI = textwrap.dedent(
    """\
    version: 1
    providers:
      oa:
        type: openai-compatible
        base_url: URL_HERE
        api_key_env: OPENAI_API_KEY
    suites:
      - name: smoke
        provider: oa
        model: m1
        prompt: prompts/p.yaml
        cases: cases/c.jsonl
        graders:
          - id: g1
            type: exact
    """
)

VALID_PROMPT = "messages:\n  - role: user\n    content: hello\n"
VALID_CASE = '{"id": "q-001", "vars": {}, "expected": "x"}\n'

DEVICE_NAMES = [
    "con",
    "prn",
    "aux",
    "nul",
    *[f"com{n}" for n in range(1, 10)],
    *[f"lpt{n}" for n in range(1, 10)],
]
DEVICE_PROBLEM = "is a reserved device name on Windows. Use another name."


def write_project(tmp_path: Path, text: str) -> Path:
    """Write evalpin.yaml, a valid prompt file, and a valid cases file. Return the config path."""
    root = tmp_path / "proj"
    (root / "prompts").mkdir(parents=True)
    (root / "cases").mkdir()
    (root / "prompts" / "p.yaml").write_text(VALID_PROMPT, encoding="utf-8")
    (root / "cases" / "c.jsonl").write_text(VALID_CASE, encoding="utf-8")
    config_path = root / "evalpin.yaml"
    config_path.write_text(text, encoding="utf-8")
    return config_path


def checked_lines(error: ConfigError) -> list[str]:
    """Return the rendered lines. Check the exit code and that each issue is one line."""
    assert error.exit_code == 2
    lines = error.lines()
    assert lines == [issue.render() for issue in error.issues]
    for line in lines:
        assert CONTROL.search(line) is None, repr(line)
    return lines


def config_lines(config_path: Path) -> list[str]:
    with pytest.raises(ConfigError) as exc_info:
        load_project(config_path)
    return checked_lines(exc_info.value)


def project_lines(config_path: Path) -> list[str]:
    with pytest.raises(ConfigError) as exc_info:
        load_project(config_path)
    return checked_lines(exc_info.value)


def strict_lines(tmp_path: Path, text: str) -> tuple[Path, list[str]]:
    config_path = write_project(tmp_path, text)
    return config_path, config_lines(config_path)


def with_model(value: str) -> str:
    assert MODEL_LINE in BASE
    return BASE.replace(MODEL_LINE, f"    model: {value}\n")


def with_live(body: str) -> str:
    """Append a live section. "live:" is line 14 and the first key is line 15."""
    return BASE + "live:\n" + body


def with_params(body: str) -> str:
    return BASE.replace(MODEL_LINE, MODEL_LINE + "    params:\n" + body)


def with_gate(body: str) -> str:
    return BASE.replace(TYPE_EXACT_LINE, TYPE_EXACT_LINE + f"        gate: {body}\n")


def with_url(url: str) -> str:
    """Put a URL into the OpenAI config. json.dumps gives a double-quoted YAML scalar."""
    return OPENAI.replace("URL_HERE", json.dumps(url))


# ---------------------------------------------------------------------------
# A1 duplicate keys
# ---------------------------------------------------------------------------

DUPLICATES = [
    pytest.param("version: 1\n", "version: 1\nversion: 1\n", 2, 1, "version", id="top-level"),
    pytest.param("    type: fake\n", "    type: fake\n    type: fake\n", 5, 5, "type", id="nested"),
    pytest.param(MODEL_LINE, MODEL_LINE + "    model: m2\n", 9, 5, "model", id="in-suite"),
    pytest.param(MODEL_LINE, MODEL_LINE + '    "model": m2\n', 9, 5, "model", id="quoted-second"),
    pytest.param(
        TYPE_EXACT_LINE,
        TYPE_EXACT_LINE + "        id: g2\n",
        14,
        9,
        "id",
        id="in-list-item",
    ),
]


@pytest.mark.parametrize(("old", "new", "line", "column", "key"), DUPLICATES)
def test_a1_duplicate_key(
    tmp_path: Path, old: str, new: str, line: int, column: int, key: str
) -> None:
    config_path, lines = strict_lines(tmp_path, BASE.replace(old, new, 1))
    assert lines == [
        f'error: {config_path.as_posix()}: line {line}, column {column}: duplicate key "{key}". '
        "Remove one of the two keys."
    ]


def test_a1_strict_problem_has_no_not_valid_yaml_prefix(tmp_path: Path) -> None:
    _, lines = strict_lines(tmp_path, BASE.replace(MODEL_LINE, MODEL_LINE + MODEL_LINE))
    assert "not valid YAML" not in lines[0]


def test_other_yaml_error_keeps_the_old_text(tmp_path: Path) -> None:
    config_path, lines = strict_lines(tmp_path, "version: [\n")
    assert len(lines) == 1
    assert lines[0].startswith(f"error: {config_path.as_posix()}: the file is not valid YAML: ")
    assert lines[0].endswith(". Correct the YAML syntax.")


def nested_param(levels: int, style: str) -> str:
    """Return a config with this number of nested levels. The suite and ``params`` are 4 of them."""
    more = levels - 4
    if style == "flow":
        return with_params("      x: " + "[" * more + "]" * more + "\n")
    lines = [" " * (6 + n) + "x:\n" for n in range(more)]
    return with_params("".join(lines) + " " * (6 + more) + "x: 1\n")


@pytest.mark.parametrize("style", ["flow", "block"])
def test_64_nested_levels_are_accepted(tmp_path: Path, style: str) -> None:
    config_path = write_project(tmp_path, nested_param(64, style))
    assert len(load_project(config_path).suites) == 1


@pytest.mark.parametrize("levels", [65, 400, 1000])
@pytest.mark.parametrize(
    ("style", "where"), [("flow", "line 10, column 70"), ("block", "line 71, column 68")]
)
def test_more_nested_levels_are_an_error(
    tmp_path: Path, style: str, where: str, levels: int
) -> None:
    """The message shows the place where level 65 starts."""
    config_path, lines = strict_lines(tmp_path, nested_param(levels, style))
    assert lines == [
        f"error: {config_path.as_posix()}: {where}: the file is nested too deeply. "
        "Use at most 64 nested levels."
    ]


def test_deep_yaml_with_no_end_is_too_deep(tmp_path: Path) -> None:
    _, lines = strict_lines(tmp_path, "version: " + "[" * 3000 + "\n")
    assert len(lines) == 1
    assert lines[0].endswith("nested too deeply. Use at most 64 nested levels.")


def test_levels_that_are_not_nested_have_no_limit(tmp_path: Path) -> None:
    config_path = write_project(tmp_path, with_params("      x: [" + "[], " * 200 + "[]]\n"))
    assert len(load_project(config_path).suites) == 1


def test_a_prompt_file_has_the_same_limit(tmp_path: Path) -> None:
    path = tmp_path / "p.yaml"
    path.write_text("messages: " + "[" * 64 + "]" * 64, encoding="utf-8")
    with pytest.raises(ConfigError, match=r"p\.yaml: line 1, column 74: the file is nested too"):
        load_prompt(path, "p.yaml")


# ---------------------------------------------------------------------------
# A2 anchors and aliases
# ---------------------------------------------------------------------------

ANCHORS = [
    pytest.param(MODEL_LINE, "    model: &a m1\n", 8, 12, "a", id="anchor-on-scalar"),
    pytest.param(MODEL_LINE, "    model: &ref m1\n", 8, 12, "ref", id="anchor-real-name"),
    pytest.param(MODEL_LINE, "    model: *a\n", 8, 12, "a", id="alias"),
    pytest.param("  demo:\n", "  demo: &d\n", 3, 9, "d", id="anchor-on-mapping"),
    pytest.param("    graders:\n", "    graders: &g\n", 11, 14, "g", id="anchor-on-sequence"),
]


@pytest.mark.parametrize(("old", "new", "line", "column", "name"), ANCHORS)
def test_a2_anchor_or_alias(
    tmp_path: Path, old: str, new: str, line: int, column: int, name: str
) -> None:
    config_path, lines = strict_lines(tmp_path, BASE.replace(old, new, 1))
    assert lines == [
        f"error: {config_path.as_posix()}: line {line}, column {column}: "
        f'an anchor or alias ("&{name}", "*{name}") is not allowed. Write the value in full.'
    ]


def test_a2_anchor_with_alias_reports_the_anchor_first(tmp_path: Path) -> None:
    text = BASE.replace("    type: fake\n", "    type: fake\n    default_reply: &r hi\n")
    text = text.replace(MODEL_LINE, "    model: *r\n")
    config_path, lines = strict_lines(tmp_path, text)
    assert lines == [
        f"error: {config_path.as_posix()}: line 5, column 20: "
        'an anchor or alias ("&r", "*r") is not allowed. Write the value in full.'
    ]


# ---------------------------------------------------------------------------
# A3 merge key
# ---------------------------------------------------------------------------

MERGE_PROBLEM = 'the merge key "<<" is not allowed. Write the keys in full.'


def test_a3_merge_key_in_suite(tmp_path: Path) -> None:
    text = BASE.replace(MODEL_LINE, MODEL_LINE + "    <<: {a: 1}\n")
    config_path, lines = strict_lines(tmp_path, text)
    assert lines == [f"error: {config_path.as_posix()}: line 9, column 5: {MERGE_PROBLEM}"]


def test_a3_merge_key_at_top_level(tmp_path: Path) -> None:
    config_path, lines = strict_lines(tmp_path, "<<: {}\n" + BASE)
    assert lines == [f"error: {config_path.as_posix()}: line 1, column 1: {MERGE_PROBLEM}"]


def test_a3_quoted_merge_key_is_not_a_merge_key(tmp_path: Path) -> None:
    text = BASE.replace(MODEL_LINE, MODEL_LINE + '    "<<": 1\n')
    _, lines = strict_lines(tmp_path, text)
    assert len(lines) == 1
    assert "merge key" not in lines[0]


# ---------------------------------------------------------------------------
# A4 explicit tags
# ---------------------------------------------------------------------------

TAGS = [
    pytest.param(MODEL_LINE, "    model: !!str m1\n", 8, 12, "!!str", id="str-on-scalar"),
    pytest.param(MODEL_LINE, "    model: !custom m1\n", 8, 12, "!custom", id="local-tag"),
    pytest.param("  demo:\n", "  demo: !!map\n", 3, 9, "!!map", id="map-on-mapping"),
]


@pytest.mark.parametrize(("old", "new", "line", "column", "tag"), TAGS)
def test_a4_explicit_tag(
    tmp_path: Path, old: str, new: str, line: int, column: int, tag: str
) -> None:
    config_path, lines = strict_lines(tmp_path, BASE.replace(old, new, 1))
    assert lines == [
        f'error: {config_path.as_posix()}: line {line}, column {column}: the tag "{tag}" is not allowed. '
        "Remove the tag."
    ]


def test_a4_python_tag_is_a_config_error_not_an_object(tmp_path: Path) -> None:
    text = with_model('!!python/object/apply:os.system ["true"]')
    config_path, lines = strict_lines(tmp_path, text)
    assert len(lines) == 1
    pattern = (
        re.escape(f"error: {config_path.as_posix()}: {MODEL_POS}: ")
        + r'the tag ".+" is not allowed\.'
    )
    assert re.match(pattern, lines[0])
    assert lines[0].endswith(" Remove the tag.")


def test_a4_the_plain_bang_tag_is_allowed(tmp_path: Path) -> None:
    config_path = write_project(tmp_path, with_model("! m1"))
    assert load_project(config_path).loaded.config.suites[0].model == "m1"


# ---------------------------------------------------------------------------
# A5 YAML 1.1 booleans
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("word", ["yes", "No", "ON", "off", "y", "N"])
def test_a5_unquoted_boolean_word_as_value(tmp_path: Path, word: str) -> None:
    config_path, lines = strict_lines(tmp_path, with_model(word))
    assert lines == [
        f'error: {config_path.as_posix()}: {MODEL_POS}: the unquoted word "{word}" is not allowed '
        "(YAML 1.1 reads it as a boolean). Write true or false, or quote the word."
    ]


@pytest.mark.parametrize("word", ["yes", "n"])
def test_a5_unquoted_boolean_word_as_key(tmp_path: Path, word: str) -> None:
    text = BASE.replace(MODEL_LINE, MODEL_LINE + f"    {word}: 1\n")
    config_path, lines = strict_lines(tmp_path, text)
    assert lines == [
        f'error: {config_path.as_posix()}: line 9, column 5: the unquoted word "{word}" is not allowed '
        "(YAML 1.1 reads it as a boolean). Write true or false, or quote the word."
    ]


def test_a5_unquoted_boolean_word_in_flow_mapping(tmp_path: Path) -> None:
    text = BASE.replace(MODEL_LINE, MODEL_LINE + "    params: {x: on}\n")
    config_path, lines = strict_lines(tmp_path, text)
    assert lines == [
        f'error: {config_path.as_posix()}: line 9, column 17: the unquoted word "on" is not allowed '
        "(YAML 1.1 reads it as a boolean). Write true or false, or quote the word."
    ]


@pytest.mark.parametrize("quote", ['"', "'"])
@pytest.mark.parametrize("word", ["yes", "no", "on", "off", "y", "n"])
def test_a5_quoted_words_are_text(tmp_path: Path, word: str, quote: str) -> None:
    config_path = write_project(tmp_path, with_model(f"{quote}{word}{quote}"))
    assert load_project(config_path).loaded.config.suites[0].model == word


def test_a5_true_and_false_stay_booleans(tmp_path: Path) -> None:
    options = "        options: {strip: False, casefold: TRUE, collapse_whitespace: true}\n"
    config_path = write_project(tmp_path, BASE.replace(TYPE_EXACT_LINE, TYPE_EXACT_LINE + options))
    grader = load_project(config_path).loaded.config.suites[0].graders[0]
    assert isinstance(grader, ExactGraderConfig)
    assert (grader.options.strip, grader.options.casefold) == (False, True)
    assert grader.options.collapse_whitespace is True


# ---------------------------------------------------------------------------
# A6 numbers that YAML 1.1 reads in a surprising way
# ---------------------------------------------------------------------------

NUMBER_FORMS = ["010", "0x1f", "0o7", "0b1", "1_000", "1:30", "1_0.5", ".inf", "-.Inf", ".NaN"]


@pytest.mark.parametrize("form", NUMBER_FORMS)
def test_a6_number_is_not_allowed(tmp_path: Path, form: str) -> None:
    config_path, lines = strict_lines(tmp_path, with_model(form))
    assert lines == [
        f'error: {config_path.as_posix()}: {MODEL_POS}: the number "{form}" is not allowed. '
        "Write a plain decimal number such as 10 or 0.5, or quote the text."
    ]


def test_a6_max_cost_usd_with_leading_zero(tmp_path: Path) -> None:
    # "live:" is line 14, "  max_cost_usd: " has 16 characters, so the value is at column 17.
    config_path, lines = strict_lines(tmp_path, with_live("  max_cost_usd: 010\n"))
    assert lines == [
        f'error: {config_path.as_posix()}: line 15, column 17: the number "010" is not allowed. '
        "Write a plain decimal number such as 10 or 0.5, or quote the text."
    ]


def test_a6_plain_numbers_are_allowed(tmp_path: Path) -> None:
    text = with_live("  max_calls: 10\n  timeout_s: 0.5\n  max_cost_usd: 1.5\n")
    text = text.replace(
        MODEL_LINE,
        MODEL_LINE + "    params: {temperature: -0.5, seed: 0, top_p: +1, max_tokens: 7}\n",
    )
    config = load_project(write_project(tmp_path, text)).loaded.config
    assert (config.live.max_calls, config.live.timeout_s) == (10, 0.5)
    assert config.suites[0].params == {"temperature": -0.5, "seed": 0, "top_p": 1, "max_tokens": 7}


# ---------------------------------------------------------------------------
# A7 numbers that YAML 1.1 reads as text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("form", "decimal"),
    [
        ("1e-3", "0.001"),
        ("2E5", "200000"),
        ("-4e+2", "-400"),
        ("1e3", "1000"),
        ("1.0e3", "1000"),
        ("1.e3", "1000"),
        ("-.5", "-0.5"),
        ("+.5", "0.5"),
    ],
)
def test_a7_number_read_as_text(tmp_path: Path, form: str, decimal: str) -> None:
    config_path, lines = strict_lines(tmp_path, with_model(form))
    assert lines == [
        f'error: {config_path.as_posix()}: {MODEL_POS}: the number "{form}" is read as text by YAML 1.1. '
        f"Write {decimal}, or quote the text."
    ]


def test_a7_quoted_number_text_is_allowed(tmp_path: Path) -> None:
    config = load_project(write_project(tmp_path, with_model('"1e3"'))).loaded.config
    assert config.suites[0].model == "1e3"


# ---------------------------------------------------------------------------
# A8 dates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("form", ["2024-01-01", "2023-13-45", "2024-01-01 10:00:00"])
def test_a8_unquoted_date(tmp_path: Path, form: str) -> None:
    config_path, lines = strict_lines(tmp_path, with_model(form))
    assert lines == [
        f'error: {config_path.as_posix()}: {MODEL_POS}: the unquoted date "{form}" is not allowed '
        "(YAML 1.1 reads it as a date). Quote the text."
    ]


def test_a8_quoted_date_is_text(tmp_path: Path) -> None:
    config_path = write_project(tmp_path, with_model('"2024-01-01"'))
    assert load_project(config_path).loaded.config.suites[0].model == "2024-01-01"


# ---------------------------------------------------------------------------
# A9 huge integers
# ---------------------------------------------------------------------------

HUGE = "1" + "0" * 4999


def test_a9_huge_int_under_version(tmp_path: Path) -> None:
    config_path, lines = strict_lines(tmp_path, BASE.replace("version: 1\n", f"version: {HUGE}\n"))
    assert lines == [
        f"error: {config_path.as_posix()}: line 1, column 10: the number is too large."
    ]


def test_a9_huge_int_under_max_calls(tmp_path: Path) -> None:
    # "  max_calls: " has 13 characters, so the value is at column 14 of line 15.
    config_path, lines = strict_lines(tmp_path, with_live(f"  max_calls: {HUGE}\n"))
    assert lines == [
        f"error: {config_path.as_posix()}: line 15, column 14: the number is too large."
    ]


# ---------------------------------------------------------------------------
# A10 keys that are not text
# ---------------------------------------------------------------------------

NOT_TEXT_PROBLEM = "is not text. Quote the key."


@pytest.mark.parametrize("key", ["1", "1.5", "true", "null", "~"])
def test_a10_key_in_providers(tmp_path: Path, key: str) -> None:
    config_path, lines = strict_lines(tmp_path, BASE.replace("  demo:\n", f"  {key}:\n"))
    assert lines == [
        f'error: {config_path.as_posix()}: line 3, column 3: the key "{key}" {NOT_TEXT_PROBLEM}'
    ]


def test_a10_top_level_integer_key(tmp_path: Path) -> None:
    config_path, lines = strict_lines(tmp_path, "1: 2\n" + BASE)
    assert lines == [
        f'error: {config_path.as_posix()}: line 1, column 1: the key "1" {NOT_TEXT_PROBLEM}'
    ]


@pytest.mark.parametrize("key", ["[a, b]", "{a: 1}"])
def test_a10_collection_as_key(tmp_path: Path, key: str) -> None:
    config_path, lines = strict_lines(tmp_path, f"? {key}\n: 1\n" + BASE)
    assert len(lines) == 1
    pattern = re.escape(f"error: {config_path.as_posix()}: line 1, column 3: the key ") + r".* "
    assert re.fullmatch(pattern + re.escape(NOT_TEXT_PROBLEM), lines[0])


# ---------------------------------------------------------------------------
# Prompt files use the same strict loader
# ---------------------------------------------------------------------------

PROMPT_CASES = [
    pytest.param(
        "messages:\n  - role: user\n    content: a\n    content: b\n",
        'line 4, column 5: duplicate key "content". Remove one of the two keys.',
        id="duplicate-key",
    ),
    pytest.param(
        "messages:\n  - role: user\n    content: &a hi\n",
        'line 3, column 14: an anchor or alias ("&a", "*a") is not allowed. '
        "Write the value in full.",
        id="anchor",
    ),
    pytest.param(
        "messages:\n  - role: user\n    content: yes\n",
        'line 3, column 14: the unquoted word "yes" is not allowed '
        "(YAML 1.1 reads it as a boolean). Write true or false, or quote the word.",
        id="boolean-word",
    ),
]


@pytest.mark.parametrize(("prompt_text", "problem"), PROMPT_CASES)
def test_prompt_file_uses_the_strict_loader(tmp_path: Path, prompt_text: str, problem: str) -> None:
    config_path = write_project(tmp_path, BASE)
    (config_path.parent / "prompts" / "p.yaml").write_text(prompt_text, encoding="utf-8")
    assert project_lines(config_path) == [f"error: prompts/p.yaml: {problem}"]


# ---------------------------------------------------------------------------
# R5 value tag and merge tag as a plain value
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("form", ["=", "<<"])
def test_r5_unquoted_value_or_merge_tag_as_value(tmp_path: Path, form: str) -> None:
    config_path, lines = strict_lines(tmp_path, with_model(form))
    assert lines == [
        f'error: {config_path.as_posix()}: {MODEL_POS}: the unquoted "{form}" is not allowed. Quote the text.'
    ]


# ---------------------------------------------------------------------------
# B one line
# ---------------------------------------------------------------------------


def test_b_provider_type_with_newline(tmp_path: Path) -> None:
    config_path, lines = strict_lines(tmp_path, BASE.replace("type: fake", 'type: "a\\nb"'))
    assert len(lines) == 1
    assert lines[0].startswith(
        f"error: {config_path.as_posix()}: providers.demo: Input tag 'a\\nb' found"
    )


ESCAPES = [
    pytest.param("\\n", "\\n", id="newline"),
    pytest.param("\\t", "\\t", id="tab"),
    pytest.param("\\r", "\\r", id="carriage-return"),
    pytest.param("\\u0001", "\\u0001", id="soh"),
    pytest.param("\\u0085", "\\u0085", id="next-line"),
    pytest.param("\\u2028", "\\u2028", id="line-separator"),
    pytest.param("\\u2029", "\\u2029", id="paragraph-separator"),
]


@pytest.mark.parametrize(("yaml_escape", "shown"), ESCAPES)
def test_b_unknown_suite_key_with_control_character(
    tmp_path: Path, yaml_escape: str, shown: str
) -> None:
    text = BASE.replace(MODEL_LINE, MODEL_LINE + f'    "k{yaml_escape}x": 1\n')
    config_path, lines = strict_lines(tmp_path, text)
    assert lines == [
        f"error: {config_path.as_posix()}: suites[0].k{shown}x: Extra inputs are not permitted"
    ]


@pytest.mark.parametrize(
    ("yaml_escape", "shown"),
    [
        pytest.param("\\u009b", "\\u009b", id="c1-csi"),
        pytest.param("\\u202e", "\\u202e", id="bidi-override"),
        pytest.param("\\u2066", "\\u2066", id="bidi-isolate"),
        pytest.param("\\u200b", "\\u200b", id="zero-width-space"),
        pytest.param("\\x7f", "\\u007f", id="del"),
    ],
)
def test_r3_unknown_provider_name_escapes_format_and_control_characters(
    tmp_path: Path, yaml_escape: str, shown: str
) -> None:
    text = BASE.replace("provider: demo", f'provider: "a{yaml_escape}b"')
    config_path = write_project(tmp_path, text)
    lines = project_lines(config_path)
    assert lines == [
        f'error: {config_path.as_posix()}: suites[0].provider: unknown provider "a{shown}b". '
        'Use a key of "providers".'
    ]
    assert len(lines[0].splitlines()) == 1


def test_b_prompt_file_unknown_key_with_newline_load_prompt(tmp_path: Path) -> None:
    path = tmp_path / "p.yaml"
    path.write_text(VALID_PROMPT + '"k\\nx": 1\n', encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        load_prompt(path, "prompts/p.yaml")
    assert checked_lines(exc_info.value) == [
        "error: prompts/p.yaml: k\\nx: Extra inputs are not permitted"
    ]


def test_b_prompt_file_unknown_key_with_newline_load_project(tmp_path: Path) -> None:
    config_path = write_project(tmp_path, BASE)
    (config_path.parent / "prompts" / "p.yaml").write_text(
        VALID_PROMPT + '"k\\nx": 1\n', encoding="utf-8"
    )
    assert project_lines(config_path) == [
        "error: prompts/p.yaml: k\\nx: Extra inputs are not permitted"
    ]


def test_b_cases_line_unknown_key_with_newline(tmp_path: Path) -> None:
    path = tmp_path / "c.jsonl"
    path.write_text('{"id": "q-001", "vars": {}, "k\\nx": 1}\n', encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        load_cases(path, "cases/c.jsonl", require_expected=False)
    assert checked_lines(exc_info.value) == [
        "error: cases/c.jsonl: line 1: k\\nx: Extra inputs are not permitted"
    ]


# ---------------------------------------------------------------------------
# C1 Windows device names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", DEVICE_NAMES)
def test_c1_suite_name(tmp_path: Path, name: str) -> None:
    config_path = write_project(tmp_path, BASE.replace("name: smoke", f"name: {name}"))
    assert project_lines(config_path) == [
        f'error: {config_path.as_posix()}: suites[0].name: "{name}" {DEVICE_PROBLEM}'
    ]


@pytest.mark.parametrize("name", DEVICE_NAMES)
def test_c1_grader_id(tmp_path: Path, name: str) -> None:
    config_path = write_project(tmp_path, BASE.replace("id: g1", f"id: {name}"))
    assert project_lines(config_path) == [
        f'error: {config_path.as_posix()}: suites[0].graders[0].id: "{name}" {DEVICE_PROBLEM}'
    ]


@pytest.mark.parametrize("name", DEVICE_NAMES)
def test_c1_case_id(tmp_path: Path, name: str) -> None:
    config_path = write_project(tmp_path, BASE)
    cases = VALID_CASE + "\n" + f'{{"id": "{name}", "vars": {{}}, "expected": "x"}}\n'
    (config_path.parent / "cases" / "c.jsonl").write_text(cases, encoding="utf-8")
    assert project_lines(config_path) == [
        f'error: cases/c.jsonl: line 3: "{name}" {DEVICE_PROBLEM}'
    ]


@pytest.mark.parametrize("name", ["com0", "lpt0", "com10", "console", "con-x", "nul2", "auxiliary"])
def test_c1_other_names_are_allowed(tmp_path: Path, name: str) -> None:
    text = BASE.replace("name: smoke", f"name: {name}").replace("id: g1", f"id: {name}")
    config_path = write_project(tmp_path, text)
    case = f'{{"id": "{name}", "vars": {{}}, "expected": "x"}}\n'
    (config_path.parent / "cases" / "c.jsonl").write_text(case, encoding="utf-8")
    assert load_project(config_path).loaded.config.suites[0].name == name


# ---------------------------------------------------------------------------
# C2 base_url rules
# ---------------------------------------------------------------------------

P_SCHEME = "the URL must start with http:// or https:// and have a host."
P_USER = (
    "the URL must not contain a user name or password. "
    'Put the key in the environment variable of "api_key_env".'
)
P_QUERY = "the URL must not have a query or a fragment."
P_SPACE = "the URL must not contain spaces or control characters."
P_PORT = "the URL has an invalid port or host."

URL_PROBLEMS = [
    ("ftp://example.com/v1", P_SCHEME),
    ("file:///etc/passwd", P_SCHEME),
    ("example.com/v1", P_SCHEME),
    ("//example.com/v1", P_SCHEME),
    ("/v1", P_SCHEME),
    ("https://", P_SCHEME),
    ("https:///v1", P_SCHEME),
    ("", P_SCHEME),
    ("https://user:pw@host/", P_USER),
    ("https://user@host/v1", P_USER),
    ("https://:pw@host/", P_USER),
    ("https://example.com/v1?x=1", P_QUERY),
    ("https://example.com/v1?", P_QUERY),
    ("https://example.com/v1#frag", P_QUERY),
    ("https://example.com/v1#", P_QUERY),
    ("https://example.com/a b", P_SPACE),
    ("https://example.com/a\tb", P_SPACE),
    ("https://example.com/a\nb", P_SPACE),
    ("https://example.com/a\x01b", P_SPACE),
    ("https://example.com/a\x7fb", P_SPACE),
    (" https://example.com/v1", P_SPACE),
    ("https://example.com/v1 ", P_SPACE),
    ("https://example.com/v1\n", P_SPACE),
    ("https://example.com:99999/v1", P_PORT),
    ("https://example.com:65536/v1", P_PORT),
    ("https://example.com:abc/v1", P_PORT),
    ("https://example.com:-1/v1", P_PORT),
    ("https://[::1/v1", P_PORT),
    ("https://h:0/", P_PORT),
    ("https://h\\evil/", P_PORT),
    ("https://%68/", P_PORT),
    ("https://h\u200b/", P_PORT),
    ("https://\uff48/", P_PORT),
    ("https://h../", P_PORT),
    ("https://-h/", P_PORT),
]
VALID_URLS = [
    "https://api.openai.com/v1",
    "https://example.com:8443/v1",
    "http://localhost:11434/v1",
    "http://[::1]:8080/v1/",
    "https://host:80/v1",
    "https://h./",
    "https://xn--bcher-kva.example/",
    "http://[::1]/",
    "https://10.0.0.1:8443/v1",
]


@pytest.mark.parametrize(("url", "problem"), URL_PROBLEMS)
def test_c2_base_url_problem_in_config(tmp_path: Path, url: str, problem: str) -> None:
    config_path = write_project(tmp_path, with_url(url))
    assert project_lines(config_path) == [
        f"error: {config_path.as_posix()}: providers.oa.base_url: {problem}"
    ]


@pytest.mark.parametrize("url", VALID_URLS)
def test_c2_valid_base_url_loads(tmp_path: Path, url: str) -> None:
    config_path = write_project(tmp_path, with_url(url))
    assert load_project(config_path).loaded.config.providers["oa"].type == "openai-compatible"


def test_c2_password_is_not_printed(tmp_path: Path) -> None:
    config_path = write_project(tmp_path, with_url("https://user:s3cret-pw@host/"))
    lines = project_lines(config_path)
    assert all("s3cret-pw" not in line for line in lines)


@pytest.mark.parametrize(("url", "problem"), URL_PROBLEMS)
def test_c2_urls_module_base_url_problem(url: str, problem: str) -> None:
    assert urls.base_url_problem(url) == problem


@pytest.mark.parametrize("url", [*VALID_URLS, "http://example.com/v1", "HTTP://Host:80/"])
def test_c2_urls_module_accepts_valid_urls(url: str) -> None:
    assert urls.base_url_problem(url) is None


NORMALIZED = [
    ("https://API.OpenAI.com:443/v1/", "https://api.openai.com/v1"),
    ("http://localhost:11434/v1/", "http://localhost:11434/v1"),
    ("HTTP://Host:80/", "http://host"),
    ("https://host:8443/V1", "https://host:8443/V1"),
    ("https://host/v1///", "https://host/v1"),
    ("http://[::1]:8080/v1/", "http://[::1]:8080/v1"),
]


@pytest.mark.parametrize(("url", "expected"), NORMALIZED)
def test_c2_normalize_base_url_in_urls_and_in_keys(url: str, expected: str) -> None:
    assert urls.normalize_base_url(url) == expected
    assert keys.normalize_base_url(url) == expected


@pytest.mark.parametrize(("url", "_problem"), URL_PROBLEMS)
def test_c2_normalize_base_url_rejects_bad_urls(url: str, _problem: str) -> None:
    with pytest.raises(ValueError, match=r"."):
        urls.normalize_base_url(url)
    with pytest.raises(KeyMaterialError):
        keys.normalize_base_url(url)


def test_c2_urls_module_imports_nothing_from_evalpin() -> None:
    tree = ast.parse(Path(urls.__file__).read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.append("." * node.level + (node.module or ""))
    assert not [
        name for name in imported if name.startswith(".") or name.split(".")[0] == "evalpin"
    ]


# ---------------------------------------------------------------------------
# C3 http with an API key
# ---------------------------------------------------------------------------

HTTP_HOSTS = [
    ("http://example.com/v1", "example.com"),
    ("http://example.com:8080/v1", "example.com"),
    ("http://10.0.0.5/v1", "10.0.0.5"),
    ("http://128.0.0.1/v1", "128.0.0.1"),
    ("http://0.0.0.0/v1", "0.0.0.0"),  # noqa: S104
    ("http://localhost.example.com/v1", "localhost.example.com"),
    ("http://127.0.0.1.example.com/v1", "127.0.0.1.example.com"),
    ("http://2130706433/v1", "2130706433"),
]


@pytest.mark.parametrize(("url", "host"), HTTP_HOSTS)
def test_c3_http_with_non_loopback_host(tmp_path: Path, url: str, host: str) -> None:
    config_path = write_project(tmp_path, with_url(url))
    assert project_lines(config_path) == [
        f'error: {config_path.as_posix()}: providers.oa.base_url: an "http" URL sends the API key in '
        f'clear text to "{host}". Use https, or a loopback host.'
    ]


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:11434/v1",
        "http://localhost/v1",
        "http://127.0.0.1:8080/v1",
        "http://127.1.2.3/v1",
        "http://127.255.255.254/v1",
        "http://[::1]:8000/v1",
        "https://example.com/v1",
    ],
)
def test_c3_loopback_http_and_https_are_allowed(tmp_path: Path, url: str) -> None:
    config_path = write_project(tmp_path, with_url(url))
    assert load_project(config_path).loaded.config.suites[0].provider == "oa"


@pytest.mark.parametrize(
    ("first", "problems"),
    [
        ("{type: fake}", []),
        (
            '{type: openai-compatible, base_url: "ftp://a.example", api_key_env: A_KEY}',
            [f"providers.first.base_url: {P_SCHEME}"],
        ),
    ],
)
def test_c3_each_provider_is_checked(tmp_path: Path, first: str, problems: list[str]) -> None:
    """The API key of a later provider must not go out in clear text."""
    text = with_url("http://example.com/v1").replace("  oa:\n", f"  first: {first}\n  oa:\n")
    config_path = write_project(tmp_path, text)
    problems = [
        *problems,
        'providers.oa.base_url: an "http" URL sends the API key in clear text to "example.com". '
        "Use https, or a loopback host.",
    ]
    assert project_lines(config_path) == [
        f"error: {config_path.as_posix()}: {problem}" for problem in problems
    ]


# ---------------------------------------------------------------------------
# C4 prompt and cases paths
# ---------------------------------------------------------------------------

ABSOLUTE = [
    pytest.param("/etc/x", '"/etc/x"', id="posix"),
    pytest.param("C:\\x", '"C:\\\\x"', id="drive-backslash"),
    pytest.param("c:\\x", '"c:\\\\x"', id="drive-lowercase"),
    pytest.param("C:/x", '"C:/x"', id="drive-slash"),
    pytest.param("\\\\host\\x", '"\\\\\\\\host\\\\x"', id="unc"),
]
FIELDS = [("prompt", PROMPT_LINE), ("cases", CASES_LINE)]


def with_path(field_line: str, value: str) -> str:
    field = field_line.split(":")[0].strip()
    assert field_line in BASE
    return BASE.replace(field_line, f"    {field}: {json.dumps(value)}\n")


@pytest.mark.parametrize(("field", "line"), FIELDS)
@pytest.mark.parametrize(("value", "shown"), ABSOLUTE)
def test_c4_absolute_path(tmp_path: Path, field: str, line: str, value: str, shown: str) -> None:
    config_path = write_project(tmp_path, with_path(line, value))
    assert project_lines(config_path) == [
        f"error: {config_path.as_posix()}: suites[0].{field}: {shown} is an absolute path. "
        "Use a path relative to the config directory."
    ]


@pytest.mark.parametrize(("field", "line"), FIELDS)
@pytest.mark.parametrize(
    ("value", "shown"),
    [
        pytest.param("..\\x", '"..\\\\x"', id="dotdot-backslash"),
        pytest.param("sub\\p.yaml", '"sub\\\\p.yaml"', id="inner-backslash"),
    ],
)
def test_r4_backslash_in_path(
    tmp_path: Path, field: str, line: str, value: str, shown: str
) -> None:
    config_path = write_project(tmp_path, with_path(line, value))
    assert project_lines(config_path) == [
        f"error: {config_path.as_posix()}: suites[0].{field}: {shown} uses a backslash. "
        "Use / as the separator."
    ]


@pytest.mark.parametrize(("field", "line"), FIELDS)
def test_r4_drive_letter_without_separator_is_absolute(
    tmp_path: Path, field: str, line: str
) -> None:
    config_path = write_project(tmp_path, with_path(line, "C:x"))
    assert project_lines(config_path) == [
        f'error: {config_path.as_posix()}: suites[0].{field}: "C:x" is an absolute path. '
        "Use a path relative to the config directory."
    ]


@pytest.mark.parametrize(("field", "line"), FIELDS)
@pytest.mark.parametrize("target_exists", [True, False])
@pytest.mark.parametrize("value", ["../x.yaml", "prompts/../../x.yaml", "./../x.yaml"])
def test_c4_path_leaves_config_directory(
    tmp_path: Path, field: str, line: str, value: str, *, target_exists: bool
) -> None:
    config_path = write_project(tmp_path, with_path(line, value))
    if target_exists:
        (tmp_path / "x.yaml").write_text(VALID_PROMPT, encoding="utf-8")
    assert project_lines(config_path) == [
        f"error: {config_path.as_posix()}: suites[0].{field}: {json.dumps(value)} leaves the config "
        "directory. Use a path inside it."
    ]


def test_c4_path_with_dotdot_that_stays_inside_is_allowed(tmp_path: Path) -> None:
    config_path = write_project(tmp_path, with_path(PROMPT_LINE, "cases/../prompts/p.yaml"))
    assert len(load_project(config_path).suites) == 1


@pytest.mark.parametrize(("field", "line"), FIELDS)
@pytest.mark.parametrize("kind", ["file-link", "dir-link", "dangling-link"])
def test_c4_symlink_that_leaves_the_config_directory(
    tmp_path: Path, field: str, line: str, kind: str
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "p.yaml").write_text(VALID_PROMPT, encoding="utf-8")
    (outside / "c.jsonl").write_text(VALID_CASE, encoding="utf-8")
    config_path = write_project(tmp_path, BASE)
    root = config_path.parent
    if kind == "file-link":
        (root / "prompts" / "link.yaml").symlink_to(outside / "p.yaml")
        relative = "prompts/link.yaml"
    elif kind == "dir-link":
        (root / "linkdir").symlink_to(outside, target_is_directory=True)
        relative = "linkdir/p.yaml"
    else:
        (root / "prompts" / "gone.yaml").symlink_to(outside / "missing.yaml")
        relative = "prompts/gone.yaml"
    config_path.write_text(with_path(line, relative), encoding="utf-8")
    assert project_lines(config_path) == [
        f"error: {config_path.as_posix()}: suites[0].{field}: {json.dumps(relative)} leaves the config "
        "directory. Use a path inside it."
    ]


def test_c4_symlink_that_stays_inside_is_allowed(tmp_path: Path) -> None:
    config_path = write_project(tmp_path, BASE)
    root = config_path.parent
    (root / "prompts" / "alias.yaml").symlink_to(root / "prompts" / "p.yaml")
    config_path.write_text(with_path(PROMPT_LINE, "prompts/alias.yaml"), encoding="utf-8")
    assert len(load_project(config_path).suites) == 1


@pytest.mark.parametrize("error", [OSError, ValueError, RuntimeError])
def test_c4_a_path_that_cannot_be_resolved_is_not_inside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    loaded = load_project(write_project(tmp_path, BASE)).loaded
    assert loaded.inside("prompts/p.yaml")

    def broken(_path: Path, **_options: object) -> Path:
        raise error

    monkeypatch.setattr(Path, "resolve", broken)
    assert not loaded.inside("prompts/p.yaml")


def test_c4_resolve_still_returns_root_joined_with_relative(tmp_path: Path) -> None:
    loaded = load_project(write_project(tmp_path, BASE)).loaded
    assert loaded.resolve("prompts/p.yaml") == loaded.root / "prompts/p.yaml"
    assert loaded.resolve("../x") == loaded.root / "../x"


# ---------------------------------------------------------------------------
# C5 params
# ---------------------------------------------------------------------------

FORBIDDEN_PARAMS = [
    ("model", "x", "evalpin sets it."),
    ("messages", "[]", "evalpin sets it."),
    ("stream", "false", "evalpin does not support it."),
    ('"n"', "2", "evalpin does not support it."),
    ("tools", "[]", "evalpin does not support it."),
    ("tool_choice", "auto", "evalpin does not support it."),
    ("functions", "[]", "evalpin does not support it."),
    ("service_tier", "priority", "evalpin does not support it."),
    ("web_search_options", "{}", "evalpin does not support it."),
    ("prediction", "{type: content, content: x}", "evalpin does not support it."),
    ("audio", "{voice: alloy, format: wav}", "evalpin does not support it."),
    ("modalities", "[text, audio]", "evalpin does not support it."),
]


@pytest.mark.parametrize(("key", "value", "tail"), FORBIDDEN_PARAMS)
def test_c5_forbidden_param_key(tmp_path: Path, key: str, value: str, tail: str) -> None:
    name = key.strip('"')
    config_path = write_project(tmp_path, with_params(f"      {key}: {value}\n"))
    assert project_lines(config_path) == [
        f'error: {config_path.as_posix()}: suites[0].params.{name}: the key "{name}" is not allowed in '
        f"params. {tail}"
    ]


INT_RANGE = "the integer is out of range (at most 9007199254740991 in absolute value)."


@pytest.mark.parametrize("value", ["9007199254740992", "-9007199254740992", "18446744073709551616"])
def test_c5_integer_out_of_range(tmp_path: Path, value: str) -> None:
    config_path = write_project(tmp_path, with_params(f"      big: {value}\n"))
    assert project_lines(config_path) == [
        f"error: {config_path.as_posix()}: suites[0].params.big: {INT_RANGE}"
    ]


@pytest.mark.parametrize(
    "value",
    [
        "{a: [1, 9007199254740992]}",
        "[[0, -9007199254740992]]",
        "[true, 9007199254740992, true]",  # a bool on each side does not end the search
    ],
)
def test_c5_nested_integer_out_of_range(tmp_path: Path, value: str) -> None:
    config_path = write_project(tmp_path, with_params(f"      big: {value}\n"))
    lines = project_lines(config_path)
    assert len(lines) == 1
    assert lines[0].startswith(f"error: {config_path.as_posix()}: suites[0].params.big")
    assert lines[0].endswith(f": {INT_RANGE}")


def test_c5_integers_at_the_limit_and_booleans_are_allowed(tmp_path: Path) -> None:
    body = "      a: 9007199254740991\n      b: -9007199254740991\n      c: true\n"
    config_path = write_project(tmp_path, with_params(body))
    params = load_project(config_path).loaded.config.suites[0].params
    assert params == {"a": 9007199254740991, "b": -9007199254740991, "c": True}


@pytest.mark.parametrize("key", ["temperature", "top_p"])
@pytest.mark.parametrize("value", ["hot", "true", "[1]", '"0.5"'])
def test_c5_number_params_must_be_numbers(tmp_path: Path, key: str, value: str) -> None:
    config_path = write_project(tmp_path, with_params(f"      {key}: {value}\n"))
    assert project_lines(config_path) == [
        f'error: {config_path.as_posix()}: suites[0].params.{key}: "{key}" must be a number.'
    ]


@pytest.mark.parametrize("key", ["max_tokens", "max_completion_tokens", "seed"])
@pytest.mark.parametrize("value", ["1.5", "10.0", "true", '"10"', "[1]"])
def test_c5_integer_params_must_be_integers(tmp_path: Path, key: str, value: str) -> None:
    config_path = write_project(tmp_path, with_params(f"      {key}: {value}\n"))
    assert project_lines(config_path) == [
        f'error: {config_path.as_posix()}: suites[0].params.{key}: "{key}" must be an integer.'
    ]


def test_c5_known_params_with_valid_types_are_allowed(tmp_path: Path) -> None:
    body = (
        "      temperature: 0\n      top_p: 0.9\n      max_tokens: 5\n"
        "      max_completion_tokens: 6\n      seed: 0\n"
    )
    config_path = write_project(tmp_path, with_params(body))
    assert len(load_project(config_path).suites) == 1


# ---------------------------------------------------------------------------
# C6 gate decimal places
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["min", "max_drop"])
@pytest.mark.parametrize("value", ["0.12345", "0.00001", "0.30000000000000004", "0.99999"])
def test_c6_more_than_four_decimal_places(tmp_path: Path, field: str, value: str) -> None:
    config_path = write_project(tmp_path, with_gate(f"{{{field}: {value}}}"))
    assert project_lines(config_path) == [
        f"error: {config_path.as_posix()}: suites[0].graders[0].gate.{field}: use at most 4 decimal places."
    ]


@pytest.mark.parametrize("value", [0.12345, 1e-05, 0.00015, 0.30000000000000004])
def test_c6_the_gate_model_refuses_the_value_without_the_loader(value: float) -> None:
    for gate in ({"min": value}, {"max_drop": value}):
        with pytest.raises(ValidationError, match="use at most 4 decimal places"):
            Gate.model_validate(gate)


@given(st.integers(min_value=0, max_value=10000))
@settings(derandomize=True, database=None)
def test_c6_every_unit_of_0_0001_is_a_valid_gate_value(units: int) -> None:
    gate = Gate(min=units / 10000, max_drop=units / 10000)
    assert gate_units(gate) == GateUnits(min_e4=units, max_drop_e4=units)


def test_c6_both_fields_give_two_lines_in_order(tmp_path: Path) -> None:
    config_path = write_project(tmp_path, with_gate("{min: 0.12345, max_drop: 0.00001}"))
    assert project_lines(config_path) == [
        f"error: {config_path.as_posix()}: suites[0].graders[0].gate.min: use at most 4 decimal places.",
        f"error: {config_path.as_posix()}: suites[0].graders[0].gate.max_drop: use at most 4 decimal places.",
    ]


@pytest.mark.parametrize("value", ["0", "1", "0.5", "0.1", "0.1234", "0.0001", "1.0"])
def test_c6_up_to_four_decimal_places_are_allowed(tmp_path: Path, value: str) -> None:
    config_path = write_project(tmp_path, with_gate(f"{{min: {value}, max_drop: {value}}}"))
    assert len(load_project(config_path).suites) == 1


def test_empty_graders_list_prints_with_the_other_issues(tmp_path: Path) -> None:
    text = BASE.replace("provider: demo", "provider: nope")
    text = text[: text.index("    graders:\n")] + "    graders: []\n"
    config_path = write_project(tmp_path, text)
    lines = project_lines(config_path)
    assert len(lines) == 2
    assert 'suites[0].provider: unknown provider "nope"' in lines[0]
    assert lines[1] == (
        f"error: {config_path.as_posix()}: suites[0].graders: the list is empty. Add at least one grader."
    )


# ---------------------------------------------------------------------------
# C7 all issues together, and early stops
# ---------------------------------------------------------------------------


def test_c7_config_issue_and_cases_issue_in_one_error(tmp_path: Path) -> None:
    duplicate = TYPE_EXACT_LINE + "      - id: g1\n" + TYPE_EXACT_LINE
    config_path = write_project(tmp_path, BASE.replace(TYPE_EXACT_LINE, duplicate))
    (config_path.parent / "cases" / "c.jsonl").write_text(
        '{"id": "q-001", "vars": {}}\n', encoding="utf-8"
    )
    assert project_lines(config_path) == [
        f'error: {config_path.as_posix()}: suites[0].graders[1].id: duplicate id "g1". Use a unique id.',
        'error: cases/c.jsonl: line 1: expected: case "q-001" has no "expected". '
        "The exact grader needs it.",
    ]


def test_c7_other_suite_files_are_checked_when_one_suite_has_a_path_issue(
    tmp_path: Path,
) -> None:
    second = BASE.split("suites:\n")[1].replace("name: smoke", "name: second")
    second = second.replace("prompts/p.yaml", "/etc/x").replace("cases/c.jsonl", "cases/d.jsonl")
    text = BASE + second
    config_path = write_project(tmp_path, text)
    (config_path.parent / "cases" / "d.jsonl").write_text(VALID_CASE, encoding="utf-8")
    (config_path.parent / "cases" / "c.jsonl").write_text(
        '{"id": "q-001", "vars": {}}\n', encoding="utf-8"
    )
    lines = project_lines(config_path)
    assert sorted(lines) == sorted(
        [
            f'error: {config_path.as_posix()}: suites[1].prompt: "/etc/x" is an absolute path. '
            "Use a path relative to the config directory.",
            'error: cases/c.jsonl: line 1: expected: case "q-001" has no "expected". '
            "The exact grader needs it.",
        ]
    )


def test_c7_yaml_error_stops_early(tmp_path: Path) -> None:
    text = BASE.replace(MODEL_LINE, MODEL_LINE + MODEL_LINE).replace("name: smoke", "name: con")
    config_path = write_project(tmp_path, text)
    (config_path.parent / "cases" / "c.jsonl").write_text(
        '{"id": "q-001", "vars": {}}\n', encoding="utf-8"
    )
    assert project_lines(config_path) == [
        f'error: {config_path.as_posix()}: line 9, column 5: duplicate key "model". '
        "Remove one of the two keys."
    ]


def test_c7_schema_error_stops_early(tmp_path: Path) -> None:
    text = BASE.replace("name: smoke", "name: con") + "bogus: 1\n"
    config_path = write_project(tmp_path, text)
    (config_path.parent / "cases" / "c.jsonl").write_text(
        '{"id": "q-001", "vars": {}}\n', encoding="utf-8"
    )
    assert project_lines(config_path) == [
        f"error: {config_path.as_posix()}: bogus: Extra inputs are not permitted"
    ]


# ---------------------------------------------------------------------------
# The five acceptance criteria of issue 21
# ---------------------------------------------------------------------------


def test_acceptance_1_duplicate_key_exits_2_and_names_the_key_and_the_line(tmp_path: Path) -> None:
    config_path = write_project(tmp_path, BASE.replace(MODEL_LINE, MODEL_LINE + "    model: m2\n"))
    with pytest.raises(ConfigError) as exc_info:
        load_project(config_path)
    assert exc_info.value.exit_code == 2
    assert exc_info.value.lines() == [
        f'error: {config_path.as_posix()}: line 9, column 5: duplicate key "model". '
        "Remove one of the two keys."
    ]


def test_acceptance_2_path_with_dotdot_out_of_the_config_directory_exits_2(tmp_path: Path) -> None:
    config_path = write_project(tmp_path, with_path(CASES_LINE, "../c.jsonl"))
    (tmp_path / "c.jsonl").write_text(VALID_CASE, encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        load_project(config_path)
    assert exc_info.value.exit_code == 2
    assert exc_info.value.lines() == [
        f'error: {config_path.as_posix()}: suites[0].cases: "../c.jsonl" leaves the config directory. '
        "Use a path inside it."
    ]


def test_acceptance_3_base_url_with_user_and_password_exits_2(tmp_path: Path) -> None:
    config_path = write_project(tmp_path, OPENAI.replace("URL_HERE", "https://user:pw@host/"))
    with pytest.raises(ConfigError) as exc_info:
        load_project(config_path)
    assert exc_info.value.exit_code == 2
    assert exc_info.value.lines() == [
        f"error: {config_path.as_posix()}: providers.oa.base_url: {P_USER}"
    ]


def test_acceptance_4_all_config_errors_of_one_run_print_together(tmp_path: Path) -> None:
    text = textwrap.dedent(
        """\
        version: 1
        providers:
          oa:
            type: openai-compatible
            base_url: https://user:pw@host/
            api_key_env: OPENAI_API_KEY
        suites:
          - name: smoke
            provider: oa
            model: m1
            params: {stream: false}
            prompt: prompts/p.yaml
            cases: cases/c.jsonl
            graders:
              - id: g1
                type: exact
                gate: {min: 0.12345}
          - name: smoke
            provider: nope
            model: m1
            prompt: /etc/x
            cases: cases/c.jsonl
            graders:
              - id: g1
                type: exact
          - name: con
            provider: oa
            model: m1
            prompt: prompts/p.yaml
            cases: cases/c.jsonl
            graders:
              - id: g1
                type: exact
        """
    )
    config_path = write_project(tmp_path, text)
    with pytest.raises(ConfigError) as exc_info:
        load_project(config_path)
    lines = checked_lines(exc_info.value)
    expected = [
        f"error: {config_path.as_posix()}: providers.oa.base_url: {P_USER}",
        f'error: {config_path.as_posix()}: suites[0].params.stream: the key "stream" is not allowed in '
        "params. evalpin does not support it.",
        f"error: {config_path.as_posix()}: suites[0].graders[0].gate.min: use at most 4 decimal places.",
        f'error: {config_path.as_posix()}: suites[1].name: duplicate name "smoke". Use a unique name.',
        f'error: {config_path.as_posix()}: suites[1].provider: unknown provider "nope". '
        'Use a key of "providers".',
        f'error: {config_path.as_posix()}: suites[1].prompt: "/etc/x" is an absolute path. '
        "Use a path relative to the config directory.",
        f'error: {config_path.as_posix()}: suites[2].name: "con" {DEVICE_PROBLEM}',
    ]
    assert len(lines) == len(expected)
    assert sorted(lines) == sorted(expected)
    assert str(exc_info.value) == "\n".join(lines)


def test_acceptance_5_http_with_non_loopback_host_and_api_key_env_exits_2(tmp_path: Path) -> None:
    config_path = write_project(tmp_path, OPENAI.replace("URL_HERE", "http://example.com/v1"))
    with pytest.raises(ConfigError) as exc_info:
        load_project(config_path)
    assert exc_info.value.exit_code == 2
    assert exc_info.value.lines() == [
        f'error: {config_path.as_posix()}: providers.oa.base_url: an "http" URL sends the API key in '
        'clear text to "example.com". Use https, or a loopback host.'
    ]


# ---------------------------------------------------------------------------
# The example projects of the repository still load
# ---------------------------------------------------------------------------


def test_example_projects_still_load() -> None:
    examples = Path(__file__).resolve().parents[2] / "examples"
    configs = sorted(examples.rglob("evalpin.yaml")) if examples.is_dir() else []
    if not configs:
        pytest.skip("the repository has no example project")
    for config_path in configs:
        assert load_project(config_path).suites
