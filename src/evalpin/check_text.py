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
from evalpin.check_result import CheckResult, Move, StaleRecording, SuiteResult
from evalpin.config import one_line
from evalpin.errors import exit_code, redact
from evalpin.recordings import EDITED_BY_HAND
from evalpin.scoring import GatedMetric, NotCompared, format_units, units_or_dash
from evalpin.stale import Change, DiffLine, DiffMark, crop, diff_lines, escape

MAX_NAMES: Final = 20
MAX_WRONG: Final = 5
MAX_REPLY: Final = 60
# A change of a prompt that holds the text of the case gives a different diff for each case. More
# blocks than this, of one suite and with the same changed fields, become one block.
MAX_BLOCKS: Final = 3

GATE_HINT: Final = (
    "Correct the prompt, the model settings, or a wrong `expected` text. "
    "Then run `evalpin record`, and commit the files in .evalpin/."
)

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
    parts.append(_not_scored(result))
    parts.append(note_lines(result))
    if (step := next_step(result)) is not None:
        parts.append([f"next: {step}"])
    parts.append([f"result: {result_text(result)}"])
    lines = [_header(result)]
    for part in filter(None, parts):
        lines.extend(("", *part))
    return lines


def plain_lines(result: CheckResult) -> list[str]:
    """Return ``check_lines`` with no control character, so a text cannot start a new line."""
    return [one_line(line) for line in check_lines(result)]


def next_step(result: CheckResult) -> str | None:
    """Return what the author of the change must do, or ``None`` if the check passed."""
    return result.fix or (GATE_HINT if result.findings.gate_failed else None)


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
        lines.append(f"{indent}{'':{width}}  score {base}  needs   min     max_drop")
    after_list = False
    for name, (suite, item) in zip(names, rows, strict=True):
        if after_list:
            lines.append("")
        start = f"{item.result:<{status}}  {name:<{width}}"
        if not width:
            lines.append(start)
            start = " " * status
        lines.append(f"{start}  {_numbers(item, with_base=with_base)}")
        lines.extend(f"{indent}{reason}" for reason in failed_rules(item, result.base_ref))
        wrong = _wrong_lines(result, suite, item) if item.result == "FAIL" else []
        lines.extend(f"{indent}{line}" for line in wrong)
        after_list = bool(wrong)
    return lines


def _numbers(item: GatedMetric, *, with_base: bool) -> str:
    gate = item.metric.gate
    cells = [units_or_dash(item.base_e4)] if with_base else []
    cells.append(units_or_dash(item.needs_e4))
    cells.append(units_or_dash(None if gate is None else gate.min_e4))
    cells.append(units_or_dash(None if gate is None else gate.max_drop_e4))
    return "  ".join(f"{cell:<6}" for cell in (format_units(item.metric.score_e4), *cells)).rstrip()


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
    if item.max_drop_skipped and item.not_compared is not None:
        why = _NOT_COMPARED[item.not_compared]
        reasons.append(f"max_drop {units_or_dash(gate.max_drop_e4)} is not checked: {why}")
    return reasons


def _wrong_lines(result: CheckResult, suite: SuiteResult, item: GatedMetric) -> list[str]:
    """Return the first replies with the score 0, each with the expected text."""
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
    for case_id in shown:
        reply = suite.replies[case_id]
        want = "" if reply.expected is None else f"  expected {quoted(reply.expected)}"
        move = f"  {Move.WORSE}" if case_id in lost else ""
        lines.append(f"  {case_id:<{width}}{want}  got {quoted(reply.text)}{move}")
    if len(wrong) > len(shown):
        lines.append(f"  and {len(wrong) - len(shown)} more")
    return lines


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


def _reply_part(result: CheckResult) -> list[str]:
    """Return the changed replies. A gate can pass although a good reply is wrong now."""
    if not result.reply_changes:
        return []
    lines = [moves_text(result)]
    others = result.other_reply_changes
    shown = others[:MAX_WRONG]
    width = max((len(change.label) for change in shown), default=0)
    for change in shown:
        texts = f"was {quoted(change.before)}  now {quoted(change.after)}"
        lines.append(f"       {change.move:<11}  {change.label:<{width}}  {texts}")
    if len(others) > len(shown):
        lines.append(f"       and {len(others) - len(shown)} more")
    return lines


def quoted(text: str) -> str:
    """Return a short form of a reply in quotes, so that an empty reply is visible."""
    text = redact(text)
    shown = escape(text[: MAX_REPLY + 1], at_end=False)
    return f'"{shown}"' if len(shown) <= MAX_REPLY else f'"{shown[: MAX_REPLY - 3]}..."'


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
