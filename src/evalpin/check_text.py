"""The plain text of ``check``: the printed lines of a ``CheckResult``. Pure code, no I/O.

The parts are in this order: what stops the check, the other parts, the notes, the next step, and
the result. Each line with a text of a pull request starts with a word or an indent of evalpin, so
such a text cannot look like the result line.

``plain_lines`` makes each line a single line. The caller must still remove the secrets. A text
that is cut here has no secret, because half of a key is still a secret.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import Final

from evalpin import scorefile
from evalpin.baseref import ChangedRecording
from evalpin.check_result import (
    BadGrade,
    CheckResult,
    GradeCause,
    GradeChange,
    JudgeGrade,
    Move,
    ReplyChange,
    StaleRecording,
    SuiteResult,
    WeakerGate,
    WeakerKind,
    WrongReply,
)
from evalpin.config import one_line
from evalpin.errors import exit_code, redact
from evalpin.recordings import EDITED_BY_HAND
from evalpin.scoring import GatedMetric, NotCompared, format_units, units_or_dash
from evalpin.stale import Change, DiffLine, DiffMark, crop, diff_lines, escape

MAX_NAMES: Final = 20
MAX_WRONG: Final = 5
MAX_REPLY: Final = 60
MAX_REASON: Final = 120
# A change of a prompt that holds the text of the case gives a different diff for each case. More
# blocks than this, of one suite and with the same changed fields, become one block.
MAX_BLOCKS: Final = 3

_THEN_RECORD: Final = "Then run `evalpin record`, and commit the files in .evalpin/."
COMMIT_SCORES: Final = "Commit .evalpin/scores.json."
WEAKER_HINT: Final = "A reviewer must accept this. It has no effect on the exit code."
GRADE_HINT: Final = "`check` cannot find an edited grade. To check them, run `evalpin record --all` in a trusted place."

_STATUS_WIDTH: Final = 5
_WIDE_NAME: Final = 38  # a longer name of a metric gets its own line
_KINDS: Final = (("M", "modified"), ("T", "type changed"), ("D", "deleted"), ("A", "added"))
_NOT_COMPARED: Final = {
    NotCompared.NO_BASE_REF: "no base branch",
    NotCompared.NO_BASE_SCORE: "no base score",
    NotCompared.GRADER_CHANGED: "the grader changed",
}


@dataclass(frozen=True, slots=True)
class StaleGroup:
    """The recordings that are stale for one reason with one change.

    ``example`` is the label of the recording that the diff comes from, if the diffs are not equal.
    """

    labels: tuple[str, ...]
    reason: str
    changes: tuple[Change, ...]
    example: str | None = None


def path_list(names: Sequence[str]) -> str:
    """Return the number of names and the first ``MAX_NAMES`` names."""
    return f"({len(names)}): {_first_names(names)}"


def _first_names(names: Sequence[str], limit: int = MAX_NAMES) -> str:
    return ", ".join(names[:limit]) + _more(names, limit)


def _more(names: Sequence[str], limit: int = MAX_NAMES) -> str:
    more = len(names) - limit
    return f" and {more} more" if more > 0 else ""


def _by_suite(names: Sequence[str]) -> str:
    """Return ``qa/q-1, q-2, tone/t-1``: the name of a suite is there one time."""
    parts: list[str] = []
    for suite, found in groupby(names, key=_suite_of):
        first, *others = found
        parts.extend((first, *(name.removeprefix(f"{suite}/") for name in others)))
    return ", ".join(parts)


def count(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or f'{one}s'}"


def check_lines(result: CheckResult) -> list[str]:
    """Return all printed lines. The last one is the result line, and scripts can look for it."""
    parts = [_metric_part(result), *_stale_parts(result)]
    if not result.findings.gate_failed:
        # What stops the check comes first. A PASS must not be the first word of a red run.
        parts = [*parts[1:], parts[0]]
    parts.append(_reply_part(result))
    parts.append(_grade_part(result))
    parts.append(_not_scored(result))
    parts.append(note_lines(result))
    if (step := next_step(result)) is not None:
        parts.append([f"next: {step}"])
    parts.append([f"result: {result_text(result)}"])
    lines = [_header(result)]
    for part in filter(None, (_weaker_part(result), *parts)):
        lines.extend(("", *part))
    return lines


def weaker_title(result: CheckResult) -> str:
    """Return the title of the list, or no text if nothing is weaker."""
    if not result.weaker:
        return ""
    return f"Gate weakened from {result.base_ref}: {count(len(result.weaker), 'change')}"


def weaker_text(item: WeakerGate) -> str:
    """Return what is weaker, for example ``min is lower: was 0.9000, now 0.8000``."""
    if item.kind in (WeakerKind.SUITE, WeakerKind.GRADER):
        return f"the {item.kind} is removed"
    if item.kind is WeakerKind.CASES:
        return _removed_cases(item)
    was = f"was {units_or_dash(item.before)}"
    if item.now is None:
        return f"{item.kind} is removed: {was}"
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
    return f"{text}: {_first_names(item.cases)}"


def _weaker_part(result: CheckResult) -> list[str]:
    """Return what makes the gate weaker. The list has no limit, so that it can hide nothing."""
    if not (title := weaker_title(result)):
        return []
    rows = [f"       {item.label}: {weaker_text(item)}" for item in result.weaker or ()]
    return [title, *rows, f"       {WEAKER_HINT}"]


def plain_lines(result: CheckResult) -> list[str]:
    """Return ``check_lines`` with no control character, so a text cannot start a new line."""
    return [one_line(line) for line in check_lines(result)]


def next_step(result: CheckResult) -> str | None:
    """Return what the author of the change must do, or ``None`` if there is nothing to do."""
    if result.fix is not None:
        return result.fix
    if result.findings.gate_failed:
        return _gate_hint(result)
    return None if result.new_scores is None else COMMIT_SCORES


def _gate_hint(result: CheckResult) -> str:
    """Return what can be wrong. It names only what a grader that failed uses."""
    parts = ["the prompt", "the model settings"]
    failed = [
        (s, x.metric.grader_id) for s in result.suites for x in s.scored if x.result == "FAIL"
    ]
    if any(grader in suite.grades for suite, grader in failed):
        parts.append("the rubric")
    if any(grader in suite.patterns for suite, grader in failed):
        parts.append("the pattern")
    if any(grader not in suite.patterns for suite, grader in failed):
        parts.append("a wrong `expected` text")
    return f"Correct {', '.join(parts[:-1])}, or {parts[-1]}. {_THEN_RECORD}"


def result_text(result: CheckResult) -> str:
    """Return the exit code, its name, and the reasons: ``exit 1 GATE_FAILED (1 below min)``."""
    findings = result.findings
    code = exit_code(findings)
    details: list[str] = []
    if findings.stale:
        details.append(f"{len(result.stale)} stale, {len(result.missing)} missing")
    if findings.score_file_mismatch:
        details.append("score file mismatch")
    if result.below_min:
        details.append(f"{result.below_min} below min")
    if result.over_max_drop:
        details.append(f"{result.over_max_drop} over max_drop")
    if result.above_max:
        details.append(f"{result.above_max} above max")
    text = f"exit {int(code)} {code.name}"
    return f"{text} ({', '.join(details)})" if details else text


def _header(result: CheckResult) -> str:
    cases = sum(suite.case_count for suite in result.suites)
    base = "no base branch" if result.base_ref is None else f"base {result.base_ref}"
    return f"evalpin check  {count(len(result.suites), 'suite')}, {count(cases, 'case')}, {base}"


# ---------------------------------------------------------------- scores


def _metric_part(result: CheckResult) -> list[str]:
    """Return a table with a row for each metric. The metrics that fail come first."""
    rows = [(suite, item) for suite in result.suites for item in suite.scored]
    if not rows:
        return []
    rows.sort(key=lambda row: row[1].result != "FAIL")
    names = [f"{item.metric.suite}/{item.metric.grader_id}" for _, item in rows]
    widest = max(map(len, names))
    width = 0 if widest > _WIDE_NAME else widest
    status = max(_STATUS_WIDTH, *(len(item.result) for _, item in rows))
    with_base = result.base_ref is not None
    indent = " " * (status + 2)
    lines: list[str] = []
    if width:
        base = f"  {'base':<6}" if with_base else ""
        head = f"{indent}{'':{width}}  score {base}  needs   min     max_drop"
        lines.append(f"{head}  max" if result.has_max else head)
    after_list = False
    for name, (suite, item) in zip(names, rows, strict=True):
        if after_list:
            lines.append("")
        start = f"{item.result:<{status}}  {name:<{width}}"
        if not width:
            lines.append(start)
            start = " " * status
        lines.append(f"{start}  {_numbers(item, with_base=with_base, with_max=result.has_max)}")
        lines.extend(f"{indent}{reason}" for reason in failed_rules(item, result.base_ref))
        wrong = _wrong_lines(result, suite, item) if item.result == "FAIL" else []
        lines.extend(f"{indent}{line}" for line in wrong)
        after_list = bool(wrong)
    return lines


def _numbers(item: GatedMetric, *, with_base: bool, with_max: bool) -> str:
    gate = item.metric.gate
    cells = [units_or_dash(item.base_e4)] if with_base else []
    cells.append(units_or_dash(item.needs_e4))
    cells.append(units_or_dash(None if gate is None else gate.min_e4))
    cells.append(f"{units_or_dash(None if gate is None else gate.max_drop_e4):<8}")
    if with_max:
        cells.append(units_or_dash(None if gate is None else gate.max_e4))
    return "  ".join(f"{cell:<6}" for cell in (format_units(item.metric.score_e4), *cells)).rstrip()


def step_text(item: GatedMetric) -> str | None:
    """Return a sentence if ``max_drop`` fails and permits no change of one case.

    "Up to", because the step is rounded up: a drop of 1/12 is 0.0833 or 0.0834.
    """
    gate, step = item.metric.gate, item.step_over_max_drop_e4
    if gate is None or step is None:
        return None
    what = "one case" if item.metric.case_steps == 1 else "one point"
    return (
        f"{what} changes this score by up to {format_units(step)}, "
        f"which is more than max_drop {units_or_dash(gate.max_drop_e4)}"
    )


def failed_rules(item: GatedMetric, base_ref: str | None) -> list[str]:
    """Return a line for each rule that fails, and for a ``max_drop`` that nothing checks."""
    metric, gate = item.metric, item.metric.gate
    if gate is None:
        return []
    reasons: list[str] = []
    if item.below_min:
        reasons.append(f"below min: {format_units(metric.score_e4)} < {units_or_dash(gate.min_e4)}")
    if item.over_max_drop and item.delta_e4 is not None:
        reasons.append(
            f"over max_drop: dropped {format_units(-item.delta_e4)} from {base_ref}, "
            f"the limit is {units_or_dash(gate.max_drop_e4)}"
        )
    if (text := step_text(item)) is not None:
        reasons.append(text)
    if item.above_max:
        reasons.append(f"above max: {format_units(metric.score_e4)} > {units_or_dash(gate.max_e4)}")
    if item.max_drop_skipped and item.not_compared is not None:
        why = _NOT_COMPARED[item.not_compared]
        reasons.append(f"max_drop {units_or_dash(gate.max_drop_e4)} is not checked: {why}")
    return reasons


def _wrong_lines(result: CheckResult, suite: SuiteResult, item: GatedMetric) -> list[str]:
    """Return the first wrong replies, each with the expected text or the rule of a ``regex``."""
    if item.metric.grader_id in suite.grades:
        return _low_lines(result, suite, item)
    wrong = result.wrong_cases(item)
    lost = result.lost_cases(item)
    if not wrong:
        return []
    total = item.metric.case_count
    lines = [
        f"{len(wrong)} of {count(total, 'reply', 'replies')} {'is' if len(wrong) == 1 else 'are'} wrong:"
    ]
    shown = wrong[:MAX_WRONG]
    width = max(map(len, shown))
    rule = suite.rule(item)
    for case_id in shown:
        reply = suite.replies[case_id]
        want = "" if rule or reply.expected is None else f"  expected {quoted(reply.expected)}"
        why = f"  {rule}" if rule else ""
        move = f"  {Move.WORSE}" if case_id in lost else ""
        lines.append(f"  {case_id:<{width}}{want}  got {quoted(reply.text)}{why}{move}")
    if len(wrong) > len(shown):
        lines.append(f"  and {len(wrong) - len(shown)} more")
    return lines


def rule_texts(item: WrongReply) -> list[str]:
    """Return what is wrong for the ``regex`` graders. Two different texts name their graders."""
    if len(item.rules) < 2:
        return list(item.rules)
    return [f"{text} ({_first_names(graders)})" for text, graders in item.rules.items()]


def _low_lines(result: CheckResult, suite: SuiteResult, item: GatedMetric) -> list[str]:
    """Return the worst grades of a judge, each with its reason and the reply."""
    low = result.bad_grades_of(suite, item)
    if not low:
        return []
    total = count(item.metric.case_count, "grade")
    if low[0].grade.pass_at is None:
        where = "above the lowest score" if item.lower_is_better else "below the best score"
    else:
        where = "at pass_at or above" if item.lower_is_better else "below pass_at"
    lines = [f"{len(low)} of {total} {'is' if len(low) == 1 else 'are'} {where}:"]
    shown = low[:MAX_WRONG]
    names = [grade.label.removeprefix(f"{suite.name}/").partition(".")[0] for grade in shown]
    width = max(map(len, names))
    for name, found in zip(names, shown, strict=True):
        move = f"  {Move.WORSE_GRADE}" if found.worse else ""
        texts = f"{grade_text(found.grade)}{reason_text(found.grade)}  got {quoted(found.reply)}"
        lines.append(f"  {name:<{width}}  {texts}{move}")
    if len(low) > len(shown):
        lines.append(f"  and {len(low) - len(shown)} more")
    return lines


def grades_word(grades: Sequence[BadGrade]) -> str:
    """Return the word for the bad grades. With ``max`` as the only limit, the high ones are bad."""
    high = sum(item.high for item in grades)
    if not high:
        return "low"
    return "high" if high == len(grades) else "low or high"


def grade_text(grade: JudgeGrade) -> str:
    """Return the points and the scale, and the limit if there is one: ``2/5 (pass_at 4)``."""
    limit = "" if grade.pass_at is None else f" (pass_at {grade.pass_at})"
    return f"{grade.points}/{grade.scale}{limit}"


def reason_text(grade: JudgeGrade) -> str:
    """Return the reason of the judge in quotes, with two spaces before it, or no text."""
    return "" if grade.reason is None else f"  {quoted(grade.reason, MAX_REASON)}"


def moves_text(result: CheckResult) -> str:
    """Return ``3 replies changed from origin/main: 1 now wrong, 2 same result``, or no text."""
    if not result.reply_changes:
        return ""
    changed = count(len(result.reply_changes), "reply", "replies")
    return f"{changed} changed from {result.base_ref}: {move_counts(result)}"


def move_counts(result: CheckResult) -> str:
    """Return ``1 now wrong, 2 same result``."""
    counts = [(sum(x.move is move for x in result.reply_changes), move) for move in Move]
    return ", ".join(f"{n} {move}" for n, move in counts if n)


def move_width(changes: Sequence[ReplyChange]) -> int:
    """Return the width of the column with the move. The words for a grade are longer."""
    return max(len(Move.OTHER), *(len(change.move) for change in changes), 0)


def _reply_part(result: CheckResult) -> list[str]:
    """Return the changed replies. A gate can pass although a good reply is wrong now."""
    if not result.reply_changes:
        return []
    lines = [moves_text(result)]
    others = result.other_reply_changes
    shown = others[:MAX_WRONG]
    width = max((len(change.label) for change in shown), default=0)
    moves = move_width(shown)
    for change in shown:
        texts = f"was {quoted(change.before)}  now {quoted(change.after)}"
        lines.append(f"       {change.move:<{moves}}  {change.label:<{width}}  {texts}")
    if len(others) > len(shown):
        lines.append(f"       and {len(others) - len(shown)} more")
    return lines


def grades_title(result: CheckResult) -> str:
    """Return ``3 grades are different from origin/main``, or no text."""
    if not (files := result.grades.files):
        return ""
    are = "grade is" if files == 1 else "grades are"
    return f"{files} {are} different from {result.base_ref}"


def grade_totals(result: CheckResult) -> list[str]:
    """Return a line for each kind of a changed grade. No limit of a list can hide a kind."""
    review = result.grades
    lines: list[str] = []
    for cause in GradeCause:
        found = [change.delta for change in review.changes if change.cause is cause]
        if found:
            higher = sum(delta > 0 for delta in found)
            numbers = [(higher, "higher"), (len(found) - higher, "lower")]
            text = ", ".join(f"{n} {word}" for n, word in numbers if n)
            which = "the" if cause is GradeCause.SAME_REQUEST else "a"
            lines.append(f"{count(len(found), 'grade')} changed with {which} {cause}: {text}")
    if n := review.not_compared:
        lines.append(f"{n} {'grade has' if n == 1 else 'grades have'} nothing to compare")
    if n := review.files - len(review.changes) - review.not_compared:
        lines.append(f"{n} {'grade has' if n == 1 else 'grades have'} the same points as before")
    return lines


def grade_move(change: GradeChange) -> str:
    return "higher" if change.delta > 0 else "lower"


def change_text(change: GradeChange) -> str:
    """Return ``was 2/5  now 5/5``."""
    return f"was {change.before}/{change.after.scale}  now {grade_text(change.after)}"


def _grade_part(result: CheckResult) -> list[str]:
    """Return the grades of the judges that are not those of the base."""
    if not (title := grades_title(result)):
        return []
    lines = [title, *(f"       {line}" for line in grade_totals(result)), f"       {GRADE_HINT}"]
    changes = result.grades.changes
    shown = changes[:MAX_WRONG]
    width = max((len(change.label) for change in shown), default=0)
    for change in shown:
        start = f"       {grade_move(change):<6}  {change.label:<{width}}  {change_text(change)}"
        lines.append(f"{start}  {change.cause}{reason_text(change.after)}")
    if len(changes) > len(shown):
        lines.append(f"       and {len(changes) - len(shown)} more")
    return lines


def quoted(text: str, limit: int = MAX_REPLY) -> str:
    """Return a short form of a reply in quotes, so that an empty reply is visible."""
    text = redact(text)
    shown = escape(text[: limit + 1], at_end=False)
    return f'"{shown}"' if len(shown) <= limit else f'"{shown[: limit - 3]}..."'


def _not_scored(result: CheckResult) -> list[str]:
    names = [suite.name for suite in result.suites if not suite.scored]
    if not names:
        return []
    return [f"not scored: {', '.join(names)}. The gate needs a current recording for each case."]


# ---------------------------------------------------------------- stale recordings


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
            groups.extend(found)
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
            parts.append(f"{suite}/{_first_names(names, limit)}")
        elif grader:
            parts.append(f"all {len(names)} grades of {suite}/{grader}")
        else:
            parts.append(f"all {len(names)} cases of {suite}")
    return "; ".join(parts)


def _stale_parts(result: CheckResult) -> list[list[str]]:
    """Return a block for each cause of exit code 3."""
    sizes = {suite.name: suite.case_count for suite in result.suites}
    parts: list[list[str]] = []
    for group in stale_groups(result.stale):
        diff = diff_lines(group.changes)
        sides = " (- in the recording, + now)" if diff else ""
        lines = [f"STALE  {case_names(group.labels, sizes)}: {crop(group.reason)}{sides}"]
        if group.example is not None:
            lines.append(f"       the text is different in each case; this is {group.example}")
        lines.extend(f"       {_diff_text(line)}" for line in diff)
        parts.append(lines)
    if result.missing:
        parts.append([f"MISSING  {case_names(result.missing, sizes)}: no recording"])
    if result.differences:
        lines = [f"STALE  {scorefile.MISMATCH}"]
        lines.extend(f"       {difference}" for difference in result.differences)
        parts.append(lines)
    return parts


def _diff_text(line: DiffLine) -> str:
    if line.mark is DiffMark.FIELD:
        return f"{line.text} changed"
    return f"... {line.text}" if line.mark is DiffMark.MORE else f"{line.mark} {line.text}"


# ---------------------------------------------------------------- notes


def note_lines(result: CheckResult) -> list[str]:
    """Return the warnings, the notices, and the changed recordings."""
    lines = [note.line for note in result.sorted_notes]
    if result.changed:
        lines.append(f"notice: recordings changed from the base: {changed_text(result.changed)}")
    return lines


def changed_text(changed: Sequence[ChangedRecording]) -> str:
    """Return the number of changed recordings of each kind, with names.

    A pull request that adds many files must not hide one edited reply. So the modified files are
    first, and the added files are only a number for each suite.
    """
    parts: list[str] = []
    for status, word in _KINDS:
        found = [_short_path(change.path) for change in changed if change.status == status]
        if not found:
            continue
        if status == "A":
            added: dict[str, int] = {}
            for name in found:
                added[_suite_of(name)] = added.get(_suite_of(name), 0) + 1
            names = _first_names([f"{suite} {n}" for suite, n in added.items()])
        else:
            names = _by_suite(found[:MAX_NAMES]) + _more(found)
        parts.append(f"{len(found)} {word} ({names})")
    others = sum(change.status not in dict(_KINDS) for change in changed)
    if others:
        parts.append(f"{others} with a different change")
    return ", ".join(parts)


def _short_path(path: str) -> str:
    """Return ``qa/q-1`` for ``.evalpin/recordings/qa/q-1.json``."""
    return path.partition(".evalpin/recordings/")[2].removesuffix(".json") or path
