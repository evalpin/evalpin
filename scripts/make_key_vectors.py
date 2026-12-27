"""Print tests/vectors/request_key_v1.json, made from the rules of the request key.

    python scripts/make_key_vectors.py | cmp - tests/vectors/request_key_v1.json

The rules are in docs/reference.md, "Request key". This script is a second implementation of them:
it uses only the standard library and no evalpin code. So it can help you to write one in a
different language. It writes no file. If the output is different from the file, the script is
wrong and not the file: a changed vector makes the recordings of all users stale.
"""

import hashlib
import json
import math
import re
import sys
import unicodedata
from typing import Any
from urllib.parse import urlsplit

OPENAI = "https://api.openai.com/v1"


# --- the rules ---


def text(value: str) -> str:
    """Rules 1, 2, 7: line ends, NFC, and the escapes."""
    normal = unicodedata.normalize("NFC", re.sub(r"\r+\n", "\n", value))
    normal.encode("utf-8")  # a lone surrogate is a UnicodeEncodeError, which is a ValueError
    return json.dumps(normal, ensure_ascii=False)


def to_json(value: Any, *, sort: bool = True) -> str:
    """Return the canonical JSON. With no ``sort``, the keys keep their order."""
    if isinstance(value, str):
        return text(value)
    if isinstance(value, list):
        return f"[{','.join(to_json(item, sort=sort) for item in value)}]"
    if isinstance(value, dict):
        # The JSON text of a key sorts differently from the key, for example with a quote in it.
        pairs = [(json.loads(text(key)), to_json(item, sort=sort)) for key, item in value.items()]
        if len({key for key, _ in pairs}) != len(pairs):
            message = "two equal keys after rules 1 and 2"
            raise ValueError(message)
        ordered = sorted(pairs, key=lambda pair: pair[0]) if sort else pairs  # rule 5
        return f"{{{','.join(f'{text(key)}:{item}' for key, item in ordered)}}}"  # rule 6
    if isinstance(value, float):
        if not math.isfinite(value):
            message = "the number is not finite"
            raise ValueError(message)
        return str(int(value)) if value.is_integer() else json.dumps(value)  # rules 3 and 4
    return json.dumps(value)  # an integer, true, false, or null


def has_object(value: Any) -> bool:
    if isinstance(value, list):
        return any(map(has_object, value))
    return isinstance(value, dict)


def normal_url(url: str) -> str:
    """Scheme and host in lower case, no default port, and no ``/`` at the end.

    The URL must be valid. This function does not look for errors in it.
    """
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:  # an IPv6 address: ``hostname`` has no brackets
        host = f"[{host}]"
    default = {"http": 80, "https": 443}[parts.scheme]
    port = "" if parts.port in (None, default) else f":{parts.port}"
    return f"{parts.scheme}://{host}{port}{parts.path.rstrip('/')}"


# --- the examples ---


def user(content: str) -> list[dict[str, str]]:
    return [{"content": content, "role": "user"}]


def live(params: dict[str, Any], messages: Any = None, *, url: str = OPENAI) -> dict[str, Any]:
    """Return the key material of a request to a real provider."""
    texts = {
        name: to_json(value, sort=False) for name, value in params.items() if has_object(value)
    }
    return {
        "base_url": normal_url(url),
        "key_version": 1,
        "kind": "completion",
        "messages": messages or user("hi"),
        "model": "gpt-6-luna",
        **({"object_params": dict(sorted(texts.items()))} if texts else {}),
        "params": params,
        "provider_type": "openai-compatible",
    }


def fake(reply: str, rules: list[dict[str, str]], content: str) -> dict[str, Any]:
    """Return the key material of a request to the provider ``fake``."""
    return {
        "base_url": None,
        "fake": {"default_reply": reply, "rules": rules},
        "key_version": 1,
        "kind": "completion",
        "messages": user(content),
        "model": "fake-1",
        "params": {"temperature": 0},
        "provider_type": "fake",
    }


def schema(*names: str) -> dict[str, Any]:
    """Return params with a reply schema. Its properties have the order of ``names``."""
    properties = {name: {"type": "string"} for name in names}
    reply = {"name": "reply", "schema": {"type": "object", "properties": properties}}
    return {
        "max_tokens": 300,
        "response_format": {"type": "json_schema", "json_schema": reply},
    }


def reverse_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: reverse_keys(value[key]) for key in reversed(value)}
    return [reverse_keys(item) for item in value] if isinstance(value, list) else value


SUPPORT = [
    {"content": "You are a support agent. Answer in one sentence.", "role": "system"},
    *user("Question: How do I reset my password?\n"),
]
COLD = {"temperature": 0}
BASIC = live({"max_tokens": 300, "temperature": 0}, SUPPORT)
CONTROL = "".join(map(chr, range(0x20))) + '\x7f"\\'
URL_INPUT = "HTTPS://API.OpenAI.com:443/v1/"

# This example is only for the order of the keys (rule 5). It is older than ``object_params``, so it
# does not have this field although a param contains an object.
KEY_ORDER = live(
    {"B": 1, "Z": 2, "a": 3, "\u00e9": {"x": 1, "y": 2}, "\u65e5": True}
    | {"\uff5e": False, "\U0001f600": None}
)
del KEY_ORDER["object_params"]

MATERIALS: dict[str, dict[str, Any]] = {
    "completion-basic": BASIC,
    "completion-basic-unsorted-input": reverse_keys(BASIC),
    "fake-init": fake("unknown", [{"match": "2+2", "reply": "4"}], "Answer briefly. 2+2?"),
    "crlf-to-lf": live(COLD, user("a\r\nb\rc\r\n\r\nd")),
    "nfd-to-nfc": live({"cafe\u0301": 1, **COLD}, user("Re\u0301sume\u0301 cafe\u0301")),
    "non-ascii-unescaped": live(
        COLD,
        user("Gr\u00fc\u00dfe, \u65e5\u672c\u8a9e, \u041f\u0440\u0438\u0432\u0435\u0442"),
    ),
    "emoji-non-bmp": live(COLD, user("ok \U0001f600 end")),
    "control-chars": live(COLD, user(CONTROL)),
    "float-integral": live({"a": 1.0, "b": -0.0, "c": 1e22}),
    "float-shortest": live({"a": 0.1, "b": 0.30000000000000004, "c": 1e-07}),
    "big-integer": live({"neg": -9223372036854775809, "seed": 18446744073709551617}),
    "key-order-unicode": KEY_ORDER,
    "base-url-normalized": live(COLD, url=URL_INPUT),
    "params-no-default": live({"max_tokens": 300}, SUPPORT),
    "fake-rules-order": fake(
        "fake reply",
        [{"match": "b", "reply": "first"}, {"match": "a", "reply": "second"}],
        "hi",
    ),
    "fake-empty-rules-crlf": fake("fake reply", [], "line one\r\r\nline two\r\n"),
    "cr-in-object-key": live({"a\r\nb": 1, **COLD}),
    "object-params-reasoning-first": live(schema("reasoning", "answer")),
    "object-params-answer-first": live(schema("answer", "reasoning")),
    "object-params-in-list-normalized": live(
        {
            "stop": ["a", "b"],
            "extras": ["x", [{"z": 1.0, "cafe\u0301": "p\r\nq", "b": None}]],
            "metadata": {},
            "temperature": 0.5,
        }
    ),
    "object-params-accent-after-escape": live({"metadata": {"a": "\n\u0301"}}),
}
REJECTS = {
    "nan": '{"params": {"x": NaN}}',
    "infinity": '{"params": {"x": Infinity}}',
    "lone-surrogate": '{"messages": [{"content": "\\ud800", "role": "user"}]}',
}


def vector(name: str, material: dict[str, Any]) -> dict[str, Any]:
    canonical = to_json(material)
    return {
        **({"base_url_input": URL_INPUT} if name == "base-url-normalized" else {}),
        "canonical_json": canonical,
        "key_material": material,
        "name": name,
        "request_key": f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}",
    }


def reject(name: str, input_text: str) -> dict[str, str]:
    try:
        to_json(json.loads(input_text))
    except ValueError:
        return {"error": "KeyMaterialError", "input_text": input_text, "name": name}
    message = f"the rules must refuse {name}"
    raise RuntimeError(message)


def main() -> None:
    document = {
        "key_version": 1,
        "rejects": [reject(*item) for item in REJECTS.items()],
        "vectors": [vector(*item) for item in MATERIALS.items()],
    }
    # Bytes, because Windows changes the line ends of a text output.
    sys.stdout.buffer.write((json.dumps(document, indent=2) + "\n").encode("ascii"))


if __name__ == "__main__":
    main()
