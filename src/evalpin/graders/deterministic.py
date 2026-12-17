"""Deterministic graders (02 section 9.1)."""

import re
from fractions import Fraction
from typing import TYPE_CHECKING, ClassVar, Literal

from pydantic import JsonValue

from evalpin.config import Case, ContainsOptions, ExactOptions

if TYPE_CHECKING:
    from evalpin.graders import CaseResult

_WHITESPACE = re.compile(r"\s+")


def _expected(case: Case) -> str:
    if case.expected is None:
        message = f"case {case.id!r} has no expected value; config must reject this"
        raise ValueError(message)
    return case.expected


class ExactGrader:
    """Score 1 if output and expected text are equal after the chosen normalization, else 0."""

    kind: ClassVar[Literal["deterministic"]] = "deterministic"
    type_name: ClassVar[str] = "exact"

    def __init__(self, grader_id: str, options: ExactOptions) -> None:
        self.grader_id = grader_id
        self.options = options

    def _normalize(self, text: str) -> str:
        """Apply strip, then collapse_whitespace, then casefold. No Unicode normalization."""
        if self.options.strip:
            text = text.strip()
        if self.options.collapse_whitespace:
            text = _WHITESPACE.sub(" ", text)
        if self.options.casefold:
            text = text.casefold()
        return text

    def score(self, case: Case, output: str) -> "CaseResult":
        """Score one output against ``case.expected``."""
        from evalpin.graders import CaseResult

        equal = self._normalize(output) == self._normalize(_expected(case))
        return CaseResult(Fraction(1 if equal else 0))

    def fingerprint_data(self) -> dict[str, JsonValue]:
        """Return all options with their values."""
        return {
            "casefold": self.options.casefold,
            "collapse_whitespace": self.options.collapse_whitespace,
            "strip": self.options.strip,
        }


class ContainsGrader:
    """Score 1 if the expected text is a substring of the output, else 0.

    Whitespace counts in both texts. There is no Unicode normalization.
    """

    kind: ClassVar[Literal["deterministic"]] = "deterministic"
    type_name: ClassVar[str] = "contains"

    def __init__(self, grader_id: str, options: ContainsOptions) -> None:
        self.grader_id = grader_id
        self.options = options

    def score(self, case: Case, output: str) -> "CaseResult":
        """Score one output against ``case.expected``."""
        from evalpin.graders import CaseResult

        expected = _expected(case)
        if self.options.casefold:
            expected, output = expected.casefold(), output.casefold()
        return CaseResult(Fraction(1 if expected in output else 0))

    def fingerprint_data(self) -> dict[str, JsonValue]:
        """Return all options with their values."""
        return {"casefold": self.options.casefold}
