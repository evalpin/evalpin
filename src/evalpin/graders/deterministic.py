"""Deterministic graders."""

import re
from collections.abc import Sequence
from fractions import Fraction
from typing import TYPE_CHECKING, ClassVar, Literal

from pydantic import JsonValue

from evalpin.config import Case, ContainsOptions, ExactOptions, RegexOptions
from evalpin.errors import UsageError
from evalpin.regex_process import RegexStoppedError, matches

if TYPE_CHECKING:
    from evalpin.graders import CaseResult

_WHITESPACE = re.compile(r"\s+")


def _expected(case: Case) -> str:
    if case.expected is None:
        message = f"case {case.id!r} has no expected value; config must reject this"
        raise ValueError(message)
    return case.expected


class _OneByOne:
    """A grader that scores each reply alone."""

    def score(self, case: Case, output: str) -> "CaseResult":
        raise NotImplementedError

    def scores(self, replies: Sequence[tuple[Case, str]]) -> "list[CaseResult]":
        """Score each reply, in order."""
        return [self.score(case, output) for case, output in replies]


class ExactGrader(_OneByOne):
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


class ContainsGrader(_OneByOne):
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


class RegexGrader:
    """Score 1 if the pattern matches the reply, else 0. It does not use ``expected``."""

    kind: ClassVar[Literal["deterministic"]] = "deterministic"
    type_name: ClassVar[str] = "regex"

    def __init__(self, grader_id: str, options: RegexOptions) -> None:
        self.grader_id = grader_id
        self.options = options

    def score(self, case: Case, output: str) -> "CaseResult":
        """Score one output. For more than one, ``scores`` starts only one process."""
        return self.scores([(case, output)])[0]

    def scores(self, replies: Sequence[tuple[Case, str]]) -> "list[CaseResult]":
        """Score all replies in one process. A process that stops is an error, never a score."""
        from evalpin.graders import CaseResult

        if not replies:
            return []
        options = self.options
        texts = [output for _, output in replies]
        try:
            found = matches(options.pattern, options.flags, texts, full=options.mode == "fullmatch")
        except RegexStoppedError as exc:
            case = f' at case "{replies[exc.done][0].id}"' if 0 <= exc.done < len(replies) else ""
            raise UsageError(f"{exc.problem}{case}", fix="Use a simpler pattern.") from None
        return [CaseResult(Fraction(1 if match else 0)) for match in found]

    def fingerprint_data(self) -> dict[str, JsonValue]:
        """Return all options. The order of the flags and a flag that is there twice do not count."""
        flags: list[JsonValue] = [*sorted(set(self.options.flags))]
        return {"flags": flags, "mode": self.options.mode, "pattern": self.options.pattern}
