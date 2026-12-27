"""Tests for the config loader (#6). Expected values come from the interface spec, not from the code."""

from __future__ import annotations

import dataclasses
import socket
import sys
import textwrap
from decimal import Decimal
from pathlib import Path
from typing import NoReturn

import pytest

from evalpin.config import (
    CONFIG_VERSION,
    DEFAULT_FAKE_REPLY,
    DEFAULT_MAX_CALLS,
    DEFAULT_TIMEOUT_S,
    ContainsGraderConfig,
    ContainsOptions,
    ExactGraderConfig,
    FakeProviderConfig,
    LlmRubricGraderConfig,
    OpenAICompatibleProviderConfig,
    format_loc,
    load_project,
)
from evalpin.errors import ConfigError, ConfigIssue

MINIMAL = textwrap.dedent(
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

FULL_EXAMPLE = textwrap.dedent(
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

DEFAULT_FILES = ("prompts/p.yaml", "cases/c.jsonl")
PROMPT = "messages: [{role: user, content: hi}]\n"
CASE = '{"id": "c1", "vars": {}, "expected": "x"}\n'
EXTRA_PROBLEM = "Extra inputs are not permitted"


class NetworkBlockedError(RuntimeError):
    """Raised when a test tries to use the network."""


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise NetworkBlockedError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def write_project(root: Path, config_text: str, files: tuple[str, ...] = DEFAULT_FILES) -> Path:
    """Write evalpin.yaml and the listed files into root. Return the config path."""
    config_path = root / "evalpin.yaml"
    config_path.write_text(textwrap.dedent(config_text), encoding="utf-8")
    for relative in files:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(PROMPT if relative.endswith(".yaml") else CASE, encoding="utf-8")
    return config_path


def mutated(old: str, new: str, base: str = MINIMAL) -> str:
    assert old in base
    return base.replace(old, new)


def load_error(config_path: Path) -> ConfigError:
    with pytest.raises(ConfigError) as exc_info:
        load_project(config_path)
    return exc_info.value


def single_issue(error: ConfigError) -> ConfigIssue:
    assert len(error.issues) == 1
    return error.issues[0]


# --- network guard ---


def test_network_fixture_blocks_connect() -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
        pytest.raises(NetworkBlockedError),
    ):
        sock.connect(("127.0.0.1", 9))
    with pytest.raises(NetworkBlockedError):
        socket.getaddrinfo("example.invalid", 80)


# --- valid configs ---


def test_full_example_loads_with_typed_values(tmp_path: Path) -> None:
    cfg_path = write_project(
        tmp_path, FULL_EXAMPLE, ("prompts/support-qa.yaml", "cases/support-qa.jsonl")
    )
    loaded = load_project(cfg_path).loaded
    config = loaded.config
    assert config.version == 1
    assert set(config.providers) == {"demo", "openai"}

    demo = config.providers["demo"]
    assert isinstance(demo, FakeProviderConfig)
    assert len(demo.rules) == 1
    assert demo.rules[0].match == "2+2"
    assert demo.rules[0].reply == "4"
    assert demo.default_reply == "unknown"

    openai = config.providers["openai"]
    assert isinstance(openai, OpenAICompatibleProviderConfig)
    assert openai.base_url == "https://api.openai.com/v1"
    assert openai.api_key_env == "OPENAI_API_KEY"
    assert set(openai.prices) == {"gpt-6-luna"}
    price = openai.prices["gpt-6-luna"]
    assert isinstance(price.input_per_mtok, Decimal)
    assert isinstance(price.output_per_mtok, Decimal)
    assert price.input_per_mtok == Decimal("0.1")
    assert price.output_per_mtok == Decimal("0.5")

    assert isinstance(config.live.max_cost_usd, Decimal)
    assert config.live.max_cost_usd == Decimal("1.0")
    assert config.live.max_calls == 1000
    assert config.live.timeout_s == 60

    assert len(config.suites) == 1
    suite = config.suites[0]
    assert suite.name == "support-qa"
    assert suite.provider == "openai"
    assert suite.model == "gpt-6-luna"
    assert suite.params == {"temperature": 0, "max_tokens": 300}
    assert suite.prompt == "prompts/support-qa.yaml"
    assert suite.cases == "cases/support-qa.jsonl"
    assert len(suite.graders) == 1
    grader = suite.graders[0]
    assert grader.id == "exact-answer"
    assert grader.type == "exact"
    assert grader.options.casefold is True
    assert grader.options.strip is True
    assert grader.options.collapse_whitespace is False
    assert grader.gate is not None
    assert grader.gate.min == 0.70
    assert grader.gate.max_drop == 0.05


def test_minimal_config_gets_documented_defaults(tmp_path: Path) -> None:
    loaded = load_project(write_project(tmp_path, MINIMAL)).loaded
    config = loaded.config
    demo = config.providers["demo"]
    assert isinstance(demo, FakeProviderConfig)
    assert demo.rules == []
    assert demo.default_reply == "fake reply"
    assert config.live.max_cost_usd is None
    assert config.live.max_calls == 1000
    assert config.live.timeout_s == 60
    grader = config.suites[0].graders[0]
    assert isinstance(grader, ExactGraderConfig)
    assert grader.options.strip is True
    assert grader.options.casefold is False
    assert grader.options.collapse_whitespace is False
    assert grader.gate is None
    assert config.suites[0].params == {}


def test_public_constants() -> None:
    assert CONFIG_VERSION == 1
    assert DEFAULT_FAKE_REPLY == "fake reply"
    assert DEFAULT_MAX_CALLS == 1000
    assert DEFAULT_TIMEOUT_S == 60


def test_params_are_kept_exactly_as_written(tmp_path: Path) -> None:
    text = mutated(
        "    model: m1\n",
        '    model: m1\n    params: {seed: 7, stop: ["a", "b"], nested: {k: null}}\n',
    )
    loaded = load_project(write_project(tmp_path, text)).loaded
    assert loaded.config.suites[0].params == {"seed": 7, "stop": ["a", "b"], "nested": {"k": None}}


def test_loaded_config_root_file_and_resolve(tmp_path: Path) -> None:
    cfg_path = write_project(tmp_path, MINIMAL)
    loaded = load_project(cfg_path).loaded
    assert loaded.file == cfg_path
    assert loaded.root == tmp_path
    assert loaded.resolve("prompts/p.yaml") == tmp_path / "prompts/p.yaml"
    assert loaded.resolve("prompts/p.yaml").is_file()


def test_utf8_bom_is_accepted(tmp_path: Path) -> None:
    cfg_path = write_project(tmp_path, MINIMAL)
    cfg_path.write_bytes(b"\xef\xbb\xbf" + MINIMAL.encode("utf-8"))
    assert load_project(cfg_path).loaded.config.version == 1


def test_non_ascii_text_is_read_as_utf8(tmp_path: Path) -> None:
    text = mutated("type: fake\n", 'type: fake\n    default_reply: "café"\n')
    cfg_path = write_project(tmp_path, text)
    demo = load_project(cfg_path).loaded.config.providers["demo"]
    assert isinstance(demo, FakeProviderConfig)
    assert demo.default_reply == "café"


# --- acceptance lines ---


def test_missing_prompt_gives_one_exact_line(tmp_path: Path) -> None:
    cfg_path = write_project(tmp_path, mutated("prompts/p.yaml", "prompts/missing.yaml"))
    error = load_error(cfg_path)
    assert error.exit_code == 2
    assert len(error.issues) == 1
    assert len(error.lines()) == 1
    expected = (
        f"error: {cfg_path.as_posix()}: suites[0].prompt: "
        'file "prompts/missing.yaml" does not exist. Create the file or correct the path.'
    )
    assert error.lines() == [expected]
    assert str(error) == expected


def test_missing_prompt_line_with_relative_config_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_project(tmp_path, mutated("prompts/p.yaml", "prompts/missing.yaml"))
    monkeypatch.chdir(tmp_path)
    error = load_error(Path("evalpin.yaml"))
    assert error.lines() == [
        "error: evalpin.yaml: suites[0].prompt: "
        'file "prompts/missing.yaml" does not exist. Create the file or correct the path.'
    ]


def test_version_2_gives_exact_line(tmp_path: Path) -> None:
    cfg_path = write_project(tmp_path, mutated("version: 1", "version: 2"))
    error = load_error(cfg_path)
    assert error.exit_code == 2
    assert error.lines() == [
        f"error: {cfg_path.as_posix()}: version: unsupported config version 2; this evalpin reads version 1"
    ]


# --- file level problems ---


def test_missing_config_file(tmp_path: Path) -> None:
    cfg_path = tmp_path / "evalpin.yaml"
    error = load_error(cfg_path)
    issue = single_issue(error)
    assert issue.file == cfg_path.as_posix()
    assert issue.path == ""
    problem = (
        "the file does not exist. Check the path of the config file, "
        "or make an example project with `evalpin init`."
    )
    assert issue.problem == problem
    assert error.lines() == [f"error: {cfg_path.as_posix()}: {problem}"]


def test_config_path_that_is_a_directory(tmp_path: Path) -> None:
    issue = single_issue(load_error(tmp_path))
    assert issue.path == ""
    if sys.platform == "win32":  # it says only that the access is not permitted
        assert issue.problem.startswith("the file cannot be read (Permission denied). ")
    else:
        assert (
            issue.problem
            == "the path is a directory, not a file. Check the path of the config file."
        )


def test_config_path_under_a_file(tmp_path: Path) -> None:
    parent = tmp_path / "not-a-directory"
    parent.write_text("x\n", encoding="utf-8")
    issue = single_issue(load_error(parent / "evalpin.yaml"))
    assert issue.path == ""
    assert issue.problem.startswith("the file does not exist. Check the path of the config file, ")


def test_config_file_that_cannot_be_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_path = write_project(tmp_path, MINIMAL)

    def denied(_self: Path, _mode: str) -> NoReturn:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "open", denied)
    error = load_error(cfg_path)
    assert error.lines() == [
        f"error: {cfg_path.as_posix()}: the file cannot be read (Permission denied). "
        "Check the permissions of the file."
    ]
    assert error.exit_code == 2


def test_invalid_utf8(tmp_path: Path) -> None:
    cfg_path = tmp_path / "evalpin.yaml"
    cfg_path.write_bytes(b"version: \xff\n")
    issue = single_issue(load_error(cfg_path))
    assert issue.file == cfg_path.as_posix()
    assert issue.path == ""
    assert issue.problem == "the file is not valid UTF-8. Save the file as UTF-8."


def test_yaml_syntax_error(tmp_path: Path) -> None:
    cfg_path = write_project(tmp_path, "version: [1\nproviders: {\n")
    error = load_error(cfg_path)
    issue = single_issue(error)
    assert issue.path == ""
    assert issue.problem.startswith("the file is not valid YAML: ")
    assert issue.problem.endswith(". Correct the YAML syntax.")
    assert "\n" not in issue.problem
    assert error.exit_code == 2


@pytest.mark.parametrize("text", ["- a\n- b\n", "", "just text\n", "# only a comment\n"])
def test_top_level_not_a_mapping(tmp_path: Path, text: str) -> None:
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == ""
    assert issue.problem == 'the config must be a YAML mapping with the key "version".'


# --- version ---


def test_version_missing(tmp_path: Path) -> None:
    text = mutated("version: 1\n", "")
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "version"


@pytest.mark.parametrize("number", ["2", "0", "99", "-1"])
def test_version_other_integer(tmp_path: Path, number: str) -> None:
    cfg_path = write_project(tmp_path, mutated("version: 1", f"version: {number}"))
    issue = single_issue(load_error(cfg_path))
    assert issue.path == "version"
    assert issue.problem == f"unsupported config version {number}; this evalpin reads version 1"


def test_version_2_reports_only_the_version(tmp_path: Path) -> None:
    text = mutated("version: 1", "version: 2\nunknown_key: 1").replace("type: fake", "type: nope")
    error = load_error(write_project(tmp_path, text))
    assert [issue.path for issue in error.issues] == ["version"]


@pytest.mark.parametrize("value", ['"1"', "true", "1.0"])
def test_version_wrong_type_is_a_schema_error(tmp_path: Path, value: str) -> None:
    # true and 1.0 are equal to 1 in Python. The version must still be the integer 1.
    issue = single_issue(
        load_error(write_project(tmp_path, mutated("version: 1", f"version: {value}")))
    )
    assert issue.path == "version"
    assert not issue.problem.startswith("unsupported config version")


# --- schema errors ---


@pytest.mark.parametrize(
    ("old", "new", "expected_path"),
    [
        ("version: 1\n", "version: 1\nextra: 1\n", "extra"),
        ("    type: fake\n", "    type: fake\n    colour: red\n", "providers.demo.colour"),
        ("providers:\n", "live:\n  speed: 2\nproviders:\n", "live.speed"),
        ("    model: m1\n", "    model: m1\n    temp: 1\n", "suites[0].temp"),
        (
            "        type: exact\n",
            "        type: exact\n        gate: {target: 0.5}\n",
            "suites[0].graders[0].gate.target",
        ),
        (
            "        type: exact\n",
            "        type: exact\n        options: {lower: true}\n",
            "suites[0].graders[0].options.lower",
        ),
    ],
)
def test_unknown_keys(tmp_path: Path, old: str, new: str, expected_path: str) -> None:
    issue = single_issue(load_error(write_project(tmp_path, mutated(old, new))))
    assert issue.path == expected_path
    assert issue.problem == EXTRA_PROBLEM


def test_unknown_key_grader_has_the_hint_graders(tmp_path: Path) -> None:
    config_path = write_project(tmp_path, mutated("    graders:\n", "    grader:\n"))
    assert load_error(config_path).lines() == [
        f"error: {config_path.as_posix()}: suites[0].graders: Field required",
        f"error: {config_path.as_posix()}: suites[0].grader: "
        "Extra inputs are not permitted; did you mean `graders`?",
    ]


@pytest.mark.parametrize(
    ("old", "new", "expected_path", "hint"),
    [
        ("version: 1\n", "version: 1\nlives: {}\n", "lives", "live"),
        (
            "    type: fake\n",
            "    type: fake\n    default_replies: x\n",
            "providers.demo.default_replies",
            "default_reply",
        ),
        (
            "    type: fake\n",
            "    type: fake\n    rules: [{match: a, reply: b, matches: c}]\n",
            "providers.demo.rules[0].matches",
            "match",
        ),
        ("providers:\n", "live:\n  maxCalls: 2\nproviders:\n", "live.maxCalls", "max_calls"),
        ("    model: m1\n", "    model: m1\n    PARAMS: {}\n", "suites[0].PARAMS", "params"),
        (
            "        type: exact\n",
            "        type: exact\n        gates: {min: 0.5}\n",
            "suites[0].graders[0].gates",
            "gate",
        ),
        (
            "        type: exact\n",
            "        type: exact\n        gate: {maxdrop: 0.5}\n",
            "suites[0].graders[0].gate.maxdrop",
            "max_drop",
        ),
        (
            "        type: exact\n",
            "        type: contains\n        options: {case_fold: true}\n",
            "suites[0].graders[0].options.case_fold",
            "casefold",
        ),
    ],
)
def test_unknown_key_near_a_valid_key_has_a_hint(
    tmp_path: Path, old: str, new: str, expected_path: str, hint: str
) -> None:
    issue = single_issue(load_error(write_project(tmp_path, mutated(old, new))))
    assert issue.path == expected_path
    assert issue.problem == f"{EXTRA_PROBLEM}; did you mean `{hint}`?"


def test_unknown_key_of_a_model_price_has_a_hint(tmp_path: Path) -> None:
    line = "input_per_mtok: 0.10\n"
    text = mutated(line, f"{line}        input_per_tok: 1\n", FULL_EXAMPLE)
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "providers.openai.prices.gpt-6-luna.input_per_tok"
    assert issue.problem == f"{EXTRA_PROBLEM}; did you mean `input_per_mtok`?"


def test_hint_does_not_show_an_option_of_another_grader(tmp_path: Path) -> None:
    # "strip" is an option of the exact grader only.
    text = mutated("type: exact\n", "type: contains\n        options: {strips: true}\n")
    assert single_issue(load_error(write_project(tmp_path, text))).problem == EXTRA_PROBLEM


def test_unknown_key_with_a_command_has_a_hint_on_one_safe_line(tmp_path: Path) -> None:
    text = mutated("    model: m1\n", '    model: m1\n    "graders\\n\\e[2K": 1\n')
    config_path = write_project(tmp_path, text)
    assert load_error(config_path).lines() == [
        f"error: {config_path.as_posix()}: suites[0].graders\\n\\u001b[2K: "
        "Extra inputs are not permitted; did you mean `graders`?"
    ]


def test_model_yaml_bool_is_not_a_string(tmp_path: Path) -> None:
    issue = single_issue(load_error(write_project(tmp_path, mutated("model: m1", "model: true"))))
    assert issue.path == "suites[0].model"


def test_strict_strings_reject_numbers(tmp_path: Path) -> None:
    issue = single_issue(load_error(write_project(tmp_path, mutated("model: m1", "model: 5"))))
    assert issue.path == "suites[0].model"


@pytest.mark.parametrize("name", ["Bad", "1abc", "has_underscore", "a" * 41, '""'])
def test_bad_suite_name(tmp_path: Path, name: str) -> None:
    issue = single_issue(
        load_error(write_project(tmp_path, mutated("name: smoke", f"name: {name}")))
    )
    assert issue.path == "suites[0].name"


def test_good_suite_name_at_maximum_length(tmp_path: Path) -> None:
    name = "a" * 40
    loaded = load_project(write_project(tmp_path, mutated("name: smoke", f"name: {name}"))).loaded
    assert loaded.config.suites[0].name == name


@pytest.mark.parametrize(
    ("old", "new", "path", "characters"),
    [
        ("name: smoke", "name: Smoke", "suites[0].name", 'a to z, 0 to 9, and "-"'),
        ("id: g1", "id: G1", "suites[0].graders[0].id", 'a to z, 0 to 9, and "-"'),
        ("  demo:\n", "  Demo:\n", "providers.Demo", 'a to z, 0 to 9, "_", and "-"'),
    ],
)
def test_a_wrong_name_gives_the_rule_in_words(
    tmp_path: Path, old: str, new: str, path: str, characters: str
) -> None:
    issue = single_issue(load_error(write_project(tmp_path, mutated(old, new))))
    assert (issue.path, issue.problem) == (
        path,
        f"Use only {characters} (no capital letters), 40 characters at most. Start with a letter.",
    )


def test_an_empty_model_of_a_judge_gives_no_pattern(tmp_path: Path) -> None:
    judge = "id: g1\n        provider: demo\n        model: ''\n        options: {rubric: ' ', scale: 5}"
    text = mutated("id: g1", judge).replace("type: exact", "type: llm-rubric")
    error = load_error(write_project(tmp_path, text))
    assert [issue.problem for issue in error.issues] == ["the text is empty. Write a text."] * 2


@pytest.mark.parametrize("grader_id", ["Bad", "x_y", "9x", "a" * 41])
def test_bad_grader_id(tmp_path: Path, grader_id: str) -> None:
    issue = single_issue(load_error(write_project(tmp_path, mutated("id: g1", f"id: {grader_id}"))))
    assert issue.path == "suites[0].graders[0].id"


def test_bad_provider_id_key(tmp_path: Path) -> None:
    text = mutated("  demo:\n", "  Bad_Id:\n").replace("provider: demo", "provider: Bad_Id")
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "providers.Bad_Id"


def test_provider_id_with_underscore_and_hyphen_is_valid(tmp_path: Path) -> None:
    text = mutated("  demo:\n", "  my_demo-1:\n").replace("provider: demo", "provider: my_demo-1")
    loaded = load_project(write_project(tmp_path, text)).loaded
    assert "my_demo-1" in loaded.config.providers


def test_unknown_provider_type(tmp_path: Path) -> None:
    issue = single_issue(
        load_error(write_project(tmp_path, mutated("type: fake", "type: anthropic")))
    )
    assert issue.path == "providers.demo"
    assert "anthropic" in issue.problem


def test_fake_rule_missing_reply(tmp_path: Path) -> None:
    text = mutated("    type: fake\n", '    type: fake\n    rules:\n      - {match: "x"}\n')
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "providers.demo.rules[0].reply"


def test_openai_compatible_missing_base_url(tmp_path: Path) -> None:
    text = (
        mutated(
            "    type: fake\n",
            "    type: openai-compatible\n    api_key_env: OPENAI_API_KEY\n",
        )
        .replace("  demo:", "  openai:")
        .replace("provider: demo", "provider: openai")
    )
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "providers.openai.base_url"


def test_openai_compatible_missing_api_key_env(tmp_path: Path) -> None:
    text = mutated(
        "    type: fake\n",
        "    type: openai-compatible\n    base_url: https://example.test/v1\n",
    )
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "providers.demo.api_key_env"


def test_negative_price_is_rejected(tmp_path: Path) -> None:
    text = mutated(
        "    type: fake\n",
        "    type: openai-compatible\n"
        "    base_url: https://example.test/v1\n"
        "    api_key_env: KEY\n"
        "    prices:\n"
        "      gpt:\n"
        "        input_per_mtok: -1\n"
        "        output_per_mtok: 1\n",
    )
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "providers.demo.prices.gpt.input_per_mtok"


@pytest.mark.parametrize("grader_type", ["rubric", "Regex", "Exact", "1", "[exact]"])
def test_unknown_grader_type(tmp_path: Path, grader_type: str) -> None:
    text = mutated("type: exact", f"type: {grader_type}")
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "suites[0].graders[0].type"
    assert issue.problem == "Input should be 'exact', 'contains', 'regex' or 'llm-rubric'"


def test_grader_that_is_not_a_mapping(tmp_path: Path) -> None:
    text = mutated("      - id: g1\n        type: exact\n", "      - exact\n")
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "suites[0].graders[0]"


def test_missing_grader_type(tmp_path: Path) -> None:
    issue = single_issue(load_error(write_project(tmp_path, mutated("        type: exact\n", ""))))
    assert issue.path == "suites[0].graders[0].type"
    assert issue.problem == "Field required"


def test_contains_grader_with_its_defaults_and_its_option(tmp_path: Path) -> None:
    text = mutated("type: exact", "type: contains")
    grader = load_project(write_project(tmp_path, text)).loaded.config.suites[0].graders[0]
    assert isinstance(grader, ContainsGraderConfig)
    assert grader.options == ContainsOptions(casefold=False)
    text = mutated("type: exact", "type: contains\n        options: {casefold: true}")
    grader = load_project(write_project(tmp_path, text)).loaded.config.suites[0].graders[0]
    assert grader.options == ContainsOptions(casefold=True)


@pytest.mark.parametrize("option", ["strip", "collapse_whitespace", "case_sensitive"])
def test_contains_refuses_the_options_of_other_graders(tmp_path: Path, option: str) -> None:
    text = mutated("type: exact", f"type: contains\n        options: {{{option}: true}}")
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == f"suites[0].graders[0].options.{option}"


@pytest.mark.parametrize(
    ("value", "key"), [("1.5", "min"), ("-0.1", "min"), ("1.5", "max_drop"), ("-0.1", "max_drop")]
)
def test_gate_out_of_range(tmp_path: Path, value: str, key: str) -> None:
    text = mutated(
        "        type: exact\n", f"        type: exact\n        gate: {{{key}: {value}}}\n"
    )
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == f"suites[0].graders[0].gate.{key}"


@pytest.mark.parametrize("value", ["0", "1"])
def test_gate_boundaries_are_valid(tmp_path: Path, value: str) -> None:
    text = mutated(
        "        type: exact\n", f"        type: exact\n        gate: {{min: {value}}}\n"
    )
    loaded = load_project(write_project(tmp_path, text)).loaded
    gate = loaded.config.suites[0].graders[0].gate
    assert gate is not None
    assert gate.min == float(value)
    assert gate.max_drop is None


@pytest.mark.parametrize(
    ("line", "expected_path"),
    [
        ("max_cost_usd: 0", "live.max_cost_usd"),
        ("max_cost_usd: -1", "live.max_cost_usd"),
        ("max_calls: 0", "live.max_calls"),
        ("max_calls: 1.5", "live.max_calls"),
        ("max_calls: true", "live.max_calls"),
        ("max_calls: 1.0", "live.max_calls"),
        ("retries: -1", "live.retries"),
        ("retries: 11", "live.retries"),
        ("retries: 1.0", "live.retries"),
        ("retries: true", "live.retries"),
    ],
)
def test_live_limits_are_rejected(tmp_path: Path, line: str, expected_path: str) -> None:
    text = mutated("providers:\n", f"live:\n  {line}\nproviders:\n")
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == expected_path


def test_live_values_that_are_valid(tmp_path: Path) -> None:
    text = mutated(
        "providers:\n", "live:\n  max_cost_usd: 0.5\n  max_calls: 1\n  timeout_s: 2.5\nproviders:\n"
    )
    live = load_project(write_project(tmp_path, text)).loaded.config.live
    assert isinstance(live.max_cost_usd, Decimal)
    assert live.max_cost_usd == Decimal("0.5")
    assert live.max_calls == 1
    assert live.timeout_s == 2.5


def test_several_schema_errors_are_all_reported_in_one_error(tmp_path: Path) -> None:
    text = mutated("model: m1", "model: 5").replace("id: g1", "id: Bad")
    error = load_error(write_project(tmp_path, text))
    assert {issue.path for issue in error.issues} == {"suites[0].model", "suites[0].graders[0].id"}


# --- cross-field rules ---


def test_duplicate_suite_name(tmp_path: Path) -> None:
    second = (
        "  - name: smoke\n"
        "    provider: demo\n"
        "    model: m1\n"
        "    prompt: prompts/p.yaml\n"
        "    cases: cases/c.jsonl\n"
        "    graders:\n"
        "      - id: g1\n"
        "        type: exact\n"
    )
    error = load_error(write_project(tmp_path, MINIMAL + second))
    issue = single_issue(error)
    assert issue.path == "suites[1].name"
    assert issue.problem == 'duplicate name "smoke". Use a unique name.'


def test_unknown_provider(tmp_path: Path) -> None:
    issue = single_issue(
        load_error(write_project(tmp_path, mutated("provider: demo", "provider: nope")))
    )
    assert issue.path == "suites[0].provider"
    assert issue.problem == 'unknown provider "nope". Use a key of "providers".'


def test_duplicate_grader_id(tmp_path: Path) -> None:
    text = MINIMAL + "      - id: g1\n        type: exact\n"
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "suites[0].graders[1].id"
    assert issue.problem == 'duplicate id "g1". Use a unique id.'


def test_same_grader_id_in_different_suites_is_valid(tmp_path: Path) -> None:
    second = MINIMAL.split("suites:\n")[1].replace("name: smoke", "name: other")
    loaded = load_project(write_project(tmp_path, MINIMAL + second)).loaded
    assert [suite.name for suite in loaded.config.suites] == ["smoke", "other"]


def test_missing_cases_file(tmp_path: Path) -> None:
    cfg_path = write_project(tmp_path, mutated("cases/c.jsonl", "cases/none.jsonl"))
    issue = single_issue(load_error(cfg_path))
    assert issue.path == "suites[0].cases"
    assert issue.problem == (
        'file "cases/none.jsonl" does not exist. Create the file or correct the path.'
    )


def test_prompt_that_is_a_directory_is_reported(tmp_path: Path) -> None:
    cfg_path = write_project(tmp_path, MINIMAL, ("cases/c.jsonl",))
    (tmp_path / "prompts" / "p.yaml").mkdir(parents=True)
    issue = single_issue(load_error(cfg_path))
    assert issue.path == "suites[0].prompt"
    assert issue.problem == '"prompts/p.yaml" is not a file. Use the path of a file.'


def test_missing_prompt_and_duplicate_grader_id_are_both_reported(tmp_path: Path) -> None:
    text = (
        mutated("prompts/p.yaml", "prompts/missing.yaml") + "      - id: g1\n        type: exact\n"
    )
    error = load_error(write_project(tmp_path, text))
    assert error.exit_code == 2
    assert [issue.path for issue in error.issues] == ["suites[0].graders[1].id", "suites[0].prompt"]
    assert len(error.lines()) == 2


def test_cross_field_issue_order(tmp_path: Path) -> None:
    text = (
        MINIMAL.replace("prompts/p.yaml", "prompts/missing.yaml") + "  - name: smoke\n"
        "    provider: nope\n"
        "    model: m1\n"
        "    prompt: prompts/gone.yaml\n"
        "    cases: cases/gone.jsonl\n"
        "    graders:\n"
        "      - id: g1\n"
        "        type: exact\n"
        "      - id: g1\n"
        "        type: exact\n"
    )
    error = load_error(write_project(tmp_path, text, ("cases/c.jsonl",)))
    assert [issue.path for issue in error.issues] == [
        "suites[0].prompt",
        "suites[1].name",
        "suites[1].provider",
        "suites[1].graders[1].id",
        "suites[1].prompt",
        "suites[1].cases",
    ]


def test_schema_errors_stop_before_cross_field_rules(tmp_path: Path) -> None:
    text = mutated("model: m1", "model: 5").replace("prompts/p.yaml", "prompts/missing.yaml")
    error = load_error(write_project(tmp_path, text))
    assert [issue.path for issue in error.issues] == ["suites[0].model"]


# --- ConfigIssue and ConfigError ---


def test_issue_render_with_path() -> None:
    issue = ConfigIssue(file="a.yaml", path="suites[0].name", problem="bad")
    assert issue.render() == "error: a.yaml: suites[0].name: bad"


def test_issue_render_without_path() -> None:
    issue = ConfigIssue(file="a.yaml", path="", problem="bad")
    assert issue.render() == "error: a.yaml: bad"


def test_issue_is_frozen() -> None:
    issue = ConfigIssue(file="a.yaml", path="", problem="bad")
    with pytest.raises(dataclasses.FrozenInstanceError):
        issue.problem = "other"  # type: ignore[misc]  # frozen dataclass: the test proves the error


def test_error_without_issues_is_a_value_error() -> None:
    with pytest.raises(ValueError):  # noqa: PT011  # the spec gives no message text
        ConfigError([])


def test_error_lines_and_str() -> None:
    first = ConfigIssue(file="a.yaml", path="x", problem="one")
    second = ConfigIssue(file="a.yaml", path="", problem="two")
    error = ConfigError([first, second])
    assert error.exit_code == 2
    assert ConfigError.exit_code == 2
    assert error.issues == (first, second)
    assert error.lines() == ["error: a.yaml: x: one", "error: a.yaml: two"]
    assert str(error) == "error: a.yaml: x: one\nerror: a.yaml: two"
    assert isinstance(error, Exception)


# --- format_loc ---


@pytest.mark.parametrize(
    ("loc", "expected"),
    [
        (("suites", 0, "graders", 1, "id"), "suites[0].graders[1].id"),
        (("suites", 0, "graders", 1, "contains", "id"), "suites[0].graders[1].id"),
        (
            ("suites", 0, "graders", 1, "exact", "options", "exact"),
            "suites[0].graders[1].options.exact",
        ),
        (("suites", 0, "params", "graders", "exact"), "suites[0].params.graders.exact"),
        (("providers", "demo", "fake", "rules", 0, "match"), "providers.demo.rules[0].match"),
        (
            ("providers", "oa", "openai-compatible", "base_url"),
            "providers.oa.base_url",
        ),
        (("providers", "Bad", "[key]"), "providers.Bad"),
        ((), ""),
        (("version",), "version"),
        (("suites", 0), "suites[0]"),
        (("suites", 0, "params", "fake"), "suites[0].params.fake"),
        ((True,), "True"),
        (("providers", None), "providers.None"),
    ],
)
def test_format_loc(loc: tuple[object, ...], expected: str) -> None:
    assert format_loc(loc) == expected  # type: ignore[arg-type]  # tests pass odd elements


# --- money is Decimal ---

OPENAI_PRICE_BASE = textwrap.dedent(
    """\
    version: 1
    providers:
      openai:
        type: openai-compatible
        base_url: https://example.test/v1
        api_key_env: KEY
        prices:
          gpt-6-luna:
            input_per_mtok: {value}
            output_per_mtok: 1
    suites:
      - name: smoke
        provider: openai
        model: gpt-6-luna
        prompt: prompts/p.yaml
        cases: cases/c.jsonl
        graders:
          - id: g1
            type: exact
    """
)
PRICE_PATH = "providers.openai.prices.gpt-6-luna.input_per_mtok"


def test_integer_price_becomes_decimal(tmp_path: Path) -> None:
    text = OPENAI_PRICE_BASE.format(value="2")
    provider = load_project(write_project(tmp_path, text)).loaded.config.providers["openai"]
    assert isinstance(provider, OpenAICompatibleProviderConfig)
    price = provider.prices["gpt-6-luna"]
    assert isinstance(price.input_per_mtok, Decimal)
    assert price.input_per_mtok == Decimal("2")
    assert isinstance(price.output_per_mtok, Decimal)
    assert price.output_per_mtok == Decimal("1")


def test_integer_max_cost_becomes_decimal(tmp_path: Path) -> None:
    text = mutated("providers:\n", "live:\n  max_cost_usd: 2\nproviders:\n")
    cap = load_project(write_project(tmp_path, text)).loaded.config.live.max_cost_usd
    assert isinstance(cap, Decimal)
    assert cap == Decimal("2")


@pytest.mark.parametrize("value", ['"0.10"', "true", "false", "[1]"])
def test_price_that_is_not_a_number(tmp_path: Path, value: str) -> None:
    text = OPENAI_PRICE_BASE.format(value=value)
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == PRICE_PATH


def test_negative_decimal_price(tmp_path: Path) -> None:
    text = OPENAI_PRICE_BASE.format(value="-0.5")
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == PRICE_PATH


@pytest.mark.parametrize("value", ['"1.0"', "true"])
def test_max_cost_that_is_not_a_number(tmp_path: Path, value: str) -> None:
    text = mutated("providers:\n", f"live:\n  max_cost_usd: {value}\nproviders:\n")
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "live.max_cost_usd"


def test_max_cost_zero_is_rejected(tmp_path: Path) -> None:
    text = mutated("providers:\n", "live:\n  max_cost_usd: 0.0\nproviders:\n")
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "live.max_cost_usd"


# --- review fixes ---


def test_prompt_path_too_long_is_reported_as_missing(tmp_path: Path) -> None:
    cfg_path = write_project(tmp_path, mutated("prompts/p.yaml", "a" * 5000))
    issue = single_issue(load_error(cfg_path))
    assert issue.path == "suites[0].prompt"
    assert issue.problem == (
        f'file "{"a" * 5000}" does not exist. Create the file or correct the path.'
    )


def test_deeply_nested_yaml_is_reported(tmp_path: Path) -> None:
    text = "version: 1\nx: " + "[" * 5000 + "]" * 5000
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == ""
    # The file and the first 63 brackets are the 64 permitted levels.
    assert issue.problem == (
        "line 2, column 67: the file is nested too deeply. Use at most 64 nested levels."
    )


@pytest.mark.parametrize("value", ["0", "-5"])
def test_timeout_that_is_not_positive_and_finite(tmp_path: Path, value: str) -> None:
    text = mutated("providers:\n", f"live:\n  timeout_s: {value}\nproviders:\n")
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "live.timeout_s"


@pytest.mark.parametrize("value", ["2147484", "2147483.5", "1.0e+10", "1.0e+300"])
def test_timeout_that_is_too_large(tmp_path: Path, value: str) -> None:
    """The system cannot wait longer. Before, ``record`` stopped with exit 70."""
    text = mutated("providers:\n", f"live:\n  timeout_s: {value}\nproviders:\n")
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == "live.timeout_s"
    assert issue.problem == "Input should be less than or equal to 2147483"


def test_largest_timeout_is_valid(tmp_path: Path) -> None:
    text = mutated("providers:\n", "live:\n  timeout_s: 2147483\nproviders:\n")
    timeout = load_project(write_project(tmp_path, text)).loaded.config.live.timeout_s
    assert timeout == 2147483
    with socket.socket() as unconnected:  # the system accepts it
        unconnected.settimeout(timeout)


def test_small_timeout_is_valid(tmp_path: Path) -> None:
    text = mutated("providers:\n", "live:\n  timeout_s: 0.5\nproviders:\n")
    assert load_project(write_project(tmp_path, text)).loaded.config.live.timeout_s == 0.5


def test_user_text_stays_on_one_line(tmp_path: Path) -> None:
    cfg_path = write_project(tmp_path, mutated("provider: demo", 'provider: "a\\nb"'))
    error = load_error(cfg_path)
    issue = single_issue(error)
    assert issue.problem == 'unknown provider "a\\nb". Use a key of "providers".'
    assert all("\n" not in line for line in error.lines())


def test_price_that_is_a_string_gives_the_plain_message(tmp_path: Path) -> None:
    text = OPENAI_PRICE_BASE.format(value='"0.10"')
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.problem == "Input should be a valid number"


def test_version_true_gives_the_plain_message(tmp_path: Path) -> None:
    issue = single_issue(
        load_error(write_project(tmp_path, mutated("version: 1", "version: true")))
    )
    assert issue.problem == "Input should be 1"


JUDGE = """\
      - id: tone
        type: llm-rubric
        provider: demo
        model: judge-1
        params: {temperature: 0}
        options: {rubric: 'Is it polite?'}
"""


def test_rubric_grader_with_its_defaults(tmp_path: Path) -> None:
    grader = (
        load_project(write_project(tmp_path, MINIMAL + JUDGE)).loaded.config.suites[0].graders[1]
    )
    assert isinstance(grader, LlmRubricGraderConfig)
    assert (grader.provider, grader.model, grader.options.scale) == ("demo", "judge-1", 5)
    assert grader.params == {"temperature": 0}


@pytest.mark.parametrize(
    ("old", "new", "path"),
    [
        ("provider: demo", "provider: other", "provider"),
        ("provider: demo", "provider: ''", "provider"),
        ("        provider: demo\n", "", "provider"),
        ("model: judge-1", "model: ''", "model"),
        ("model: judge-1", "model: ' '", "model"),
        ("        model: judge-1\n", "", "model"),
        ("{temperature: 0}", "{'n': 2}", "params.n"),
        ("{temperature: 0}", "{stream: true}", "params.stream"),
        ("{temperature: 0}", "{tools: []}", "params.tools"),
        ("{temperature: 0}", "{service_tier: flex}", "params.service_tier"),
        ("{temperature: 0}", "{model: x}", "params.model"),
        ("{temperature: 0}", "{messages: []}", "params.messages"),
        ("{temperature: 0}", "{max_tokens: '9'}", "params.max_tokens"),
        ("{rubric: 'Is it polite?'}", "{rubric: ' '}", "options.rubric"),
        ("{rubric: 'Is it polite?'}", "{scale: 5}", "options.rubric"),
        ("        options: {rubric: 'Is it polite?'}\n", "", "options"),
        ("polite?'}", "polite?', scale: 1}", "options.scale"),
        ("polite?'}", "polite?', scale: 11}", "options.scale"),
        ("polite?'}", "polite?', scale: true}", "options.scale"),
        ("polite?'}", "polite?', pass_at: 1}", "options.pass_at"),
        ("polite?'}", "polite?', pass_at: 6}", "options.pass_at"),  # the scale is 5
        ("polite?'}", "polite?', scale: 3, pass_at: 4}", "options.pass_at"),
        ("polite?'}", "polite?', scale: 10, pass_at: 11}", "options.pass_at"),
        ("polite?'}", "polite?', pass_at: true}", "options.pass_at"),
        ("polite?'}", "polite?', pass_at: 4.0}", "options.pass_at"),
        ("id: tone", "id: g1", "id"),
        ("id: tone", "id: con", "id"),
        ("id: tone", "id: a.b", "id"),
    ],
)
def test_the_rules_of_a_judge(tmp_path: Path, old: str, new: str, path: str) -> None:
    """Only the judge has the problem, and the suite is correct."""
    assert JUDGE.count(old) == 1
    text = MINIMAL + JUDGE.replace(old, new)
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.path == f"suites[0].graders[1].{path}"


def test_pass_at_above_the_scale_has_a_clear_message(tmp_path: Path) -> None:
    text = MINIMAL + JUDGE.replace("polite?'}", "polite?', scale: 3, pass_at: 4}")
    issue = single_issue(load_error(write_project(tmp_path, text)))
    assert issue.problem == (
        "`pass_at` is above `scale`, so no grade can pass. Correct one of them."
    )


def test_pass_at_can_be_equal_to_the_scale_and_has_no_default(tmp_path: Path) -> None:
    for options, expected in ((", scale: 3, pass_at: 3}", 3), ("}", None)):
        text = MINIMAL + JUDGE.replace("polite?'}", "polite?'" + options)
        grader = load_project(write_project(tmp_path, text)).loaded.config.suites[0].graders[1]
        assert grader.type == "llm-rubric"
        assert grader.options.pass_at == expected
