"""What one run of ``check`` found, as data. Pure code, no I/O.

``run_check`` makes a ``CheckResult``, and ``check_text`` turns it into printed lines. Each text in
it can come from a file of a pull request, and nothing here escapes it. The code that prints a text
must do that.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from evalpin.baseref import ChangedRecording
from evalpin.errors import Findings
from evalpin.report import UnscoredMetric
from evalpin.scoring import GatedMetric
from evalpin.stale import Change


class NoteKind(StrEnum):
    """How important a note is. The value is the printed word."""

    WARNING = "warning"
    NOTICE = "notice"


@dataclass(frozen=True, slots=True)
class Note:
    """A fact that does not change the exit code."""

    kind: NoteKind
    text: str

    @property
    def line(self) -> str:
        """Return the printed line, for example ``notice: removed: triage``."""
        return f"{self.kind}: {self.text}"


@dataclass(frozen=True, slots=True)
class Reply:
    """The recorded reply of one case, the last message before it, and the expected text."""

    input: str
    expected: str | None
    text: str


@dataclass(frozen=True, slots=True)
class SuiteResult:
    """One selected suite, with each metric of the config in config order.

    ``replies`` maps each case id to its reply. A case with no fresh recording is not in it.
    """

    name: str
    case_count: int
    metrics: tuple[GatedMetric | UnscoredMetric, ...]
    replies: Mapping[str, Reply]

    @property
    def scored(self) -> tuple[GatedMetric, ...]:
        """Return the metrics that have a score. A suite has a score for all metrics or for none."""
        return tuple(metric for metric in self.metrics if isinstance(metric, GatedMetric))


@dataclass(frozen=True, slots=True)
class StaleRecording:
    """A stale recording. ``changes`` is empty if the reason is not a changed request."""

    label: str
    reason: str
    changes: tuple[Change, ...]


@dataclass(frozen=True, slots=True)
class CheckResult:
    """All facts of one run. ``base_ref`` and ``changed`` are ``None`` if there is no base ref.

    ``fix`` is the next step, or ``None`` if ``record`` does not help.
    """

    suites: tuple[SuiteResult, ...]
    base_ref: str | None
    stale: tuple[StaleRecording, ...]
    missing: tuple[str, ...]
    differences: tuple[str, ...]
    changed: tuple[ChangedRecording, ...] | None
    notes: tuple[Note, ...]
    fix: str | None

    @property
    def sorted_notes(self) -> Sequence[Note]:
        """Return the warnings, and then the notices. The output and the report use this order."""
        return sorted(self.notes, key=lambda note: note.kind is not NoteKind.WARNING)

    @property
    def metrics(self) -> Sequence[GatedMetric | UnscoredMetric]:
        """Return the metrics of all suites, in config order."""
        return tuple(metric for suite in self.suites for metric in suite.metrics)

    @property
    def below_min(self) -> int:
        """Return the number of metrics that fail the ``min`` rule."""
        return sum(metric.below_min for suite in self.suites for metric in suite.scored)

    @property
    def over_max_drop(self) -> int:
        """Return the number of metrics that fail the ``max_drop`` rule."""
        return sum(metric.over_max_drop for suite in self.suites for metric in suite.scored)

    @property
    def findings(self) -> Findings:
        """Return what decides the exit code."""
        return Findings(
            stale=bool(self.stale or self.missing),
            score_file_mismatch=bool(self.differences),
            gate_failed=self.below_min + self.over_max_drop > 0,
        )
