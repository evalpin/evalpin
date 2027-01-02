"""The score file ``.evalpin/scores.json``: build, write, read, and compare.

The file is committed and ``check`` compares it with the scores from the recordings. Every
number is an integer in units of 0.0001, and the bytes are the same for the same input.
"""

import json
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BeforeValidator, Field

import evalpin
from evalpin import paths
from evalpin.config import GraderId, SuiteName
from evalpin.errors import UsageError, redact
from evalpin.scoring import MetricScore, format_units
from evalpin.strict_json import Model, loads, problem_of, require_int

FORMAT_VERSION: Final = 1
MISMATCH: Final = "score file does not match the recordings"
_VERSION_TEXT_LIMIT: Final = 40


class ScoreFileError(UsageError):
    """The score file cannot be read."""


@dataclass(frozen=True, slots=True)
class _Fixes:
    """What to do about a bad file: in the work tree, or on the base branch."""

    read: str
    version: str


_OWN: Final = _Fixes(
    "Restore the file from git, or run `evalpin record` to write it again.",
    "Use the evalpin version that wrote the file, or delete the file and record again.",
)
_BASE: Final = _Fixes(
    "Correct the file on the base branch: run `evalpin record` there, then commit the file.",
    "Use the evalpin version that the base branch uses.",
)


def _cannot_read(where: str, why: str, fix: str) -> ScoreFileError:
    return ScoreFileError("the score file cannot be read", where=where, why=why, fix=fix)


class ScoreFileVersionError(UsageError):
    """The score file has a ``format_version`` that this evalpin does not know.

    This is not a ``ScoreFileError``. ``record`` can replace a damaged file, but it must not
    replace a file that another version of evalpin wrote.
    """


# The file can come from a fork. ``SuiteName`` and ``GraderId`` accept only names that a config can
# have, so a name cannot put a newline or a control character into a line that evalpin prints.
class GateEntry(Model):
    """A gate. Only the keys that are set are written."""

    max_drop_e4: int | None = Field(default=None, ge=0, le=10000)
    max_e4: int | None = Field(default=None, ge=0, le=10000)
    min_e4: int | None = Field(default=None, ge=0, le=10000)


class MetricEntry(Model):
    """The score of one grader."""

    case_count: int = Field(ge=1)
    gate: GateEntry | None = None
    grader_fingerprint: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    score_e4: int = Field(ge=0, le=10000)


class SuiteEntry(Model):
    """The metrics of one suite, by grader id."""

    metrics: dict[GraderId, MetricEntry]


class ScoreFile(Model):
    """The content of the score file."""

    evalpin_version: str
    format_version: Annotated[Literal[1], BeforeValidator(require_int)]
    suites: dict[SuiteName, SuiteEntry]


def from_metrics(metrics: Sequence[MetricScore]) -> dict[str, SuiteEntry]:
    """Group the metrics by suite."""
    grouped: dict[str, dict[str, MetricEntry]] = {}
    for metric in metrics:
        gate = metric.gate
        grouped.setdefault(metric.suite, {})[metric.grader_id] = MetricEntry(
            case_count=metric.case_count,
            gate=None if gate is None else GateEntry(**asdict(gate)),
            grader_fingerprint=metric.grader_fingerprint,
            score_e4=metric.score_e4,
        )
    return {suite: SuiteEntry(metrics=entries) for suite, entries in grouped.items()}


def updated(
    existing: ScoreFile | None,
    calculated: dict[str, SuiteEntry],
    *,
    config_suites: Collection[str],
) -> ScoreFile:
    """Return the new file. Calculated suites replace old ones; suites not in config go."""
    old = {} if existing is None else existing.suites
    suites = {name: entry for name, entry in old.items() if name in config_suites} | calculated
    return ScoreFile(
        evalpin_version=evalpin.__version__, format_version=FORMAT_VERSION, suites=suites
    )


def score_file_bytes(score_file: ScoreFile) -> bytes:
    """Return the bytes of the file: sorted keys, indent 2, final newline, no ``None`` fields."""
    data = score_file.model_dump(mode="json", exclude_none=True)
    text = json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False)
    return (text + "\n").encode("utf-8")


def _reject_float(text: str) -> object:
    message = f"{text} is not an integer; the score file has integers only"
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
    shown = redact(shown)  # before the cut, because a part of a key is not found
    if len(shown) > _VERSION_TEXT_LIMIT:
        shown = shown[:_VERSION_TEXT_LIMIT] + "..."
    raise ScoreFileVersionError(
        f"the score file has format_version {shown}, "
        f"and this evalpin reads format_version {FORMAT_VERSION}",
        where=where,
        fix=fix,
    )


def _parse(raw: bytes, where: str, fixes: _Fixes) -> ScoreFile:
    try:
        text = raw.decode("utf-8-sig")
        _check_version(text, where=where, fix=fixes.version)
        return ScoreFile.model_validate(loads(text, _reject_float))
    except (ValueError, RecursionError) as exc:
        raise _cannot_read(where, problem_of(exc), fixes.read) from exc


def parse_base_score_file(raw: bytes, *, where: str) -> ScoreFile:
    """Validate the score file of the base branch. ``where`` names the file and the ref.

    Raise the errors of ``read_score_file``. A base file that cannot be read is never the same
    as no base file: the comparison would stop with no failure.
    """
    return _parse(raw, where, _BASE)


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
        why = f"{type(exc).__name__}: {exc.strerror or exc}"
        raise _cannot_read(path.as_posix(), why, _OWN.read) from exc
    return _parse(raw, path.as_posix(), _OWN)


def _field_text(field: str, value: object) -> str:
    match value:
        case GateEntry():
            return json.dumps(value.model_dump(mode="json", exclude_none=True), sort_keys=True)
        case None:
            return "none"
        case int() if field == "score_e4":  # the output has the same form for each score
            return format_units(value)
        case _:
            return str(value)


def _metric_differences(label: str, old: MetricEntry, new: MetricEntry) -> Iterator[str]:
    for (field, before), (_, now) in zip(old, new, strict=True):
        if before == now:
            continue
        if field == "grader_fingerprint":  # two hashes say nothing to a reader
            yield f"{label}: the file has the scores of a different grader config"
        else:
            texts = f"{_field_text(field, before)} in the file, {_field_text(field, now)}"
            yield f"{label}: {field.removesuffix('_e4')} is {texts} from the recordings"


def _differences[T](
    old: Mapping[str, T], new: Mapping[str, T], names: Collection[str], prefix: str = ""
) -> Iterator[str | tuple[str, T, T]]:
    """Yield a line for each name that only one side has, and the two values of the others."""
    for name in names:
        label = f"{prefix}{name}"
        if name in old and name in new:
            yield label, old[name], new[name]
        elif name in new:
            yield f"{label}: missing in the file"
        elif name in old:
            yield f"{label}: in the file, not in the config"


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
    for suite in _differences(committed.suites, calculated, suites):
        if isinstance(suite, str):
            lines.append(suite)
            continue
        name, old, new = suite
        graders = old.metrics.keys() | new.metrics.keys()
        for grader in _differences(old.metrics, new.metrics, graders, f"{name}/"):
            lines += [grader] if isinstance(grader, str) else _metric_differences(*grader)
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
    if existing is not None and existing.suites == score_file.suites:
        return False
    paths.atomic_write_bytes(path, score_file_bytes(score_file))
    return True
