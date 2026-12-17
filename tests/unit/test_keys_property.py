"""Property tests for the request key (#8): key order, idempotence, normalization, format."""

from __future__ import annotations

import json
import re
import socket
from typing import TYPE_CHECKING, Literal

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from evalpin.keys import canonical_bytes, request_key
from evalpin.render import normalize

if TYPE_CHECKING:
    from random import Random

    from evalpin.messages import JsonValue

PROPERTY_SETTINGS = settings(derandomize=True, max_examples=200, database=None)

KEY_FORMAT = re.compile(r"sha256:[0-9a-f]{64}")


class NetworkBlockedError(RuntimeError):
    """Raised when a test tries to use the network."""


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise NetworkBlockedError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


NO_SURROGATES: tuple[Literal["Cs"]] = ("Cs",)
# Text that favors the interesting cases: CR, LF, and combining marks (NFC changes them).
TRICKY_TEXT = st.text(
    alphabet=st.one_of(
        st.sampled_from(["\r", "\n", "e", "́", "é", "a", " "]),
        st.characters(exclude_categories=NO_SURROGATES),
    )
)
# Fixed examples: random text seldom has them, and each one catches a wrong normalization.
CR_RUN = "\r\r\n"
NOT_NFC = "e\u0301"
FLOATS = st.floats(allow_nan=False, allow_infinity=False)


def _unique_dict(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    """Build a dict and drop later keys that clash with an earlier key after normalization."""
    seen: set[str] = set()
    result: dict[str, JsonValue] = {}
    for key, value in pairs:
        normalized = normalize(key)
        if normalized in seen:
            continue
        seen.add(normalized)
        result[key] = value
    return result


def _extend(children: st.SearchStrategy[JsonValue]) -> st.SearchStrategy[JsonValue]:
    return st.one_of(
        st.lists(children, max_size=4),
        st.lists(st.tuples(TRICKY_TEXT, children), max_size=4).map(_unique_dict),
    )


JSON_VALUES: st.SearchStrategy[JsonValue] = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), FLOATS, TRICKY_TEXT),
    _extend,
    max_leaves=12,
)


def reorder(value: JsonValue, rng: Random) -> JsonValue:
    """Rebuild every dict with its items in an order that the given generator picks."""
    if isinstance(value, dict):
        items = list(value.items())
        rng.shuffle(items)
        return {key: reorder(item, rng) for key, item in items}
    if isinstance(value, list):
        return [reorder(item, rng) for item in value]
    return value


def material_with(content: str) -> dict[str, JsonValue]:
    return {
        "model": "m",
        "params": {"temperature": 0},
        "messages": [{"role": "user", "content": content}],
    }


@PROPERTY_SETTINGS
@example(CR_RUN)
@example(NOT_NFC)
@given(JSON_VALUES)
def test_canonical_bytes_is_idempotent(value: JsonValue) -> None:
    first = canonical_bytes(value)
    parsed: JsonValue = json.loads(first.decode("utf-8"))
    assert canonical_bytes(parsed) == first


@PROPERTY_SETTINGS
@given(JSON_VALUES, st.randoms(use_true_random=False))
def test_key_does_not_depend_on_dict_order(value: JsonValue, rng: Random) -> None:
    shuffled = reorder(value, rng)
    assert canonical_bytes(shuffled) == canonical_bytes(value)
    assert request_key(shuffled) == request_key(value)


@PROPERTY_SETTINGS
@example(CR_RUN)
@example(NOT_NFC)
@given(TRICKY_TEXT)
def test_string_and_its_normalization_give_the_same_key(text: str) -> None:
    assert request_key(material_with(text)) == request_key(material_with(normalize(text)))


@PROPERTY_SETTINGS
@example(CR_RUN, "\n")
@example(NOT_NFC, "\u00e9")
@given(TRICKY_TEXT, TRICKY_TEXT)
def test_strings_equal_after_normalization_give_the_same_key(left: str, right: str) -> None:
    same_key = request_key(material_with(left)) == request_key(material_with(right))
    assert same_key == (normalize(left) == normalize(right))


@PROPERTY_SETTINGS
@given(TRICKY_TEXT.filter(lambda text: "\r" not in text))
def test_crlf_variant_gives_the_same_key(text: str) -> None:
    crlf = text.replace("\n", "\r\n")
    assert request_key(material_with(crlf)) == request_key(material_with(text))


@PROPERTY_SETTINGS
@given(JSON_VALUES)
def test_output_is_compact_sorted_utf8_json(value: JsonValue) -> None:
    data = canonical_bytes(value)
    parsed: JsonValue = json.loads(data.decode("utf-8"))
    # Integral floats are ints in the output, so the parsed value dumps to the same bytes.
    redumped = json.dumps(
        parsed, separators=(",", ":"), sort_keys=True, ensure_ascii=False, allow_nan=False
    )
    assert redumped.encode("utf-8") == data


@PROPERTY_SETTINGS
@given(JSON_VALUES)
def test_key_format(value: JsonValue) -> None:
    key = request_key(value)
    assert KEY_FORMAT.fullmatch(key) is not None
