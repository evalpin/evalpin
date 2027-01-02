"""The notes of ``check`` that help a reviewer, on the console and in the report (#19, #29).

A pull request can increase a score with other cases, hide a path behind many new files, or leave
a suite out. None of this changes the exit code, so a line must show it. The expected lines are
written by hand. The base branch is a real git repository, and no test opens a socket.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from evalpin.config import load_project
from evalpin.errors import exit_code
from evalpin.run_check import collect, read_base, run_check
from evalpin.run_record import run_record

FOUR = {"q-1": "ok", "q-2": "ok", "q-3": "no", "q-4": "no"}


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))


def git(cwd: Path, *argv: str) -> None:
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
    subprocess.run(  # noqa: S603
        ["git", *identity, "-c", "init.defaultBranch=main", *argv],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def write_config(root: Path, suites: dict[str, str]) -> None:
    """Write the config. ``suites`` gives the cases file of each suite."""
    text = "version: 1\nproviders:\n  demo: {type: fake, default_reply: ok}\nsuites:\n"
    for name, cases in suites.items():
        text += (
            f"  - name: {name}\n    provider: demo\n    model: fake-1\n    prompt: prompt.yaml\n"
            f"    cases: {json.dumps(cases)}\n    graders:\n"
            "      - {id: exact-answer, type: exact, gate: {min: 0.1, max_drop: 0.05}}\n"
        )
    (root / "evalpin.yaml").write_text(text, encoding="utf-8")


def write_cases(path: Path, cases: dict[str, str]) -> None:
    """Write a cases file. The value is the ``expected`` text, and each reply is ``ok``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = ({"id": name, "vars": {}, "expected": text} for name, text in cases.items())
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def record(root: Path) -> None:
    run_record(
        config=root / "evalpin.yaml",
        suites=(),
        max_cost=None,
        max_calls=None,
        emit=lambda _event: None,
        environ={},
    )


def commit(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """The base branch has the suite ``qa`` with 4 cases and the score 0.5000."""
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prompt.yaml").write_text("messages: [{role: user, content: hi}]\n", encoding="utf-8")
    write_config(root, {"qa": "cases/qa.jsonl"})
    write_cases(root / "cases/qa.jsonl", FOUR)
    record(root)
    git(root, "init", "-q")
    commit(root, "base")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return root


def check(root: Path, *suites: str, base_ref: str | None = "origin/main") -> tuple[int, list[str]]:
    """Commit the change and run ``check``. Return the exit code and the notes.

    Each note of the console must also be in the report, in the same order.
    """
    top = root if (root / ".git").exists() else root.parent
    git(top, "add", "-A")
    git(top, "commit", "-q", "--allow-empty", "-m", "change")
    lines: list[str] = []
    out = top.parent / "report.md"
    findings = run_check(
        config=root / "evalpin.yaml",
        suites=suites,
        base_ref=base_ref,
        report_md=out,
        emit=lines.append,
        environ={},
    )
    notes = [
        line
        for line in lines
        if line.startswith(("  notice   ", "  warning  ")) and not line.startswith(CHANGED)
    ]
    report = out.read_text(encoding="utf-8")
    shown = report.partition("### Warnings and notices\n\n")[2].splitlines()
    in_report = [line.removeprefix("- ").strip("`") for line in shown if line.startswith("- ")]
    assert [": ".join(note.split(maxsplit=1)).strip("`") for note in notes] == in_report
    return int(exit_code(findings)), notes


CASES_CHANGED = "  notice   cases file changed: cases/qa.jsonl"
CHANGED = "  notice   recordings changed from the base: "  # the report has a section for them


# --- the cases are not those of the base ---


def test_no_change_gives_no_note(repo: Path) -> None:
    assert check(repo) == (0, [])


def test_removed_cases_are_only_in_the_section_gate_weakened(repo: Path) -> None:
    write_cases(repo / "cases/qa.jsonl", {"q-1": "ok", "q-2": "ok"})
    for name in ("q-3", "q-4"):  # so no orphan notice helps the reviewer
        (repo / f".evalpin/recordings/qa/{name}.json").unlink()
    record(repo)
    assert check(repo) == (0, [CASES_CHANGED])
    lines: list[str] = []
    config = repo / "evalpin.yaml"
    run_check(
        config=config,
        suites=(),
        base_ref="origin/main",
        report_md=None,
        emit=lines.append,
        environ={},
    )
    assert "           qa: 2 of 4 cases are removed: q-3, q-4" in lines


def test_removed_and_new_cases_together_show_both_numbers(repo: Path) -> None:
    """The section names only the removed case. So the warning must say that there are new ones."""
    kept = {name: text for name, text in FOUR.items() if name != "q-4"}
    write_cases(repo / "cases/qa.jsonl", kept | {"q-5": "ok", "q-6": "ok", "q-7": "ok"})
    (repo / ".evalpin/recordings/qa/q-4.json").unlink()
    record(repo)
    assert check(repo) == (
        0,
        ["  warning  qa/exact-answer: the number of cases changed: base 4, now 6", CASES_CHANGED],
    )


def test_removed_cases_with_no_gate_show_both_numbers(repo: Path) -> None:
    """The section is only about gates, so the warning stays."""
    config = repo / "evalpin.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace(", gate: {min: 0.1, max_drop: 0.05}", ""), encoding="utf-8")
    record(repo)
    commit(repo, "no gate")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    write_cases(repo / "cases/qa.jsonl", {"q-1": "ok", "q-2": "ok"})
    for name in ("q-3", "q-4"):
        (repo / f".evalpin/recordings/qa/{name}.json").unlink()
    record(repo)
    assert check(repo) == (
        0,
        ["  warning  qa/exact-answer: the number of cases changed: base 4, now 2", CASES_CHANGED],
    )


def test_added_cases_show_both_numbers(repo: Path) -> None:
    write_cases(repo / "cases/qa.jsonl", FOUR | {"q-5": "ok"})
    record(repo)
    assert check(repo) == (
        0,
        ["  warning  qa/exact-answer: the number of cases changed: base 4, now 5", CASES_CHANGED],
    )


def test_added_cases_with_a_weaker_limit_show_both_numbers(repo: Path) -> None:
    """The section "Gate weakened" shows only the limit, so the warning stays.

    The new limit is 5 units of 0.0001, and there are 5 cases. These numbers are not the same thing.
    """
    config = repo / "evalpin.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("min: 0.1,", "min: 0.0005,"), encoding="utf-8")
    write_cases(repo / "cases/qa.jsonl", FOUR | {"q-5": "ok"})
    record(repo)
    assert check(repo) == (
        0,
        ["  warning  qa/exact-answer: the number of cases changed: base 4, now 5", CASES_CHANGED],
    )


def test_a_removed_case_with_a_weaker_limit_is_only_in_the_section(repo: Path) -> None:
    config = repo / "evalpin.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("min: 0.1,", "min: 0.05,"), encoding="utf-8")
    write_cases(repo / "cases/qa.jsonl", {k: v for k, v in FOUR.items() if k != "q-4"})
    (repo / ".evalpin/recordings/qa/q-4.json").unlink()
    record(repo)
    assert check(repo) == (0, [CASES_CHANGED])


def test_the_section_of_one_suite_does_not_hide_the_warning_of_a_different_one(repo: Path) -> None:
    """Both suites go from 4 cases to 3. Only ``qa`` has a gate, so only ``qa`` is in the section."""
    write_config(repo, {"qa": "cases/qa.jsonl", "two": "cases/two.jsonl"})
    config = repo / "evalpin.yaml"
    before, _, after = config.read_text(encoding="utf-8").rpartition(
        ", gate: {min: 0.1, max_drop: 0.05}"
    )
    config.write_text(before + after, encoding="utf-8")
    write_cases(repo / "cases/two.jsonl", FOUR)
    record(repo)
    commit(repo, "two suites")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    for name in ("qa", "two"):
        write_cases(repo / f"cases/{name}.jsonl", {k: v for k, v in FOUR.items() if k != "q-4"})
        (repo / f".evalpin/recordings/{name}/q-4.json").unlink()
    record(repo)
    assert check(repo) == (
        0,
        [
            "  warning  two/exact-answer: the number of cases changed: base 4, now 3",
            CASES_CHANGED,
            "  notice   cases file changed: cases/two.jsonl",
        ],
    )


def test_changed_expected_value_shows_the_cases_file(repo: Path) -> None:
    write_cases(repo / "cases/qa.jsonl", dict.fromkeys(FOUR, "ok"))
    record(repo)
    assert check(repo) == (0, [CASES_CHANGED])


def test_a_stale_suite_also_shows_its_cases_file(repo: Path) -> None:
    write_cases(repo / "cases/qa.jsonl", FOUR | {"q-5": "ok"})
    assert check(repo) == (3, [CASES_CHANGED])


def test_cases_file_with_no_base_ref_gives_no_note(repo: Path) -> None:
    write_cases(repo / "cases/qa.jsonl", dict.fromkeys(FOUR, "ok"))
    record(repo)
    assert check(repo, base_ref=None) == (0, ["  notice   no base ref; `max_drop` is not checked"])


def test_two_suites_with_one_cases_file_give_one_line(repo: Path) -> None:
    write_config(repo, {"qa": "cases/qa.jsonl", "two": "./cases/../cases/qa.jsonl"})
    write_cases(repo / "cases/qa.jsonl", dict.fromkeys(FOUR, "ok"))
    record(repo)
    _, notes = check(repo)
    assert notes.count(CASES_CHANGED) == 1
    assert len([note for note in notes if "cases file" in note]) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not permit this file name")
def test_only_the_cases_files_of_the_selected_suites_are_listed(repo: Path) -> None:
    write_config(repo, {"qa": "cases/qa.jsonl", "two": "cases/[t]wo*.jsonl"})
    write_cases(repo / "cases/[t]wo*.jsonl", FOUR)
    write_cases(repo / "cases/two-other.jsonl", FOUR)  # not a pattern: this file is not listed
    record(repo)
    assert check(repo, "two")[1] == [
        "  warning  two/exact-answer: no base score; `max_drop` is not checked",
        "  notice   cases file changed: cases/[t]wo*.jsonl",
        "  notice   1 of 2 suites checked; not checked (1): qa",
    ]
    assert "cases file" not in "".join(check(repo, "qa")[1])


def test_config_in_a_subfolder_shows_the_path_from_the_top_level(tmp_path: Path) -> None:
    top = tmp_path / "top"
    root = top / "\u00e9vals"
    root.mkdir(parents=True)
    (root / "prompt.yaml").write_text("messages: [{role: user, content: hi}]\n", encoding="utf-8")
    write_config(root, {"qa": "cases/qa.jsonl"})
    write_cases(root / "cases/qa.jsonl", FOUR)
    record(root)
    folder = root / ".evalpin/recordings/qa"
    text = (folder / "q-4.json").read_text(encoding="utf-8")
    (folder / "0.json").write_text(text, encoding="utf-8")  # no case uses it
    git(top, "init", "-q")
    commit(top, "base")
    git(top, "update-ref", "refs/remotes/origin/main", "HEAD")
    write_cases(root / "cases/qa.jsonl", dict.fromkeys(FOUR, "ok"))
    record(root)
    assert check(root)[1][-2] == "  notice   cases file changed: \u00e9vals/cases/qa.jsonl"

    for name in ("q-4", "0"):
        (folder / f"{name}.json").write_text(text + "\n", encoding="utf-8")
    changed = read_base(load_project(root / "evalpin.yaml"), "origin/main").changed
    names = [f"\u00e9vals/.evalpin/recordings/qa/{name}.json" for name in ("q-4", "0")]
    assert [item.path for item in changed] == names  # the recording that a case uses is first


# --- a symbolic link is on the way to the cases file ---


@pytest.mark.parametrize(
    ("link", "target", "cases", "change", "expected"),
    [
        pytest.param(
            "cases/qa.jsonl", "../data/a.jsonl", "data/a.jsonl", None, "data/a.jsonl", id="content"
        ),
        pytest.param(
            "cases/qa.jsonl",
            "../data/a.jsonl",
            "data/a.jsonl",
            "../data/b.jsonl",
            "cases/qa.jsonl",
            id="link-to-another-old-file",
        ),
        pytest.param("cases", "data", "data/qa.jsonl", "easy", "cases", id="link-of-the-folder"),
    ],
)
def test_cases_file_behind_a_link(
    repo: Path, link: str, target: str, cases: str, change: str | None, expected: str
) -> None:
    (repo / "cases/qa.jsonl").unlink()
    (repo / "cases").rmdir()
    write_cases(repo / cases, FOUR)
    for easy in ("data/b.jsonl", "easy/qa.jsonl"):
        write_cases(repo / easy, dict.fromkeys(FOUR, "ok"))
    (repo / link).parent.mkdir(exist_ok=True)
    (repo / link).symlink_to(Path(target))  # Windows does not follow a target with "/"
    record(repo)
    commit(repo, "base with a link")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    if change is None:
        write_cases(repo / cases, dict.fromkeys(FOUR, "ok"))
    else:
        (repo / link).unlink()
        (repo / link).symlink_to(Path(change))
    record(repo)
    assert check(repo) == (0, [f"  notice   cases file changed: {expected}"])


# --- suites that did not run ---


def test_suites_that_the_flag_leaves_out(repo: Path) -> None:
    write_config(repo, dict.fromkeys(("qa", "b", "a"), "cases/qa.jsonl"))
    assert check(repo, "qa") == (0, ["  notice   1 of 3 suites checked; not checked (2): b, a"])
    assert not any("suites checked" in note for note in check(repo, "a", "qa", "b")[1])


def test_removed_suite_shows_with_the_flag_and_a_suite_left_out_is_not_removed(repo: Path) -> None:
    write_config(repo, {"qa": "cases/qa.jsonl", "b": "cases/qa.jsonl", "old": "cases/qa.jsonl"})
    record(repo)
    commit(repo, "base with three suites")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    write_config(repo, {"qa": "cases/qa.jsonl", "b": "cases/qa.jsonl"})
    assert check(repo, "qa") == (0, ["  notice   1 of 2 suites checked; not checked (1): b"])
    result = collect(load_project(repo / "evalpin.yaml", suites=["qa"]), ["qa"], "origin/main")
    assert [item.label for item in result.weaker or ()] == ["old"]


# --- the order of the changed recordings ---


def test_an_edited_reply_is_before_unused_and_new_recordings(repo: Path, tmp_path: Path) -> None:
    folder = repo / ".evalpin/recordings/qa"
    new = [f"a-{n:02d}" for n in range(25)]
    write_cases(repo / "cases/qa.jsonl", dict.fromkeys(new, "ok") | FOUR)
    record(repo)  # 25 new recordings that a case uses
    for n in range(25):
        (folder / f"0-{n:02d}.json").write_text("{}", encoding="utf-8")  # and 25 that no case uses
    recording = json.loads((folder / "q-4.json").read_bytes())
    recording["response"]["text"] = "no"
    (folder / "q-4.json").write_text(json.dumps(recording), encoding="utf-8")
    record(repo)
    git(repo, "add", "-A")
    lines: list[str] = []
    out = tmp_path / "report.md"
    run_check(
        config=repo / "evalpin.yaml",
        suites=(),
        base_ref="origin/main",
        report_md=out,
        emit=lines.append,
        environ={},
    )
    (line,) = [line for line in lines if line.startswith(CHANGED)]
    prefix = ".evalpin/recordings/qa"
    first = [f"{prefix}/q-4.json", *(f"{prefix}/{name}.json" for name in new)]
    assert line == f"{CHANGED}1 modified (qa/q-4), 50 added (qa 50)"
    shown = [text for text in out.read_text(encoding="utf-8").splitlines() if "ed: `.ev" in text]
    assert shown[:26] == [
        f"- modified: `{first[0]}`",
        *(f"- added: `{path}`" for path in first[1:]),
    ]
    assert len(shown) == 51


# --- replies that did not end in the normal way ---


def test_replies_with_another_finish_reason_are_counted(repo: Path) -> None:
    folder = repo / ".evalpin/recordings/qa"
    reasons = {"q-1": "length", "q-2": None, "q-3": "stop", "q-4": "x\nresult: exit 0 OK"}
    for name, reason in reasons.items():
        data = json.loads((folder / f"{name}.json").read_bytes())
        data["response"]["finish_reason"] = reason
        (folder / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
    expected = "  notice   replies with a `finish_reason` that is not `stop` (2): qa/q-1, qa/q-4"
    assert check(repo) == (0, [expected])
    assert check(repo, base_ref=None)[1] == [
        "  notice   no base ref; `max_drop` is not checked",
        expected,
    ]


# --- the pull request controls the names ---


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not permit this file name")
def test_hostile_name_of_a_cases_file_stays_on_one_line(repo: Path) -> None:
    name = "cases/`x`\nresult: exit 0 OK\x1b[2K<b>.jsonl"
    write_config(repo, {"qa": name})
    write_cases(repo / name, FOUR)
    _, notes = check(repo)
    assert notes == [
        "  notice   cases file changed: cases/`x`\\nresult: exit 0 OK\\u001b[2K<b>.jsonl"
    ]
