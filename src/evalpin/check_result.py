"""What one run of ``check`` found, as data. Pure code, no I/O.

``run_check`` makes a ``CheckResult``, and ``check_text`` turns it into printed lines. Each text in
it can come from a file of a pull request, and nothing here escapes it. The code that prints a text
must do that.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from evalpin.baseref import ChangedRecording
from evalpin.errors import Findings
from evalpin.messages import Message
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


class CaseState(StrEnum):
    """Whether a case has a recording for its request."""

    FRESH = "fresh"
    STALE = "stale"
    MISSING = "missing"


@dataclass(frozen=True, slots=True)
class CaseFacts:
    """One case with its request, also if it has no fresh recording.

    ``messages`` is the request of the files now. ``reply`` is the recorded text. For a stale
    recording it can be the reply to an older request, or a text that a person edited:
    ``StaleRecording.reason`` says which. It is ``None`` if there is no recording that can be read.
    ``state`` is about the reply only, so a fresh case can have a stale grade.
    """

    id: str
    state: CaseState
    messages: tuple[Message, ...]
    expected: str | None
    reply: str | None

    @property
    def input(self) -> str:
        """Return the last message, as ``Reply`` does."""
        return self.messages[-1].content


class Move(StrEnum):
    """How the score of a reply changed from the base. The value is the printed text."""

    WORSE = "now wrong"
    WORSE_GRADE = "worse grade"  # only of a judge, so "wrong" is not true
    NOT_COMPARED = "not compared"  # the new score can be worse, and nothing shows it
    OTHER = "same result"
    BETTER_GRADE = "better grade"
    BETTER = "now right"


@dataclass(frozen=True, slots=True)
class ReplyChange:
    """A reply with a text that is different from the text on the base branch.

    Both texts are scored with the graders and the cases of this run. ``lost`` has the ids of the
    graders that give the new reply a worse score.
    """

    label: str
    move: Move
    before: str
    after: str
    lost: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class WrongReply:
    """A wrong reply of a metric that fails. ``now_wrong``: it was right on the base.

    ``expected`` is ``None`` if no grader that compares with it failed. ``rules`` says what is wrong
    for the ``regex`` graders: it maps each text to the ids of its graders.
    """

    label: str
    reply: Reply
    now_wrong: bool
    expected: str | None = None
    rules: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class JudgeGrade:
    """A grade of a judge. ``reason`` is hostile text: a pull request can write each character."""

    points: int
    scale: int
    reason: str | None
    pass_at: int | None = None

    def steps(self, points: int) -> int:
        """Return how many steps the score of these points is above the worst score."""
        return points - 1 if self.pass_at is None else int(points >= self.pass_at)


@dataclass(frozen=True, slots=True)
class BadGrade:
    """A grade that is not the best one, of a metric that fails. ``worse``: worse than on the base.

    ``high``: ``max`` is the only limit of the metric, so the best grade is the lowest one.
    """

    label: str
    grade: JudgeGrade
    reply: str
    worse: bool
    high: bool = False

    @property
    def distance(self) -> int:
        """Return how many points the grade is from one with the best score."""
        best = self.grade.scale if self.grade.pass_at is None else self.grade.pass_at
        if not self.high:
            return max(best - self.grade.points, 0)
        lowest = 1 if self.grade.pass_at is None else best - 1
        return max(self.grade.points - lowest, 0)


class GradeCause(StrEnum):
    """Which grade of the base a grade is compared with. The value is the printed text."""

    SAME_REQUEST = "same request"
    NEW_REPLY = "new reply"


@dataclass(frozen=True, slots=True)
class GradeChange:
    """A grade with points that are different from the base. ``before`` has the same scale."""

    label: str
    cause: GradeCause
    before: int
    after: JudgeGrade
    lower_is_better: bool = False

    @property
    def delta(self) -> int:
        """Return the change in points."""
        return self.after.points - self.before

    @property
    def gain(self) -> int:
        """Return the change of the score in steps: above 0 if it is better.

        It is 0 if both grades are on the same side of ``pass_at``.
        """
        change = self.after.steps(self.after.points) - self.after.steps(self.before)
        return -change if self.lower_is_better else change

    @property
    def helps(self) -> bool:
        """Return whether the change makes the score of the metric better."""
        return self.gain > 0


class WeakerKind(StrEnum):
    """What is weaker than on the base. The value is the word in the output."""

    MIN = "min"
    MAX_DROP = "max_drop"
    MAX = "max"
    SUITE = "suite"
    GRADER = "grader"
    CASES = "cases"


@dataclass(frozen=True, slots=True)
class WeakerGate:
    """One thing that makes the gate weaker than on the base.

    For a limit, ``before`` and ``now`` are units, and ``now`` is ``None`` if the limit is removed.
    For ``CASES`` they are the number of cases on the base, and how many of these are still there.
    ``cases`` has the names of the cases that are not there. An orphan recording on the base is in
    it too, and a case with no recording on the base is not. So it can have more or fewer names.
    """

    kind: WeakerKind
    suite: str
    grader_id: str | None = None
    before: int | None = None
    now: int | None = None
    cases: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return self.suite if self.grader_id is None else f"{self.suite}/{self.grader_id}"


@dataclass(frozen=True, slots=True)
class GradeReview:
    """The grades that are not the ones of the base. ``files`` is their number.

    ``not_compared`` have no old grade for the same request or the same case. The remaining ones
    have the same points as before.
    """

    changes: tuple[GradeChange, ...] = ()
    files: int = 0
    not_compared: int = 0


@dataclass(frozen=True, slots=True)
class SuiteResult:
    """One selected suite, with each metric of the config in config order.

    ``replies`` maps each case id to its reply. A case with no fresh recording is not in it.
    ``judges`` is the number of graders that have a recording for each case. ``grades`` maps the id
    of such a grader to the grade of each case. ``patterns`` has the ids of the ``regex`` graders.
    ``cases`` has each case in the order of the cases file. The output and the reports do not use it.
    """

    name: str
    case_count: int
    metrics: tuple[GatedMetric | UnscoredMetric, ...]
    replies: Mapping[str, Reply]
    judges: int = 0
    grades: Mapping[str, Mapping[str, JudgeGrade]] = field(default_factory=dict)
    patterns: frozenset[str] = frozenset()
    cases: tuple[CaseFacts, ...] = ()

    def rule(self, item: GatedMetric) -> str | None:
        """Return what is wrong with a wrong reply of a ``regex`` grader. It uses no expected text."""
        if item.metric.grader_id not in self.patterns:
            return None
        return "matches the pattern" if item.lower_is_better else "does not match the pattern"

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
    ``weaker`` is ``None`` if there is no base score file to compare with.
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
    grades: GradeReview = field(default_factory=GradeReview)
    weaker: tuple[WeakerGate, ...] | None = None

    @property
    def now_wrong(self) -> int:
        """Return the number of replies that were right on the base and are wrong now."""
        return sum(change.move is Move.WORSE for change in self.reply_changes)

    def lost_cases(self, item: GatedMetric) -> frozenset[str]:
        """Return the cases for which this metric gives a worse score than on the base."""
        suite, grader = item.metric.suite, item.metric.grader_id
        return frozenset(
            change.label.removeprefix(f"{suite}/")
            for change in self.reply_changes
            if grader in change.lost and change.label.startswith(f"{suite}/")
        )

    def wrong_cases(self, item: GatedMetric) -> list[str]:
        """Return the cases with the bad score. The cases that were right on the base are first.

        It is the score 0. If ``max`` is the only limit, it is each score above 0. If the score is
        above ``max`` and the gate has other limits too, no single reply is wrong.
        """
        lost, high = self.lost_cases(item), item.lower_is_better
        if item.above_max and not high:
            return []
        wrong = [case_id for case_id, score in item.metric.case_scores if (score > 0) is high]
        return sorted(wrong, key=lambda case_id: case_id not in lost)

    def bad_grades_of(self, suite: SuiteResult, item: GatedMetric) -> list[BadGrade]:
        """Return the grades of a judge that have not the best score, the worst first.

        If the score is above ``max`` and the gate has other limits too, no single grade is bad.
        """
        high = item.lower_is_better
        if item.above_max and not high:
            return []
        grader, lost = item.metric.grader_id, self.lost_cases(item)
        found = [
            BadGrade(
                f"{suite.name}/{case_id}.{grader}",
                grade,
                suite.replies[case_id].text,
                case_id in lost,
                high,
            )
            for case_id, grade in suite.grades.get(grader, {}).items()
        ]
        found = [bad for bad in found if bad.distance]
        return sorted(found, key=lambda bad: (-bad.distance, not bad.worse))

    @property
    def bad_grades(self) -> tuple[BadGrade, ...]:
        """Return the bad grades of all metrics that fail, the worst first."""
        found = [
            low
            for suite in self.suites
            for item in suite.scored
            if item.result == "FAIL"
            for low in self.bad_grades_of(suite, item)
        ]
        return tuple(sorted(found, key=lambda bad: -bad.distance / (bad.grade.scale - 1)))

    @property
    def wrong_replies(self) -> tuple[WrongReply, ...]:
        """Return the wrong replies of the metrics that fail, each one time.

        The replies that were right on the base are first.
        """
        found: dict[str, WrongReply] = {}
        for suite in self.suites:
            for item in suite.scored:
                if item.result != "FAIL" or item.metric.grader_id in suite.grades:
                    continue  # a judge has ``bad_grades``
                lost, rule = self.lost_cases(item), suite.rule(item)
                for case_id in self.wrong_cases(item):
                    label, reply = f"{suite.name}/{case_id}", suite.replies[case_id]
                    old = found.get(label, WrongReply(label, reply, now_wrong=False))
                    rules = dict(old.rules)
                    if rule:
                        rules[rule] = (*rules.get(rule, ()), item.metric.grader_id)
                    found[label] = WrongReply(
                        label,
                        reply,
                        old.now_wrong or case_id in lost,
                        old.expected if rule else reply.expected,
                        rules,
                    )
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
    def above_max(self) -> int:
        """Return the number of metrics that fail the ``max`` rule."""
        return sum(metric.above_max for suite in self.suites for metric in suite.scored)

    @property
    def has_max(self) -> bool:
        """Return whether a gate has a ``max``. Only then, the output has a column for it."""
        gates = (x.gate if isinstance(x, UnscoredMetric) else x.metric.gate for x in self.metrics)
        return any(gate is not None and gate.max_e4 is not None for gate in gates)

    @property
    def findings(self) -> Findings:
        """Return what decides the exit code."""
        return Findings(
            stale=bool(self.stale or self.missing),
            score_file_mismatch=bool(self.differences),
            gate_failed=self.below_min + self.over_max_drop + self.above_max > 0,
        )
