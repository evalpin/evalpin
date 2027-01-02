"""Deterministic graders."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import ClassVar

from pydantic import JsonValue

from evalpin.config import (
    Case,
    ContainsGraderConfig,
    ContainsOptions,
    DeterministicGraderConfig,
    ExactGraderConfig,
    ExactOptions,
    RegexGraderConfig,
    RegexOptions,
)
from evalpin.errors import UsageError
from evalpin.regex_process import RegexStoppedError, matches

_WHITESPACE = re.compile(r"\s+")


def _expected(case: Case) -> str:
    if case.expected is None:
        message = f"case {case.id!r} has no expected value; config must reject this"
        raise ValueError(message)
    return case.expected


@dataclass(frozen=True, slots=True)
class ExactGrader:
    """Score 1 if output and expected text are equal after the chosen normalization, else 0."""

    grader_id: str
    options: ExactOptions
    type_name: ClassVar = "exact"

    def _normalize(self, text: str) -> str:
        """Apply strip, then collapse_whitespace, then casefold. No Unicode normalization."""
        text = text.strip() if self.options.strip else text
        text = _WHITESPACE.sub(" ", text) if self.options.collapse_whitespace else text
        return text.casefold() if self.options.casefold else text

    def scores(self, replies: Sequence[tuple[Case, str]]) -> list[Fraction]:
        """Compare each reply with ``case.expected``."""
        same = self._normalize
        return [Fraction(same(output) == same(_expected(case))) for case, output in replies]


@dataclass(frozen=True, slots=True)
class ContainsGrader:
    """Score 1 if the expected text is a substring of the output, else 0.

    Whitespace counts in both texts. There is no Unicode normalization.
    """

    grader_id: str
    options: ContainsOptions
    type_name: ClassVar = "contains"

    def scores(self, replies: Sequence[tuple[Case, str]]) -> list[Fraction]:
        """Look for ``case.expected`` in each reply."""
        fold = str.casefold if self.options.casefold else str
        return [Fraction(fold(_expected(case)) in fold(output)) for case, output in replies]


@dataclass(frozen=True, slots=True)
class RegexGrader:
    """Score 1 if the pattern matches the reply, else 0. It does not use ``expected``."""

    grader_id: str
    options: RegexOptions
    type_name: ClassVar = "regex"

    def scores(self, replies: Sequence[tuple[Case, str]]) -> list[Fraction]:
        """Score all replies in one process. A process that stops is an error, never a score."""
        if not replies:
            return []
        options, texts = self.options, [output for _, output in replies]
        try:
            found = matches(options.pattern, options.flags, texts, full=options.mode == "fullmatch")
        except RegexStoppedError as exc:
            case = f' at case "{replies[exc.done][0].id}"' if 0 <= exc.done < len(replies) else ""
            raise UsageError(f"{exc.problem}{case}", fix="Use a simpler pattern.") from None
        return [Fraction(match) for match in found]


type DeterministicGrader = ExactGrader | ContainsGrader | RegexGrader


def build_grader(config: DeterministicGraderConfig) -> DeterministicGrader:
    """Build the grader of a config entry."""
    match config:
        case ExactGraderConfig():
            return ExactGrader(config.id, config.options)
        case ContainsGraderConfig():
            return ContainsGrader(config.id, config.options)
        case RegexGraderConfig():
            return RegexGrader(config.id, config.options)


def fingerprint_data(
    options: ExactOptions | ContainsOptions | RegexOptions,
) -> dict[str, JsonValue]:
    """Return all options. The order of the flags and a flag that is there twice do not count."""
    data = options.model_dump(mode="json")
    return data | {"flags": sorted(set(data["flags"]))} if "flags" in data else data
