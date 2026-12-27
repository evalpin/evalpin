"""Find what makes the gate weaker than on the base branch (#59).

``check`` reads the gate from the config of the pull request, so a pull request can make it weaker
and still pass. This is information for a reviewer, and it has no effect on the gate.

The limits, the suites, the graders, and the number of cases of the base come from its score file.
The names of the removed cases come from the recordings on the base.
"""

import re
from collections.abc import Collection, Sequence
from pathlib import Path

from evalpin import baseref, paths
from evalpin.check_result import WeakerGate, WeakerKind
from evalpin.config import CASE_ID_PATTERN, Project, SuiteFiles
from evalpin.errors import BaseRefError
from evalpin.scorefile import GateEntry, ScoreFile, SuiteEntry
from evalpin.scoring import GateUnits, gate_units


def compare(
    project: Project, commit: baseref.BaseCommit, scores: ScoreFile
) -> tuple[tuple[WeakerGate, ...], str | None]:
    """Return each weaker part, and the problem if the cases of the base are not known.

    The gates come from the config and not from the scores, so a stale recording hides nothing.
    With ``--suite``, only a selected suite is compared, but each removed suite is in the list.
    """
    selected = {files.suite.name: files for files in project.suites}
    names = {suite.name for suite in project.loaded.config.suites}
    found: list[WeakerGate] = []
    problem: str | None = None
    for name, entry in sorted(scores.suites.items()):
        if name not in names:
            found.append(WeakerGate(WeakerKind.SUITE, name))
        elif name in selected:
            found += _graders(selected[name], entry)
            try:
                old = _base_cases(project.loaded.root, commit, name)
            except BaseRefError as exc:
                problem = exc.what
            else:
                found += _cases(selected[name], entry, old)
    return tuple(found), problem


def _graders(files: SuiteFiles, entry: SuiteEntry) -> list[WeakerGate]:
    suite = files.suite.name
    now = {grader.id: gate_units(grader.gate) for grader in files.suite.graders}
    found: list[WeakerGate] = []
    for grader_id, metric in sorted(entry.metrics.items()):
        if grader_id not in now:
            found.append(WeakerGate(WeakerKind.GRADER, suite, grader_id))
        elif metric.gate is not None:
            found += _limits(suite, grader_id, metric.gate, now[grader_id] or GateUnits())
    return found


def _limits(suite: str, grader_id: str, old: GateEntry, new: GateUnits) -> list[WeakerGate]:
    """Return the limits that let more scores pass: a lower ``min``, or a higher other limit."""
    limits = (
        (WeakerKind.MIN, old.min_e4, new.min_e4, -1),
        (WeakerKind.MAX_DROP, old.max_drop_e4, new.max_drop_e4, 1),
        (WeakerKind.MAX, old.max_e4, new.max_e4, 1),
    )
    return [
        WeakerGate(kind, suite, grader_id, before, now)
        for kind, before, now, weaker in limits
        if before is not None and (now is None or (now - before) * weaker > 0)
    ]


def _base_cases(root: Path, commit: baseref.BaseCommit, suite: str) -> set[str]:
    """Return the ids of the cases that have a reply on the base. A grade has a dot in its name."""
    folder = paths.recording_path(Path(), suite, "x").parent.as_posix()
    names = baseref.list_base_folder(root, commit, folder)
    ids = {name.removesuffix(".json") for name in names if name.endswith(".json")}
    return {name for name in ids if re.fullmatch(CASE_ID_PATTERN, name)}


def _cases(files: SuiteFiles, entry: SuiteEntry, old: Collection[str]) -> list[WeakerGate]:
    """Return the removed cases. A new case cannot hide one: only the cases of the base count."""
    total = max((metric.case_count for metric in entry.metrics.values()), default=0)
    now = {case.id for case in files.cases}
    kept = sum(name in now for name in old)
    if kept >= total:
        return []
    gone: Sequence[str] = sorted(name for name in old if name not in now)
    return [
        WeakerGate(WeakerKind.CASES, files.suite.name, before=total, now=kept, cases=tuple(gone))
    ]
