"""The words of the output of ``check`` and of the Markdown report. No layout, no I/O.

A text here can come from a pull request, and the code that prints it must escape it.
"""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import Final

from evalpin.baseref import ChangedRecording
from evalpin.check_result import (
    BadGrade,
    CheckResult,
    GradeCause,
    GradeChange,
    JudgeGrade,
    Move,
    NoteKind,
    StaleRecording,
    WeakerGate,
    WeakerKind,
    WrongReply,
)
from evalpin.errors import exit_code, redact
from evalpin.recordings import EDITED_BY_HAND
from evalpin.scoring import GatedMetric, NotCompared, UnscoredMetric, format_units, units_or_dash
from evalpin.stale import Change, escape
from evalpin.styled import Tone
from evalpin.text import MAX_NAMES, count, first_names

MAX_REPLY: Final = 60
MAX_REASON: Final = 120
# A change of a prompt that holds the text of the case gives a different diff for each case. More
# blocks than this, of one suite and with the same changed fields, become one block.
MAX_BLOCKS: Final = 3
WEAKER_HINT: Final = "A reviewer must accept this. It has no effect on the exit code."
GRADE_HINT: Final = (
    "`check` cannot find an edited grade. "
    "To check them, run `evalpin record --all` in a trusted place."
)
_COMMIT_SCORES: Final = "Commit .evalpin/scores.json."
_KINDS: Final = {"M": "modified", "T": "type changed", "D": "deleted", "A": "added"}
NOT_COMPARED: Final = {
    NotCompared.NO_BASE_REF: "no base branch",
    NotCompared.NO_BASE_SCORE: "no base score",
    NotCompared.GRADER_CHANGED: "the grader changed",
}
_MOVE_TONES: Final = {
    Move.WORSE: Tone.BAD,
    Move.WORSE_GRADE: Tone.BAD,
    Move.NOT_COMPARED: Tone.OLD,
    Move.OTHER: Tone.NEUTRAL,
    Move.BETTER_GRADE: Tone.GOOD,
    Move.BETTER: Tone.GOOD,
}


def quoted(text: str, limit: int = MAX_REPLY) -> str:
    """Return a short form of a reply in quotes, so that an empty reply is visible."""
    text = redact(text)
    shown = escape(text[: limit + 1], at_end=False)
    return f'"{shown}"' if len(shown) <= limit else f'"{shown[: limit - 3]}..."'


# ---------------------------------------------------------------- the result and the next step


def result_text(result: CheckResult) -> str:
    """Return the exit code, its name, and the reasons: ``exit 1 GATE_FAILED (1 below min)``."""
    findings = result.findings
    code = exit_code(findings)
    failed = [item for _, item in result.failed]
    rules = (
        (sum(item.below_min for item in failed), "below min"),
        (sum(item.over_max_drop for item in failed), "over max_drop"),
        (sum(item.above_max for item in failed), "above max"),
    )
    details = [f"{len(result.stale)} stale, {len(result.missing)} missing"] * findings.stale
    details += ["score file mismatch"] * findings.score_file_mismatch
    details += [f"{n} {text}" for n, text in rules if n]
    text = f"exit {int(code)} {code.name}"
    return f"{text} ({', '.join(details)})" if details else text


def next_step(result: CheckResult) -> str | None:
    """Return what the author of the change must do, or ``None`` if there is nothing to do."""
    if result.fix is not None:
        return result.fix
    if not result.failed:
        return None if result.new_scores is None else _COMMIT_SCORES
    # It names only what a grader that failed uses.
    failed = [(suite, item.grader_id) for suite, item in result.failed]
    causes = (
        (any(grader in suite.grades for suite, grader in failed), "the rubric"),
        (any(grader in suite.patterns for suite, grader in failed), "the pattern"),
        (any(x not in suite.patterns for suite, x in failed), "a wrong `expected` text"),
    )
    parts = ["the prompt", "the model settings", *(text for applies, text in causes if applies)]
    then = "Then run `evalpin record`, and commit the files in .evalpin/."
    return f"Correct {', '.join(parts[:-1])}, or {parts[-1]}. {then}"


# ---------------------------------------------------------------- a weaker gate


def weaker_title(result: CheckResult) -> str:
    """Return the title of the list, or no text if nothing is weaker."""
    if not result.weaker:
        return ""
    return f"Gate weakened from {result.base_ref}: {count(len(result.weaker), 'change')}"


def weaker_text(item: WeakerGate) -> str:
    """Return what is weaker, for example ``min is lower: was 0.9000, now 0.8000``."""
    was = f"was {units_or_dash(item.before)}"
    match item.kind:
        case WeakerKind.SUITE | WeakerKind.GRADER:
            return f"the {item.kind} is removed"
        case WeakerKind.CASES:
            return _removed_cases(item)
        case _ if item.now is None:
            return f"{item.kind} is removed: {was}"
        case _:
            word = "lower" if item.kind is WeakerKind.MIN else "higher"
            return f"{item.kind} is {word}: {was}, now {format_units(item.now)}"


def _removed_cases(item: WeakerGate) -> str:
    total = item.before or 0
    gone, known = total - (item.now or 0), len(item.cases)
    text = f"{gone} of {count(total, 'case')} {'is' if gone == 1 else 'are'} removed"
    if not known:
        return text
    if known > gone:
        # The score file has only the number. The base has recordings that no case used.
        text += f"; the base has {known} recordings with no case now, and some had no case before"
    elif known < gone:
        text += f"; {known} of these had a recording"
    return f"{text}: {first_names(item.cases)}"


# ---------------------------------------------------------------- the limits of a metric


def step_text(item: GatedMetric | UnscoredMetric) -> str | None:
    """Return a sentence if ``max_drop`` fails and permits no change of one case.

    "Up to", because the step is rounded up: a drop of 1/12 is 0.0833 or 0.0834.
    """
    if isinstance(item, UnscoredMetric) or item.step_over_max_drop_e4 is None:
        return None
    what = "one case" if item.metric.case_steps == 1 else "one point"
    return (
        f"{what} changes this score by up to {format_units(item.step_over_max_drop_e4)}, "
        f"which is more than max_drop {units_or_dash(item.limits.max_drop_e4)}"
    )


# ---------------------------------------------------------------- lists of replies and grades


@dataclass(frozen=True, slots=True)
class Row:
    """A text of an entry with the word before it. ``NEUTRAL`` is dim, and ``None`` is normal."""

    word: str
    text: str
    tone: Tone | None = None


@dataclass(frozen=True, slots=True)
class Entry:
    """A reply or a grade: its name, a word after the name, and its texts."""

    name: str
    tag: str
    tone: Tone
    rows: Sequence[Row]


@dataclass(frozen=True, slots=True)
class Listing:
    """A title, facts about all the items, and the items. The first ones are the important ones.

    With no title, there is nothing to print.
    """

    title: str = ""
    entries: Sequence[Entry] = ()
    facts: Sequence[str] = ()

    def cut(self, limit: int) -> tuple[Sequence[Entry], str]:
        """Return the first entries, and a text for the others."""
        more = len(self.entries) - limit
        return self.entries[:limit], f"and {more} more" if more > 0 else ""


def rule_texts(item: WrongReply) -> list[str]:
    """Return what is wrong for the ``regex`` graders. Two different texts name their graders."""
    if len(item.rules) < 2:
        return list(item.rules)
    return [f"{text} ({first_names(graders)})" for text, graders in item.rules.items()]


def _wrong_entry(item: WrongReply) -> Entry:
    rows = [] if item.expected is None else [Row("expected", quoted(item.expected), Tone.GOOD)]
    rows += [Row("reply", quoted(item.reply.text), Tone.BAD)]
    rows += [Row("rule", rule) for rule in rule_texts(item)]
    return Entry(item.label, str(Move.WORSE) if item.now_wrong else "", Tone.BAD, rows)


def grade_text(grade: JudgeGrade) -> str:
    """Return the points and the scale, and the limit if there is one: ``2/5 (pass_at 4)``."""
    limit = "" if grade.pass_at is None else f" (pass_at {grade.pass_at})"
    return f"{grade.points}/{grade.scale}{limit}"


def _reason_row(grade: JudgeGrade) -> tuple[Row, ...]:
    return () if grade.reason is None else (Row("reason", quoted(grade.reason, MAX_REASON)),)


def _low_entry(item: BadGrade) -> Entry:
    tag = grade_text(item.grade) + (f"  {Move.WORSE_GRADE}" if item.worse else "")
    return Entry(
        item.label, tag, Tone.BAD, (*_reason_row(item.grade), Row("reply", quoted(item.reply)))
    )


def grades_word(grades: Sequence[BadGrade]) -> str:
    """Return the word for the bad grades. With ``max`` as the only limit, the high ones are bad."""
    high = sum(item.high for item in grades)
    if not high:
        return "low"
    return "high" if high == len(grades) else "low or high"


def wrong_replies(result: CheckResult) -> Listing:
    """Return the wrong replies of the metrics that fail."""
    wrong = result.wrong_replies
    if not wrong:
        return Listing()
    title = count(len(wrong), "wrong reply", "wrong replies")
    return Listing(title, [_wrong_entry(item) for item in wrong])


def bad_grades(result: CheckResult) -> Listing:
    """Return the worst grades of the judges that fail."""
    low = result.bad_grades
    if not low:
        return Listing()
    title = count(len(low), f"{grades_word(low)} grade")
    return Listing(title, [_low_entry(item) for item in low])


def move_counts(result: CheckResult) -> str:
    """Return ``1 now wrong, 2 same result``."""
    counts = [(sum(x.move is move for x in result.reply_changes), move) for move in Move]
    return ", ".join(f"{n} {move}" for n, move in counts if n)


def changed_replies(result: CheckResult) -> Listing:
    """Return the changed replies. A gate can pass although a good reply is wrong now."""
    if not result.reply_changes:
        return Listing()
    changed = count(len(result.reply_changes), "reply", "replies")
    entries: list[Entry] = []
    for item in result.other_reply_changes:
        tone = _MOVE_TONES[item.move]
        rows = (Row("was", quoted(item.before), Tone.NEUTRAL), Row("now", quoted(item.after), tone))
        entries.append(Entry(item.label, str(item.move), tone, rows))
    title = f"{changed} changed from {result.base_ref}: {move_counts(result)}"
    return Listing(title, entries)


def grades_title(result: CheckResult) -> str:
    """Return ``3 grades are different from origin/main``, or no text."""
    if not (files := result.grades.files):
        return ""
    return f"{count(files, 'grade is', 'grades are')} different from {result.base_ref}"


def grade_totals(result: CheckResult) -> Iterator[str]:
    """Yield a line for each kind of a changed grade. No limit of a list can hide a kind."""
    review = result.grades
    for cause in GradeCause:
        found = [change.delta for change in review.changes if change.cause is cause]
        if found:
            higher = sum(delta > 0 for delta in found)
            numbers = [(higher, "higher"), (len(found) - higher, "lower")]
            text = ", ".join(f"{n} {word}" for n, word in numbers if n)
            which = "the" if cause is GradeCause.SAME_REQUEST else "a"
            yield f"{count(len(found), 'grade')} changed with {which} {cause}: {text}"
    same = review.files - len(review.changes) - review.not_compared
    for n, text in (
        (review.not_compared, "nothing to compare"),
        (same, "the same points as before"),
    ):
        if n:
            yield f"{count(n, 'grade has', 'grades have')} {text}"


def grade_move(change: GradeChange) -> str:
    """Return the direction of the change."""
    return "higher" if change.delta > 0 else "lower"


def changed_grades(result: CheckResult) -> Listing:
    """Return the grades of the judges that are not those of the base."""
    entries: list[Entry] = []
    for item in result.grades.changes:
        points = f"was {item.before}/{item.after.scale}  now {grade_text(item.after)}  {item.cause}"
        # A change with the same request is never good: nothing explains it.
        tone = Tone.GOOD if item.helps else Tone.BAD
        tone = Tone.OLD if item.cause is GradeCause.SAME_REQUEST else tone
        rows = (Row("points", points), *_reason_row(item.after))
        entries.append(Entry(item.label, grade_move(item), tone, rows))
    if not (title := grades_title(result)):
        return Listing()
    return Listing(title, entries, [*grade_totals(result), GRADE_HINT])


# ---------------------------------------------------------------- stale recordings


@dataclass(frozen=True, slots=True)
class StaleGroup:
    """The recordings that are stale for one reason with one change.

    ``example`` is the label of the recording that the diff comes from, if the diffs are not equal.
    """

    labels: tuple[str, ...]
    reason: str
    changes: tuple[Change, ...]
    example: str | None = None


def stale_groups(
    items: Iterable[StaleRecording], max_blocks: int | None = MAX_BLOCKS
) -> list[StaleGroup]:
    """Join the recordings with the same change. A file that somebody edited comes first.

    With ``max_blocks``, more different changes of the same fields than this become one group.
    One change of a prompt can make each recording stale, and that is one problem.
    """
    equal: dict[tuple[str, tuple[Change, ...]], list[str]] = {}
    order: dict[str, int] = {}
    for item in items:
        order[item.label] = len(order)
        equal.setdefault((item.reason, item.changes), []).append(item.label)
    similar: dict[tuple[str, ...], list[StaleGroup]] = {}
    for (reason, changes), labels in equal.items():
        suites = dict.fromkeys(map(_suite_of, labels))
        key = (reason, *suites, "", *(change.path for change in changes))
        similar.setdefault(key, []).append(StaleGroup(tuple(labels), reason, changes))
    groups: list[StaleGroup] = []
    for found in similar.values():
        if max_blocks is None or len(found) <= max_blocks:
            groups += found
            continue
        labels = sorted((x for group in found for x in group.labels), key=order.__getitem__)
        first = found[0]
        groups.append(StaleGroup(tuple(labels), first.reason, first.changes, first.labels[0]))
    return sorted(groups, key=lambda group: group.reason != EDITED_BY_HAND)


def _suite_of(label: str) -> str:
    return label.partition("/")[0]


def case_names(labels: Sequence[str], sizes: Mapping[str, int], limit: int = MAX_NAMES) -> str:
    """Return a short name for the recordings.

    For example ``all 12 cases of triage``, ``all 12 grades of triage/tone``, or ``tone/t-1, t-2``.
    """
    found: dict[tuple[str, str], list[str]] = {}
    for label in labels:
        suite, _, name = label.partition("/")
        found.setdefault((suite, name.partition(".")[2]), []).append(name)
    parts: list[str] = []
    for (suite, grader), names in found.items():
        if len(names) == 1 or len(names) != sizes.get(suite):
            parts.append(f"{suite}/{first_names(names, limit)}")
        elif grader:
            parts.append(f"all {len(names)} grades of {suite}/{grader}")
        else:
            parts.append(f"all {len(names)} cases of {suite}")
    return "; ".join(parts)


# ---------------------------------------------------------------- notes


def note_texts(result: CheckResult) -> Iterator[tuple[NoteKind, str]]:
    """Yield the warnings, the notices, and the changed recordings."""
    yield from ((note.kind, note.text) for note in result.sorted_notes)
    if result.changed:
        text = f"recordings changed from the base: {changed_text(result.changed)}"
        yield NoteKind.NOTICE, text


def changed_text(changed: Sequence[ChangedRecording]) -> str:
    """Return the number of changed recordings of each kind, with names.

    A pull request that adds many files must not hide one edited reply. So the modified files are
    first, and the added files are only a number for each suite.
    """
    parts: list[str] = []
    for status, word in _KINDS.items():
        found = [_short_path(change.path) for change in changed if change.status == status]
        suites = [(suite, list(names)) for suite, names in groupby(found, key=_suite_of)]
        if status == "A":
            added = dict.fromkeys((suite for suite, _ in suites), 0)
            for suite, names in suites:
                added[suite] += len(names)
            text = first_names([f"{suite} {n}" for suite, n in added.items()])
        else:  # the name of a suite is there one time: ``qa/q-1, q-2, tone/t-1``
            starts = [len(suite) + 1 if i else 0 for suite, x in suites for i in range(len(x))]
            text = first_names([name[start:] for name, start in zip(found, starts, strict=True)])
        if found:
            parts.append(f"{len(found)} {word} ({text})")
    if others := sum(change.status not in _KINDS for change in changed):
        parts.append(f"{others} with a different change")
    return ", ".join(parts)


def _short_path(path: str) -> str:
    """Return ``qa/q-1`` for ``.evalpin/recordings/qa/q-1.json``."""
    return path.partition(".evalpin/recordings/")[2].removesuffix(".json") or path
