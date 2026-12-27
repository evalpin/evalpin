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
from evalpin.scorefile import ScoreFile
from evalpin.scoring import GatedMetric, UnscoredMetric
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


class Move(StrEnum):
    """How the score of a reply changed from the base. The value is the printed text."""

    WORSE = "now wrong"
    OTHER = "same result"
    BETTER = "now right"


@dataclass(frozen=True, slots=True)
class ReplyChange:
    """A reply with a text that is different from the text on the base branch.

    Both texts are scored with the graders and the cases of this run. ``lost`` has the ids of the
    graders that give the new reply a lower score.
    """

    label: str
    move: Move
    before: str
    after: str
    lost: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class WrongReply:
    """A wrong reply of a metric that fails. ``now_wrong``: it was right on the base."""

    label: str
    reply: Reply
    now_wrong: bool


@dataclass(frozen=True, slots=True)
class SuiteResult:
    """One selected suite, with each metric of the config in config order.

    ``replies`` maps each case id to its reply. A case with no fresh recording is not in it.
    ``judges`` is the number of graders that have a recording for each case.
    """

    name: str
    case_count: int
    metrics: tuple[GatedMetric | UnscoredMetric, ...]
    replies: Mapping[str, Reply]
    judges: int = 0

    @property
    def recording_count(self) -> int:
        """Return the number of recordings that the suite needs."""
        return self.case_count * (1 + self.judges)

    @property
    def scored(self) -> tuple[GatedMetric, ...]:
        """Return the metrics that have a score. A suite has a score for all metrics or for none."""
        return tuple(metric for metric in self.metrics if isinstance(metric, GatedMetric))


@dataclass(frozen=True, slots=True)
class StaleRecording:
    """A stale recording. ``changes`` is empty if the reason is not a changed request.

    ``stored_key`` is ``None`` if the recording cannot be read.
    """

    label: str
    reason: str
    changes: tuple[Change, ...]
    stored_key: str | None = None
    current_key: str = ""


@dataclass(frozen=True, slots=True)
class CheckResult:
    """All facts of one run. ``base_ref`` and ``changed`` are ``None`` if there is no base ref.

    ``fix`` is the next step, or ``None`` if ``record`` does not help. ``reply_changes`` has the
    replies that are wrong now first. ``orphans`` is ``None`` if a folder cannot be read.
    ``not_checked`` has the suites that ``--suite`` leaves out.
    ``new_scores`` is the score file that ``--write-scores`` must write.
    """

    suites: tuple[SuiteResult, ...]
    base_ref: str | None
    stale: tuple[StaleRecording, ...]
    missing: tuple[str, ...]
    differences: tuple[str, ...]
    changed: tuple[ChangedRecording, ...] | None
    notes: tuple[Note, ...]
    fix: str | None
    reply_changes: tuple[ReplyChange, ...] = ()
    orphans: tuple[str, ...] | None = ()
    not_checked: tuple[str, ...] = ()
    new_scores: ScoreFile | None = None

    @property
    def now_wrong(self) -> int:
        """Return the number of replies that were right on the base and are wrong now."""
        return sum(change.move is Move.WORSE for change in self.reply_changes)

    def lost_cases(self, item: GatedMetric) -> frozenset[str]:
        """Return the cases for which this metric gives a lower score than on the base."""
        suite, grader = item.metric.suite, item.metric.grader_id
        return frozenset(
            change.label.removeprefix(f"{suite}/")
            for change in self.reply_changes
            if grader in change.lost and change.label.startswith(f"{suite}/")
        )

    def wrong_cases(self, item: GatedMetric) -> list[str]:
        """Return the cases with the score 0. The cases that were right on the base are first."""
        lost = self.lost_cases(item)
        wrong = [case_id for case_id, score in item.metric.case_scores if score == 0]
        return sorted(wrong, key=lambda case_id: case_id not in lost)

    @property
    def wrong_replies(self) -> tuple[WrongReply, ...]:
        """Return the wrong replies of the metrics that fail, each one time.

        The replies that were right on the base are first.
        """
        found: dict[str, WrongReply] = {}
        for suite in self.suites:
            for item in suite.scored:
                if item.result != "FAIL":
                    continue
                lost = self.lost_cases(item)
                for case_id in self.wrong_cases(item):
                    label = f"{suite.name}/{case_id}"
                    now_wrong = case_id in lost or (label in found and found[label].now_wrong)
                    found[label] = WrongReply(label, suite.replies[case_id], now_wrong)
        return tuple(sorted(found.values(), key=lambda item: not item.now_wrong))

    @property
    def other_reply_changes(self) -> tuple[ReplyChange, ...]:
        """Return the changed replies that are not in the list of wrong replies of a metric.

        A reply can be wrong for one metric before and after, and now wrong for another one. The
        list of the first metric does not say that, so the reply is also here.
        """
        listed = {item.label: item.now_wrong for item in self.wrong_replies}
        return tuple(
            change
            for change in self.reply_changes
            if change.label not in listed
            or (change.move is Move.WORSE and not listed[change.label])
        )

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
