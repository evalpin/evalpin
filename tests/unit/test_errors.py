"""Tests for evalpin.errors (contract C3). Golden strings come from the spec text."""

from __future__ import annotations

import ast
import dataclasses
import itertools
import sys
from importlib.metadata import PackageNotFoundError
from pathlib import Path

import pytest

from evalpin import errors
from evalpin.errors import (
    INTERRUPTED_EXIT_CODE,
    BaseRefError,
    BudgetExceeded,
    CliUsageError,
    ConfigError,
    ConfigIssue,
    EvalpinError,
    ExitCode,
    Findings,
    InternalError,
    KeyMaterialError,
    LiveRulesError,
    PathSafetyError,
    ProviderFailure,
    TemplateError,
    UsageError,
    error_lines,
    exit_code,
    internal_error_line,
)

ISSUES_URL = "https://github.com/evalpin/evalpin/issues"
FETCH_FIX = (
    'Use "fetch-depth: 0" in actions/checkout, or run: '
    "git fetch --no-tags --depth=1 origin +refs/heads/main:refs/remotes/origin/main"
)

# ---------------------------------------------------------------- ExitCode

EXIT_CODE_TABLE: list[tuple[str, int]] = [
    ("OK", 0),
    ("GATE_FAILED", 1),
    ("USAGE_ERROR", 2),
    ("STALE", 3),
    ("BUDGET_EXCEEDED", 4),
    ("PROVIDER_ERROR", 5),
    ("INTERNAL_ERROR", 70),
]


@pytest.mark.parametrize(("name", "value"), EXIT_CODE_TABLE)
def test_exit_code_member_value(name: str, value: int) -> None:
    assert ExitCode[name] == value
    assert int(ExitCode[name]) == value


def test_exit_code_members_are_exactly_seven() -> None:
    assert {member.name for member in ExitCode} == {name for name, _ in EXIT_CODE_TABLE}
    assert len(ExitCode) == 7


def test_interrupted_exit_code_is_not_a_member() -> None:
    assert INTERRUPTED_EXIT_CODE == 130
    assert 130 not in {int(member) for member in ExitCode}


# ---------------------------------------------------------------- exit_code()

ROWS: list[tuple[dict[str, bool], ExitCode]] = [
    ({}, ExitCode.OK),
    ({"gate_failed": True}, ExitCode.GATE_FAILED),
    ({"stale": True}, ExitCode.STALE),
    ({"score_file_mismatch": True}, ExitCode.STALE),
    ({"stale": True, "gate_failed": True}, ExitCode.STALE),
    ({"score_file_mismatch": True, "gate_failed": True}, ExitCode.STALE),
    ({"budget": True}, ExitCode.BUDGET_EXCEEDED),
    ({"budget": True, "stale": True}, ExitCode.BUDGET_EXCEEDED),
    ({"budget": True, "gate_failed": True}, ExitCode.BUDGET_EXCEEDED),
    ({"provider": True}, ExitCode.PROVIDER_ERROR),
    ({"provider": True, "budget": True}, ExitCode.PROVIDER_ERROR),
    ({"provider": True, "stale": True, "gate_failed": True}, ExitCode.PROVIDER_ERROR),
    ({"internal": True}, ExitCode.INTERNAL_ERROR),
    ({"internal": True, "provider": True}, ExitCode.INTERNAL_ERROR),
    ({"internal": True, "budget": True, "stale": True}, ExitCode.INTERNAL_ERROR),
    ({"usage": True}, ExitCode.USAGE_ERROR),
    (
        {
            "usage": True,
            "internal": True,
            "provider": True,
            "budget": True,
            "stale": True,
            "score_file_mismatch": True,
            "gate_failed": True,
        },
        ExitCode.USAGE_ERROR,
    ),
    ({"usage": True, "internal": True}, ExitCode.USAGE_ERROR),
]


@pytest.mark.parametrize(("flags", "expected"), ROWS)
def test_exit_code_rows(flags: dict[str, bool], expected: ExitCode) -> None:
    assert exit_code(Findings(**flags)) is expected


def test_findings_is_frozen_and_keyword_only() -> None:
    findings = Findings(stale=True)
    with pytest.raises(AttributeError):
        findings.stale = False  # type: ignore[misc]
    with pytest.raises(TypeError):
        Findings(True)  # type: ignore[call-arg]


FIELDS = (
    "usage",
    "internal",
    "provider",
    "budget",
    "stale",
    "score_file_mismatch",
    "gate_failed",
)

# Literal precedence list: the first row with a present field wins.
PRECEDENCE: list[tuple[tuple[str, ...], ExitCode]] = [
    (("usage",), ExitCode.USAGE_ERROR),
    (("internal",), ExitCode.INTERNAL_ERROR),
    (("provider",), ExitCode.PROVIDER_ERROR),
    (("budget",), ExitCode.BUDGET_EXCEEDED),
    (("stale", "score_file_mismatch"), ExitCode.STALE),
    (("gate_failed",), ExitCode.GATE_FAILED),
]


def _expected(flags: dict[str, bool]) -> ExitCode:
    for names, code in PRECEDENCE:
        if any(flags[name] for name in names):
            return code
    return ExitCode.OK


def test_exit_code_all_128_combinations() -> None:
    seen = 0
    for values in itertools.product((False, True), repeat=len(FIELDS)):
        flags = dict(zip(FIELDS, values, strict=True))
        assert exit_code(Findings(**flags)) is _expected(flags), flags
        seen += 1
    assert seen == 2**7


# ---------------------------------------------------------------- hierarchy

USAGE_SUBCLASSES: list[type[EvalpinError]] = [
    CliUsageError,
    ConfigError,
    TemplateError,
    BaseRefError,
    LiveRulesError,
    PathSafetyError,
    KeyMaterialError,
]


def test_hierarchy_relations() -> None:
    assert issubclass(EvalpinError, Exception)
    assert issubclass(UsageError, EvalpinError)
    for cls in USAGE_SUBCLASSES:
        assert issubclass(cls, UsageError)
    assert issubclass(BudgetExceeded, EvalpinError)
    assert not issubclass(BudgetExceeded, UsageError)
    assert issubclass(ProviderFailure, EvalpinError)
    assert not issubclass(ProviderFailure, UsageError)
    assert issubclass(InternalError, Exception)
    assert not issubclass(InternalError, EvalpinError)


EXIT_CODES_BY_CLASS: list[tuple[type[Exception], ExitCode]] = [
    (EvalpinError, ExitCode.INTERNAL_ERROR),
    (UsageError, ExitCode.USAGE_ERROR),
    (CliUsageError, ExitCode.USAGE_ERROR),
    (ConfigError, ExitCode.USAGE_ERROR),
    (TemplateError, ExitCode.USAGE_ERROR),
    (BaseRefError, ExitCode.USAGE_ERROR),
    (LiveRulesError, ExitCode.USAGE_ERROR),
    (PathSafetyError, ExitCode.USAGE_ERROR),
    (KeyMaterialError, ExitCode.USAGE_ERROR),
    (BudgetExceeded, ExitCode.BUDGET_EXCEEDED),
    (ProviderFailure, ExitCode.PROVIDER_ERROR),
    (InternalError, ExitCode.INTERNAL_ERROR),
]


@pytest.mark.parametrize(("cls", "expected"), EXIT_CODES_BY_CLASS)
def test_class_exit_code(cls: type[Exception], expected: ExitCode) -> None:
    assert getattr(cls, "exit_code") is expected  # noqa: B009


def test_no_hook_error() -> None:
    assert not hasattr(errors, "HookError")


def test_internal_error_is_plain_exception() -> None:
    exc = InternalError("boom")
    assert str(exc) == "boom"
    assert exc.exit_code is ExitCode.INTERNAL_ERROR


def test_provider_failure_keeps_cause() -> None:
    cause = RuntimeError("503 from provider")
    failure = ProviderFailure("provider call failed", cause=cause, where="suite qa", why="HTTP 503")
    assert failure.cause is cause
    assert failure.what == "provider call failed"
    assert failure.where == "suite qa"
    assert failure.why == "HTTP 503"
    assert failure.fix is None
    assert error_lines(failure) == ["error: suite qa: provider call failed. HTTP 503."]


def test_attributes_are_kept() -> None:
    exc = TemplateError(
        "undefined variable", where='case "qa/q-003"', why="No such key", fix="Add it"
    )
    assert (exc.what, exc.where, exc.why, exc.fix) == (
        "undefined variable",
        'case "qa/q-003"',
        "No such key",
        "Add it",
    )


# ---------------------------------------------------------------- rendering


def test_render_config_issue_example() -> None:
    # 03 section 8.4, first example. The problem text holds the fix (D-CTO-04).
    exc = ConfigError(
        [
            ConfigIssue(
                file="evalpin.yaml",
                path="suites[0].graders[1].id",
                problem='duplicate id "exact-answer". Use a unique id.',
            )
        ]
    )
    assert error_lines(exc) == [
        'error: evalpin.yaml: suites[0].graders[1].id: duplicate id "exact-answer". '
        "Use a unique id."
    ]


def test_config_issue_render_with_path() -> None:
    issue = ConfigIssue(file="a.yaml", path="suites[0].name", problem="bad")
    assert issue.render() == "error: a.yaml: suites[0].name: bad"


def test_config_issue_render_without_path() -> None:
    issue = ConfigIssue(file="a.yaml", path="", problem="bad")
    assert issue.render() == "error: a.yaml: bad"


def test_config_issue_takes_positional_fields_and_adds_no_period() -> None:
    issue = ConfigIssue("evalpin.yaml", "version", "unsupported config version 2; use version 1")
    assert issue.render() == (
        "error: evalpin.yaml: version: unsupported config version 2; use version 1"
    )


def test_config_issue_is_frozen() -> None:
    issue = ConfigIssue(file="a.yaml", path="", problem="bad")
    with pytest.raises(dataclasses.FrozenInstanceError):
        issue.problem = "other"  # type: ignore[misc]  # frozen dataclass: the test proves the error


def test_config_issue_render_is_one_line() -> None:
    issue = ConfigIssue(file="a\nb.yaml", path="x\r\ny", problem="one\rtwo\nthree")
    assert issue.render() == "error: a b.yaml: x y: one two three"


def test_render_base_ref_example() -> None:
    exc = BaseRefError(
        'base ref "origin/main" not found', why="The clone is shallow", fix=FETCH_FIX
    )
    expected = (
        'error: base ref "origin/main" not found. The clone is shallow. '
        'Use "fetch-depth: 0" in actions/checkout, or run: '
        "git fetch --no-tags --depth=1 origin +refs/heads/main:refs/remotes/origin/main"
    )
    assert error_lines(exc) == [expected]
    assert str(exc) == expected


def test_config_error_two_issues_in_order() -> None:
    first = ConfigIssue(file="evalpin.yaml", path="suites[0].id", problem="missing id")
    second = ConfigIssue(file="cases/qa.jsonl", path="line 7", problem="bad JSON. Fix it.")
    exc = ConfigError([first, second])
    assert error_lines(exc) == [
        "error: evalpin.yaml: suites[0].id: missing id",
        "error: cases/qa.jsonl: line 7: bad JSON. Fix it.",
    ]
    assert exc.lines() == error_lines(exc)
    assert str(exc) == (
        "error: evalpin.yaml: suites[0].id: missing id\n"
        "error: cases/qa.jsonl: line 7: bad JSON. Fix it."
    )
    assert exc.issues == (first, second)
    assert exc.exit_code == 2


def test_config_error_empty_raises_value_error() -> None:
    with pytest.raises(ValueError, match="at least one issue"):
        ConfigError([])


def test_config_error_what_and_where_come_from_first_issue() -> None:
    exc = ConfigError(
        [
            ConfigIssue(file="a.yaml", path="x.y", problem="first problem"),
            ConfigIssue(file="b.yaml", path="", problem="second problem"),
        ]
    )
    assert exc.what == "first problem"
    assert exc.where == "a.yaml: x.y"
    assert exc.fix is None
    assert exc.why is None


def test_config_issue_without_path_shows_only_file() -> None:
    exc = ConfigError([ConfigIssue(file="evalpin.yaml", path="", problem="file not found")])
    assert exc.where == "evalpin.yaml"
    assert error_lines(exc) == ["error: evalpin.yaml: file not found"]


@pytest.mark.parametrize(
    ("what", "why", "expected"),
    [
        ("bad", "worse", "error: bad. worse."),
        ("bad.", "worse.", "error: bad. worse."),
        ("bad!", "worse?", "error: bad! worse?"),
        ("bad  \t", "worse \n", "error: bad. worse."),
    ],
)
def test_punctuation_for_what_and_why(what: str, why: str, expected: str) -> None:
    assert error_lines(UsageError(what, why=why)) == [expected]


def test_fix_is_used_as_written() -> None:
    assert error_lines(UsageError("bad", fix="run: make it")) == ["error: bad. run: make it"]
    assert error_lines(UsageError("bad", fix="Do this.")) == ["error: bad. Do this."]


def test_where_is_not_punctuated() -> None:
    assert error_lines(UsageError("bad", where="evalpin.yaml")) == ["error: evalpin.yaml: bad."]


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({}, "error: bad."),
        ({"where": None, "why": None, "fix": None}, "error: bad."),
        ({"where": "", "why": "", "fix": ""}, "error: bad."),
        ({"why": "   "}, "error: bad."),
        ({"fix": "Fix"}, "error: bad. Fix"),
        ({"where": "w", "fix": "Fix"}, "error: w: bad. Fix"),
    ],
)
def test_empty_parts_are_left_out(kwargs: dict[str, str | None], expected: str) -> None:
    assert error_lines(UsageError("bad", **kwargs)) == [expected]


def test_empty_what_with_where() -> None:
    assert error_lines(UsageError("", where="w", why="Because")) == ["error: w. Because."]


def test_newlines_become_spaces() -> None:
    exc = UsageError("a\r\nb\rc\nd", where="w\n1", why="x\ny", fix="f\r\ng")
    assert error_lines(exc) == ["error: w 1: a b c d. x y. f g"]
    assert "\n" not in str(exc)


def test_str_is_the_rendered_lines() -> None:
    exc = BudgetExceeded("estimate is above the cap", why="Cap is 1 USD")
    assert str(exc) == "error: estimate is above the cap. Cap is 1 USD."
    assert error_lines(exc) == ["error: estimate is above the cap. Cap is 1 USD."]


# ---------------------------------------------------------------- control characters


def test_control_characters_are_escaped_in_the_error_line() -> None:
    exc = UsageError("a\x1bb\tc\x7fd\x85e")
    assert error_lines(exc) == [r"error: a\x1bb c\x7fd\x85e."]


def test_control_characters_are_escaped_in_every_part() -> None:
    exc = UsageError("a\x07", where="w\x1b", why="y\x00", fix="f\x9f")
    assert error_lines(exc) == [r"error: w\x1b: a\x07. y\x00. f\x9f"]


def test_config_issue_render_escapes_control_characters() -> None:
    issue = ConfigIssue(file="a\x1b.yaml", path="p\x07", problem="bad\x7f\tvalue")
    assert issue.render() == r"error: a\x1b.yaml: p\x07: bad\x7f value"


def test_internal_error_line_escapes_control_characters() -> None:
    line = internal_error_line(RuntimeError("x\x1b[31m\tred"))
    assert line.startswith(r"internal error: RuntimeError: x\x1b[31m red. This is a bug")
    assert "\x1b" not in line


@pytest.mark.parametrize("text", ["caf\u00e9", "\u65e5\u672c", "\u00a0 ok", "\U0001f600"])
def test_other_characters_stay_unchanged(text: str) -> None:
    assert error_lines(UsageError(text)) == [f"error: {text}."]


# Golden values from the rule: Cf, Zl and Zp become \uXXXX, or \UXXXXXXXX above U+FFFF.
INVISIBLE: list[tuple[str, str]] = [
    ("\u202e", "\\u202e"),  # bidi override (Cf)
    ("\u2028", "\\u2028"),  # line separator (Zl)
    ("\u2029", "\\u2029"),  # paragraph separator (Zp)
    ("\u200b", "\\u200b"),  # zero width space (Cf)
    ("\ufeff", "\\ufeff"),  # byte order mark (Cf)
    ("\U000e0001", "\\U000e0001"),  # language tag (Cf, above U+FFFF)
]


@pytest.mark.parametrize(("char", "escaped"), INVISIBLE)
def test_invisible_characters_are_escaped_in_the_error_line(char: str, escaped: str) -> None:
    assert error_lines(UsageError(f"x{char}y")) == [f"error: x{escaped}y."]
    assert error_lines(UsageError("bad", where=f"w{char}", why=f"a{char}", fix=f"f{char}")) == [
        f"error: w{escaped}: bad. a{escaped}. f{escaped}"
    ]


@pytest.mark.parametrize(("char", "escaped"), INVISIBLE)
def test_invisible_characters_are_escaped_in_config_issue_render(char: str, escaped: str) -> None:
    issue = ConfigIssue(file=f"a{char}", path=f"p{char}", problem=f"q{char}")
    assert issue.render() == f"error: a{escaped}: p{escaped}: q{escaped}"


@pytest.mark.parametrize(("char", "escaped"), INVISIBLE)
def test_invisible_characters_are_escaped_in_internal_error_line(char: str, escaped: str) -> None:
    line = internal_error_line(RuntimeError(f"x{char}y"))
    assert line.startswith(f"internal error: RuntimeError: x{escaped}y. This is a bug")
    assert char not in line


def test_internal_error_line_keeps_normal_text() -> None:
    line = internal_error_line(RuntimeError("caf\u00e9 \u65e5\u672c \U0001f600"))
    assert line.startswith("internal error: RuntimeError: caf\u00e9 \u65e5\u672c \U0001f600. This")


def test_empty_error_renders_as_unknown_error() -> None:
    assert error_lines(UsageError("")) == ["error: unknown error."]
    assert error_lines(UsageError("  ", where="", why=None, fix="")) == ["error: unknown error."]
    assert error_lines(UsageError("", fix="Fix it")) == ["error: Fix it"]


def test_bare_base_error_has_the_internal_exit_code_and_renders() -> None:
    assert error_lines(EvalpinError("x")) == ["error: x."]


# ---------------------------------------------------------------- internal_error_line()


def test_internal_error_line_exact_form() -> None:
    assert internal_error_line(KeyError("k")) == (
        f"internal error: KeyError: 'k'. This is a bug in evalpin. Report it at {ISSUES_URL}."
    )


def test_internal_error_line_plain_message() -> None:
    assert internal_error_line(ValueError("bad value")) == (
        f"internal error: ValueError: bad value. This is a bug in evalpin. Report it at {ISSUES_URL}."
    )


def test_internal_error_line_newlines() -> None:
    line = internal_error_line(RuntimeError("\n line one\r\nline two\n"))
    assert line.startswith("internal error: RuntimeError: line one line two. This is a bug")
    assert "\n" not in line
    assert "\r" not in line


def test_internal_error_line_cuts_message_to_200() -> None:
    line = internal_error_line(RuntimeError("a" * 500))
    assert line.startswith("internal error: RuntimeError: " + "a" * 200 + ". This is a bug")


class _BadStrError(Exception):
    def __str__(self) -> str:
        raise RuntimeError("boom")


def test_internal_error_line_survives_a_str_that_raises() -> None:
    assert internal_error_line(_BadStrError()) == (
        f"internal error: _BadStrError. This is a bug in evalpin. Report it at {ISSUES_URL}."
    )


def test_internal_error_line_empty_message() -> None:
    assert internal_error_line(RuntimeError()) == (
        f"internal error: RuntimeError. This is a bug in evalpin. Report it at {ISSUES_URL}."
    )


@pytest.mark.parametrize("end", [".", "!", "?"])
def test_internal_error_line_no_double_period(end: str) -> None:
    line = internal_error_line(RuntimeError(f"it broke{end}"))
    assert line.startswith(f"internal error: RuntimeError: it broke{end} This is a bug")


def test_issues_url_from_installed_metadata() -> None:
    assert errors._issues_url() == ISSUES_URL


def test_issues_url_falls_back_when_package_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> object:
        raise PackageNotFoundError(name)

    monkeypatch.setattr(errors, "metadata", missing)
    assert errors._issues_url() == ISSUES_URL
    assert internal_error_line(RuntimeError("x")).endswith(f"Report it at {ISSUES_URL}.")


class _FakeMetadata:
    def __init__(self, entries: list[str] | None) -> None:
        self._entries = entries

    def get_all(self, name: str) -> list[str] | None:
        assert name == "Project-URL"
        return self._entries


def test_issues_url_reads_issues_label(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeMetadata(["Home, https://example.test/home", "Issues, https://example.test/bugs"])
    monkeypatch.setattr(errors, "metadata", lambda _name: fake)
    assert errors._issues_url() == "https://example.test/bugs"


@pytest.mark.parametrize("entries", [None, [], ["Home, https://example.test/home"], ["Issues,"]])
def test_issues_url_falls_back_when_entry_is_missing(
    monkeypatch: pytest.MonkeyPatch, entries: list[str] | None
) -> None:
    monkeypatch.setattr(errors, "metadata", lambda _name: _FakeMetadata(entries))
    assert errors._issues_url() == ISSUES_URL


# ---------------------------------------------------------------- imports


def test_errors_imports_only_standard_library() -> None:
    source = Path(errors.__file__).read_text(encoding="utf-8")
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative import"
            assert node.module is not None
            modules.add(node.module.split(".")[0])
    assert modules
    assert modules <= set(sys.stdlib_module_names), modules - set(sys.stdlib_module_names)
