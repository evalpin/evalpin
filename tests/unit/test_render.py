"""Tests for prompt rendering (#7). Expected values come from the interface spec."""

from __future__ import annotations

import socket
import unicodedata

import pytest
from jinja2 import StrictUndefined
from jinja2.sandbox import ImmutableSandboxedEnvironment

from evalpin.config import (
    Case,
    PromptMessage,
    PromptTemplate,
    SuiteConfig,
    SuiteFiles,
)
from evalpin.errors import ConfigError
from evalpin.messages import Message
from evalpin.render import _one_line, make_environment, normalize, render_suite

PROMPT_FILE = "prompts/p.yaml"


class NetworkBlockedError(RuntimeError):
    """Raised when a test tries to use the network."""


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise NetworkBlockedError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def make_files(
    contents: list[str],
    cases: list[tuple[str, dict[str, object]]],
    roles: list[str] | None = None,
) -> SuiteFiles:
    """Build a SuiteFiles value. The first message is a system message, the others are user."""
    suite = SuiteConfig.model_validate(
        {
            "name": "smoke",
            "provider": "demo",
            "model": "m1",
            "prompt": PROMPT_FILE,
            "cases": "cases/c.jsonl",
            "graders": [{"id": "g1", "type": "exact"}],
        }
    )
    chosen = roles or ["system"] + ["user"] * (len(contents) - 1)
    prompt = PromptTemplate.model_validate(
        {"messages": [{"role": r, "content": c} for r, c in zip(chosen, contents, strict=True)]}
    )
    assert isinstance(prompt.messages[0], PromptMessage)
    return SuiteFiles(
        suite=suite,
        prompt=prompt,
        prompt_display=PROMPT_FILE,
        cases=tuple(Case.model_validate({"id": cid, "vars": v}) for cid, v in cases),
    )


def render_one(content: str, case_vars: dict[str, object] | None = None) -> str:
    files = make_files([content], [("c-1", case_vars or {})])
    (messages,) = render_suite(make_environment(), files)
    return messages[0].content


def failure(content: str, case_vars: dict[str, object] | None = None) -> ConfigError:
    files = make_files([content], [("c-1", case_vars or {})])
    with pytest.raises(ConfigError) as info:
        render_suite(make_environment(), files)
    return info.value


# --- sandbox options ---


def test_environment_options() -> None:
    env = make_environment()
    assert isinstance(env, ImmutableSandboxedEnvironment)
    assert env.undefined is StrictUndefined
    assert env.autoescape is False
    assert env.keep_trailing_newline is True
    assert env.trim_blocks is False
    assert env.lstrip_blocks is False
    assert env.loader is None


def test_autoescape_is_off() -> None:
    assert render_one('{{ "<b>" }}') == "<b>"


def test_trailing_newline_is_kept() -> None:
    assert render_one("a\n") == "a\n"


def test_blocks_keep_newline_and_indent() -> None:
    assert render_one("  {% if true %}\nx\n{% endif %}\n") == "  \nx\n\n"


def test_sandbox_attribute_violation_is_config_error() -> None:
    error = failure('{{ "".__class__ }}')
    (issue,) = error.issues
    assert issue.path == "messages[0].content"
    assert issue.problem == (
        "case \"c-1\": the template failed: access to attribute '__class__' of 'str' object "
        "is unsafe. Correct the template."
    )


def test_sandbox_chain_is_config_error() -> None:
    error = failure('{{ "".__class__.__mro__ }}')
    assert len(error.issues) == 1
    assert "is unsafe" in error.issues[0].problem


def test_list_mutation_is_config_error() -> None:
    error = failure("{{ items.append(1) }}", {"items": [1, 2]})
    (issue,) = error.issues
    assert issue.problem == (
        "case \"c-1\": the template failed: access to attribute 'append' of 'list' object "
        "is unsafe. Correct the template."
    )


def test_include_without_loader_is_config_error() -> None:
    error = failure('{% include "x" %}')
    (issue,) = error.issues
    assert issue.problem == (
        'case "c-1": the template failed: no loader for this environment specified. '
        "Correct the template."
    )


# --- errors ---


def test_missing_variable_issue_line() -> None:
    files = make_files(["Be brief.", "Q: {{ missing_var }}"], [("q-001", {"other": 1})])
    with pytest.raises(ConfigError) as info:
        render_suite(make_environment(), files)
    assert info.value.exit_code == 2
    assert info.value.lines() == [
        "error: prompts/p.yaml: messages[1].content: case \"q-001\": 'missing_var' is undefined. "
        'Add the variable to the "vars" of the case, or remove it from the template.'
    ]


def test_unused_var_is_not_an_error() -> None:
    assert render_one("hi", {"unused": 1}) == "hi"


def test_two_cases_with_one_cause_give_one_issue() -> None:
    files = make_files(["{{ x }}"], [("a-1", {}), ("ok", {"x": "1"}), ("b-2", {})])
    with pytest.raises(ConfigError) as info:
        render_suite(make_environment(), files)
    assert info.value.lines() == [
        'error: prompts/p.yaml: messages[0].content: 2 cases ("a-1", "b-2"): \'x\' is undefined. '
        'Add the variable to the "vars" of each case, or remove it from the template.'
    ]


def test_one_cause_in_many_cases_is_one_line() -> None:
    cases: list[tuple[str, dict[str, object]]] = [(f"c-{i}", {"y": 1}) for i in range(1000)]
    files = make_files(["{{ x }}", "{{ y }}{{ z }}"], [*cases, ("last", {"x": 1, "z": 2})])
    with pytest.raises(ConfigError) as info:
        render_suite(make_environment(), files)
    who = '1000 cases ("c-0", "c-1", "c-2" and 997 more)'
    assert [(i.path, i.problem.split(". ")[0]) for i in info.value.issues] == [
        ("messages[0].content", f"{who}: 'x' is undefined"),
        ("messages[1].content", f"{who}: 'z' is undefined"),
        ("messages[1].content", "case \"last\": 'y' is undefined"),
    ]


def test_issues_of_several_messages_are_collected() -> None:
    files = make_files(["{{ a }}", "ok", "{{ b }}"], [("c-1", {})])
    with pytest.raises(ConfigError) as info:
        render_suite(make_environment(), files)
    assert [i.path for i in info.value.issues] == ["messages[0].content", "messages[2].content"]


def test_syntax_errors_one_issue_per_message_and_no_render() -> None:
    files = make_files(["{% if %}", "{{ missing }}", "{{ 1 + }}"], [("c-1", {})])
    with pytest.raises(ConfigError) as info:
        render_suite(make_environment(), files)
    issues = info.value.issues
    assert [i.path for i in issues] == ["messages[0].content", "messages[2].content"]
    assert issues[0].file == PROMPT_FILE
    assert issues[0].problem == (
        "template syntax error: Expected an expression, got 'end of statement block' (line 1 of the content). "
        "Correct the template."
    )


def test_case_id_is_quoted_on_one_line() -> None:
    files = make_files(["{{ x }}"], [("c-1", {})])
    object.__setattr__(files.cases[0], "id", "a\nb")
    with pytest.raises(ConfigError) as info:
        render_suite(make_environment(), files)
    assert len(info.value.lines()) == 1
    assert 'case "a\\nb"' in info.value.lines()[0]


# --- output ---


def test_render_order_roles_and_context() -> None:
    files = make_files(
        ["You are {{ tone }}.", "Q: {{ q }} {{ n }} {{ ok }}", "A"],
        [
            ("a-1", {"tone": "kind", "q": "x", "n": 3, "ok": True}),
            ("b-2", {"tone": "dry", "q": "y", "n": 4, "ok": False}),
        ],
        roles=["system", "user", "assistant"],
    )
    assert render_suite(make_environment(), files) == (
        (
            Message(role="system", content="You are kind."),
            Message(role="user", content="Q: x 3 True"),
            Message(role="assistant", content="A"),
        ),
        (
            Message(role="system", content="You are dry."),
            Message(role="user", content="Q: y 4 False"),
            Message(role="assistant", content="A"),
        ),
    )


def test_context_holds_only_case_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVALPIN_TEST_SECRET", "x")
    error = failure("{{ EVALPIN_TEST_SECRET }}{{ suite }}{{ env }}")
    assert "'EVALPIN_TEST_SECRET' is undefined" in error.issues[0].problem


def test_vars_are_not_changed_by_render() -> None:
    files = make_files(["{{ items | join(',') }}"], [("c-1", {"items": [1, 2]})])
    render_suite(make_environment(), files)
    assert files.cases[0].vars == {"items": [1, 2]}


def test_no_cases_gives_empty_tuple() -> None:
    assert render_suite(make_environment(), make_files(["x"], [])) == ()


# --- normalization ---


def test_crlf_in_template_becomes_lf() -> None:
    assert render_one("a\r\nb\r\n") == "a\nb\n"


def test_crlf_in_var_becomes_lf() -> None:
    assert render_one("{{ v }}", {"v": "x\r\ny"}) == "x\ny"


def test_lone_cr_stays() -> None:
    assert render_one("{{ v }}", {"v": "a\rb"}) == "a\rb"


def test_nfd_becomes_nfc() -> None:
    nfd = "e\u0301"
    assert render_one("{{ v }}", {"v": nfd}) == "\u00e9"
    assert normalize(nfd) == "\u00e9"


def test_normalize_is_idempotent() -> None:
    text = "e\u0301\r\n\r x\r\ny\r"
    once = normalize(text)
    assert once == "\u00e9\n\r x\ny\r"
    assert normalize(once) == once
    assert unicodedata.is_normalized("NFC", once)


def test_normalize_makes_crlf_after_a_lone_cr_stable() -> None:
    # CR characters right before an LF are removed with it. A single replace of "\r\n"
    # turns "\r\r\n" into "\r\n", and then normalize is not idempotent (the request-key
    # acceptance criterion "canonical JSON is idempotent" needs idempotence).
    assert normalize("a\r\r\nb") == "a\nb"
    assert normalize(normalize("a\r\r\nb")) == "a\nb"


@pytest.mark.parametrize(
    ("content", "detail"),
    [
        ("{{ 1 / 0 }}", "division by zero"),
        ("{% macro m() %}{{ m() }}{% endmacro %}{{ m() }}", "maximum recursion depth"),
    ],
)
def test_other_template_failures_are_config_errors(content: str, detail: str) -> None:
    (issue,) = failure(content).issues
    assert issue.path == "messages[0].content"
    assert issue.problem.startswith('case "c-1": the template failed: ')
    assert detail in issue.problem
    assert issue.problem.endswith(". Correct the template.")
    assert ".." not in issue.problem


def test_normalize_many_cr_before_lf() -> None:
    assert normalize("\r" * 200000 + "\n") == "\n"


@pytest.mark.parametrize("text", ["\r" * 200000, "\r" * 200000 + "x\n", "a\r" * 100000])
def test_normalize_is_linear_on_cr_without_lf(text: str) -> None:
    # A quadratic step (for example the regular expression \r+\n) takes minutes here.
    assert normalize(text) == text


# --- every bad input is a ConfigError ---


@pytest.mark.parametrize(
    ("content", "case_vars"),
    [
        ("{{ '{a}'.format() }}", None),
        ('{{ "%(x)s" % {} }}', None),
        ("{{ 'a'.encode('nope') }}", None),
        ("{{ 'x'|truncate(-5) }}", None),
        ("{{ 1e999 }}", None),
        ("{{ s|dictsort }}", {"s": "abc"}),
    ],
)
def test_unexpected_exceptions_are_config_errors(
    content: str, case_vars: dict[str, object] | None
) -> None:
    (issue,) = failure(content, case_vars).issues
    assert issue.path == "messages[0].content"
    assert issue.problem.startswith('case "c-1": ')


def test_compile_recursion_is_config_error() -> None:
    files = make_files(["{{ " + "(" * 3000 + "1" + ")" * 3000 + " }}"], [("c-1", {})])
    with pytest.raises(ConfigError) as info:
        render_suite(make_environment(), files)
    (issue,) = info.value.issues
    assert issue.path == "messages[0].content"
    assert issue.problem.startswith("the template cannot be compiled: ")
    assert issue.problem.endswith(". Correct the template.")


# --- determinism: no object addresses ---

GOOD_VARS: dict[str, object] = {"items": ["a", "b"], "s": "x", "d": {"k": 1}}


@pytest.mark.parametrize(
    ("content", "type_name"),
    [
        ("{{ items|map('upper') }}", "generator"),
        ("{{ s.upper }}", "builtin_function_or_method"),
        ("{{ d.items }}", "builtin_function_or_method"),
        ("{{ [1, s.upper] }}", "builtin_function_or_method"),
        ("{{ (1, [d.keys()]) }}", "dict_keys"),
        ("{{ {range(3): 1} }}", "range"),
        ("{{ range(3) }}", "range"),
        ("{{ d.keys() }}", "dict_keys"),
        ("{{ {'a': d.items()} }}", "dict_items"),
    ],
)
def test_python_objects_are_not_printed(content: str, type_name: str) -> None:
    (issue,) = failure(content, GOOD_VARS).issues
    assert f"the template prints a Python object of type {type_name}" in issue.problem
    assert "print a value instead, for example with |list or |join" in issue.problem


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("{{ items|map('upper')|join(',') }}", "A,B"),
        ("{{ items|list }}", "['a', 'b']"),
        ("{{ d }}", "{'k': 1}"),
        ("{{ 1.5 }}", "1.5"),
        ("{{ none }}", "None"),
        ("{{ (1, 'a', true) }}", "(1, 'a', True)"),
        ("{{ s|safe }}", "x"),
    ],
)
def test_json_like_values_still_render(content: str, expected: str) -> None:
    out = render_one(content, GOOD_VARS)
    assert out == expected
    assert " at 0x" not in out


# --- newlines ---


def test_template_cr_becomes_lf_and_var_cr_stays() -> None:
    assert render_one("a\rb") == "a\nb"
    assert render_one("{{ v }}", {"v": "a\rb"}) == "a\rb"


def test_newline_sequence_is_lf() -> None:
    assert make_environment().newline_sequence == "\n"


# --- undefined hints ---


def test_missing_attribute_has_its_own_hint() -> None:
    (issue,) = failure("{{ d.zzz }}", {"d": {"a": 1}}).issues
    assert issue.problem == (
        "case \"c-1\": 'dict object' has no attribute 'zzz'. "
        "Check the vars of the case and the template."
    )


def test_missing_variable_has_the_add_hint() -> None:
    (issue,) = failure("{{ nope }}").issues
    assert issue.problem == (
        "case \"c-1\": 'nope' is undefined. "
        'Add the variable to the "vars" of the case, or remove it from the template.'
    )


# --- one line ---


def test_one_line_helper() -> None:
    assert _one_line("a\n  b\r\nc.") == "a b c"
    assert _one_line("end...") == "end"


def test_exception_text_with_newline_stays_on_one_line() -> None:
    env = make_environment()

    def boom() -> str:
        message = "first\nsecond."
        raise ValueError(message)

    env.globals["boom"] = boom
    files = make_files(["{{ boom() }}"], [("c-1", {})])
    with pytest.raises(ConfigError) as info:
        render_suite(env, files)
    (issue,) = info.value.issues
    assert issue.problem == 'case "c-1": the template failed: first second. Correct the template.'


MEMORY = "it needs too much memory. Correct the template."


def test_template_that_needs_too_much_memory_names_the_cause() -> None:
    # No computer has 10**18 bytes, so the request fails at once and uses no memory.
    files = make_files(["{{ text * count }}"], [("c-1", {"text": "a", "count": 10**18})])
    with pytest.raises(ConfigError) as info:
        render_suite(make_environment(), files)
    (issue,) = info.value.issues
    assert issue.problem == f'case "c-1": the template failed: {MEMORY}'


def test_too_much_memory_after_the_render_and_in_the_compiler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def full(*_args: object) -> None:
        raise MemoryError

    files = make_files(["a"], [("c-1", {})])
    with monkeypatch.context() as patch:
        patch.setattr("evalpin.render.normalize", full)
        with pytest.raises(ConfigError) as info:
            render_suite(make_environment(), files)
    assert info.value.issues[0].problem == f'case "c-1": the template failed: {MEMORY}'
    env = make_environment()
    monkeypatch.setattr(env, "from_string", full)
    with pytest.raises(ConfigError) as info:
        render_suite(env, files)
    assert info.value.issues[0].problem == f"the template cannot be compiled: {MEMORY}"
