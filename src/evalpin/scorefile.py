"""The score file ``.evalpin/scores.json``: build, write, read, and compare.

The file is committed and ``check`` compares it with the scores from the recordings. Every
number is an integer in units of 0.0001, and the bytes are the same for the same input.
"""

import json
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    ValidationError,
)
from pydantic_core import PydanticCustomError

import evalpin
from evalpin import paths
from evalpin.config import GRADER_ID_PATTERN, SUITE_NAME_PATTERN
from evalpin.errors import UsageError
from evalpin.scoring import MetricScore, format_units

FORMAT_VERSION: Final = 1
MISMATCH: Final = "score file does not match the recordings"
_VERSION_TEXT_LIMIT: Final = 40


class ScoreFileError(UsageError):
    """The score file cannot be read."""


_READ_FIX: Final = "Restore the file from git, or run `evalpin record` to write it again."
_VERSION_FIX: Final = (
    "Use the evalpin version that wrote the file, or delete the file and record again."
)
_BASE_READ_FIX: Final = (
    "Correct the file on the base branch: run `evalpin record` there, then commit the file."
)
_BASE_VERSION_FIX: Final = "Use the evalpin version that the base branch uses."


def _cannot_read(where: str, why: str, fix: str = _READ_FIX) -> ScoreFileError:
    return ScoreFileError("the score file cannot be read", where=where, why=why, fix=fix)


class ScoreFileVersionError(UsageError):
    """The score file has a ``format_version`` that this evalpin does not know.

    This is not a ``ScoreFileError``. ``record`` can replace a damaged file, but it must not
    replace a file that another version of evalpin wrote.
    """


# The file can come from a fork. Only names that a config can have are accepted, so a name
# cannot put a newline or a control character into a line that evalpin prints.
_SuiteName = Annotated[str, StringConstraints(pattern=SUITE_NAME_PATTERN)]
_GraderId = Annotated[str, StringConstraints(pattern=GRADER_ID_PATTERN)]


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


def _require_int(value: object) -> object:
    """Reject a bool or a float before a ``Literal[1]`` check. ``True == 1.0 == 1`` in Python."""
    if type(value) is not int:
        raise PydanticCustomError("literal_error", "Input should be 1")
    return value


class GateEntry(_Model):
    """A gate. Only the keys that are set are written."""

    max_drop_e4: int | None = Field(default=None, ge=0, le=10000)
    min_e4: int | None = Field(default=None, ge=0, le=10000)


class MetricEntry(_Model):
    """The score of one grader."""

    case_count: int = Field(ge=1)
    gate: GateEntry | None = None
    grader_fingerprint: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    score_e4: int = Field(ge=0, le=10000)


class SuiteEntry(_Model):
    """The metrics of one suite, by grader id."""

    metrics: dict[_GraderId, MetricEntry]


class ScoreFile(_Model):
    """The content of the score file."""

    evalpin_version: str
    format_version: Annotated[Literal[1], BeforeValidator(_require_int)]
    suites: dict[_SuiteName, SuiteEntry]


def from_metrics(metrics: Sequence[MetricScore]) -> dict[str, SuiteEntry]:
    """Group the metrics by suite."""
    grouped: dict[str, dict[str, MetricEntry]] = {}
    for metric in metrics:
        gate = metric.gate
        grouped.setdefault(metric.suite, {})[metric.grader_id] = MetricEntry(
            case_count=metric.case_count,
            gate=None
            if gate is None
            else GateEntry(max_drop_e4=gate.max_drop_e4, min_e4=gate.min_e4),
            grader_fingerprint=metric.grader_fingerprint,
            score_e4=metric.score_e4,
        )
    return {suite: SuiteEntry(metrics=entries) for suite, entries in grouped.items()}


def updated(
    existing: ScoreFile | None,
    calculated: Mapping[str, SuiteEntry],
    *,
    config_suites: Collection[str],
) -> ScoreFile:
    """Return the new file. Calculated suites replace old ones; suites not in config go."""
    suites: dict[str, SuiteEntry] = {}
    if existing is not None:
        suites.update(
            {name: entry for name, entry in existing.suites.items() if name in config_suites}
        )
    suites.update(calculated)
    return ScoreFile(
        evalpin_version=evalpin.__version__, format_version=FORMAT_VERSION, suites=suites
    )


def score_file_bytes(score_file: ScoreFile) -> bytes:
    """Return the bytes of the file: sorted keys, indent 2, final newline, no ``None`` fields."""
    data = score_file.model_dump(mode="json", exclude_none=True)
    text = json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False)
    return (text + "\n").encode("utf-8")


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            message = f"duplicate key {key!r}"
            raise ValueError(message)
        result[key] = value
    return result


def _reject_float(text: str) -> object:
    message = f"{text} is not an integer; the score file has integers only"
    raise ValueError(message)


def _reject_constant(name: str) -> object:
    message = f"{name} is not allowed"
    raise ValueError(message)


def _check_version(text: str, *, where: str, fix: str) -> None:
    """Raise ``ScoreFileVersionError`` if the file names another version.

    This runs before the strict parse, because the file of another version can have floats or
    unknown keys. A file that is not JSON, or has no version, is damaged: the strict parse
    reports it.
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
    raise ScoreFileVersionError(
        f"the score file has format_version {shown}, "
        f"and this evalpin reads format_version {FORMAT_VERSION}",
        where=where,
        fix=fix,
    )


def _parse(raw: bytes, *, where: str, read_fix: str, version_fix: str) -> ScoreFile:
    """Validate the bytes of a score file. ``where`` and the fixes go into the error."""
    try:
        text = raw.decode("utf-8-sig")
        _check_version(text, where=where, fix=version_fix)
        loaded = json.loads(
            text,
            object_pairs_hook=_no_duplicates,
            parse_float=_reject_float,
            parse_constant=_reject_constant,
        )
        return ScoreFile.model_validate(loaded)
    except ValidationError as exc:
        errors = exc.errors()
        first = errors[0] if errors else None
        field = ".".join(str(part) for part in first["loc"]) if first else ""
        detail = f"{field}: {first['msg']}" if first else "invalid score file"
        raise _cannot_read(where, detail, read_fix) from exc
    except (ValueError, RecursionError) as exc:  # UnicodeDecodeError and JSONDecodeError
        raise _cannot_read(where, f"{type(exc).__name__}: {exc}", read_fix) from exc


def parse_base_score_file(raw: bytes, *, where: str) -> ScoreFile:
    """Validate the score file of the base branch. ``where`` names the file and the ref.

    Raise the errors of ``read_score_file``. A base file that cannot be read is never the same
    as no base file: the comparison would stop with no failure.
    """
    return _parse(raw, where=where, read_fix=_BASE_READ_FIX, version_fix=_BASE_VERSION_FIX)


def read_score_file(path: Path) -> ScoreFile | None:
    """Read and validate the score file. Return ``None`` if it does not exist.

    Raise ``ScoreFileVersionError`` for another ``format_version``, and ``ScoreFileError`` for
    any other problem.
    """
    try:
        raw = paths.read_bytes_nofollow(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _cannot_read(path.as_posix(), f"{type(exc).__name__}: {exc.strerror or exc}") from exc
    return _parse(raw, where=path.as_posix(), read_fix=_READ_FIX, version_fix=_VERSION_FIX)


def _suites_data(suites: Mapping[str, SuiteEntry]) -> dict[str, JsonValue]:
    return {
        name: entry.model_dump(mode="json", exclude_none=True) for name, entry in suites.items()
    }


def compared_fields(score_file: ScoreFile) -> dict[str, JsonValue]:
    """Return the part of the file that ``check`` compares: the suites, not the version."""
    return {"suites": _suites_data(score_file.suites)}


def _gate_text(gate: GateEntry | None) -> str:
    if gate is None:
        return "none"
    return json.dumps(gate.model_dump(mode="json", exclude_none=True), sort_keys=True)


def _metric_differences(label: str, committed: MetricEntry, calculated: MetricEntry) -> list[str]:
    lines: list[str] = []
    for field in ("case_count", "gate", "grader_fingerprint", "score_e4"):
        old, new = getattr(committed, field), getattr(calculated, field)
        if old != new:
            name = field
            if field == "gate":
                old, new = _gate_text(committed.gate), _gate_text(calculated.gate)
            elif field == "score_e4":  # the output has the same form for each score
                name, old, new = "score", format_units(old), format_units(new)
            lines.append(f"{label}: {name} is {old} in the file, {new} from the recordings")
    return lines


def differences(
    committed: ScoreFile | None,
    calculated: Mapping[str, SuiteEntry],
    *,
    suites: Collection[str],
) -> tuple[str, ...]:
    """Compare the given suites. Return one line per difference, sorted. Empty means equal."""
    if committed is None:
        return ("the score file does not exist",)
    lines: list[str] = []
    for suite in suites:
        old_suite, new_suite = committed.suites.get(suite), calculated.get(suite)
        if new_suite is None:
            if old_suite is not None:
                lines.append(f"{suite}: in the file, not in the config")
            continue
        if old_suite is None:
            lines.append(f"{suite}: missing in the file")
            continue
        for grader in set(old_suite.metrics) | set(new_suite.metrics):
            label = f"{suite}/{grader}"
            old, new = old_suite.metrics.get(grader), new_suite.metrics.get(grader)
            if old is None:
                lines.append(f"{label}: missing in the file")
            elif new is None:
                lines.append(f"{label}: in the file, not in the config")
            else:
                lines.extend(_metric_differences(label, old, new))
    return tuple(sorted(lines))


def write_if_changed(path: Path, score_file: ScoreFile) -> bool:
    """Write the file if the compared fields changed. Keep the old bytes if not.

    A damaged file is replaced. A file with another ``format_version`` is never replaced:
    ``ScoreFileVersionError`` goes to the caller.
    """
    try:
        existing = read_score_file(path)
    except ScoreFileError:
        existing = None
    if existing is not None and compared_fields(existing) == compared_fields(score_file):
        return False
    paths.atomic_write_bytes(path, score_file_bytes(score_file))
    return True
