"""Neutral types for one model call: the request, the response, and the token usage.

The function that makes JSON text is also here: the request key and the request body both use it.

This module imports nothing from evalpin. So every module can use these types
with no import of ``evalpin.providers`` (03 sections 5.1 and 5.4).
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

type JsonValue = bool | int | float | str | list[JsonValue] | dict[str, JsonValue] | None
"""A value that JSON can hold.

A float can be NaN or infinity here; keys.py rejects them in key material.
"""


def json_text(value: JsonValue, *, sort_keys: bool = False) -> str:
    """Return the compact JSON text of a value. The key and the request body both use it.

    Each option is explicit, so no default of a Python version decides the bytes. A number that
    is not finite raises ``ValueError``.
    """
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=sort_keys,
        allow_nan=False,
    )


type Role = Literal["system", "user", "assistant"]
"""The role of a chat message."""


@dataclass(frozen=True, slots=True)
class Message:
    """One chat message. ``content`` is already normalized (NFC, LF)."""

    role: Role
    content: str


@dataclass(frozen=True, slots=True)
class ProviderRequest:
    """One request to a provider. The provider sends exactly these values.

    Not hashable when `params` holds a dict. Hash the key material, not the request.
    """

    model: str
    messages: tuple[Message, ...]
    params: Mapping[str, JsonValue]
    """Exactly the params of the config. evalpin adds no default."""
    timeout_s: float
    """Seconds for one attempt. Not part of the request key."""


@dataclass(frozen=True, slots=True)
class Usage:
    """Token counts that the provider reports for one call."""

    input_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class ProviderResponse:
    """The result of one successful attempt.

    Not hashable when `raw` holds a dict. Hash the key material, not the response.
    """

    text: str
    usage: Usage | None
    """``None`` if the provider gave no usage data."""
    finish_reason: str | None
    model: str | None
    """The model name that the provider reports."""
    raw: Mapping[str, JsonValue]
    """A small allow-list of metadata (response id, system fingerprint). Recordings do not store it."""
