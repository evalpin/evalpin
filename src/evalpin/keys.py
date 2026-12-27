"""Key material, canonical JSON, and the request key (#8).

The request key decides if a committed recording is fresh or stale. A change of any rule
here changes keys. So it is a breaking change and needs a new ``KEY_VERSION``.
"""

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from evalpin.config import FakeProviderConfig, ProviderConfig, SuiteConfig
from evalpin.errors import KeyMaterialError
from evalpin.messages import JsonValue, Message, json_text
from evalpin.render import normalize
from evalpin.urls import normalize_base_url as _normalize_base_url

KEY_VERSION: Final = 1

_SURROGATE: Final = re.compile("[\ud800-\udfff]")


def normalize_base_url(url: str) -> str:
    """Return the URL with lowercase scheme and host, no default port, and no trailing slash."""
    try:
        return _normalize_base_url(url)
    except ValueError as exc:
        raise KeyMaterialError(f"base_url {url!r} is invalid: {exc}") from exc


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
    object_params = _object_params(params)
    material: dict[str, JsonValue] = {
        "key_version": KEY_VERSION,
        "kind": kind,
        "provider_type": provider.type,
        "base_url": None,
        "model": model,
        "params": dict(params),
        "messages": [{"role": m.role, "content": m.content} for m in messages],
    }
    if object_params:
        material["object_params"] = object_params
    if isinstance(provider, FakeProviderConfig):
        material["fake"] = {
            "default_reply": provider.default_reply,
            "rules": [{"match": r.match, "reply": r.reply} for r in provider.rules],
        }
    else:
        material["base_url"] = normalize_base_url(provider.base_url)
    return material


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
    return "sha256:" + hashlib.sha256(canonical_bytes(material)).hexdigest()


def _prepare_float(value: float) -> JsonValue:
    if value != value or value in (float("inf"), float("-inf")):
        raise KeyMaterialError(f"{value!r} is not a finite number")
    return int(value) if value.is_integer() else value


def _prepare_str(text: str) -> str:
    if _SURROGATE.search(text):
        raise KeyMaterialError(f"{text!r} has a lone surrogate")
    return normalize(text)


def _prepare_dict(value: Mapping[Any, object]) -> dict[str, JsonValue]:
    result: dict[str, JsonValue] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise KeyMaterialError(f"object key {key!r} is not a string")
        name = _prepare_str(key)
        if name in result:
            raise KeyMaterialError(f"object key {name!r} is a duplicate after normalization")
        result[name] = _prepare(item)
    return result


def _prepare(value: object) -> JsonValue:
    """Apply rules 5 to 7 of canonical JSON v1. Test bool before int: True must stay true."""
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return _prepare_float(value)
    if isinstance(value, str):
        return _prepare_str(value)
    if isinstance(value, dict):
        return _prepare_dict(value)
    if isinstance(value, list | tuple):
        return [_prepare(item) for item in value]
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
    return "sha256:" + hashlib.sha256(canonical_bytes(material)).hexdigest()
