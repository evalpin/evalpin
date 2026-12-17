"""Tests for the fake provider."""

from typing import TYPE_CHECKING

import pytest

from evalpin.messages import JsonValue, Message, ProviderRequest, ProviderResponse, Role, Usage
from evalpin.providers.fake import FakeProvider

if TYPE_CHECKING:
    from evalpin.providers import Provider


def _req(
    *messages: tuple[Role, str],
    params: dict[str, JsonValue] | None = None,
    timeout_s: float = 30.0,
) -> ProviderRequest:
    return ProviderRequest(
        model="fake-1",
        messages=tuple(Message(r, c) for r, c in messages),
        params={} if params is None else params,
        timeout_s=timeout_s,
    )


def test_golden_example_b() -> None:
    provider = FakeProvider(rules=[("2+2", "4")], default_reply="unknown")
    request = _req(("user", "Answer briefly. 2+2?"), params={"temperature": 0})
    response = provider.complete(request)
    assert response.text == "4"
    assert response.model == "fake-1"
    assert response.finish_reason == "stop"
    assert response.raw == {}
    assert response.usage == Usage(input_tokens=3, output_tokens=1)


def test_first_matching_rule_wins() -> None:
    provider = FakeProvider(rules=[("a", "one"), ("b", "two")], default_reply="d")
    assert provider.complete(_req(("user", "ab"))).text == "one"


def test_later_rule_wins_when_first_does_not_match() -> None:
    provider = FakeProvider(rules=[("x", "one"), ("b", "two")], default_reply="d")
    assert provider.complete(_req(("user", "ab"))).text == "two"


def test_no_rule_matches_gives_default() -> None:
    provider = FakeProvider(rules=[("x", "one")], default_reply="d")
    assert provider.complete(_req(("user", "ab"))).text == "d"


def test_only_last_user_message_counts() -> None:
    provider = FakeProvider(rules=[("key", "hit")], default_reply="d")
    request = _req(
        ("user", "key early"),
        ("system", "key system"),
        ("assistant", "key assistant"),
        ("user", "nothing here"),
        ("assistant", "key again"),
    )
    assert provider.complete(request).text == "d"


def test_last_user_message_matches() -> None:
    provider = FakeProvider(rules=[("key", "hit")], default_reply="d")
    request = _req(("user", "nothing"), ("assistant", "x"), ("user", "the key"))
    assert provider.complete(request).text == "hit"


def test_no_user_message_gives_default() -> None:
    provider = FakeProvider(rules=[("key", "hit")], default_reply="d")
    request = _req(("system", "key"), ("assistant", "key"))
    assert provider.complete(request).text == "d"
    assert provider.complete(_req()).text == "d"


def test_empty_rules_gives_default() -> None:
    provider = FakeProvider(rules=[], default_reply="d")
    assert provider.complete(_req(("user", "anything"))).text == "d"


def test_match_is_case_sensitive() -> None:
    provider = FakeProvider(rules=[("Key", "hit")], default_reply="d")
    assert provider.complete(_req(("user", "key"))).text == "d"
    assert provider.complete(_req(("user", "Key"))).text == "hit"


@pytest.mark.parametrize(
    ("messages", "reply", "expected"),
    [
        ((("user", "one two three"),), "a b", Usage(3, 2)),
        ((("user", "a   b\t\tc\n\nd"),), "x  y\tz\nw", Usage(4, 4)),
        ((("system", "s1 s2"), ("user", "u1"), ("assistant", "a1 a2 a3")), "r", Usage(6, 1)),
        ((("user", ""),), "", Usage(0, 0)),
        ((("user", "  \t\n "),), "  ", Usage(0, 0)),
    ],
)
def test_usage_counts_words(
    messages: tuple[tuple[Role, str], ...], reply: str, expected: Usage
) -> None:
    provider = FakeProvider(rules=[], default_reply=reply)
    assert provider.complete(_req(*messages)).usage == expected


def test_same_request_gives_equal_responses() -> None:
    provider = FakeProvider(rules=[("q", "a")], default_reply="d")
    request = _req(("user", "q"))
    first: ProviderResponse = provider.complete(request)
    assert provider.complete(request) == first


def test_params_and_timeout_are_ignored() -> None:
    provider = FakeProvider(rules=[("q", "a")], default_reply="d")
    base = provider.complete(_req(("user", "q")))
    assert provider.complete(_req(("user", "q"), params={"temperature": 1})) == base
    assert provider.complete(_req(("user", "q"), timeout_s=0.5)) == base


def test_close_twice_does_not_raise() -> None:
    provider = FakeProvider(rules=[], default_reply="d")
    provider.close()
    provider.close()


def test_type_name_and_rules_from_an_iterator() -> None:
    provider = FakeProvider(rules=iter([("a", "b")]), default_reply="d")
    assert FakeProvider.type_name == "fake"
    assert provider.complete(_req(("user", "a"))).text == "b"
    assert provider.complete(_req(("user", "z"))).text == "d"


def test_empty_match_matches_any_last_user_message() -> None:
    provider = FakeProvider(rules=[("", "any")], default_reply="d")
    assert provider.complete(_req(("user", "anything"))).text == "any"
    assert provider.complete(_req(("user", ""))).text == "any"
    assert provider.complete(_req(("system", "x"), ("assistant", "y"))).text == "d"
    assert provider.complete(_req()).text == "d"


def test_fits_provider_protocol() -> None:
    provider: Provider = FakeProvider(rules=[], default_reply="x")
    assert provider.type_name == "fake"
