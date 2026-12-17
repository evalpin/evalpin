"""Key material, canonical JSON, and the request key (EG-020).

The request key decides if a committed recording is fresh or stale. A change of any rule
here changes keys. So it is a breaking change and needs a new ``KEY_VERSION`` (02 section 8.3).
"""

import hashlib
import json
import re
from collections.abc import Sequence
from typing import ClassVar, Final
from urllib.parse import urlsplit

from evalpin.config import FakeProviderConfig, ProviderConfig, SuiteConfig
from evalpin.messages import JsonValue, Message
from evalpin.render import normalize

KEY_VERSION: Final = 1

_DEFAULT_PORTS: Final = {"http": 80, "https": 443}
_SURROGATE: Final = re.compile("[\ud800-\udfff]")


class KeyMaterialError(ValueError):
    """The key material cannot be hashed. Temporary: it moves to ``evalpin.errors`` later."""

    exit_code: ClassVar[int] = 2


def normalize_base_url(url: str) -> str:
    """Return the URL with lowercase scheme and host, no default port, and no trailing slash."""
    if "?" in url or "#" in url:
        raise KeyMaterialError(f"base_url {url!r} has a query or a fragment")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        raise KeyMaterialError(f"base_url {url!r} has a whitespace or control character")
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError as exc:
        raise KeyMaterialError(f"base_url {url!r} is invalid: {exc}") from exc
    if "@" in parts.netloc:
        raise KeyMaterialError(f"base_url {url!r} has userinfo")
    if not parts.scheme or not host:
        raise KeyMaterialError(f"base_url {url!r} has no scheme or no host")
    if ":" in host:  # IPv6 literal: urlsplit removes the brackets
        host = f"[{host}]"
    if port is not None and port != _DEFAULT_PORTS.get(parts.scheme.lower()):
        host = f"{host}:{port}"
    return f"{parts.scheme.lower()}://{host}{parts.path.rstrip('/')}"


def build_key_material(
    suite: SuiteConfig, provider: ProviderConfig, messages: Sequence[Message]
) -> dict[str, JsonValue]:
    """Build the key material of one model call (02 section 8.1)."""
    material: dict[str, JsonValue] = {
        "key_version": KEY_VERSION,
        "kind": "completion",
        "provider_type": provider.type,
        "base_url": None,
        "model": suite.model,
        "params": dict(suite.params),
        "messages": [{"role": m.role, "content": m.content} for m in messages],
    }
    if isinstance(provider, FakeProviderConfig):
        material["fake"] = {
            "default_reply": provider.default_reply,
            "rules": [{"match": r.match, "reply": r.reply} for r in provider.rules],
        }
    else:
        material["base_url"] = normalize_base_url(provider.base_url)
    return material


def canonical_bytes(material: JsonValue) -> bytes:
    """Return the canonical JSON v1 of the material as UTF-8 bytes."""
    try:
        return json.dumps(
            _prepare(material),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
            allow_nan=False,
        ).encode("utf-8")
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


def _prepare_dict(value: dict[object, object]) -> dict[str, JsonValue]:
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
