"""Tests for the request key (#8). Expected values come from 02 section 8.5, written by hand."""

from __future__ import annotations

import hashlib
import socket
from typing import Any

import pytest

from evalpin.config import (
    ExactGraderConfig,
    FakeProviderConfig,
    FakeRule,
    OpenAICompatibleProviderConfig,
    SuiteConfig,
)
from evalpin.errors import KeyMaterialError, UsageError
from evalpin.keys import (
    KEY_VERSION,
    _prepare,
    build_key_material,
    canonical_bytes,
    normalize_base_url,
    request_key,
)
from evalpin.messages import JsonValue, Message

EXAMPLE_A = (
    '{"base_url":"https://api.openai.com/v1","key_version":1,"kind":"completion","messages":'
    '[{"content":"You are a support agent. Answer in one sentence.","role":"system"},'
    '{"content":"Question: How do I reset my password?\\n","role":"user"}],'
    '"model":"gpt-6-luna","params":{"max_tokens":300,"temperature":0},'
    '"provider_type":"openai-compatible"}'
)
EXAMPLE_B = (
    '{"base_url":null,"fake":{"default_reply":"unknown","rules":[{"match":"2+2","reply":"4"}]},'
    '"key_version":1,"kind":"completion","messages":[{"content":"Answer briefly. 2+2?",'
    '"role":"user"}],"model":"fake-1","params":{"temperature":0},"provider_type":"fake"}'
)


class NetworkBlockedError(AssertionError):
    """Raised when a test tries to use the network."""


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise NetworkBlockedError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def make_suite(
    model: str = "gpt-6-luna", params: dict[str, JsonValue] | None = None, **extra: Any
) -> SuiteConfig:
    return SuiteConfig(
        name=extra.pop("name", "support-qa"),
        provider="openai",
        model=model,
        params={"temperature": 0, "max_tokens": 300} if params is None else params,
        prompt="prompts/support-qa.yaml",
        cases="cases/support-qa.jsonl",
        graders=extra.pop("graders", [ExactGraderConfig(id="exact-answer", type="exact")]),
    )


def make_openai(
    base_url: str = "https://api.openai.com/v1", api_key_env: str = "OPENAI_API_KEY"
) -> OpenAICompatibleProviderConfig:
    return OpenAICompatibleProviderConfig(
        type="openai-compatible", base_url=base_url, api_key_env=api_key_env
    )


def make_fake(
    rules: tuple[tuple[str, str], ...] = (("2+2", "4"),), default_reply: str = "unknown"
) -> FakeProviderConfig:
    return FakeProviderConfig(
        type="fake",
        rules=[FakeRule(match=m, reply=r) for m, r in rules],
        default_reply=default_reply,
    )


def messages_a(question: str = "Question: How do I reset my password?\n") -> list[Message]:
    return [
        Message("system", "You are a support agent. Answer in one sentence."),
        Message("user", question),
    ]


def key_a(
    suite: SuiteConfig | None = None,
    provider: OpenAICompatibleProviderConfig | None = None,
    messages: list[Message] | None = None,
) -> str:
    material = build_key_material(
        suite or make_suite(), provider or make_openai(), messages or messages_a()
    )
    return request_key(material)


def key_b(
    suite: SuiteConfig | None = None,
    provider: FakeProviderConfig | None = None,
    messages: list[Message] | None = None,
) -> str:
    fake_suite = suite or make_suite(model="fake-1", params={"temperature": 0})
    material = build_key_material(
        fake_suite, provider or make_fake(), messages or [Message("user", "Answer briefly. 2+2?")]
    )
    return request_key(material)


# normalize_base_url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://API.OpenAI.com:443/v1/", "https://api.openai.com/v1"),
        ("http://localhost:11434/v1/", "http://localhost:11434/v1"),
        ("HTTP://Host:80/", "http://host"),
        ("https://host:8443/V1", "https://host:8443/V1"),
        ("https://host:80/v1", "https://host:80/v1"),
        ("https://host/v1///", "https://host/v1"),
        ("http://[::1]:8080/v1/", "http://[::1]:8080/v1"),
        ("http://[::1]:80", "http://[::1]"),
    ],
)
def test_normalize_base_url(url: str, expected: str) -> None:
    assert normalize_base_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pw@host/v1",
        "https://user@host/v1",
        "https://host/v1?x=1",
        "https://host/v1?",
        "https://host/v1#frag",
        "https://host:abc/v1",
        "https://host:99999/v1",
        "/v1",
        "https:///v1",
    ],
)
def test_normalize_base_url_rejects(url: str) -> None:
    with pytest.raises(KeyMaterialError):
        normalize_base_url(url)


def test_key_material_error_is_usage_error_with_exit_code_2() -> None:
    assert issubclass(KeyMaterialError, UsageError)
    assert KeyMaterialError.exit_code == 2


# worked examples


def test_example_a() -> None:
    material = build_key_material(make_suite(), make_openai(), messages_a())
    assert canonical_bytes(material) == EXAMPLE_A.encode("utf-8")


def test_example_b() -> None:
    suite = make_suite(model="fake-1", params={"temperature": 0})
    material = build_key_material(suite, make_fake(), [Message("user", "Answer briefly. 2+2?")])
    assert canonical_bytes(material) == EXAMPLE_B.encode("utf-8")


def test_request_key_is_sha256_of_canonical_bytes() -> None:
    digest = hashlib.sha256(EXAMPLE_A.encode("utf-8")).hexdigest()
    material = build_key_material(make_suite(), make_openai(), messages_a())
    assert request_key(material) == f"sha256:{digest}"


def test_key_material_fields() -> None:
    material = build_key_material(make_suite(), make_openai(), messages_a())
    assert KEY_VERSION == 1
    assert set(material) == {
        "key_version",
        "kind",
        "provider_type",
        "base_url",
        "model",
        "params",
        "messages",
    }
    fake_material = build_key_material(make_suite(), make_fake(), messages_a())
    assert set(fake_material) == set(material) | {"fake"}
    assert fake_material["base_url"] is None


def test_fake_default_reply_is_in_the_material() -> None:
    provider = FakeProviderConfig(type="fake")
    material = build_key_material(make_suite(), provider, messages_a())
    assert material["fake"] == {"default_reply": "fake reply", "rules": []}


# object_params: the send order of each param that contains an object


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({}, None),
        ({"temperature": 0, "stop": ["a", ["b"], []], "seed": None, "user": "{}"}, None),
        ({"metadata": {}}, {"metadata": "{}"}),
        ({"stop": "a", "metadata": {"b": 1, "a": True}}, {"metadata": '{"b":1,"a":true}'}),
        ({"extras": [1, [{"b": 1.0, "a": -0.0}]]}, {"extras": '[1,[{"b":1,"a":0}]]'}),
        ({"z": {"y": "\r\n\t\u007f"}, "e\u0301": {"/": 1e-05}},
         {"z": '{"y":"\\n\\t\u007f"}', "\u00e9": '{"/":1e-05}'}),
    ],
)  # fmt: skip
def test_object_params(params: dict[str, JsonValue], expected: dict[str, str] | None) -> None:
    for provider in (make_openai(), make_fake()):
        material = build_key_material(make_suite(params=params), provider, messages_a())
        assert material.get("object_params") == expected
        assert ("object_params" in material) == (expected is not None)


def test_object_params_refuse_what_canonical_json_refuses() -> None:
    deep: JsonValue = {}
    for _ in range(100_000):
        deep = [deep]
    values: list[JsonValue] = [
        {"x": float("nan")},
        {"e\u0301": 1, "\u00e9": 2},
        {"x": "\ud800"},
        deep,
    ]
    for value in values:
        suite = make_suite()
        suite.params["metadata"] = value
        with pytest.raises(KeyMaterialError):
            build_key_material(suite, make_openai(), messages_a())


def test_only_the_order_inside_a_param_changes_the_key() -> None:
    base = key_a(suite=make_suite(params={"metadata": {"a": 1, "b": 2}, "seed": 1}))
    assert key_a(suite=make_suite(params={"seed": 1, "metadata": {"a": 1, "b": 2}})) == base
    assert key_a(suite=make_suite(params={"metadata": {"b": 2, "a": 1}, "seed": 1})) != base


# stale table: key unchanged


def test_unchanged_by_excluded_fields() -> None:
    base = key_a()
    assert key_a(provider=make_openai(api_key_env="OTHER_KEY")) == base
    assert key_a(suite=make_suite(name="other-name")) == base
    gated = ExactGraderConfig.model_validate(
        {"id": "exact-answer", "type": "exact", "gate": {"min": 0.7, "max_drop": 0.05}}
    )
    assert key_a(suite=make_suite(graders=[gated])) == base
    priced = OpenAICompatibleProviderConfig.model_validate(
        {
            "type": "openai-compatible",
            "base_url": "https://api.openai.com/v1",
            "api_key_env": "OPENAI_API_KEY",
            "prices": {"gpt-6-luna": {"input_per_mtok": 1, "output_per_mtok": 2}},
        }
    )
    assert key_a(provider=priced) == base


def test_unchanged_by_trailing_slash_on_base_url() -> None:
    assert key_a(provider=make_openai(base_url="https://api.openai.com/v1/")) == key_a()


def test_unchanged_by_integral_float_param() -> None:
    suite = make_suite(params={"temperature": 0.0, "max_tokens": 300})
    assert key_a(suite=suite) == key_a()


def test_unchanged_by_crlf_prompt() -> None:
    assert key_a(messages=messages_a("Question: How do I reset my password?\r\n")) == key_a()


def test_unchanged_by_nfd_letter() -> None:
    nfc = messages_a("café?")
    nfd = messages_a("café?")
    assert key_a(messages=nfd) == key_a(messages=nfc)


# stale table: key changed


def test_changed_by_base_url_host() -> None:
    assert key_a(provider=make_openai(base_url="http://localhost:11434/v1")) != key_a()


def test_changed_by_model() -> None:
    assert key_a(suite=make_suite(model="gpt-6-luna2")) != key_a()


def test_changed_by_removing_temperature() -> None:
    assert key_a(suite=make_suite(params={"max_tokens": 300})) != key_a()


def test_changed_by_max_tokens() -> None:
    assert key_a(suite=make_suite(params={"temperature": 0, "max_tokens": 301})) != key_a()


def test_changed_by_fake_rule() -> None:
    base = key_b()
    assert key_b(provider=make_fake(rules=(("2+2", "5"),))) != base
    assert key_b(provider=make_fake(rules=(("3+3", "4"),))) != base
    assert key_b(provider=make_fake(rules=())) != base


def test_changed_by_fake_default_reply() -> None:
    assert key_b(provider=make_fake(default_reply="other")) != key_b()


def test_changed_by_trailing_space_in_message() -> None:
    assert key_a(messages=messages_a("Question: How do I reset my password? \n")) != key_a()


def test_changed_by_message_role() -> None:
    changed = [Message("user", messages_a()[0].content), messages_a()[1]]
    assert key_a(messages=changed) != key_a()


def test_changed_by_any_message_change() -> None:
    base = key_a()
    first, second = messages_a()
    assert key_a(messages=[Message("system", first.content + "!"), second]) != base
    assert key_a(messages=[first]) != base
    assert key_a(messages=[first, second, Message("assistant", "x")]) != base
    assert key_a(messages=[second, first]) != base


@pytest.mark.parametrize(
    "params",
    [
        {"temperature": 1, "max_tokens": 300},
        {"temperature": 0.5, "max_tokens": 300},
        {"temperature": 0, "max_tokens": 299},
        {"temperature": 0, "max_tokens": 300, "top_p": 1},
        {"temperature": 0},
        {"max_tokens": 300},
        {"temperature": 0, "max_completion_tokens": 300},
    ],
)
def test_changed_by_any_single_param(params: dict[str, JsonValue]) -> None:
    assert key_a(suite=make_suite(params=params)) != key_a()


def test_key_does_not_depend_on_param_order() -> None:
    reordered = make_suite(params={"max_tokens": 300, "temperature": 0})
    assert key_a(suite=reordered) == key_a()


# canonical JSON rules


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("\x00\x08\t\n\x0c\r\x1f\x7f", '"\\u0000\\b\\t\\n\\f\\r\\u001f\x7f"'),
        ('a"b\\c', '"a\\"b\\\\c"'),
        ("é中\U0001f600", '"é中\U0001f600"'),
        ("a\r\nb\r\r\nc\rd", '"a\\nb\\nc\\rd"'),
        ("é", '"é"'),
    ],
)
def test_canonical_string_forms(value: str, expected: str) -> None:
    assert canonical_bytes(value) == expected.encode("utf-8")


def test_canonical_keys_sort_by_code_point() -> None:
    material: JsonValue = {"b": 1, "B": 2, "é": 3, "\U0001f600": 4, "￮": 5, "a": 6}
    expected = '{"B":2,"a":6,"b":1,"é":3,"￮":5,"\U0001f600":4}'
    assert canonical_bytes(material) == expected.encode("utf-8")


def test_canonical_numbers() -> None:
    material: JsonValue = {"a": [1.0, -0.0, 1e22, 0.1, 0.30000000000000004, 1e-7, 2**70, -3]}
    expected = '{"a":[1,0,10000000000000000000000,0.1,0.30000000000000004,1e-07,'
    expected += "1180591620717411303424,-3]}"
    assert canonical_bytes(material) == expected.encode("utf-8")


def test_canonical_literals_and_nesting() -> None:
    assert canonical_bytes({"x": [True, False, None, {}, []]}) == b'{"x":[true,false,null,{},[]]}'


# _prepare rules


def test_prepare_bool_is_not_int() -> None:
    assert _prepare(True) is True
    assert _prepare(False) is False
    assert _prepare(1) == 1
    assert type(_prepare(1)) is int


def test_prepare_integral_floats() -> None:
    assert _prepare(1.0) == 1
    assert type(_prepare(1.0)) is int
    assert type(_prepare(-0.0)) is int
    assert str(_prepare(-0.0)) == "0"
    assert _prepare(1e22) == 10**22
    assert _prepare(0.5) == 0.5
    assert type(_prepare(0.5)) is float


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_prepare_rejects_non_finite(value: float) -> None:
    with pytest.raises(KeyMaterialError, match="not a finite number"):
        _prepare(value)


@pytest.mark.parametrize("text", ["\ud800", "a\udfffb", "\udc00\ud800"])
def test_prepare_rejects_lone_surrogate(text: str) -> None:
    with pytest.raises(KeyMaterialError, match="lone surrogate"):
        _prepare(text)
    with pytest.raises(KeyMaterialError, match="lone surrogate"):
        _prepare({text: 1})


def test_prepare_accepts_supplementary_plane_character() -> None:
    assert _prepare("\U0001f600") == "\U0001f600"


def test_prepare_rejects_non_str_key() -> None:
    with pytest.raises(KeyMaterialError, match="not a string"):
        _prepare({1: "a"})


def test_prepare_rejects_nfc_key_clash() -> None:
    with pytest.raises(KeyMaterialError, match="duplicate"):
        _prepare({"é": 1, "é": 2})


def test_prepare_normalizes_nfd_key() -> None:
    assert _prepare({"é": "é"}) == {"é": "é"}


def test_prepare_tuple_becomes_list() -> None:
    assert _prepare((1, (2.0, "a"))) == [1, [2, "a"]]
    assert isinstance(_prepare((1,)), list)


@pytest.mark.parametrize("value", [b"x", {1, 2}, object(), 1 + 2j])
def test_prepare_rejects_unsupported_type(value: object) -> None:
    with pytest.raises(KeyMaterialError, match="cannot be hashed"):
        _prepare(value)


def test_canonical_bytes_rejects_nested_nan() -> None:
    with pytest.raises(KeyMaterialError):
        canonical_bytes({"params": {"x": [float("nan")]}})


@pytest.mark.parametrize("url", ["http://[::1", "http://[bad]/"])
def test_normalize_base_url_rejects_invalid_netloc(url: str) -> None:
    with pytest.raises(KeyMaterialError) as info:
        normalize_base_url(url)
    assert info.value.exit_code == 2
    assert "base_url" in str(info.value)
    assert "\n" not in str(info.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://h/v\n1",
        "http://h/v\t1",
        " http://h/v1",
        "http://h/v1 ",
        "http://ex ample.com/",
        "http://h/\x7f",
        "http://h/\x00",
    ],
)
def test_normalize_base_url_rejects_whitespace_and_control(url: str) -> None:
    with pytest.raises(KeyMaterialError) as info:
        normalize_base_url(url)
    assert info.value.exit_code == 2


def test_too_deep_nesting_is_key_material_error() -> None:
    deep: list[Any] = []
    for _ in range(5000):
        deep = [deep]
    # Config validation of params is not in this test: canonical_bytes is called directly.
    with pytest.raises(KeyMaterialError, match="nested too deeply") as info:
        canonical_bytes({"params": {"x": deep}})
    assert info.value.exit_code == 2
    assert "\n" not in str(info.value)


# Grader fingerprint (#11, 02 section 8.4). The digests come from the host command
# printf '%s' '<canonical JSON>' | sha256sum, never from the code.
FINGERPRINT_DEFAULT_EXACT_JSON = (
    '{"fingerprint_version":1,"id":"exact-answer","options":'
    '{"casefold":false,"collapse_whitespace":false,"strip":true},"type":"exact"}'
)
FINGERPRINT_DEFAULT_EXACT_DIGEST = (
    "21468f42b541ae9167c3db020e66b704e5da96f646e60e2fba9c7deb902bd710"
)
FINGERPRINT_ALL_FLIPPED_JSON = (
    '{"fingerprint_version":1,"id":"g","options":'
    '{"casefold":true,"collapse_whitespace":true,"strip":false},"type":"exact"}'
)
FINGERPRINT_ALL_FLIPPED_DIGEST = "5ed1d31ca3961de156b70e74cb083b80802b7cf3ecbaebf5584e341fa0dc6712"
DEFAULT_EXACT_OPTIONS: dict[str, JsonValue] = {
    "casefold": False,
    "collapse_whitespace": False,
    "strip": True,
}


def test_fingerprint_version_is_1() -> None:
    from evalpin.keys import FINGERPRINT_VERSION

    assert FINGERPRINT_VERSION == 1


def test_grader_fingerprint_golden_default_exact() -> None:
    from evalpin.keys import grader_fingerprint

    result = grader_fingerprint("exact", "exact-answer", DEFAULT_EXACT_OPTIONS)
    assert result == "sha256:" + FINGERPRINT_DEFAULT_EXACT_DIGEST


def test_grader_fingerprint_golden_all_options_flipped() -> None:
    from evalpin.keys import grader_fingerprint

    options: dict[str, JsonValue] = {"casefold": True, "collapse_whitespace": True, "strip": False}
    assert grader_fingerprint("exact", "g", options) == "sha256:" + FINGERPRINT_ALL_FLIPPED_DIGEST


def test_grader_fingerprint_hashes_the_canonical_json_text() -> None:
    from evalpin.keys import grader_fingerprint

    # Guard for the hand-written constants: the JSON text above hashes to the digests above.
    assert (
        hashlib.sha256(FINGERPRINT_DEFAULT_EXACT_JSON.encode()).hexdigest()
        == FINGERPRINT_DEFAULT_EXACT_DIGEST
    )
    assert (
        hashlib.sha256(FINGERPRINT_ALL_FLIPPED_JSON.encode()).hexdigest()
        == FINGERPRINT_ALL_FLIPPED_DIGEST
    )
    assert grader_fingerprint("exact", "exact-answer", DEFAULT_EXACT_OPTIONS).startswith("sha256:")


def test_grader_fingerprint_ignores_option_order() -> None:
    from evalpin.keys import grader_fingerprint

    reordered: dict[str, JsonValue] = {
        "strip": True,
        "collapse_whitespace": False,
        "casefold": False,
    }
    assert grader_fingerprint("exact", "exact-answer", reordered) == (
        "sha256:" + FINGERPRINT_DEFAULT_EXACT_DIGEST
    )


@pytest.mark.parametrize(
    ("type_name", "grader_id", "options"),
    [
        ("exact", "exact-answer", {"casefold": True, "collapse_whitespace": False, "strip": True}),
        ("exact", "exact-answer", {"casefold": False, "collapse_whitespace": True, "strip": True}),
        (
            "exact",
            "exact-answer",
            {"casefold": False, "collapse_whitespace": False, "strip": False},
        ),
        ("exact", "other-id", {"casefold": False, "collapse_whitespace": False, "strip": True}),
        ("regex", "exact-answer", {"casefold": False, "collapse_whitespace": False, "strip": True}),
    ],
)
def test_grader_fingerprint_changes_with_every_input(
    type_name: str, grader_id: str, options: dict[str, JsonValue]
) -> None:
    from evalpin.keys import grader_fingerprint

    assert grader_fingerprint(type_name, grader_id, options) != (
        "sha256:" + FINGERPRINT_DEFAULT_EXACT_DIGEST
    )
