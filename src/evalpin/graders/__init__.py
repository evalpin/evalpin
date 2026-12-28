"""Graders: the code that scores one model output (#11).

Graders never import a provider or a network module. A grader of kind ``deterministic`` scores a
reply with no call. A grader of kind ``model`` reads the recorded answer of a judge.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, ClassVar, Final, Literal, Protocol

from pydantic import JsonValue

from evalpin.config import Case, DeterministicGraderConfig, LlmRubricGraderConfig, ProviderConfig
from evalpin.graders.deterministic import ContainsGrader, ExactGrader, RegexGrader
from evalpin.graders.rubric import LlmRubricGrader

__all__ = [
    "GRADERS",
    "CaseResult",
    "ContainsGrader",
    "DeterministicGrader",
    "ExactGrader",
    "LlmRubricGrader",
    "RegexGrader",
    "build_grader",
    "build_judge",
]


@dataclass(frozen=True, slots=True)
class CaseResult:
    """The score of one case. ``score`` is exact: 0 <= score <= 1."""

    score: Fraction
    warning: str | None = None


class DeterministicGrader(Protocol):
    """A grader that needs no model call and gives the same score for the same input."""

    kind: ClassVar[Literal["deterministic"]]
    type_name: ClassVar[str]
    grader_id: str

    def score(self, case: Case, output: str) -> CaseResult:
        """Score one output."""
        ...

    def scores(self, replies: Sequence[tuple[Case, str]]) -> list[CaseResult]:
        """Score all replies, in order. Raise ``UsageError`` if this is not possible."""
        ...

    def fingerprint_data(self) -> dict[str, JsonValue]:
        """Return the options only, every option with its value."""
        ...


# The config model of each type has the options model of its grader, so the second argument fits.
GRADERS: Final[Mapping[str, Callable[[str, Any], DeterministicGrader]]] = {
    "contains": ContainsGrader,
    "exact": ExactGrader,
    "regex": RegexGrader,
}


def build_grader(config: DeterministicGraderConfig) -> DeterministicGrader:
    """Build the grader of a config entry."""
    return GRADERS[config.type](config.id, config.options)


def build_judge(config: LlmRubricGraderConfig, provider: ProviderConfig) -> LlmRubricGrader:
    """Build the grader of a config entry that needs a judge. ``provider`` is the one it names."""
    return LlmRubricGrader(
        config.id,
        rubric=config.options.rubric,
        scale=config.options.scale,
        pass_at=config.options.pass_at,
        provider=provider,
        model=config.model,
        params=config.params,
    )
