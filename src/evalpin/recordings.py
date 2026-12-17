"""Recording files: write, read, and classify (#9).

A recording is a committed file. ``check`` replays it with no network. So a write is atomic
and the bytes of a recording are the same for the same input (02 section 7.5).
"""

import contextlib
import json
import os
import re
import secrets
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    ValidationError,
    field_validator,
)
from pydantic_core import PydanticCustomError

import evalpin
from evalpin import paths
from evalpin.errors import KeyMaterialError, UsageError
from evalpin.keys import KEY_VERSION, request_key
from evalpin.messages import ProviderResponse

FORMAT_VERSION: Final = 1
EDITED_BY_HAND: Final = "file edited by hand"
REQUEST_CHANGED: Final = "request changed"
KEY_VERSION_CHANGED: Final = "key_version changed; all recordings are stale; see CHANGELOG"
_VERSION_TEXT_LIMIT: Final = 40
_LONE_SURROGATE: Final = re.compile("[\ud800-\udfff]")


class RecordingDataError(ValueError):
    """The provider response cannot be stored. The message is one line."""


class RecordingVersionError(UsageError):
    """The recording has a ``format_version`` that this evalpin does not know.

    This is not a ``RecordingReadError``. A damaged recording is stale, and ``record`` replaces
    it. A recording that another version of evalpin wrote must stay.
    """


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


def _require_int(value: object) -> object:
    """Reject a bool or a float before a ``Literal[1]`` check. ``True == 1.0 == 1`` in Python."""
    if type(value) is not int:
        raise PydanticCustomError("literal_error", "Input should be 1")
    return value


def _to_cost(value: object) -> Decimal:
    """Convert a JSON number to ``Decimal``: ``Decimal(repr(x))`` for a float. Reject a bool."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise PydanticCustomError("decimal_type", "Input should be a valid number")
    return Decimal(repr(value)) if isinstance(value, float) else Decimal(value)


Cost = Annotated[Decimal, BeforeValidator(_to_cost)]


class RecordedResponse(_Model):
    """The part of the provider response that evalpin stores."""

    finish_reason: str | None
    model: str | None
    text: str

    @field_validator("finish_reason", "model", "text")
    @classmethod
    def _no_lone_surrogate(cls, value: str | None) -> str | None:
        """Reject a lone surrogate: it cannot be written as UTF-8."""
        if value is not None and _LONE_SURROGATE.search(value):
            message = "lone surrogate; it cannot be stored as UTF-8"
            raise ValueError(message)
        return value


class RecordedUsage(_Model):
    """Token counts of the recorded call."""

    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)


class Recording(_Model):
    """The content of one recording file."""

    evalpin_version: str
    format_version: Annotated[Literal[1], BeforeValidator(_require_int)]
    key_material: dict[str, JsonValue]
    request_key: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    response: RecordedResponse
    usage: RecordedUsage | None
    cost_usd: Cost = Field(ge=0, allow_inf_nan=False)


def make_recording(
    material: Mapping[str, JsonValue], response: ProviderResponse, cost_usd: Decimal
) -> Recording:
    """Build the recording of one successful call. ``response.raw`` is not stored."""
    usage = response.usage
    try:
        recorded = RecordedResponse(
            finish_reason=response.finish_reason, model=response.model, text=response.text
        )
    except ValidationError as exc:
        field = ".".join(str(part) for part in exc.errors()[0]["loc"])
        message = (
            f"the provider response has a lone surrogate in {field}; it cannot be stored as UTF-8"
        )
        raise RecordingDataError(message) from exc
    return Recording(
        evalpin_version=evalpin.__version__,
        format_version=FORMAT_VERSION,
        key_material=dict(material),
        request_key=request_key(dict(material)),
        response=recorded,
        usage=None
        if usage is None
        else RecordedUsage(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens),
        cost_usd=cost_usd,
    )


def _cost_text(cost: Decimal) -> str:
    """Canonical plain decimal text: zero is ``0``, else no trailing zeros and no exponent."""
    if cost == 0:
        return "0"
    text = format(cost, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def recording_bytes(recording: Recording) -> bytes:
    """Return the bytes of the file: sorted keys, indent 2, final newline, plain decimal cost."""
    placeholder = f"cost-{secrets.token_hex(16)}"
    data = recording.model_dump(mode="json")
    data["cost_usd"] = placeholder
    text = json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False)
    quoted = json.dumps(placeholder)
    # The placeholder is random hex. Replace its one occurrence. A key or text cannot equal it.
    text = text.replace(quoted, _cost_text(recording.cost_usd), 1)
    return (text + "\n").encode("utf-8")


def write_recording(path: Path, recording: Recording) -> None:
    """Write the recording atomically.

    A file with another ``format_version`` is never replaced, also when it appeared during the
    run: ``RecordingVersionError`` goes to the caller.
    """
    with contextlib.suppress(FileNotFoundError, RecordingReadError):
        read_recording(path)
    paths.atomic_write_bytes(path, recording_bytes(recording))


class RecordingReadError(Exception):
    """A recording file cannot be read. ``reason`` is one line."""

    reason: str

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _read_bytes(path: Path) -> bytes:
    """The one place that reads a recording file."""
    return paths.read_bytes_nofollow(path)


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def _reject_constant(name: str) -> object:
    raise ValueError(f"{name} is not allowed")


def _floats(value: object) -> object:
    """Convert every ``Decimal`` in parsed JSON back to ``float``."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, list):
        return [_floats(item) for item in value]
    if isinstance(value, dict):
        return {key: _floats(item) for key, item in value.items()}
    return value


def _exact_cost(loaded: object) -> object:
    """Keep the top-level cost as ``Decimal``. Every other number is a ``float``."""
    if not isinstance(loaded, dict):
        return loaded
    return {key: item if key == "cost_usd" else _floats(item) for key, item in loaded.items()}


def _one_line(detail: str) -> str:
    return " ".join(detail.split())


def _unreadable(detail: str) -> RecordingReadError:
    return RecordingReadError(f"unreadable: {_one_line(detail)}")


def _check_version(path: Path, text: str) -> None:
    """Raise ``RecordingVersionError`` if the file names another version.

    The rules are those of the score file. This runs before the strict parse, because the file
    of another version can have unknown keys. A file that is not JSON, or has no version, is
    damaged: the strict parse reports it.
    """
    try:
        loaded = json.loads(text)
    except (ValueError, RecursionError):
        return
    if not isinstance(loaded, dict) or "format_version" not in loaded:
        return
    version = loaded["format_version"]
    if type(version) is int and version == FORMAT_VERSION:
        return
    # json.dumps escapes control characters. The text can come from a fork, so it has a limit.
    shown = "of a wrong type" if isinstance(version, dict | list) else json.dumps(version)
    if len(shown) > _VERSION_TEXT_LIMIT:
        shown = shown[:_VERSION_TEXT_LIMIT] + "..."
    raise RecordingVersionError(
        f"the recording has format_version {shown}, "
        f"and this evalpin reads format_version {FORMAT_VERSION}",
        where=str(path),
        fix="Use the evalpin version that wrote the file, or delete the file and record again.",
    )


def read_recording(path: Path) -> Recording:
    """Read and validate a recording. ``FileNotFoundError`` is not caught.

    Raise ``RecordingVersionError`` for another ``format_version``, and ``RecordingReadError``
    for any other problem.
    """
    try:
        raw = _read_bytes(path)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise _unreadable(f"{type(exc).__name__}: {exc.strerror or exc}") from exc
    try:
        text = raw.decode("utf-8-sig")
        _check_version(path, text)
        loaded = json.loads(
            text,
            object_pairs_hook=_no_duplicates,
            parse_constant=_reject_constant,
            parse_float=Decimal,
        )
        return Recording.model_validate(_exact_cost(loaded))
    except ValidationError as exc:
        errors = exc.errors()
        first = errors[0] if errors else None
        where = ".".join(str(part) for part in first["loc"]) if first else ""
        detail = f"{where}: {first['msg']}" if first else "invalid recording"
        raise _unreadable(detail) from exc
    except (ValueError, RecursionError) as exc:  # UnicodeDecodeError and JSONDecodeError
        raise _unreadable(f"{type(exc).__name__}: {exc}") from exc


@dataclass(frozen=True, slots=True)
class Fresh:
    """The recording matches the request."""

    recording: Recording


@dataclass(frozen=True, slots=True)
class Stale:
    """The recording cannot be used. ``recording`` is ``None`` when it is unreadable."""

    reason: str
    recording: Recording | None


@dataclass(frozen=True, slots=True)
class Missing:
    """There is no recording file."""


type Status = Fresh | Stale | Missing


def classify(path: Path, expected_key: str) -> Status:
    """Return the status of the recording at ``path`` for the request key ``expected_key``.

    A recording with another ``format_version`` has no status: ``RecordingVersionError``.
    """
    try:
        recording = read_recording(path)
    except FileNotFoundError:
        return Missing()
    except RecordingReadError as exc:
        return Stale(exc.reason, None)
    # Before the hash: other hashing rules give another key, and that is not a hand edit.
    version = recording.key_material.get("key_version")
    if type(version) is int and version != KEY_VERSION:
        return Stale(KEY_VERSION_CHANGED, recording)
    try:
        actual = request_key(recording.key_material)
    except (KeyMaterialError, RecursionError):
        return Stale(EDITED_BY_HAND, recording)
    if actual != recording.request_key:
        return Stale(EDITED_BY_HAND, recording)
    if recording.request_key != expected_key:
        return Stale(REQUEST_CHANGED, recording)
    return Fresh(recording)


def find_orphans(suite_dir: Path, case_ids: Collection[str]) -> tuple[Path, ...]:
    """Return the recording files in ``suite_dir`` whose case id is not in ``case_ids``.

    A symbolic link in the path raises ``ConfigError`` (exit 2).
    """
    paths.refuse_symlinks(suite_dir)
    try:
        with os.scandir(suite_dir) as entries:
            names = [
                entry.name
                for entry in entries
                if not entry.name.startswith(".")
                and entry.name.endswith(".json")
                and entry.is_file(follow_symlinks=False)
            ]
    except (FileNotFoundError, NotADirectoryError):
        return ()
    known = set(case_ids)
    return tuple(suite_dir / name for name in sorted(names) if name[: -len(".json")] not in known)
