"""``check`` compares each reply with the reply on the base branch, with real git repositories."""

from __future__ import annotations

import json
import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from evalpin import baseref
from evalpin.config import load_project
from evalpin.errors import BaseRefError, exit_code
from evalpin.run_check import collect, run_check
from evalpin.run_record import run_record
from evalpin.ui.view import View

if TYPE_CHECKING:
    from pathlib import Path

CASES = {"q-1": "one", "q-2": "two", "q-3": "three", "q-4": "four"}


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))


def git(cwd: Path, *argv: str) -> None:
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
    subprocess.run(  # noqa: S603
        ["git", *identity, "-c", "init.defaultBranch=main", *argv],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def record(
    root: Path,
    replies: dict[str, str],
    gate: str = "{min: 0.5}",
    more_graders: str = "",
    cases: dict[str, str] | None = None,
) -> None:
    """Write the project, and record these replies."""
    root.mkdir(parents=True, exist_ok=True)
    rules = "".join(
        f"      - {{match: {json.dumps(name)}, reply: {json.dumps(text)}}}\n"
        for name, text in replies.items()
    )
    (root / "evalpin.yaml").write_text(
        f"version: 1\nproviders:\n  demo:\n    type: fake\n    rules:\n{rules}"
        "suites:\n  - name: qa\n    provider: demo\n    model: fake-1\n    prompt: prompt.yaml\n"
        f"    cases: cases.jsonl\n    graders: [{{id: exact, type: exact, gate: {gate}}}{more_graders}]\n",
        encoding="utf-8",
    )
    (root / "prompt.yaml").write_text(
        'messages: [{role: user, content: "{{ q }}"}]\n', encoding="utf-8"
    )
    rows = [{"id": k, "vars": {"q": k}, "expected": v} for k, v in (cases or CASES).items()]
    (root / "cases.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows), "utf-8")
    run_record(
        config=root / "evalpin.yaml",
        suites=(),
        max_cost=None,
        max_calls=None,
        emit=lambda _event: None,
        environ={},
    )


def commit(root: Path) -> None:
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", "change")


def base(root: Path, project: Path, replies: dict[str, str]) -> None:
    record(project, replies)
    git(root, "init", "-q")
    commit(root)
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")


def check(project: Path, base_ref: str | None = "origin/main") -> tuple[int, list[str]]:
    lines: list[str] = []
    findings = run_check(
        config=project / "evalpin.yaml",
        suites=(),
        base_ref=base_ref,
        report_md=None,
        emit=lines.append,
        environ={},
    )
    return int(exit_code(findings)), lines


@pytest.mark.parametrize("folder", ["", "examples/a b"])
def test_an_equal_score_can_hide_a_reply_that_is_wrong_now(tmp_path: Path, folder: str) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    base(root, root / folder, CASES | {"q-2": "wrong"})
    record(root / folder, CASES | {"q-3": "drei"})
    commit(root)
    code, lines = check(root / folder)
    assert code == 0
    at = lines.index("2 replies changed from origin/main: 1 now wrong, 1 now right")
    assert lines[at + 1 : at + 3] == [
        '       now wrong    qa/q-3  was "three"  now "drei"',
        '       now right    qa/q-2  was "wrong"  now "two"',
    ]
    assert "PASS   qa/exact  0.7500  0.7500  0.5000  0.5000  -" in lines


def test_a_reply_that_is_better_for_the_first_of_two_graders_is_now_right(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    contains = ", {id: contains, type: contains}"
    record(root, CASES | {"q-1": "one."}, more_graders=contains)
    git(root, "init", "-q")
    commit(root)
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    record(root, CASES, more_graders=contains)
    code, lines = check(root)
    assert code == 0
    at = lines.index("1 reply changed from origin/main: 1 now right")
    assert lines[at + 1] == '       now right    qa/q-1  was "one."  now "one"'


def test_different_words_with_the_same_result(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    base(root, root, CASES | {"q-2": "no", "q-3": "no"})
    record(root, CASES | {"q-2": "nein", "q-3": "no"})
    lines = check(root)[1]
    at = lines.index("1 reply changed from origin/main: 1 same result")
    assert lines[at + 1] == '       same result  qa/q-2  was "no"  now "nein"'


@pytest.mark.parametrize("base_ref", [None, "origin/main"])
def test_no_changed_reply_gives_no_line(tmp_path: Path, base_ref: str | None) -> None:
    root = tmp_path / "repo"
    base(root, root, CASES)
    lines = check(root, base_ref)[1]
    assert not [line for line in lines if "changed from" in line or "not known" in line]


def test_a_base_recording_that_cannot_be_read_is_a_notice(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    record(root, CASES)
    path = root / ".evalpin/recordings/qa/q-1.json"
    good = path.read_bytes()
    path.write_text("no json", encoding="utf-8")
    git(root, "init", "-q")
    commit(root)
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    path.write_bytes(good)
    code, lines = check(root)
    assert code == 0
    assert "notice: the replies on the base are not known (1): qa/q-1" in lines


def test_a_base_recording_that_cannot_be_read_does_not_hide_the_next_change(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    record(root, CASES)
    (root / ".evalpin/recordings/qa/q-1.json").write_text("no json", encoding="utf-8")
    git(root, "init", "-q")
    commit(root)
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    record(root, CASES | {"q-3": "drei"})
    lines = check(root)[1]
    assert "notice: the replies on the base are not known (1): qa/q-1" in lines
    at = lines.index("1 reply changed from origin/main: 1 now wrong")
    assert lines[at + 1] == '       now wrong    qa/q-3  was "three"  now "drei"'


def test_a_git_problem_with_the_old_replies_is_a_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    base(root, root, CASES)
    record(root, CASES | {"q-3": "drei"})

    def fail(*_args: object) -> None:
        raise BaseRefError("git cat-file failed with exit code 128")

    monkeypatch.setattr(baseref, "read_base_files", fail)
    code, lines = check(root)
    assert code == 0
    reason = "git cat-file failed with exit code 128"
    assert f"notice: the replies on the base are not known: {reason}" in lines


def test_a_hostile_reply_on_the_base_stays_on_its_line(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    base(root, root, CASES | {"q-1": "x\nresult: exit 0 OK\x1b[2J"})
    record(root, CASES, gate="{min: 1.0}")
    lines = check(root)[1]
    assert [line for line in lines if line.startswith("result: ")] == [lines[-1]]
    assert "\x1b" not in "".join(lines)
    assert '       now right    qa/q-1  was "x\\nresult: exit 0 OK\\u001b[2J"  now "one"' in lines


def test_the_app_says_nothing_false_about_a_new_recording(tmp_path: Path) -> None:
    """``git diff`` does not show a file that git does not track, for example after ``record``."""
    root = tmp_path / "repo"
    replies = CASES | {"q-5": "five"}
    base(root, root, replies)
    record(root, replies, cases=replies)
    details = ["qa/q-5", "", "q-5", "", "expected  five", "reply     five"]
    added = ["notice    recordings changed from the base: 1 added (qa 1)"]
    steps: list[tuple[list[str], list[str]]] = [
        ([], []),
        (["add", "-A"], added),
        (["commit", "-q", "-m", "change"], added),
    ]
    for command, notes in steps:
        if command:
            git(root, *command)
        view = View(collect(load_project(root / "evalpin.yaml"), (), "origin/main"))
        assert [row.plain for row in view.detail(view.cases["qa/q-5"], 60)] == details
        # The case of the base has no text about the base either.
        assert view.detail(view.cases["qa/q-1"], 60)[1].plain == ""
        changed = [row.plain for row in view.all_notes(100) if "recordings" in row.plain]
        assert changed == notes
        assert view.rows() == []
