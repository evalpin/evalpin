"""Find what makes the gate weaker than on the base branch (#59).

``check`` reads the gate from the config of the pull request, so a pull request can make it weaker
and still pass. This is information for a reviewer, and it has no effect on the gate.

The limits, the suites, the graders, and the number of cases of the base come from its score file.
The names of the removed cases come from the recordings on the base, and its cases file tells them
from orphan recordings.
"""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from evalpin import baseref, paths
from evalpin.check_result import WeakerGate, WeakerKind
from evalpin.config import CASE_ID_PATTERN, Project, SuiteFiles
from evalpin.errors import BaseRefError
from evalpin.scorefile import GateEntry, ScoreFile, SuiteEntry
from evalpin.scoring import GateUnits, gate_units


@dataclass(frozen=True, slots=True)
class Comparison:
    """``removed`` has the suites and graders that had no gate, so the gate is not weaker.

    ``problem`` says why the cases of the base are not known.
    """

    weaker: tuple[WeakerGate, ...]
    removed: tuple[str, ...]
    problem: str | None = None


def compare(project: Project, commit: baseref.BaseCommit, scores: ScoreFile) -> Comparison:
    """Compare the gates of the config with the gates of the base.

    The gates come from the config and not from the scores, so a stale recording hides nothing.
    With ``--suite``, only a selected suite is compared, but each removed suite is in the list.
    """
    selected = {files.suite.name: files for files in project.suites}
    names = {suite.name for suite in project.loaded.config.suites}
    found: list[WeakerGate | str] = []
    problem: str | None = None
    for name, entry in sorted(scores.suites.items()):
        gated = any(metric.gate is not None for metric in entry.metrics.values())
        if name not in names:
            found.append(WeakerGate(WeakerKind.SUITE, name) if gated else name)
        if (files := selected.get(name)) is None:
            continue
        found += _graders(files, entry)
        if gated:
            try:
                found += _cases(project.loaded.root, commit, files, entry)
            except BaseRefError as exc:
                problem = exc.what
    weaker = tuple(item for item in found if isinstance(item, WeakerGate))
    return Comparison(weaker, tuple(item for item in found if isinstance(item, str)), problem)


def _graders(files: SuiteFiles, entry: SuiteEntry) -> Iterator[WeakerGate | str]:
    """Yield each weaker limit, and the name of each removed grader that had no gate."""
    suite = files.suite.name
    now = {item.id: gate_units(item.gate) or GateUnits() for item in files.suite.graders}
    for grader_id, metric in sorted(entry.metrics.items()):
        if metric.gate is not None and grader_id in now:
            yield from _limits(suite, grader_id, metric.gate, now[grader_id])
        elif metric.gate is not None:
            yield WeakerGate(WeakerKind.GRADER, suite, grader_id)
        elif grader_id not in now:
            yield f"{suite}/{grader_id}"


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


def _recorded_cases(root: Path, commit: baseref.BaseCommit, suite: str) -> set[str]:
    """Return the ids that have a reply on the base. The name of a grade has a dot in it."""
    folder = paths.recording_path(Path(), suite, "x").parent.as_posix()
    names = baseref.list_base_folder(root, commit, folder)
    ids = {name.removesuffix(".json") for name in names if name.endswith(".json")}
    return {name for name in ids if re.fullmatch(CASE_ID_PATTERN, name)}


def _listed_cases(root: Path, commit: baseref.BaseCommit, cases: str) -> set[str]:
    """Return the ids in the cases file at this path on the base. No file gives an empty set."""
    contents = baseref.read_base_files(root, commit, paths.with_links(root, cases))
    ids: set[str] = set()
    for content in contents.values():
        for line in content.decode("utf-8-sig", errors="replace").split("\n"):
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):  # an empty line, or a link and not the file
                continue
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                ids.add(row["id"])
    return ids


def _cases(
    root: Path, commit: baseref.BaseCommit, files: SuiteFiles, entry: SuiteEntry
) -> list[WeakerGate]:
    """Return the removed cases. A new case must not hide one.

    The recordings of the base are not sufficient. With an orphan, a new case with its id looks like
    an old case. If a recording is missing, its case looks removed. The cases file of the base
    decides, but only if it explains the numbers: with a different path, it can be another file.
    """
    total = max((metric.case_count for metric in entry.metrics.values()), default=0)
    now = {case.id for case in files.cases}
    recorded = _recorded_cases(root, commit, files.suite.name)
    gone = recorded - now
    count = total - len(recorded & now)
    if count > 0 or gone:
        listed = _listed_cases(root, commit, files.suite.cases)
        old = listed if gone <= listed and len(listed) >= total else recorded & listed
        if old is listed or len(old - now) >= count:
            gone = old - now
            count = len(gone)
            total = max(total, len(old))  # the score file can be older than the cases file
    if count <= 0:
        return []
    suite, cases = files.suite.name, tuple(sorted(gone))
    return [WeakerGate(WeakerKind.CASES, suite, before=total, now=total - count, cases=cases)]
