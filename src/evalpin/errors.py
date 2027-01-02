"""Error types, exit codes and error rendering (contract C3).

This module imports only the standard library. Every other module imports it.
"""

from __future__ import annotations

import json
import re
import traceback
import unicodedata
from dataclasses import dataclass
from enum import IntEnum
from typing import TYPE_CHECKING, ClassVar, Final

if TYPE_CHECKING:
    from collections.abc import Sequence


class ExitCode(IntEnum):
    """Process exit codes. Names and values are public and frozen."""

    OK = 0
    GATE_FAILED = 1
    USAGE_ERROR = 2
    STALE = 3
    BUDGET_EXCEEDED = 4
    PROVIDER_ERROR = 5
    INTERNAL_ERROR = 70


# Ctrl-C (SIGINT). A process code, not an ExitCode member.
INTERRUPTED_EXIT_CODE: Final = 130

_ISSUES_URL: Final = "https://github.com/evalpin/evalpin/issues"
_MESSAGE_LIMIT: Final = 200
_TRACE_LINES: Final = 200
_TRACE_WIDTH: Final = 500
_SENTENCE_END: Final = (".", "!", "?")
_INVISIBLE_CATEGORIES: Final = frozenset({"Cf", "Zl", "Zp"})
_UNKNOWN_ERROR: Final = "unknown error"
_DOUBLE_COLON: Final = re.compile(":(?=:)")  # the first colon, so ":::" has two of them

# What replaces the value of a secret in every text that leaves the process.
REDACTED: Final = "***"
_BEARER_PREFIX: Final = "Bearer "
# value -> the forms in which the value can occur in a text (see `_forms`)
_SECRETS: dict[str, tuple[str, ...]] = {}


def _forms(value: str) -> tuple[str, ...]:
    """Return the forms of a value: raw, inside a JSON string, and inside a Python literal.

    A serialized recording holds the escaped form of a value with a quote, a backslash, a
    control character or a non-ASCII character. The message of an exception can hold the
    ``repr`` of the text or of its bytes. If the text around the value has a ``"``, this ``repr``
    escapes each ``'`` too.
    """
    quoted = value + '"'
    forms = {
        value,
        json.dumps(value)[1:-1],
        json.dumps(value, ensure_ascii=False)[1:-1],
        repr(value)[1:-1],
        repr(value.encode("utf-8", "surrogatepass"))[2:-1],
        repr(quoted)[1:-2],
        repr(quoted.encode("utf-8", "surrogatepass"))[2:-2],
    }
    return tuple(sorted(forms))


def register_secret(value: str) -> None:
    """Remember the value of a loaded secret. `redact` replaces it from now on.

    An empty string is ignored: replacing "" would break every text. Every other value is
    kept, also a short one. The same value twice is fine.
    """
    if value and value not in _SECRETS:
        _SECRETS[value] = _forms(value)


def clear_secrets() -> None:
    """Forget every registered value. For tests, and for a second run in one process."""
    _SECRETS.clear()


def all_needles() -> list[str]:
    """Return each text that `redact` looks for."""
    needles: list[str] = []
    for forms in _SECRETS.values():
        for form in forms:
            needles.append(form)
            needles.append(_BEARER_PREFIX + form)
    return needles


def redact(text: str) -> str:
    """Return the text with every registered value replaced by ``***``.

    Each occurrence of a value (in every form, and also with "Bearer " in front) marks its
    characters, overlapping occurrences included. Each run of marked characters becomes one
    ``***``, so no fragment of a value stays when values overlap. With no registered value
    the text is returned as is.
    """
    if not _SECRETS:
        return text
    mask = bytearray(len(text))
    for needle in all_needles():
        at = text.find(needle)
        while at != -1:
            mask[at : at + len(needle)] = b"\x01" * len(needle)
            at = text.find(needle, at + 1)
    parts, at = [], 0
    for run in re.finditer(b"\x01+", mask):
        parts += [text[at : run.start()], REDACTED]
        at = run.end()
    return "".join([*parts, text[at:]])


def contains_secret(text: str) -> bool:
    """Return True if any registered value occurs in the text, in any of its forms."""
    return any(form in text for forms in _SECRETS.values() for form in forms)


def escape_commands(text: str) -> str:
    """Put a backslash in each text that GitHub Actions reads as a command in a job log.

    GitHub reads ``##[name]text`` at any place of a line, and ``::name::text`` at the start. Such
    a command can hide lines of the log. A recording, a case, or a file name of a pull request can
    hold this text. ``##[`` becomes ``##\\[``. In a line with two or more ``::``, all but the last
    one become ``:\\:``, so a single ``std::vector`` stays. A second call changes nothing.
    """
    if "##[" not in text and "::" not in text:
        return text
    return "\n".join(_escape_commands_in_line(line) for line in text.split("\n"))


def _escape_commands_in_line(line: str) -> str:
    line = line.replace("##[", "##\\[")
    last = max(line.rfind("::"), 0)
    return _DOUBLE_COLON.sub(r":\\", line[:last]) + line[last:]


@dataclass(frozen=True, slots=True, kw_only=True)
class Findings:
    """The conditions that one run found. `exit_code` maps them to one code."""

    usage: bool = False
    internal: bool = False
    provider: bool = False
    budget: bool = False
    stale: bool = False
    score_file_mismatch: bool = False
    gate_failed: bool = False


def exit_code(findings: Findings) -> ExitCode:
    """Return the exit code for the findings. Precedence: 2, 70, 5, 4, 3, 1, 0."""
    for code, present in (
        (ExitCode.USAGE_ERROR, findings.usage),
        (ExitCode.INTERNAL_ERROR, findings.internal),
        (ExitCode.PROVIDER_ERROR, findings.provider),
        (ExitCode.BUDGET_EXCEEDED, findings.budget),
        (ExitCode.STALE, findings.stale or findings.score_file_mismatch),
        (ExitCode.GATE_FAILED, findings.gate_failed),
    ):
        if present:
            return code
    return ExitCode.OK


def _one_line(text: str) -> str:
    """Return the text as one safe line for a terminal.

    Each line break and each tab becomes a space. Every other control character (Unicode
    category "Cc": C0, DEL and C1) becomes a visible escape such as ``\\x1b``, so user text
    cannot send commands to the terminal. A character of category "Cf" (format: bidi
    overrides, zero-width characters, the byte order mark, tags), "Zl" (U+2028) or "Zp"
    (U+2029) becomes ``\\uXXXX`` (4 hex digits) or, above U+FFFF, ``\\UXXXXXXXX`` (8 hex
    digits), in lower case. These characters can reorder or split a line on a terminal.
    """
    spaced = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return "".join(_escape(char) for char in spaced)


def _escape(char: str) -> str:
    """Return the character, or its visible escape when it is not safe in one line."""
    category = unicodedata.category(char)
    code = ord(char)
    if category == "Cc":
        return f"\\x{code:02x}"
    if category in _INVISIBLE_CATEGORIES:
        return f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}"
    return char


def _safe(text: str) -> str:
    """Redact the raw text, then make it one safe line. The order matters: see `_one_line`."""
    return _one_line(redact(text))


def _sentence(text: str) -> str:
    """Return the text as one line with a final period, or "" when the text is empty."""
    clean = _safe(text).rstrip()
    return clean if not clean or clean.endswith(_SENTENCE_END) else f"{clean}."


def _render(what: str, where: str | None, why: str | None, fix: str | None) -> str:
    """Join the parts of one error. The result has no "error: " prefix and no newline."""
    first = ": ".join(part for part in (where, what) if part and part.strip())
    parts = [_sentence(first), _sentence(why or ""), _safe(fix or "")]
    return " ".join(part for part in parts if part) or _sentence(_UNKNOWN_ERROR)


def _redact_optional(text: str | None) -> str | None:
    return None if text is None else redact(text)


class EvalpinError(Exception):
    """Base of the errors that the CLI reports with an exit code. Raise a subclass."""

    exit_code: ClassVar[ExitCode] = ExitCode.INTERNAL_ERROR

    def __init__(
        self,
        what: str,
        *,
        where: str | None = None,
        why: str | None = None,
        fix: str | None = None,
    ) -> None:
        # The fields keep no secret. `lines` redacts again: a value can be registered later.
        self.what = redact(what)
        self.where = _redact_optional(where)
        self.why = _redact_optional(why)
        self.fix = _redact_optional(fix)
        super().__init__(self.what)

    def lines(self) -> list[str]:
        """Return the lines to print on stderr: one for each error, with "error: ", no newline."""
        return [redact(f"error: {_render(self.what, self.where, self.why, self.fix)}")]

    def __str__(self) -> str:
        return "\n".join(self.lines())

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self)!r})"


class UsageError(EvalpinError):
    """The user can fix the problem."""

    exit_code: ClassVar[ExitCode] = ExitCode.USAGE_ERROR


class CliUsageError(UsageError):
    """A bad flag or argument."""


@dataclass(frozen=True, slots=True)
class ConfigIssue:
    """One problem in a config file. The problem text holds the fix, when there is one.

    The shape is the one that config.py uses: ``render`` adds no period.
    """

    file: str
    path: str
    problem: str

    def render(self) -> str:
        """Return the issue as one line of text for the user."""
        parts = (self.file, self.path, self.problem)
        return redact(": ".join(["error", *(_safe(part) for part in parts if part)]))


class ConfigError(UsageError):
    """One or more config problems. All issues of one run print together, one line each."""

    issues: tuple[ConfigIssue, ...]

    def __init__(self, issues: Sequence[ConfigIssue]) -> None:
        if not issues:
            msg = "ConfigError needs at least one issue"
            raise ValueError(msg)
        self.issues = tuple(
            ConfigIssue(file=redact(i.file), path=redact(i.path), problem=redact(i.problem))
            for i in issues
        )
        first = self.issues[0]
        super().__init__(
            first.problem, where=f"{first.file}: {first.path}" if first.path else first.file
        )

    def lines(self) -> list[str]:
        """Return the rendered issues, in order."""
        return [issue.render() for issue in self.issues]


class BaseRefError(UsageError):
    """The base ref is not found, git failed, or the format_version is wrong."""


class LiveRulesError(UsageError):
    """A live run breaks a rule: no spend cap, no max_tokens, no price, and so on."""


class KeyMaterialError(UsageError):
    """NaN, infinity, or a lone surrogate in key material."""


class BudgetExceeded(EvalpinError):  # noqa: N818
    """A live run reached the spend cap or the call cap, or the estimate is above the cap."""

    exit_code: ClassVar[ExitCode] = ExitCode.BUDGET_EXCEEDED


class ProviderFailure(EvalpinError):  # noqa: N818
    """A provider call failed. `cause` is the last provider error."""

    exit_code: ClassVar[ExitCode] = ExitCode.PROVIDER_ERROR

    def __init__(self, what: str, *, cause: Exception, **more: str | None) -> None:
        self.cause = cause
        super().__init__(what, **more)


def ensure_no_secret(text: str, *, where: str) -> None:
    """Raise LiveRulesError (exit 2) if the text holds the value of a registered secret.

    The record pipeline calls this before it writes a recording. The
    message never holds the secret.
    """
    if contains_secret(text):
        raise LiveRulesError(
            "the recording contains the value of a secret",
            where=where,
            why="A prompt, a case, or the model response holds the value of an API key",
            fix="Remove the secret from the prompt or the case, then run `evalpin record` again.",
        )


def error_lines(exc: EvalpinError) -> list[str]:
    """Return the lines to print on stderr, without newlines. One line for each error."""
    return exc.lines()


def traceback_lines(exc: BaseException) -> list[str]:
    """Return the traceback for ``--verbose``: redacted, and each line safe for a terminal.

    The message of an exception can hold text of a pull request. Each line starts with a bar, so
    no text can look like a line of evalpin or a command for GitHub Actions. A long traceback
    keeps its end, because the error is there.
    """
    try:
        text = "".join(traceback.format_exception(exc))
    except Exception:  # noqa: BLE001 - a broken exception must not hide the error that we report
        return []
    # Redact before the split and the cut, so that they cannot split a secret.
    lines = redact(text).rstrip("\n").split("\n")
    left_out = len(lines) - _TRACE_LINES
    if left_out > 0:
        lines = [f"({left_out} lines are left out)", *lines[left_out:]]
    return [f"  | {_one_line(line)[:_TRACE_WIDTH]}".rstrip() for line in lines]


def internal_error_line(exc: BaseException) -> str:
    """Return the message that the CLI prints for an unexpected error (exit 70)."""
    try:
        text = str(exc)
    except Exception:  # noqa: BLE001 - a broken __str__ must not hide the error that we report
        text = ""
    if isinstance(exc, EvalpinError):
        # str() of an evalpin error starts with "error: "; the line already says "internal error".
        text = text.removeprefix("error: ")
    # Redact before the cut, so that the cut cannot split a secret.
    message = redact(_safe(text).strip())[:_MESSAGE_LIMIT]
    head = f"internal error: {type(exc).__name__}"
    if message:
        head += f": {message}"
    if not head.endswith(_SENTENCE_END):
        head += "."
    return redact(f"{head} This is a bug in evalpin. Report it at {_ISSUES_URL}.")
