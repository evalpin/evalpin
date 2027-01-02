"""Key material, canonical JSON, and the request key (#8).

The request key decides if a committed recording is fresh or stale. A change of any rule
here changes keys. So it is a breaking change and needs a new ``KEY_VERSION``.
"""

import hashlib
import math
from collections.abc import Mapping, Sequence
from typing import Any, Final

from evalpin.config import FakeProviderConfig, ProviderConfig, SuiteConfig
from evalpin.errors import KeyMaterialError
from evalpin.messages import JsonValue, Message, json_text
from evalpin.render import normalize
from evalpin.strict_json import LONE_SURROGATE
from evalpin.urls import normalize_base_url

KEY_VERSION: Final = 1


def build_key_material(
    suite: SuiteConfig, provider: ProviderConfig, messages: Sequence[Message]
) -> dict[str, JsonValue]:
    """Build the key material of one model call."""
    return _material("completion", provider, suite.model, suite.params, messages)


def build_grading_material(
    grader: Mapping[str, JsonValue],
    provider: ProviderConfig,
    model: str,
    params: Mapping[str, JsonValue],
    messages: Sequence[Message],
) -> dict[str, JsonValue]:
    """Build the key material of one call to a judge. ``grader`` says how the text is made."""
    return _material("grading", provider, model, params, messages) | {"grader": dict(grader)}


def _material(
    kind: str,
    provider: ProviderConfig,
    model: str,
    params: Mapping[str, JsonValue],
    messages: Sequence[Message],
) -> dict[str, JsonValue]:
    material: dict[str, JsonValue] = {
        "key_version": KEY_VERSION,
        "kind": kind,
        "provider_type": provider.type,
        "base_url": None,
        "model": model,
        "params": dict(params),
        "messages": [{"role": m.role, "content": m.content} for m in messages],
    }
    if object_params := _object_params(params):
        material["object_params"] = object_params
    if isinstance(provider, FakeProviderConfig):
        material["fake"] = {
            "default_reply": provider.default_reply,
            "rules": [{"match": r.match, "reply": r.reply} for r in provider.rules],
        }
        return material
    try:
        return material | {"base_url": normalize_base_url(provider.base_url)}
    except ValueError as exc:
        raise KeyMaterialError(f"base_url {provider.base_url!r} is invalid: {exc}") from exc


def sent_params(params: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """Return the params as evalpin sends them: normalized, with the keys in the given order."""
    return _prepare_dict(params)


def _has_object(value: JsonValue) -> bool:
    return isinstance(value, dict) or (isinstance(value, list) and any(map(_has_object, value)))


def _object_params(params: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """Return the sent JSON text of each param that contains an object.

    The canonical JSON sorts the keys of an object. But a model can follow the order in which it
    gets them, for example the properties of a JSON schema. A text keeps this order in the key.
    """
    try:
        sent = sent_params(params)
        return {name: json_text(value) for name, value in sent.items() if _has_object(value)}
    except RecursionError as exc:
        raise KeyMaterialError("the key material is nested too deeply") from exc


def canonical_bytes(material: JsonValue) -> bytes:
    """Return the canonical JSON v1 of the material as UTF-8 bytes."""
    try:
        return json_text(_prepare(material), sort_keys=True).encode("utf-8")
    except RecursionError as exc:
        raise KeyMaterialError("the key material is nested too deeply") from exc


def request_key(material: JsonValue) -> str:
    """Return ``sha256:`` and the SHA-256 hex digest of the canonical bytes."""
    return f"sha256:{hashlib.sha256(canonical_bytes(material)).hexdigest()}"


def _prepare_dict(value: Mapping[Any, object]) -> dict[str, JsonValue]:
    result: dict[str, JsonValue] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise KeyMaterialError(f"object key {key!r} is not a string")
        name = str(_prepare(key))
        if name in result:
            raise KeyMaterialError(f"object key {name!r} is a duplicate after normalization")
        result[name] = _prepare(item)
    return result


def _prepare(value: object) -> JsonValue:
    """Apply rules 5 to 7 of canonical JSON v1. ``True`` is an int too, and it stays ``True``."""
    match value:
        case None | bool() | int():
            return value
        case float():
            if not math.isfinite(value):
                raise KeyMaterialError(f"{value!r} is not a finite number")
            return int(value) if value.is_integer() else value
        case str():
            if LONE_SURROGATE.search(value):
                raise KeyMaterialError(f"{value!r} has a lone surrogate")
            return normalize(value)
        case dict():
            return _prepare_dict(value)
        case list() | tuple():
            return [_prepare(item) for item in value]
        case _:
            raise KeyMaterialError(f"type {type(value).__name__} cannot be hashed")


FINGERPRINT_VERSION: Final = 1


def grader_fingerprint(type_name: str, grader_id: str, options: Mapping[str, JsonValue]) -> str:
    """Return ``sha256:`` and the digest of the canonical grader data."""
    material: dict[str, JsonValue] = {
        "fingerprint_version": FINGERPRINT_VERSION,
        "id": grader_id,
        "options": dict(options),
        "type": type_name,
    }
    return request_key(material)
