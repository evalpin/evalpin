"""What makes the gate weaker than on the base (#59). The base is data here, with no git."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from evalpin import baseref, scorefile, weaker_gate
from evalpin.check_text import weaker_text
from evalpin.config import load_project
from evalpin.errors import BaseRefError
from evalpin.scorefile import GateEntry

if TYPE_CHECKING:
    from pathlib import Path

COMMIT = baseref.BaseCommit("origin/main", "0" * 40, "", is_head=False)
CONFIG = """\
version: 1
providers:
  demo: {type: fake, default_reply: fine}
suites:
"""
SUITE = """\
  - name: NAME
    provider: demo
    model: m
    prompt: p.yaml
    cases: c.jsonl
    graders:
      - {id: tone, type: exact GATE}
"""


def base(gate: GateEntry | None = None, *graders: str, cases: int = 3) -> scorefile.SuiteEntry:
    entry = scorefile.MetricEntry(
        case_count=cases, gate=gate, grader_fingerprint=f"sha256:{'0' * 64}", score_e4=10000
    )
    return scorefile.SuiteEntry(metrics=dict.fromkeys(graders or ("tone",), entry))


def lines(
    root: Path,
    old: dict[str, scorefile.SuiteEntry],
    *,
    gate: str = "",
    suites: tuple[str, ...] = ("qa",),
    selected: tuple[str, ...] = (),
) -> tuple[list[str], str | None]:
    """Compare a project of the cases q-1 to q-3 with a base score file. Return the texts."""
    limits = f", gate: {gate}" if gate else ""
    text = "".join(SUITE.replace("NAME", name).replace(" GATE", limits) for name in suites)
    (root / "evalpin.yaml").write_text(CONFIG + text, encoding="utf-8")
    (root / "p.yaml").write_text("messages: [{role: user, content: hi}]\n", encoding="utf-8")
    rows = [json.dumps({"id": f"q-{n}", "vars": {}, "expected": "fine"}) + "\n" for n in (1, 2, 3)]
    (root / "c.jsonl").write_text("".join(rows), encoding="utf-8")
    project = load_project(root / "evalpin.yaml", suites=selected)
    scores = scorefile.ScoreFile(evalpin_version="0.1.0", format_version=1, suites=old)
    found = weaker_gate.compare(project, COMMIT, scores)
    texts = [f"{item.label}: {weaker_text(item)}" for item in found.weaker]
    return texts + [f"removed: {name}" for name in found.removed], found.problem


@pytest.fixture
def listed() -> list[str]:
    """Return the ids in the cases file on the base. Empty: the file had a different path."""
    return []


@pytest.fixture(autouse=True)
def names(monkeypatch: pytest.MonkeyPatch, listed: list[str]) -> list[str]:
    """Return the names of the recordings on the base. A test can change the list."""

    def cases_file(_root: object, _commit: object, files: list[str]) -> dict[str, bytes]:
        assert files == ["c.jsonl"]
        # U+2028 is a line end for str.splitlines, but not in a cases file.
        rows = [json.dumps({"id": name, "a": "\u2028"}, ensure_ascii=False) for name in listed]
        # The first line is empty. This is permitted, and it does not end the file.
        return {"c.jsonl": "\n".join(["", *rows, "", "[1]", '{"id": 1}', "no JSON"]).encode()}

    monkeypatch.setattr(baseref, "read_base_files", cases_file)
    found = ["q-1.json", "q-2.json", "q-3.json", "q-1.tone.json", "notes.txt"]
    monkeypatch.setattr(baseref, "list_base_folder", lambda *_args: found)
    return found


@pytest.mark.parametrize(
    ("old", "gate", "expected"),
    [
        (GateEntry(min_e4=5000), "{min: 0.5}", []),
        (GateEntry(min_e4=5000), "{min: 0.5001}", []),
        (GateEntry(min_e4=5000), "{min: 0.4999}", ["min is lower: was 0.5000, now 0.4999"]),
        (GateEntry(max_drop_e4=500), "{max_drop: 0.0499}", []),
        (
            GateEntry(max_drop_e4=500),
            "{max_drop: 0.0501}",
            ["max_drop is higher: was 0.0500, now 0.0501"],
        ),
        (GateEntry(max_e4=1000), "{max: 0.0999}", []),
        (GateEntry(max_e4=1000), "{max: 0.1001}", ["max is higher: was 0.1000, now 0.1001"]),
        (GateEntry(max_e4=0), "", ["max is removed: was 0.0000"]),
        (None, "{min: 0.1}", []),
        # With `max` as the only limit, a lower score is better. So the old limits are gone.
        (
            GateEntry(min_e4=5000, max_drop_e4=500),
            "{max: 0}",
            ["min is removed: was 0.5000", "max_drop is removed: was 0.0500"],
        ),
    ],
)
def test_a_limit_is_weaker_only_if_more_scores_pass(
    tmp_path: Path, old: GateEntry | None, gate: str, expected: list[str]
) -> None:
    found = lines(tmp_path, {"qa": base(old)}, gate=gate)
    assert found == ([f"qa/tone: {text}" for text in expected], None)


def test_a_removed_suite_and_a_removed_grader_have_a_line(tmp_path: Path) -> None:
    gate = GateEntry(min_e4=1)
    old = {"qa": base(gate, "form", "tone"), "old": base(gate), "b": base(gate)}
    assert lines(tmp_path, old, gate="{min: 1}", suites=("qa", "b"), selected=("qa",)) == (
        ["old: the suite is removed", "qa/form: the grader is removed"],  # b is not selected
        None,
    )


def test_what_had_no_gate_does_not_make_the_gate_weaker(tmp_path: Path) -> None:
    old = {"qa": base(None, "form", "tone", cases=9), "old": base()}
    assert lines(tmp_path, old) == (["removed: old", "removed: qa/form"], None)


@pytest.mark.parametrize(
    ("total", "orphans", "in_file", "text"),
    [
        # q-3 is the id of an orphan, and the pull request uses it for a new case.
        (3, ["old.json"], ["q-1", "q-2", "old"], "1 of 3 cases is removed: old"),
        (4, ["a.json", "b.json"], ["q-1", "q-2", "a", "b"], "2 of 4 cases are removed: a, b"),
        (3, ["old.json"], ["q-1", "q-2", "q-3"], None),  # an orphan that nobody uses
        (2, ["old.json"], ["q-1", "q-2"], None),  # the orphan q-3 has a case now
        # Without the file, the names of the orphans would be in the line.
        (4, ["a.json", "old.json"], ["q-1", "q-2", "q-3", "a"], "1 of 4 cases is removed: a"),
        # The score file on the base is older than the case a.
        (3, ["a.json"], ["q-1", "q-2", "q-3", "a"], "1 of 4 cases is removed: a"),
        # b has no recording on the base. The file has its name.
        (5, ["a.json"], ["q-1", "q-2", "q-3", "a", "b"], "2 of 5 cases are removed: a, b"),
    ],
)
def test_an_orphan_recording_hides_no_removed_case(
    tmp_path: Path,
    names: list[str],
    listed: list[str],
    total: int,
    orphans: list[str],
    in_file: list[str],
    text: str | None,
) -> None:
    names += orphans
    listed += in_file
    found = lines(tmp_path, {"qa": base(GateEntry(min_e4=1), cases=total)}, gate="{min: 1}")
    assert found == ([] if text is None else [f"qa: {text}"], None)


@pytest.mark.parametrize(
    ("recorded", "in_file", "text"),
    [
        (["q-1", "q-2"], ["q-1", "q-2", "q-3"], None),
        ([], ["q-1", "q-2", "q-3"], None),
        (["q-1", "a"], ["q-1", "q-2", "a"], "1 of 3 cases is removed: a"),  # and not q-2
        (["q-1", "q-2"], ["q-1", "q-2", "a"], "1 of 3 cases is removed: a"),
    ],
)
def test_a_missing_recording_on_the_base_is_not_a_removed_case(
    tmp_path: Path,
    names: list[str],
    listed: list[str],
    recorded: list[str],
    in_file: list[str],
    text: str | None,
) -> None:
    names[:] = [f"{name}.json" for name in recorded]
    listed += in_file
    found = lines(tmp_path, {"qa": base(GateEntry(min_e4=1), cases=3)}, gate="{min: 1}")
    assert found == ([] if text is None else [f"qa: {text}"], None)


@pytest.mark.parametrize(
    ("total", "more", "text"),
    [
        (3, [], None),
        (3, ["old.json"], None),  # an orphan of the base
        (4, ["old.json"], "1 of 4 cases is removed: old"),
        (5, ["a.json", "b.json"], "2 of 5 cases are removed: a, b"),
        (5, ["a.json"], "2 of 5 cases are removed; 1 of these had a recording: a"),
        (4, [], "1 of 4 cases is removed"),
        (4, ["old.tone.json", "Not An Id.json"], "1 of 4 cases is removed"),
        (
            4,
            ["a.json", "b.json"],
            "1 of 4 cases is removed; the base has 2 recordings with no case now, "
            "and some had no case before: a, b",
        ),
    ],
)
def test_the_number_of_removed_cases_comes_from_the_score_file(
    tmp_path: Path, names: list[str], total: int, more: list[str], text: str | None
) -> None:
    names += more
    found = lines(tmp_path, {"qa": base(GateEntry(min_e4=1), cases=total)}, gate="{min: 1}")
    assert found == ([] if text is None else [f"qa: {text}"], None)


def test_a_problem_with_git_hides_only_the_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> list[str]:
        raise BaseRefError("git ls-tree failed")

    monkeypatch.setattr(baseref, "list_base_folder", broken)
    old = {"qa": base(GateEntry(min_e4=1), cases=9)}
    assert lines(tmp_path, old) == (["qa/tone: min is removed: was 0.0001"], "git ls-tree failed")
