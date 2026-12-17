"""Error types, exit codes and error rendering (contract C3).

This module imports only the standard library. Every other module imports it.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from enum import IntEnum
from importlib.metadata import PackageNotFoundError, metadata
from typing import TYPE_CHECKING, ClassVar, Final

if TYPE_CHECKING:
    from collections.abc import Sequence


class ExitCode(IntEnum):
    """Process exit codes (02 section 5.7). Names and values are public and frozen."""

    OK = 0
    GATE_FAILED = 1
    USAGE_ERROR = 2
    STALE = 3
    BUDGET_EXCEEDED = 4
    PROVIDER_ERROR = 5
    INTERNAL_ERROR = 70


# Ctrl-C (SIGINT). A process code, not an ExitCode member.
INTERRUPTED_EXIT_CODE: Final = 130

_FALLBACK_ISSUES_URL: Final = "https://github.com/evalpin/evalpin/issues"
_MESSAGE_LIMIT: Final = 200
_SENTENCE_END: Final = (".", "!", "?")
_INVISIBLE_CATEGORIES: Final = frozenset({"Cf", "Zl", "Zp"})
_UNKNOWN_ERROR: Final = "unknown error"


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
    """Return the exit code for the findings. Precedence (D-014): 2, 70, 5, 4, 3, 1, 0."""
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


def _sentence(text: str | None) -> str:
    """Return the text as one line with a final period, or "" when the text is empty."""
    if text is None:
        return ""
    clean = _one_line(text).rstrip()
    if not clean:
        return ""
    return clean if clean.endswith(_SENTENCE_END) else clean + "."


def _render(what: str, where: str | None, why: str | None, fix: str | None) -> str:
    """Join the parts of one error. The result has no "error: " prefix and no newline."""
    parts: list[str] = []
    where_text = _one_line(where) if where else ""
    what_text = _sentence(what)
    if where_text and what_text:
        what_text = f"{where_text}: {what_text}"
    elif where_text:
        what_text = _sentence(where_text)
    parts.append(what_text)
    parts.append(_sentence(why))
    parts.append(_one_line(fix) if fix else "")
    body = " ".join(part for part in parts if part)
    return body or _sentence(_UNKNOWN_ERROR)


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
        self.what = what
        self.where = where
        self.why = why
        self.fix = fix
        super().__init__(what)

    def lines(self) -> list[str]:
        """Return the lines to print on stderr: one for each error, with "error: ", no newline."""
        return [f"error: {_render(self.what, self.where, self.why, self.fix)}"]

    def __str__(self) -> str:
        return "\n".join(self.lines())


class UsageError(EvalpinError):
    """The user can fix the problem."""

    exit_code: ClassVar[ExitCode] = ExitCode.USAGE_ERROR


class CliUsageError(UsageError):
    """A bad flag or argument."""


@dataclass(frozen=True, slots=True)
class ConfigIssue:
    """One problem in a config file. The problem text holds the fix, when there is one.

    The shape is the one that config.py uses (D-CTO-04): ``render`` adds no period.
    """

    file: str
    path: str
    problem: str

    def render(self) -> str:
        """Return the issue as one line of text for the user."""
        file, problem = _one_line(self.file), _one_line(self.problem)
        if self.path:
            return f"error: {file}: {_one_line(self.path)}: {problem}"
        return f"error: {file}: {problem}"


class ConfigError(UsageError):
    """One or more config problems. All issues of one run print together, one line each."""

    issues: tuple[ConfigIssue, ...]

    def __init__(self, issues: Sequence[ConfigIssue]) -> None:
        if not issues:
            msg = "ConfigError needs at least one issue"
            raise ValueError(msg)
        self.issues = tuple(issues)
        first = self.issues[0]
        super().__init__(
            first.problem, where=f"{first.file}: {first.path}" if first.path else first.file
        )

    def lines(self) -> list[str]:
        """Return the rendered issues, in order."""
        return [issue.render() for issue in self.issues]


class TemplateError(UsageError):
    """A render problem. `where` names the case."""


class BaseRefError(UsageError):
    """The base ref is not found, git failed, or the format_version is wrong."""


class LiveRulesError(UsageError):
    """A live run breaks a rule: no spend cap, no max_tokens, no price, and so on."""


class PathSafetyError(UsageError):
    """A path is outside the config directory, or a symlink is under .evalpin/."""


class KeyMaterialError(UsageError):
    """NaN, infinity, or a lone surrogate in key material."""


class BudgetExceeded(EvalpinError):  # noqa: N818
    """A live run reached the spend cap or the call cap, or the estimate is above the cap."""

    exit_code: ClassVar[ExitCode] = ExitCode.BUDGET_EXCEEDED


class ProviderFailure(EvalpinError):  # noqa: N818
    """A provider call failed. `cause` is the last provider error."""

    exit_code: ClassVar[ExitCode] = ExitCode.PROVIDER_ERROR

    def __init__(
        self,
        what: str,
        *,
        cause: Exception,
        where: str | None = None,
        why: str | None = None,
        fix: str | None = None,
    ) -> None:
        self.cause = cause
        super().__init__(what, where=where, why=why, fix=fix)


class InternalError(Exception):
    """An unexpected error in evalpin. It is not an EvalpinError."""

    exit_code: ClassVar[ExitCode] = ExitCode.INTERNAL_ERROR


def error_lines(exc: EvalpinError) -> list[str]:
    """Return the lines to print on stderr, without newlines. One line for each error."""
    return exc.lines()


def _issues_url() -> str:
    """Return the Issues URL from the package metadata, or the fallback constant."""
    try:
        entries = metadata("evalpin").get_all("Project-URL") or []
    except PackageNotFoundError:
        return _FALLBACK_ISSUES_URL
    for entry in entries:
        label, _, url = entry.partition(",")
        if label.strip() == "Issues" and url.strip():
            return str(url.strip())
    return _FALLBACK_ISSUES_URL


def internal_error_line(exc: BaseException) -> str:
    """Return the message that the CLI prints for an unexpected error (exit 70)."""
    try:
        text = str(exc)
    except Exception:  # a broken __str__ must not hide the error that we report
        text = ""
    if isinstance(exc, EvalpinError):
        # str() of an evalpin error starts with "error: "; the line already says "internal error".
        text = text.removeprefix("error: ")
    message = _one_line(text).strip()[:_MESSAGE_LIMIT]
    head = f"internal error: {type(exc).__name__}"
    if message:
        head += f": {message}"
    if not head.endswith(_SENTENCE_END):
        head += "."
    return f"{head} This is a bug in evalpin. Report it at {_issues_url()}."
