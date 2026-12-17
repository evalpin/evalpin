"""Graders: the code that scores one model output (#11).

Graders never import a provider or a network module. ``check`` uses only graders of kind
``deterministic``.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, ClassVar, Final, Literal, Protocol

from pydantic import JsonValue

from evalpin.config import Case, GraderConfig
from evalpin.graders.deterministic import ContainsGrader, ExactGrader

__all__ = [
    "GRADERS",
    "CaseResult",
    "ContainsGrader",
    "DeterministicGrader",
    "ExactGrader",
    "build_grader",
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

    def fingerprint_data(self) -> dict[str, JsonValue]:
        """Return the options only, every option with its value."""
        ...


# The config model of each type has the options model of its grader, so the second argument fits.
GRADERS: Final[Mapping[str, Callable[[str, Any], DeterministicGrader]]] = {
    "contains": ContainsGrader,
    "exact": ExactGrader,
}


def build_grader(config: GraderConfig) -> DeterministicGrader:
    """Build the grader of a config entry."""
    return GRADERS[config.type](config.id, config.options)
