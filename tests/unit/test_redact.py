"""Tests for the central secret redactor of evalpin.errors (#26)."""

from __future__ import annotations

import json

import pytest

from evalpin import errors
from evalpin.errors import (
    REDACTED,
    BudgetExceeded,
    ConfigError,
    ConfigIssue,
    LiveRulesError,
    ProviderFailure,
    UsageError,
    clear_secrets,
    contains_secret,
    ensure_no_secret,
    error_lines,
    hide_parts,
    internal_error_line,
    redact,
    register_secret,
)

CANARY = "sk-canary-0123456789abcdef01234567"


# ---------------------------------------------------------------- redact


def test_redacted_marker() -> None:
    assert REDACTED == "***"


def test_redact_one_value() -> None:
    register_secret(CANARY)
    assert redact(f"key={CANARY}!") == "key=***!"


def test_redact_two_values() -> None:
    register_secret("alpha-secret")
    register_secret("beta-secret")
    assert redact("a alpha-secret b beta-secret c") == "a *** b *** c"


def test_redact_longer_value_first() -> None:
    register_secret("abc")
    register_secret("abcdef")
    assert redact("x abcdef y") == "x *** y"
    clear_secrets()
    register_secret("abcdef")
    register_secret("abc")
    assert redact("x abcdef y abc z") == "x *** y *** z"


def test_redact_bearer_form_is_replaced_as_a_whole() -> None:
    register_secret(CANARY)
    assert redact(f"Authorization: Bearer {CANARY}") == "Authorization: ***"


def test_redact_value_that_occurs_several_times() -> None:
    register_secret(CANARY)
    assert redact(f"{CANARY} and {CANARY}{CANARY}") == "*** and ***"


def test_register_empty_string_is_ignored() -> None:
    register_secret("")
    assert redact("some text") == "some text"
    assert not contains_secret("some text")


@pytest.mark.parametrize(
    ("value", "text", "hidden"),
    [
        ("first\n", "the first line", "the *** line"),
        ("first\r\n", "the first line", "the *** line"),
        ("first\nsecond", "first\nsecond", "***"),
        ("first\nsecond", "+ first\n+ second", "+ ***\n+ ***"),
        ("first\r\nsecond", "first second", "*** ***"),
        ("my key", "my key, my name", "***, *** name"),
        ("  \r\n ", "a   b \r\n c", "a   b \r\n c"),
    ],
)
def test_hide_parts(value: str, text: str, hidden: str) -> None:
    if value.strip():
        register_secret(value)
    hide_parts(value)
    assert redact(text) == hidden


@pytest.mark.parametrize("value", ["my key-123", "my\nkey-123", "my\r\nkey-123"])
def test_a_part_is_hidden_but_only_the_complete_value_is_the_secret(value: str) -> None:
    hide_parts(value)
    assert redact("Is my name key-123?") == "Is *** name ***?"
    assert not contains_secret(f"Is my name key-123? {value}")
    register_secret(value)
    assert not contains_secret("Is my name key-123?")
    assert contains_secret(f"a {value} b")


def test_register_secret_does_not_hide_the_parts() -> None:
    register_secret("Answer key")
    assert redact("the API key, Answer") == "the API key, Answer"


def test_clear_secrets_forgets_the_parts() -> None:
    register_secret("my key-123")
    hide_parts("my key-123")
    clear_secrets()
    assert redact("my key-123, my") == "my key-123, my"
    assert not contains_secret("my key-123")


def test_register_short_value_is_kept() -> None:
    register_secret("ab")
    assert redact("cabd") == "c***d"


def test_register_same_value_twice() -> None:
    register_secret(CANARY)
    register_secret(CANARY)
    assert redact(CANARY) == "***"


def test_redact_without_registration_returns_the_text() -> None:
    text = f"nothing is registered: {CANARY}"
    assert redact(text) is text


def test_clear_secrets_forgets() -> None:
    register_secret(CANARY)
    clear_secrets()
    assert redact(CANARY) == CANARY
    assert not contains_secret(CANARY)


# ---------------------------------------------------------------- contains_secret, ensure_no_secret


def test_contains_secret() -> None:
    assert not contains_secret(CANARY)
    register_secret(CANARY)
    assert contains_secret(f"a {CANARY} b")
    assert not contains_secret("a clean text")


def test_ensure_no_secret_passes_a_clean_text() -> None:
    register_secret(CANARY)
    ensure_no_secret("a clean recording", where='case "qa/q-003"')


def test_ensure_no_secret_raises_live_rules_error() -> None:
    register_secret(CANARY)
    with pytest.raises(LiveRulesError) as info:
        ensure_no_secret(f"prompt with {CANARY}", where='case "qa/q-003"')
    exc = info.value
    assert exc.exit_code == 2
    assert error_lines(exc) == [
        'error: case "qa/q-003": the recording contains the value of a secret. '
        "A prompt, a case, or the model response holds the value of an API key. "
        "Remove the secret from the prompt or the case, then run `evalpin record` again."
    ]
    assert CANARY not in str(exc)
    assert CANARY not in repr(exc)


def test_ensure_no_secret_does_not_leak_a_secret_in_where() -> None:
    register_secret(CANARY)
    with pytest.raises(LiveRulesError) as info:
        ensure_no_secret(CANARY, where=f"case {CANARY}")
    assert error_lines(info.value)[0].startswith("error: case ***: the recording contains")
    assert CANARY not in error_lines(info.value)[0]


# ---------------------------------------------------------------- error rendering


def _assert_clean(text: str) -> None:
    assert CANARY not in text
    assert "***" in text


def test_every_part_of_an_error_is_redacted() -> None:
    register_secret(CANARY)
    exc = UsageError(
        f"what {CANARY}", where=f"where {CANARY}", why=f"why {CANARY}", fix=f"fix {CANARY}"
    )
    assert error_lines(exc) == ["error: where ***: what ***. why ***. fix ***"]
    _assert_clean(str(exc))
    _assert_clean(repr(exc))
    assert repr(exc) == f"UsageError({str(exc)!r})"


def test_repr_of_every_part_alone() -> None:
    register_secret(CANARY)
    for exc in (
        UsageError(CANARY),
        UsageError("a", where=CANARY),
        UsageError("a", why=CANARY),
        UsageError("a", fix=CANARY),
        BudgetExceeded(f"cap {CANARY}"),
    ):
        _assert_clean(repr(exc))
        _assert_clean(str(exc))
        _assert_clean("\n".join(error_lines(exc)))


def test_config_issue_problem_is_redacted() -> None:
    register_secret(CANARY)
    exc = ConfigError(
        [
            ConfigIssue(file="evalpin.yaml", path="api_key", problem=f"bad value {CANARY}"),
            ConfigIssue(file="b.yaml", path="", problem=f"also {CANARY}"),
        ]
    )
    assert error_lines(exc) == [
        "error: evalpin.yaml: api_key: bad value ***",
        "error: b.yaml: also ***",
    ]
    _assert_clean(str(exc))
    _assert_clean(repr(exc))


def test_provider_failure_message_is_redacted() -> None:
    register_secret(CANARY)
    exc = ProviderFailure(
        f"provider call failed with key {CANARY}", cause=RuntimeError("down"), why=f"401 {CANARY}"
    )
    assert error_lines(exc) == ["error: provider call failed with key ***. 401 ***."]
    _assert_clean(str(exc))
    _assert_clean(repr(exc))


def test_error_with_no_registered_secret_is_unchanged() -> None:
    assert error_lines(UsageError("bad")) == ["error: bad."]
    assert repr(UsageError("bad")) == "UsageError('error: bad.')"


# ---------------------------------------------------------------- internal_error_line


def test_internal_error_line_redacts_the_message() -> None:
    register_secret(CANARY)
    line = internal_error_line(RuntimeError(f"failed with {CANARY} here"))
    assert line.startswith("internal error: RuntimeError: failed with *** here. This is a bug")
    assert CANARY not in line


@pytest.mark.parametrize("offset", [190, 195, 200, 205, 215, 220])
def test_internal_error_line_cut_cannot_split_a_secret(offset: int) -> None:
    register_secret(CANARY)
    line = internal_error_line(RuntimeError("x" * offset + CANARY + "y" * 50))
    assert CANARY not in line
    assert CANARY[:12] not in line
    assert "sk-canary" not in line


def test_internal_error_line_redacts_a_secret_in_the_exception_name() -> None:
    class SecretNamedError(Exception):
        pass

    SecretNamedError.__name__ = f"Err{CANARY}"
    register_secret(CANARY)
    line = internal_error_line(SecretNamedError("x"))
    assert CANARY not in line
    assert line.startswith("internal error: Err***: x.")


def test_redactor_names_are_public() -> None:
    for name in (
        "REDACTED",
        "register_secret",
        "clear_secrets",
        "redact",
        "contains_secret",
        "ensure_no_secret",
        "hide_parts",
    ):
        assert hasattr(errors, name)


# ---------------------------------------------------------------- overlap, forms, raw parts

SPECIAL = "\n\t\x1b\u200b\u202e"
PIECES = ("sk-canary-", "0123456789ab", "cdef01234567", "tail-end-xyz")
SPECIAL_SECRET = SPECIAL.join(PIECES)
JSON_SECRET = 'sk-"q"\\é\nz-0123456789'  # noqa: S105


def _assert_no_piece(text: str, secret: str = SPECIAL_SECRET) -> None:
    assert secret not in text
    for piece in PIECES:
        assert piece not in text


def test_overlapping_values_leave_no_fragment() -> None:
    register_secret("abc")
    register_secret("bcd")
    assert redact("xabcdx") == "x***x"


def test_overlap_in_both_registration_orders() -> None:
    register_secret("bcd")
    register_secret("abc")
    assert redact("xabcdx") == "x***x"


def test_value_inside_another_value() -> None:
    register_secret("bc")
    register_secret("abcd")
    assert redact("1abcd2 bc 3") == "1***2 *** 3"


def test_adjacent_values_become_one_marker() -> None:
    register_secret("K")
    assert redact("KK") == "***"
    assert redact("K K") == "*** ***"


def test_adjacent_different_values() -> None:
    register_secret("aa")
    register_secret("bb")
    assert redact("1aabb2") == "1***2"


def test_overlap_of_a_value_with_itself() -> None:
    register_secret("aaa")
    assert redact("xaaaay") == "x***y"


def test_bearer_form_goes_with_its_prefix() -> None:
    register_secret("K")
    assert redact("Bearer K") == "***"
    assert redact("a Bearer K b") == "a *** b"
    assert redact("Bearer  K") == "Bearer  ***"


def test_json_form_is_redacted_and_found() -> None:
    register_secret(JSON_SECRET)
    escaped = json.dumps(JSON_SECRET)[1:-1]
    unescaped = json.dumps(JSON_SECRET, ensure_ascii=False)[1:-1]
    assert escaped != JSON_SECRET
    assert unescaped not in (escaped, JSON_SECRET)
    for form in (JSON_SECRET, escaped, unescaped):
        assert redact(f"<{form}>") == "<***>"
        assert contains_secret(form)
    recording = json.dumps({"r": JSON_SECRET})
    assert contains_secret(recording)
    assert redact(recording) == '{"r": "***"}'
    with pytest.raises(LiveRulesError):
        ensure_no_secret(recording, where="case a")
    with pytest.raises(LiveRulesError):
        ensure_no_secret(json.dumps({"r": JSON_SECRET}, ensure_ascii=False), where="case a")


def test_clear_secrets_forgets_the_forms() -> None:
    register_secret(JSON_SECRET)
    clear_secrets()
    assert not contains_secret(json.dumps({"r": JSON_SECRET}))


def test_special_characters_in_every_part() -> None:
    register_secret(SPECIAL_SECRET)
    exc = UsageError(
        f"w {SPECIAL_SECRET}",
        where=f"f {SPECIAL_SECRET}",
        why=f"y {SPECIAL_SECRET}",
        fix=f"x {SPECIAL_SECRET}",
    )
    assert error_lines(exc) == ["error: f ***: w ***. y ***. x ***"]
    for text in (str(exc), repr(exc)):
        _assert_no_piece(text)


@pytest.mark.parametrize("part", ["what", "where", "why", "fix"])
def test_special_characters_in_one_part(part: str) -> None:
    register_secret(SPECIAL_SECRET)
    fields: dict[str, str | None] = {"where": None, "why": None, "fix": None}
    what = "plain"
    if part == "what":
        what = SPECIAL_SECRET
    else:
        fields[part] = SPECIAL_SECRET
    exc = UsageError(what, where=fields["where"], why=fields["why"], fix=fields["fix"])
    _assert_no_piece("\n".join(error_lines(exc)))
    _assert_no_piece(str(exc))
    assert "***" in str(exc)


def test_special_characters_in_config_issue_fields() -> None:
    register_secret(SPECIAL_SECRET)
    issue = ConfigIssue(file=SPECIAL_SECRET, path=SPECIAL_SECRET, problem=SPECIAL_SECRET)
    assert issue.render() == "error: ***: ***: ***"
    assert ConfigIssue(file=SPECIAL_SECRET, path="", problem=SPECIAL_SECRET).render() == (
        "error: ***: ***"
    )
    exc = ConfigError([issue])
    for text in (*error_lines(exc), str(exc), repr(exc)):
        _assert_no_piece(text)


def test_config_issue_render_redacts_directly() -> None:
    register_secret(CANARY)
    issue = ConfigIssue(file=f"{CANARY}.yaml", path=f"a.{CANARY}", problem=f"bad {CANARY}")
    assert issue.render() == "error: ***.yaml: a.***: bad ***"
    assert ConfigIssue(file="f.yaml", path="", problem=f"bad {CANARY}").render() == (
        "error: f.yaml: bad ***"
    )


def test_special_characters_in_the_internal_error_line() -> None:
    register_secret(SPECIAL_SECRET)
    line = internal_error_line(RuntimeError(f"failed {SPECIAL_SECRET} here"))
    _assert_no_piece(line)
    assert line.startswith("internal error: RuntimeError: failed *** here. This is a bug")


def test_fields_hold_no_secret() -> None:
    register_secret(CANARY)
    exc = UsageError(f"k {CANARY}", where=CANARY, why=f"y {CANARY}", fix=f"f {CANARY}")
    assert exc.args == ("k ***",)
    assert exc.what == "k ***"
    assert (exc.where, exc.why, exc.fix) == ("***", "y ***", "f ***")
    bare = UsageError("a")
    assert (bare.where, bare.why, bare.fix) == (None, None, None)


def test_provider_failure_fields_hold_no_secret() -> None:
    register_secret(CANARY)
    cause = RuntimeError("down")
    exc = ProviderFailure(f"k {CANARY}", cause=cause, where=CANARY, why=CANARY, fix=CANARY)
    assert exc.args == ("k ***",)
    assert (exc.what, exc.where, exc.why, exc.fix) == ("k ***", "***", "***", "***")
    assert exc.cause is cause


def test_config_error_holds_no_secret() -> None:
    register_secret(CANARY)
    exc = ConfigError(
        [
            ConfigIssue(file=f"{CANARY}.yaml", path=CANARY, problem=f"bad {CANARY}"),
            ConfigIssue(file="b.yaml", path="", problem=CANARY),
        ]
    )
    assert exc.issues == (
        ConfigIssue(file="***.yaml", path="***", problem="bad ***"),
        ConfigIssue(file="b.yaml", path="", problem="***"),
    )
    assert exc.args == ("bad ***",)
    assert exc.what == "bad ***"
    assert exc.where == "***.yaml: ***"


def test_value_registered_after_the_exception_is_redacted() -> None:
    exc = UsageError(f"k {CANARY}", where=CANARY)
    config = ConfigError([ConfigIssue(file="f", path="p", problem=CANARY)])
    assert CANARY in str(exc)
    register_secret(CANARY)
    for text in (
        str(exc),
        repr(exc),
        *error_lines(exc),
        *config.lines(),
        str(config),
        repr(config),
    ):
        _assert_clean(text)
