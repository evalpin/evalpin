"""Tests for evalpin.recordings (#9). Expected values come from the spec and the golden vectors.

The Recording in the example test is built with evalpin_version "0.1.0" directly. So the test does not depend on
the installed package version. The round trip test uses make_recording and evalpin.__version__.
"""

from __future__ import annotations

import json
import socket
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError

import evalpin
from evalpin.keys import request_key
from evalpin.messages import JsonValue, ProviderResponse, Usage
from evalpin.recordings import (
    EDITED_BY_HAND,
    FORMAT_VERSION,
    Fresh,
    Missing,
    RecordedResponse,
    RecordedUsage,
    Recording,
    RecordingDataError,
    RecordingReadError,
    RecordingVersionError,
    Stale,
    classify,
    find_orphans,
    make_recording,
    read_recording,
    recording_bytes,
    write_recording,
)

VECTORS = Path(__file__).parent.parent / "vectors" / "request_key_v1.json"

REAL_KEY = "sha256:bc9aa9c989c6fb048619c53143754c7a73539093ad5c288240a26177011e16d1"

EXPECTED_EXAMPLE = r"""{
  "cost_usd": 0.0000086,
  "evalpin_version": "0.1.0",
  "format_version": 1,
  "key_material": {
    "base_url": "https://api.openai.com/v1",
    "key_version": 1,
    "kind": "completion",
    "messages": [
      {
        "content": "You are a support agent. Answer in one sentence.",
        "role": "system"
      },
      {
        "content": "Question: How do I reset my password?\n",
        "role": "user"
      }
    ],
    "model": "gpt-6-luna",
    "params": {
      "max_tokens": 300,
      "temperature": 0
    },
    "provider_type": "openai-compatible"
  },
  "request_key": "sha256:bc9aa9c989c6fb048619c53143754c7a73539093ad5c288240a26177011e16d1",
  "response": {
    "finish_reason": "stop",
    "model": "gpt-6-luna-2026-11-01",
    "text": "Use the reset link on the login page."
  },
  "usage": {
    "input_tokens": 41,
    "output_tokens": 9
  }
}
"""


class NetworkBlockedError(Exception):
    """Raised when a test tries to use the network."""


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise NetworkBlockedError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def example_material() -> dict[str, JsonValue]:
    """The key material of Example A: entry "completion-basic" of the golden vector file."""
    data = json.loads(VECTORS.read_text(encoding="utf-8"))
    for entry in data["vectors"]:
        if entry["name"] == "completion-basic":
            assert entry["request_key"] == REAL_KEY
            return cast("dict[str, JsonValue]", entry["key_material"])
    pytest.fail("vector completion-basic not found")


def example_recording(usage: RecordedUsage | None = None) -> Recording:
    return Recording(
        evalpin_version="0.1.0",
        format_version=1,
        key_material=example_material(),
        request_key=REAL_KEY,
        response=RecordedResponse(
            finish_reason="stop",
            model="gpt-6-luna-2026-11-01",
            text="Use the reset link on the login page.",
        ),
        usage=usage,
        cost_usd=Decimal("0.0000086"),
    )


def example_with_usage() -> Recording:
    return example_recording(RecordedUsage(input_tokens=41, output_tokens=9))


def write_example(tmp_path: Path) -> Path:
    path = tmp_path / "support-qa" / "q-001.json"
    write_recording(path, example_with_usage())
    return path


def edit_text(path: Path, old: str, new: str) -> None:
    """Edit the file text as a person would: read, replace one substring, write back."""
    text = path.read_bytes().decode("utf-8")
    assert text.count(old) == 1
    path.write_bytes(text.replace(old, new).encode("utf-8"))


def test_constants() -> None:
    assert FORMAT_VERSION == 1
    assert EDITED_BY_HAND == "file edited by hand"


def test_example_bytes_equal_the_hand_written_text() -> None:
    assert recording_bytes(example_with_usage()) == EXPECTED_EXAMPLE.encode("utf-8")


def test_example_bytes_have_no_bom_and_one_final_newline() -> None:
    data = recording_bytes(example_with_usage())
    assert not data.startswith(b"\xef\xbb\xbf")
    assert data.endswith(b"}\n")
    assert not data.endswith(b"\n\n")


def test_written_file_has_the_example_bytes(tmp_path: Path) -> None:
    path = write_example(tmp_path)
    assert path.read_bytes() == EXPECTED_EXAMPLE.encode("utf-8")


def test_usage_none_is_written_as_null() -> None:
    data = recording_bytes(example_recording(None)).decode("utf-8")
    assert '"usage": null\n' in data
    assert data == EXPECTED_EXAMPLE.replace(
        '"usage": {\n    "input_tokens": 41,\n    "output_tokens": 9\n  }',
        '"usage": null',
    )


def test_null_finish_reason_and_model_are_written_as_null() -> None:
    recording = example_recording().model_copy(
        update={"response": RecordedResponse(finish_reason=None, model=None, text="t")}
    )
    data = recording_bytes(recording).decode("utf-8")
    assert '"finish_reason": null,\n    "model": null,\n    "text": "t"' in data


def test_non_ascii_text_is_written_as_utf8_not_escaped() -> None:
    recording = example_recording().model_copy(
        update={"response": RecordedResponse(finish_reason="stop", model="m", text="café ☃")}
    )
    data = recording_bytes(recording)
    assert "café ☃".encode() in data
    assert b"\\u" not in data


def test_small_cost_is_plain_decimal_text_without_exponent() -> None:
    recording = example_recording().model_copy(update={"cost_usd": Decimal("0.00000001")})
    assert b'"cost_usd": 0.00000001,\n' in recording_bytes(recording)


def test_zero_cost_is_written_as_a_json_number() -> None:
    recording = example_recording().model_copy(update={"cost_usd": Decimal(0)})
    assert b'"cost_usd": 0,\n' in recording_bytes(recording)


def test_second_write_of_the_same_recording_gives_the_same_bytes(tmp_path: Path) -> None:
    path = tmp_path / "s" / "c.json"
    recording = example_with_usage()
    write_recording(path, recording)
    first = path.read_bytes()
    write_recording(path, recording)
    assert path.read_bytes() == first
    assert recording_bytes(recording) == first


def test_round_trip_equals_the_original(tmp_path: Path) -> None:
    material = example_material()
    response = ProviderResponse(
        text="Use the reset link on the login page.",
        usage=Usage(input_tokens=41, output_tokens=9),
        finish_reason="stop",
        model="gpt-6-luna-2026-11-01",
        raw={"id": "resp-1"},
    )
    original = make_recording(material, response, Decimal("0.0000086"))
    path = tmp_path / "support-qa" / "q-001.json"
    write_recording(path, original)
    assert read_recording(path) == original


def test_round_trip_with_usage_none_and_odd_text(tmp_path: Path) -> None:
    response = ProviderResponse(
        text='line1\nline2 "quoted" \\ café ☃ \U0001f600',
        usage=None,
        finish_reason=None,
        model=None,
        raw={},
    )
    original = make_recording(example_material(), response, Decimal("1.25"))
    path = tmp_path / "c.json"
    write_recording(path, original)
    assert read_recording(path) == original


def test_make_recording_fields() -> None:
    material = example_material()
    response = ProviderResponse(
        text="hello",
        usage=Usage(input_tokens=3, output_tokens=4),
        finish_reason="length",
        model="reported-model",
        raw={"id": "resp-1", "system_fingerprint": "fp"},
    )
    recording = make_recording(material, response, Decimal("0.5"))
    assert recording.evalpin_version == evalpin.__version__
    assert recording.format_version == 1
    assert recording.key_material == material
    assert recording.request_key == request_key(material) == REAL_KEY
    assert recording.response == RecordedResponse(
        finish_reason="length", model="reported-model", text="hello"
    )
    assert recording.usage == RecordedUsage(input_tokens=3, output_tokens=4)
    assert recording.cost_usd == Decimal("0.5")
    assert "raw" not in recording_bytes(recording).decode("utf-8")
    assert "resp-1" not in recording_bytes(recording).decode("utf-8")


def test_make_recording_without_usage() -> None:
    response = ProviderResponse(text="x", usage=None, finish_reason=None, model=None, raw={})
    assert make_recording(example_material(), response, Decimal(0)).usage is None


def test_make_recording_copies_the_material() -> None:
    material = example_material()
    response = ProviderResponse(text="x", usage=None, finish_reason=None, model=None, raw={})
    recording = make_recording(material, response, Decimal(0))
    material["model"] = "changed"
    assert recording.key_material["model"] == "gpt-6-luna"


def test_read_example_file_values(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_bytes(EXPECTED_EXAMPLE.encode("utf-8"))
    assert read_recording(path) == example_with_usage()


def test_read_accepts_a_utf8_bom(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_bytes(b"\xef\xbb\xbf" + EXPECTED_EXAMPLE.encode("utf-8"))
    assert read_recording(path) == example_with_usage()


def test_read_accepts_a_json_integer_cost(tmp_path: Path) -> None:
    path = write_example(tmp_path)
    edit_text(path, '"cost_usd": 0.0000086', '"cost_usd": 2')
    assert read_recording(path).cost_usd == Decimal(2)


def test_read_missing_file_raises_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        read_recording(tmp_path / "missing.json")


def test_recordings_are_frozen() -> None:
    recording = example_with_usage()
    with pytest.raises(ValueError, match="frozen"):
        recording.request_key = "sha256:" + "0" * 64  # type: ignore[misc]


def test_hand_edit_of_a_message_gives_stale_edited_by_hand(tmp_path: Path) -> None:
    path = write_example(tmp_path)
    assert classify(path, REAL_KEY) == Fresh(example_with_usage())
    edit_text(path, "reset my password", "reset my passwords")
    status = classify(path, REAL_KEY)
    assert isinstance(status, Stale)
    assert status.reason == "file edited by hand"
    assert status.recording is not None
    assert status.recording.key_material != example_material()


def test_hand_edit_of_the_expected_key_argument_does_not_matter_when_edited_by_hand(
    tmp_path: Path,
) -> None:
    path = write_example(tmp_path)
    edit_text(path, "reset my password", "reset my passwords")
    status = classify(path, "sha256:" + "1" * 64)
    assert isinstance(status, Stale)
    assert status.reason == EDITED_BY_HAND


def test_hand_edit_of_the_request_key_gives_stale_edited_by_hand(tmp_path: Path) -> None:
    path = write_example(tmp_path)
    forged = "sha256:" + "2" * 64
    edit_text(path, REAL_KEY, forged)
    status = classify(path, forged)
    assert isinstance(status, Stale)
    assert status.reason == EDITED_BY_HAND


def test_hand_edit_of_the_response_text_stays_fresh_because_the_response_is_not_in_the_key(
    tmp_path: Path,
) -> None:
    path = write_example(tmp_path)
    edit_text(path, "Use the reset link on the login page.", "Click the link.")
    status = classify(path, REAL_KEY)
    assert isinstance(status, Fresh)
    assert status.recording.response.text == "Click the link."


def test_key_material_that_cannot_be_hashed_gives_stale_edited_by_hand(tmp_path: Path) -> None:
    path = write_example(tmp_path)
    edit_text(path, '"key_version": 1,', '"key_version": 1,\n    "extra": [1e999],')
    # 1e999 is a float infinity after parsing, which the key hash rejects (not NaN literal text).
    status = classify(path, REAL_KEY)
    assert isinstance(status, Stale)
    assert status.reason == EDITED_BY_HAND


def test_missing_file_gives_missing(tmp_path: Path) -> None:
    assert classify(tmp_path / "none" / "x.json", REAL_KEY) == Missing()


def test_matching_key_gives_fresh_with_the_recording(tmp_path: Path) -> None:
    path = write_example(tmp_path)
    assert classify(path, REAL_KEY) == Fresh(example_with_usage())


def test_other_key_version_wins_over_the_hand_edit_reason(tmp_path: Path) -> None:
    path = write_example(tmp_path)
    edit_text(path, '"key_version": 1', '"key_version": 2')
    status = classify(path, REAL_KEY)
    assert isinstance(status, Stale)
    assert status.reason == "key_version changed; all recordings are stale; see CHANGELOG"


@pytest.mark.parametrize("value", ["true", "1.5", '"1"', "null"])
def test_key_version_that_is_no_integer_is_a_hand_edit(tmp_path: Path, value: str) -> None:
    path = write_example(tmp_path)
    edit_text(path, '"key_version": 1', f'"key_version": {value}')
    status = classify(path, REAL_KEY)
    assert isinstance(status, Stale)
    assert status.reason == EDITED_BY_HAND


def test_different_expected_key_gives_stale_request_changed(tmp_path: Path) -> None:
    path = write_example(tmp_path)
    status = classify(path, "sha256:" + "3" * 64)
    assert status == Stale("request changed", example_with_usage())


def bad_variants() -> list[tuple[str, bytes]]:
    good = EXPECTED_EXAMPLE
    return [
        ("invalid-json", b'{"cost_usd": '),
        ("empty", b""),
        ("not-an-object", b"[1, 2]"),
        ("invalid-utf8", good.encode("utf-8").replace(b"Use the", b"Use \xff\xfe the")),
        (
            "duplicate-key",
            good.replace(
                '"format_version": 1,', '"format_version": 1,\n  "format_version": 1,'
            ).encode(),
        ),
        ("nan", good.replace("0.0000086", "NaN").encode()),
        ("infinity", good.replace("0.0000086", "Infinity").encode()),
        ("bad-request-key-pattern", good.replace(REAL_KEY, "sha256:XYZ").encode()),
        ("uppercase-hex-key", good.replace(REAL_KEY, "sha256:" + "A" * 64).encode()),
        ("no-format-version", good.replace('  "format_version": 1,\n', "").encode()),
        ("version-2-but-not-json", b'{"format_version": 2'),
        ("unknown-key", good.replace('"cost_usd"', '"extra": 1,\n  "cost_usd"').encode()),
        (
            "missing-key",
            good.replace(
                '  "usage": {\n    "input_tokens": 41,\n    "output_tokens": 9\n  }\n', '  "x": 1\n'
            ).encode(),
        ),
        ("negative-cost", good.replace("0.0000086", "-1").encode()),
        ("bool-cost", good.replace("0.0000086", "true").encode()),
        ("string-cost", good.replace("0.0000086", '"0.5"').encode()),
        ("negative-tokens", good.replace('"input_tokens": 41', '"input_tokens": -1').encode()),
        (
            "deep-nesting",
            b'{"key_material": ' + b"[" * 200_000 + b"]" * 200_000 + b"}",
        ),
    ]


@pytest.mark.parametrize(
    ("name", "content"), bad_variants(), ids=[name for name, _ in bad_variants()]
)
def test_unreadable_file_gives_stale_with_one_line_reason(
    tmp_path: Path, name: str, content: bytes
) -> None:
    path = tmp_path / f"{name}.json"
    path.write_bytes(content)
    status = classify(path, REAL_KEY)
    assert isinstance(status, Stale)
    assert status.recording is None
    assert status.reason.startswith("unreadable: ")
    assert "\n" not in status.reason
    assert "\r" not in status.reason


@pytest.mark.parametrize(
    ("name", "content"), bad_variants(), ids=[name for name, _ in bad_variants()]
)
def test_read_recording_raises_read_error_with_reason(
    tmp_path: Path, name: str, content: bytes
) -> None:
    path = tmp_path / f"{name}.json"
    path.write_bytes(content)
    with pytest.raises(RecordingReadError) as info:
        read_recording(path)
    assert info.value.reason.startswith("unreadable: ")
    assert "\n" not in info.value.reason


def with_version(version: str) -> str:
    return EXPECTED_EXAMPLE.replace('"format_version": 1', f'"format_version": {version}')


# The last ones have content that version 1 does not permit. So a strict parse before the
# version check would call them damaged, and ``record`` would replace them.
OTHER_VERSIONS = [
    pytest.param(with_version("2"), "2", id="newer"),
    pytest.param(with_version("0"), "0", id="zero"),
    pytest.param(with_version("true"), "true", id="bool"),
    pytest.param(with_version("1.0"), "1.0", id="float"),
    pytest.param(with_version('"1"'), '"1"', id="text"),
    pytest.param(with_version("null"), "null", id="null"),
    pytest.param(with_version('"a\\n\\u001b[31m"'), '"a\\n\\u001b[31m"', id="control"),
    pytest.param(with_version('"' + "x" * 500 + '"'), '"' + "x" * 39 + "...", id="long"),
    pytest.param(with_version("[2]"), "of a wrong type", id="list"),
    pytest.param('{"format_version": 2, "trials": [], "new": NaN}', "2", id="new-shape"),
    pytest.param("\ufeff" + with_version("2"), "2", id="bom"),
]


@pytest.mark.parametrize(("text", "shown"), OTHER_VERSIONS)
def test_another_format_version_is_a_usage_error_and_the_file_stays(
    tmp_path: Path, text: str, shown: str
) -> None:
    path = tmp_path / "q-001.json"
    path.write_bytes(text.encode("utf-8"))
    message = (
        f"error: {path}: the recording has format_version {shown}, "
        "and this evalpin reads format_version 1. "
        "Use the evalpin version that wrote the file, or delete the file and record again."
    )
    with pytest.raises(RecordingVersionError) as info:
        classify(path, REAL_KEY)
    assert str(info.value) == message
    assert info.value.exit_code == 2
    with pytest.raises(RecordingVersionError) as info:
        write_recording(path, example_with_usage())
    assert str(info.value) == message
    assert path.read_bytes() == text.encode("utf-8")
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("version", [True, 1.0, 2])
def test_the_model_accepts_only_the_integer_1(version: object) -> None:
    data = example_with_usage().model_dump()
    with pytest.raises(ValidationError):
        Recording.model_validate({**data, "format_version": version})


def test_write_replaces_a_damaged_recording(tmp_path: Path) -> None:
    path = tmp_path / "q-001.json"
    path.write_bytes(b"<<<<<<< HEAD\n")
    write_recording(path, example_with_usage())
    assert read_recording(path) == example_with_usage()


def test_directory_in_place_of_file_gives_stale_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "dir.json"
    path.mkdir()
    status = classify(path, REAL_KEY)
    assert isinstance(status, Stale)
    assert status.recording is None
    assert status.reason.startswith("unreadable: ")


def test_find_orphans_with_a_mix_of_files(tmp_path: Path) -> None:
    suite = tmp_path / "suite"
    suite.mkdir()
    for name in ("q-001.json", "q-002.json", "z-old.json", "a-old.json", "m-old.json"):
        (suite / name).write_text("{}", encoding="utf-8")
    (suite / "notes.txt").write_text("x", encoding="utf-8")
    (suite / "q-003.json.bak").write_text("x", encoding="utf-8")
    (suite / ".q-009.json.0123456789abcdef.tmp").write_text("x", encoding="utf-8")
    (suite / ".hidden.json").write_text("{}", encoding="utf-8")
    (suite / "dir-named.json").mkdir()
    orphans = find_orphans(suite, ["q-001", "q-002"])
    assert orphans == (suite / "a-old.json", suite / "m-old.json", suite / "z-old.json")


def test_find_orphans_returns_a_tuple_and_accepts_any_collection(tmp_path: Path) -> None:
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "a.json").write_text("{}", encoding="utf-8")
    (suite / "b.json").write_text("{}", encoding="utf-8")
    assert find_orphans(suite, {"a"}) == (suite / "b.json",)
    assert find_orphans(suite, frozenset({"a", "b"})) == ()
    assert find_orphans(suite, []) == (suite / "a.json", suite / "b.json")


def test_find_orphans_of_a_missing_directory_is_empty(tmp_path: Path) -> None:
    assert find_orphans(tmp_path / "nope", ["a"]) == ()


def test_find_orphans_of_a_written_recording_set(tmp_path: Path) -> None:
    path = write_example(tmp_path)
    assert find_orphans(path.parent, ["q-001"]) == ()
    assert find_orphans(path.parent, ["other"]) == (path,)


def test_find_orphans_of_a_file_in_place_of_the_directory_is_empty(tmp_path: Path) -> None:
    not_a_dir = tmp_path / "suite"
    not_a_dir.write_text("x", encoding="utf-8")
    assert find_orphans(not_a_dir, ["a"]) == ()


def test_find_orphans_propagates_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(*_args: object, **_kwargs: object) -> None:
        raise PermissionError

    monkeypatch.setattr("evalpin.recordings.os.scandir", denied)
    with pytest.raises(PermissionError):
        find_orphans(tmp_path, ["a"])


def provider_response(**changes: str | None) -> ProviderResponse:
    fields: dict[str, str | None] = {"text": "ok", "finish_reason": "stop", "model": "m"}
    fields.update(changes)
    return ProviderResponse(
        text=cast("str", fields["text"]),
        usage=None,
        finish_reason=fields["finish_reason"],
        model=fields["model"],
        raw={},
    )


@pytest.mark.parametrize("field", ["text", "model", "finish_reason"])
@pytest.mark.parametrize("code", [0xD800, 0xDC00, 0xDFFF])
def test_make_recording_rejects_a_lone_surrogate(tmp_path: Path, field: str, code: int) -> None:
    response = provider_response(**{field: f"a{chr(code)}b"})
    with pytest.raises(RecordingDataError) as info:
        make_recording(example_material(), response, Decimal(1))
    message = str(info.value)
    assert message == (
        f"the provider response has a lone surrogate in {field}; it cannot be stored as UTF-8"
    )
    assert isinstance(info.value, ValueError)
    assert list(tmp_path.iterdir()) == []


def test_recorded_response_rejects_a_lone_surrogate_directly() -> None:
    with pytest.raises(ValueError, match="lone surrogate"):
        RecordedResponse(finish_reason=None, model=None, text="\ud83d")


def test_a_valid_surrogate_pair_character_is_accepted() -> None:
    response = RecordedResponse(finish_reason=None, model=None, text="\U0001f600")
    assert response.text == "\U0001f600"


def test_file_with_a_lone_surrogate_escape_in_the_text_is_unreadable(tmp_path: Path) -> None:
    path = write_example(tmp_path)
    edit_text(path, "Use the reset link on the login page.", "bad \\ud800 here")
    status = classify(path, REAL_KEY)
    assert isinstance(status, Stale)
    assert status.recording is None
    assert status.reason.startswith("unreadable: ")
    assert "\n" not in status.reason


def test_exact_cost_round_trips(tmp_path: Path) -> None:
    cost = Decimal("0.1234567890123456789")
    original = example_with_usage().model_copy(update={"cost_usd": cost})
    path = tmp_path / "c.json"
    write_recording(path, original)
    first = path.read_bytes()
    assert b'"cost_usd": 0.1234567890123456789,\n' in first
    loaded = read_recording(path)
    assert loaded == original
    assert loaded.cost_usd == cost
    write_recording(path, loaded)
    assert path.read_bytes() == first


def test_long_cost_is_not_rounded_by_the_canonical_text() -> None:
    cost = Decimal("0." + "1234567890" * 5 + "1")
    data = recording_bytes(example_recording().model_copy(update={"cost_usd": cost}))
    assert f'"cost_usd": 0.{"1234567890" * 5}1,\n'.encode() in data


def test_key_material_numbers_read_back_as_floats(tmp_path: Path) -> None:
    material = example_material()
    material["params"] = {
        "temperature": 0.1,
        "top_p": 1e-07,
        "nested": [0.5, {"x": 2.5e10}],
        "n": 3,
    }
    recording = example_recording().model_copy(
        update={"key_material": material, "request_key": request_key(material)}
    )
    path = tmp_path / "c.json"
    write_recording(path, recording)
    loaded = read_recording(path)
    params = cast("dict[str, JsonValue]", loaded.key_material["params"])
    assert params["temperature"] == 0.1
    assert type(params["temperature"]) is float
    assert params["top_p"] == 1e-07
    assert type(params["top_p"]) is float
    nested = cast("list[JsonValue]", params["nested"])
    assert nested[0] == 0.5
    assert type(nested[0]) is float
    inner = cast("dict[str, JsonValue]", nested[1])
    assert inner["x"] == 2.5e10
    assert type(inner["x"]) is float
    assert type(params["n"]) is int
    assert loaded == recording
    assert isinstance(classify(path, request_key(material)), Fresh)


def test_huge_float_in_key_material_stays_stale(tmp_path: Path) -> None:
    path = write_example(tmp_path)
    edit_text(path, '"temperature": 0', '"temperature": 1e999')
    status = classify(path, REAL_KEY)
    assert isinstance(status, Stale)
    assert status.reason == EDITED_BY_HAND


@pytest.mark.parametrize(
    ("cost", "text"),
    [
        (Decimal("0E-10"), "0"),
        (Decimal("-0"), "0"),
        (Decimal("0E-7"), "0"),
        (Decimal("1.50"), "1.5"),
        (Decimal("1E+2"), "100"),
        (Decimal("0.0000086"), "0.0000086"),
        (Decimal("10"), "10"),
        (Decimal("1.0"), "1"),
    ],
)
def test_cost_text_is_canonical_and_writes_are_idempotent(
    tmp_path: Path, cost: Decimal, text: str
) -> None:
    recording = example_with_usage().model_copy(update={"cost_usd": cost})
    first = recording_bytes(recording)
    assert f'"cost_usd": {text},\n'.encode() in first
    path = tmp_path / "c.json"
    write_recording(path, recording)
    again = recording_bytes(read_recording(path))
    assert again == first
