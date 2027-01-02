"""Golden vectors for the request key (#8).

The expected canonical JSON and SHA-256 values in tests/vectors/request_key_v1.json were
written by hand from the rules of the request key and hashed with sha256sum. They never came
from running evalpin code. A change of any byte of the canonical form must fail this test.
"""

from __future__ import annotations

import json
import socket
import unicodedata
from pathlib import Path
from typing import Any

import pytest

from evalpin.config import OpenAICompatibleProviderConfig, SuiteConfig
from evalpin.errors import KeyMaterialError
from evalpin.keys import (
    KEY_VERSION,
    build_key_material,
    canonical_bytes,
    request_key,
)
from evalpin.messages import Message
from evalpin.urls import normalize_base_url

VECTOR_PATH = Path(__file__).parents[1] / "vectors" / "request_key_v1.json"
DATA: dict[str, Any] = json.loads(VECTOR_PATH.read_bytes())
VECTORS: list[dict[str, Any]] = DATA["vectors"]
REJECTS: list[dict[str, Any]] = DATA["rejects"]
UNIDATA = f"unicodedata.unidata_version={unicodedata.unidata_version}"


class NetworkBlockedError(RuntimeError):
    """Raised when a test tries to use the network."""


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise NetworkBlockedError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def test_file_header() -> None:
    assert DATA["key_version"] == 1
    assert KEY_VERSION == 1


def test_enough_vectors_and_unique_names() -> None:
    names = [vector["name"] for vector in VECTORS]
    assert len(names) >= 10
    assert len(set(names)) == len(names)
    reject_names = [reject["name"] for reject in REJECTS]
    assert len(set(reject_names)) == len(reject_names)
    assert {"nan", "infinity", "lone-surrogate"} <= set(reject_names)


def test_unsorted_input_has_unsorted_keys_and_the_key_of_the_sorted_input() -> None:
    by_name = {vector["name"]: vector for vector in VECTORS}
    unsorted = by_name["completion-basic-unsorted-input"]
    for keys in (
        list(unsorted["key_material"]),
        list(unsorted["key_material"]["params"]),
        list(unsorted["key_material"]["messages"][0]),
    ):
        assert keys != sorted(keys)
    assert unsorted["request_key"] == by_name["completion-basic"]["request_key"]


@pytest.mark.parametrize("vector", VECTORS, ids=[v["name"] for v in VECTORS])
def test_vector(vector: dict[str, Any]) -> None:
    material = vector["key_material"]
    expected = vector["canonical_json"].encode("utf-8")
    assert canonical_bytes(material) == expected, UNIDATA
    assert request_key(material) == vector["request_key"], UNIDATA
    assert vector["request_key"].startswith("sha256:")
    assert material["key_version"] == 1
    if "base_url_input" in vector:
        assert normalize_base_url(vector["base_url_input"]) == material["base_url"]


ORDERED = [vector for vector in VECTORS if "object_params" in vector["key_material"]]


@pytest.mark.parametrize("vector", ORDERED, ids=[v["name"] for v in ORDERED])
def test_object_params_come_from_params(vector: dict[str, Any]) -> None:
    """The texts of the file were written by hand from ``params`` in the same vector."""
    expected = vector["key_material"]
    suite = SuiteConfig(
        name="qa",
        provider="openai",
        model=expected["model"],
        params=expected["params"],
        prompt="p.yaml",
        cases="c.jsonl",
        graders=[{"id": "e", "type": "exact"}],  # type: ignore[list-item]
    )
    provider = OpenAICompatibleProviderConfig(
        type="openai-compatible", base_url=expected["base_url"], api_key_env="TEST_LLM_KEY"
    )
    material = build_key_material(suite, provider, [Message("user", "hi")])
    assert material == expected
    assert request_key(material) == vector["request_key"], UNIDATA


def test_the_order_vectors_differ_only_in_the_order_of_keys() -> None:
    by_name = {vector["name"]: vector for vector in VECTORS}
    first, second = (by_name[f"object-params-{x}-first"] for x in ("reasoning", "answer"))
    assert first["key_material"]["params"] == second["key_material"]["params"]
    assert first["request_key"] != second["request_key"]


@pytest.mark.parametrize("reject", REJECTS, ids=[r["name"] for r in REJECTS])
def test_reject(reject: dict[str, Any]) -> None:
    assert reject["error"] == "KeyMaterialError"
    material = json.loads(reject["input_text"])
    with pytest.raises(KeyMaterialError):
        canonical_bytes(material)
