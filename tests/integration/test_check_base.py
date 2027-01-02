"""Tests of ``check`` against a base branch, with real git repositories (#19).

The expected lines, rows, and exit codes are written by hand. No test opens a socket.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from evalpin import baseref, scorefile
from evalpin.config import load_project
from evalpin.errors import EvalpinError, Findings, error_lines, exit_code
from evalpin.messages import ProviderResponse, Usage
from evalpin.paths import score_file_path
from evalpin.recordings import make_recording, write_recording
from evalpin.run_check import evaluate, prepare, run_check

SUB = "examples/quickstart"
NO_BASE_REF = "  notice   no base ref; `max_drop` is not checked"
CASES_CHANGED = "  notice   cases file changed: cases.jsonl"  # write_project changes `expected`
DROP = "✕ FAIL  qa fell from 0.9000 to 0.8000. It needs 0.8500 or more."
DROP_ROW = "  ✕ qa/exact-answer  0.8000  ━━━━━━━━━━━━━━━━─┃──  needs 0.8500  -0.1000"


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Neither the tests nor the code under test read the git configuration of the user."""
    home = tmp_path / "home"
    home.mkdir()
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".xdg"))


def git(cwd: Path, *argv: str) -> None:
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
    subprocess.run(  # noqa: S603
        ["git", *identity, "-c", "init.defaultBranch=main", *argv],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def suite(gate: str = "{max_drop: 0.05}", grader: str = "exact-answer", options: str = "{}") -> str:
    """Return the text of the ``graders`` list of one suite."""
    gate_text = f", gate: {gate}" if gate else ""
    return f"[{{id: {grader}, type: exact, options: {options}{gate_text}}}]"


def write_project(
    root: Path, suites: dict[str, str], correct: int = 18, total: int = 20, prompt: str = "Say"
) -> Path:
    """Write a project and record it. ``correct`` of ``total`` cases pass in every suite.

    ``expected`` is not in the request. So a change of ``correct`` changes only the scores.
    """
    root.mkdir(parents=True, exist_ok=True)
    (root / "prompt.yaml").write_text(
        f'messages:\n  - role: user\n    content: "{prompt} {{{{ q }}}}"\n', encoding="utf-8"
    )
    cases = [
        {"id": f"c-{n:02d}", "vars": {"q": str(n)}, "expected": "ok" if n < correct else "other"}
        for n in range(total)
    ]
    (root / "cases.jsonl").write_text(
        "".join(json.dumps(case) + "\n" for case in cases), encoding="utf-8"
    )
    config = root / "evalpin.yaml"
    config.write_text(
        "version: 1\nproviders:\n  demo: {type: fake, default_reply: ok}\nsuites:\n"
        + "".join(
            f"  - name: {name}\n    provider: demo\n    model: fake-1\n    prompt: prompt.yaml\n"
            f"    cases: cases.jsonl\n    graders: {graders}\n"
            for name, graders in suites.items()
        ),
        encoding="utf-8",
    )
    project = load_project(config)
    response = ProviderResponse(
        text="ok", finish_reason="stop", model="fake-1", usage=Usage(1, 1), raw={}
    )
    for prepared in prepare(project):
        write_recording(prepared.path, make_recording(prepared.material, response, Decimal(0)))
    metrics = scorefile.from_metrics(evaluate(project).metrics)
    path = score_file_path(root)
    scorefile.write_if_changed(path, scorefile.updated(None, metrics, config_suites=suites))
    return config


def commit_base(repo: Path) -> None:
    """Commit everything as the base branch, and create ``origin/main`` with no network.

    HEAD is one empty commit after the base, as in a pull request.
    """
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repo, "commit", "-q", "--allow-empty", "-m", "pull request")


def check(
    config: Path,
    *suites: str,
    base_ref: str | None = "origin/main",
    environ: dict[str, str] | None = None,
) -> tuple[Findings, list[str]]:
    lines: list[str] = []
    findings = run_check(
        config=config,
        suites=suites,
        base_ref=base_ref,
        report_md=None,
        emit=lines.append,
        environ=environ,
    )
    return findings, lines


def usage_error(config: Path, base_ref: str | None = "origin/main") -> str:
    """Run ``check``. It must raise an error with exit code 2 and print no line."""
    printed: list[str] = []
    with pytest.raises(EvalpinError) as info:
        run_check(config=config, suites=(), base_ref=base_ref, report_md=None, emit=printed.append)
    assert info.value.exit_code == 2
    assert printed == []
    return "\n".join(error_lines(info.value))


# --- max_drop ---


def test_drop_above_max_drop_fails(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    graders = {"qa": suite("{min: 0.7, max_drop: 0.05}")}
    write_project(repo, graders, correct=18)
    commit_base(repo)
    config = write_project(repo, graders, correct=16)
    findings, lines = check(config)
    assert findings == Findings(gate_failed=True)
    assert exit_code(findings) == 1
    assert lines == [
        DROP,
        "",
        DROP_ROW,
        "    min 0.7000, max_drop 0.0500, base 0.9000",
        "",
        "  4 wrong replies",
        '    qa/c-16  "Say 16"  "other" → "ok"',
        '    qa/c-17  "Say 17"  "other" → "ok"',
        '    qa/c-18  "Say 18"  "other" → "ok"',
        '    qa/c-19  "Say 19"  "other" → "ok"',
        "",
        CASES_CHANGED,
        "",
        "  next     Correct the prompt, the model settings, or a wrong `expected` text. "
        "Then run `evalpin record`, and commit the files in .evalpin/.",
        "",
        "result: exit 1 GATE_FAILED (1 over max_drop)",
    ]


@pytest.mark.parametrize(
    ("max_drop", "total", "base", "new", "code"),
    [
        pytest.param("0.03", 20, 18, 17, 1, id="1-flip-0.03"),
        pytest.param("0.05", 20, 18, 17, 0, id="1-flip-0.05-equal"),
        pytest.param("0.03", 20, 18, 16, 1, id="2-flips-0.03"),
        pytest.param("0.05", 20, 18, 16, 1, id="2-flips-0.05"),
        pytest.param("0.1429", 7, 6, 5, 0, id="7-cases"),
        pytest.param("0.1427", 7, 6, 5, 1, id="7-cases-one-unit-less"),
        pytest.param("0", 20, 18, 18, 0, id="no-change-max-drop-0"),
        pytest.param("0", 20, 18, 20, 0, id="increase"),
    ],
)
def test_worked_examples(
    tmp_path: Path, max_drop: str, total: int, base: int, new: int, code: int
) -> None:
    repo = tmp_path / "repo"
    graders = {"qa": suite(f"{{max_drop: {max_drop}}}")}
    write_project(repo, graders, correct=base, total=total)
    commit_base(repo)
    findings, lines = check(write_project(repo, graders, correct=new, total=total))
    assert exit_code(findings) == code
    assert lines[2].startswith("  ✕ " if code else "  ✓ ")


def test_equal_drop_and_increase_show_both_scores(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    write_project(repo, {"qa": suite()}, correct=18)
    commit_base(repo)
    rows = []
    for correct in (17, 18, 19):
        _, lines = check(write_project(repo, {"qa": suite()}, correct=correct))
        rows.append(lines[2])
        assert lines[3] == "    max_drop 0.0500, base 0.9000"
        changed = [] if correct == 18 else [CASES_CHANGED, ""]
        assert lines[4:] == ["", *changed, "result: exit 0 OK"]
    assert rows == [
        "  ✓ qa/exact-answer  0.8500  ━━━━━━━━━━━━━━━━━┃──  needs 0.8500  -0.0500",
        "  ✓ qa/exact-answer  0.9000  ━━━━━━━━━━━━━━━━━┃──  needs 0.8500  0.0000",
        "  ✓ qa/exact-answer  0.9500  ━━━━━━━━━━━━━━━━━┃━─  needs 0.8500  +0.0500",
    ]


def test_both_rules_can_fail_for_one_metric(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    graders = {"qa": suite("{min: 0.85, max_drop: 0.05}")}
    write_project(repo, graders, correct=18)
    commit_base(repo)
    findings, lines = check(write_project(repo, graders, correct=16))
    assert exit_code(findings) == 1
    assert lines[:4] == [DROP, "", DROP_ROW, "    min 0.8500, max_drop 0.0500, base 0.9000"]
    assert lines[-1] == "result: exit 1 GATE_FAILED (1 below min, 1 over max_drop)"


def test_metric_with_no_gate_shows_the_base_score(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    write_project(repo, {"qa": suite("")}, correct=18)
    commit_base(repo)
    findings, lines = check(write_project(repo, {"qa": suite("")}, correct=2))
    assert exit_code(findings) == 0
    assert lines[2] == "  · qa/exact-answer  0.1000  ━━──────────────────  no limit      -0.8000"


def test_the_base_gate_is_not_used(tmp_path: Path) -> None:
    """The config of the pull request has the gate. Its change shows in the score file diff."""
    repo = tmp_path / "repo"
    write_project(repo, {"qa": suite("{max_drop: 0.5}")}, correct=18)
    commit_base(repo)
    findings, _ = check(write_project(repo, {"qa": suite("{max_drop: 0.01}")}, correct=17))
    assert exit_code(findings) == 1


# --- no comparison: always visible, and min still applies ---


@pytest.mark.parametrize(
    ("minimum", "code", "row"),
    [
        ("0.1", 0, "  ✓ qa/exact-answer  0.5000  ━━┃━━━━━━━──────────  needs 0.1000"),
        ("0.9", 1, "  ✕ qa/exact-answer  0.5000  ━━━━━━━━━━────────┃─  needs 0.9000"),
    ],
)
def test_changed_grader_skips_max_drop_and_min_applies(
    tmp_path: Path, minimum: str, code: int, row: str
) -> None:
    repo = tmp_path / "repo"
    gate = f"{{min: {minimum}, max_drop: 0.05}}"
    write_project(repo, {"qa": suite(gate)}, correct=18)
    commit_base(repo)
    config = write_project(repo, {"qa": suite(gate, options="{casefold: true}")}, correct=10)
    findings, lines = check(config)
    assert exit_code(findings) == code
    limits = f"min {minimum}000, max_drop 0.0500 (not checked), base 0.9000, the grader changed"
    assert lines[2:4] == [row, f"    {limits}"]
    assert (
        "  warning  qa/exact-answer: grader changed; the scores are not comparable; "
        "`max_drop` is not checked"
    ) in lines


def test_changed_grader_with_no_max_drop_has_a_warning(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    write_project(repo, {"qa": suite("{min: 0.1}")})
    commit_base(repo)
    _, lines = check(write_project(repo, {"qa": suite("{min: 0.1}", options="{strip: false}")}))
    assert "  warning  qa/exact-answer: grader changed; the scores are not comparable" in lines


def test_new_suite_and_new_metric_have_no_base_score(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    write_project(repo, {"qa": suite("{min: 0.5, max_drop: 0.05}")})
    commit_base(repo)
    both = suite("{min: 0.5, max_drop: 0.05}")[:-1] + ", " + suite("{min: 0.6}", "tone")[1:]
    config = write_project(repo, {"qa": both, "new": suite("{max_drop: 0.05}")}, correct=2)
    findings, lines = check(config)
    assert exit_code(findings) == 1
    # The two graders have the same wrong replies, and each reply is in the list one time.
    wrong = [f'    qa/c-{n:02d}  {f'"Say {n}"':8}  "other" → "ok"' for n in range(2, 20)]
    assert lines[:-6] == [
        "✕ FAIL  2 of 3 scores are too low. The first one is qa/exact-answer. "
        "It needs 0.8500 or more.",
        "",
        "  ✕ qa/exact-answer   0.1000  ━━───────────────┃──  needs 0.8500  -0.8000",
        "    min 0.5000, max_drop 0.0500, base 0.9000",
        "  ✕ qa/tone           0.1000  ━━──────────┃───────  needs 0.6000",
        "    min 0.6000, no base score",
        "  ! new/exact-answer  0.1000  ━━──────────────────  not checked",
        "    max_drop 0.0500 (not checked), no base score",
        "",
        "  18 wrong replies",
        *wrong,
        "",
        "  warning  new/exact-answer: no base score; `max_drop` is not checked",
    ]
    assert lines[-6:-4] == [
        CASES_CHANGED,
        "  notice   recordings changed from the base: 20 added (new 20)",
    ]
    assert lines[-1] == "result: exit 1 GATE_FAILED (2 below min, 1 over max_drop)"


@pytest.mark.parametrize(("minimum", "code"), [("0.5", 0), ("0.95", 1)])
def test_base_ref_with_no_score_file_has_a_warning(tmp_path: Path, minimum: str, code: int) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README").write_text("x", encoding="utf-8")
    commit_base(repo)
    config = write_project(repo, {"qa": suite(f"{{min: {minimum}, max_drop: 0.05}}")})
    findings, lines = check(config)
    assert exit_code(findings) == code
    assert lines[3] == f"    min {float(minimum):.4f}, max_drop 0.0500 (not checked), no base score"
    assert [line for line in lines if line.startswith("  warning  ")] == [
        "  warning  no base score file at .evalpin/scores.json on origin/main; "
        "`max_drop` and a weaker gate are not checked"
    ]


def test_no_base_ref_has_a_notice_and_runs_no_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = write_project(tmp_path / "repo", {"qa": suite()})
    monkeypatch.setenv("PATH", "")
    findings, lines = check(config, base_ref=None)
    assert exit_code(findings) == 0
    assert lines == [
        "✓ PASS  No score has a check. max_drop is not checked for 1 score.",
        "",
        "  ! qa/exact-answer  0.9000  ━━━━━━━━━━━━━━━━━━──  not checked",
        "    max_drop 0.0500 (not checked), no base branch",
        "",
        NO_BASE_REF,
        "",
        "result: exit 0 OK",
    ]


def test_removed_suite_and_metric_with_no_gate_have_a_notice(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    two = suite("", "a")[:-1] + ", " + suite("", "b")[1:]
    write_project(repo, {"qa": two, "tone": suite("")})
    commit_base(repo)
    config = write_project(repo, {"qa": suite("", "b")})
    findings, lines = check(config)
    assert exit_code(findings) == 0
    assert lines[4:6] == ["  notice   removed: qa/a", "  notice   removed: tone"]
    assert lines[6].startswith(
        "  notice   orphan recordings (20): .evalpin/recordings/tone/c-00.json,"
    )
    assert lines[7:] == ["", "result: exit 0 OK"]


def test_suite_flag_compares_only_the_selected_suite(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    suites = {"qa": suite(), "tone": suite(), "old": suite()}
    write_project(repo, suites, correct=18)
    commit_base(repo)
    del suites["old"]
    suites["tone"] = suite("{max_drop: 1}")
    config = write_project(repo, suites, correct=10)
    findings, lines = check(config, "tone")
    assert exit_code(findings) == 0
    assert [line for line in lines if "qa" in line or "old" in line] == [
        "           old: the suite is removed",
        "  notice   1 of 2 suites checked; not checked (1): qa",
    ]
    assert exit_code(check(config)[0]) == 1


def test_stale_suite_and_failed_gate_give_exit_3_and_report_both(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    suites = {"qa": suite(), "tone": suite()}
    write_project(repo, suites, correct=18)
    commit_base(repo)
    config = write_project(repo, suites, correct=10)
    (repo / ".evalpin" / "recordings" / "tone" / "c-00.json").unlink()
    findings, lines = check(config)
    assert exit_code(findings) == 3
    assert lines[2:4] == [
        "  ✕ qa/exact-answer  0.5000  ━━━━━━━━━━───────┃──  needs 0.8500  -0.4000",
        "    max_drop 0.0500, base 0.9000",
    ]
    assert lines[5:7] == ["  new      tone/c-00", "           There is no recording."]
    assert "  notice   recordings changed from the base: 1 deleted (tone/c-00)" in lines
    assert lines[-1] == "result: exit 3 STALE (0 stale, 1 missing, 1 over max_drop)"


# --- which ref and which file ---


def test_config_in_a_subfolder_uses_the_file_of_that_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    write_project(repo, {"qa": suite()}, correct=1)  # a wrong base file at the top level
    write_project(repo / SUB, {"qa": suite()}, correct=18)
    commit_base(repo)
    config = write_project(repo / SUB, {"qa": suite()}, correct=16, prompt="Tell")
    runs = [check(config)]
    monkeypatch.chdir(repo)
    runs.append(check(Path(SUB) / "evalpin.yaml"))
    monkeypatch.chdir(repo / SUB)
    runs.append(check(Path("evalpin.yaml")))
    for findings, lines in runs:
        assert exit_code(findings) == 1
        assert lines[2] == DROP_ROW
        names = "qa/" + ", ".join(f"c-{n:02d}" for n in range(20))
        assert f"  notice   recordings changed from the base: 20 modified ({names})" in lines


def test_missing_file_in_a_subfolder_names_the_full_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    write_project(repo, {"qa": suite()})
    commit_base(repo)
    _, lines = check(write_project(repo / SUB, {"qa": suite()}))
    assert (
        f"  warning  no base score file at {SUB}/.evalpin/scores.json on origin/main; "
        "`max_drop` and a weaker gate are not checked"
    ) in lines


def test_github_base_ref_gives_the_base_and_the_flag_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    write_project(repo, {"qa": suite()}, correct=18)
    commit_base(repo)
    config = write_project(repo, {"qa": suite()}, correct=16)
    git(repo, "commit", "-q", "-a", "-m", "change")
    assert exit_code(check(config, base_ref=None, environ={"GITHUB_BASE_REF": "main"})[0]) == 1
    assert exit_code(check(config, base_ref=None, environ={"GITHUB_BASE_REF": ""})[0]) == 0
    assert exit_code(check(config, base_ref="HEAD", environ={"GITHUB_BASE_REF": "main"})[0]) == 0
    monkeypatch.setenv("GITHUB_BASE_REF", "main")  # the default is the process environment
    assert exit_code(check(config, base_ref=None)[0]) == 1


@pytest.mark.parametrize(("total", "more"), [(20, ""), (21, " and 1 more"), (30, " and 10 more")])
def test_changed_recordings_line_has_at_most_20_paths(
    tmp_path: Path, total: int, more: str
) -> None:
    repo = tmp_path / "repo"
    write_project(repo, {"qa": suite("")}, total=total)
    commit_base(repo)
    _, lines = check(write_project(repo, {"qa": suite("")}, total=total, prompt="Tell"))
    names = "qa/" + ", ".join(f"c-{n:02d}" for n in range(20))
    assert lines[-3] == (
        f"  notice   recordings changed from the base: {total} modified ({names}{more})"
    )


def test_the_line_is_the_same_before_git_add_and_after_the_commit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    write_project(repo / SUB, {"qa": suite("")}, total=2, correct=2)
    commit_base(repo)
    config = write_project(repo / SUB, {"qa": suite("")}, total=5, correct=5)
    before = check(config)[1]
    assert "  notice   recordings changed from the base: 3 added (qa 3)" in before
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "three cases")
    assert check(config)[1] == before


def test_suite_flag_lists_only_the_changed_recordings_of_the_selected_suites(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    suites = {"a": suite(""), "a-b": suite(""), "c": suite("")}
    write_project(repo / SUB, suites, total=1, correct=1)
    commit_base(repo)
    config = write_project(repo / SUB, suites, total=1, correct=1, prompt="Tell")
    start = "  notice   recordings changed from the base: "

    def changed(*selected: str) -> list[str]:
        lines = check(config, *selected)[1]
        return [line.removeprefix(start) for line in lines if line.startswith(start)]

    assert changed("a") == ["1 modified (a/c-00)"]
    assert changed("c", "a") == ["2 modified (a/c-00, c/c-00)"]
    assert changed() == ["3 modified (a-b/c-00, a/c-00, c/c-00)"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not permit this file name")
def test_changed_recording_name_cannot_print_a_second_line(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    write_project(repo, {"qa": suite()})
    folder = repo / ".evalpin" / "recordings" / "qa"
    (folder / "x\nresult: exit 0 OK\x1b[2K.json").write_text("{}", encoding="utf-8")
    commit_base(repo)
    (folder / "x\nresult: exit 0 OK\x1b[2K.json").unlink()
    _, lines = check(repo / "evalpin.yaml")
    assert lines[-3] == (
        "  notice   recordings changed from the base: 1 deleted (qa/x\\nresult: exit 0 OK\\u001b[2K)"
    )


# --- one name, two refs: no tag and no local branch replaces the base branch ---


def drop_project(repo: Path) -> Path:
    """Commit a score of 0.9 as the base branch, and a score of 0.8 as HEAD. The gate fails."""
    write_project(repo, {"qa": suite()}, correct=18)
    commit_base(repo)
    config = write_project(repo, {"qa": suite()}, correct=16)
    git(repo, "commit", "-q", "-a", "-m", "drop")
    return config


BOTH_WAYS = pytest.mark.parametrize(
    ("flag", "environ"),
    [
        pytest.param("origin/main", {}, id="flag"),
        pytest.param(None, {"GITHUB_BASE_REF": "main"}, id="github"),
    ],
)


@BOTH_WAYS
@pytest.mark.parametrize(
    "rival", ["refs/tags/origin/main", "refs/heads/origin/main", "refs/origin/main"]
)
def test_a_ref_with_the_name_of_the_base_branch_does_not_replace_it(
    tmp_path: Path, rival: str, flag: str | None, environ: dict[str, str]
) -> None:
    """git takes each of these refs for the short name ``origin/main``. They are on the head."""
    config = drop_project(tmp_path / "repo")
    git(tmp_path / "repo", "update-ref", rival, "HEAD")
    findings, lines = check(config, base_ref=flag, environ=environ)
    assert exit_code(findings) == 1
    assert DROP in lines


@BOTH_WAYS
def test_a_head_branch_with_the_name_of_the_base_branch_does_not_replace_it(
    tmp_path: Path, flag: str | None, environ: dict[str, str]
) -> None:
    config = drop_project(tmp_path / "repo")
    git(tmp_path / "repo", "checkout", "-q", "-b", "origin/main")
    assert exit_code(check(config, base_ref=flag, environ=environ)[0]) == 1


@BOTH_WAYS
@pytest.mark.parametrize(
    "rival",
    ["refs/tags/origin/main", "refs/heads/origin/main", "refs/tags/refs/remotes/origin/main"],
)
def test_no_other_ref_is_used_when_the_base_branch_is_not_in_the_clone(
    tmp_path: Path, rival: str, flag: str | None, environ: dict[str, str]
) -> None:
    repo = tmp_path / "repo"
    config = drop_project(repo)
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    git(repo, "update-ref", rival, "HEAD")
    with pytest.raises(EvalpinError) as info:
        check(config, base_ref=flag, environ=environ)
    assert info.value.exit_code == 2
    assert error_lines(info.value) == [
        "error: base ref `origin/main` not found. Use `actions/checkout` with `fetch-depth: 0`,"
        " or run: git fetch --no-tags --depth=1 origin +refs/heads/main:refs/remotes/origin/main"
    ]


def test_an_ambiguous_base_ref_is_exit_2(tmp_path: Path) -> None:
    config = drop_project(tmp_path / "repo")
    git(tmp_path / "repo", "branch", "base", "refs/remotes/origin/main")
    assert exit_code(check(config, base_ref="base")[0]) == 1
    git(tmp_path / "repo", "tag", "base")
    assert "--base-ref refs/heads/base" in usage_error(config, "base")


def test_all_reads_of_the_base_use_one_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `git fetch` can move the branch while `check` runs."""
    repo = tmp_path / "repo"
    write_project(repo, {"qa": suite()}, correct=18, total=20)
    commit_base(repo)
    config = write_project(repo, {"qa": suite()}, correct=16, total=20, prompt="Tell")
    git(repo, "commit", "-q", "-a", "-m", "drop")
    expected = check(config)
    real = baseref.read_base_score_file

    def read_then_move(config_dir: Path, base: baseref.BaseCommit) -> baseref.BaseScoreFile:
        found = real(config_dir, base)
        git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        return found

    monkeypatch.setattr(baseref, "read_base_score_file", read_then_move)
    assert check(config) == expected
    assert any("changed from the base: 20 modified (" in line for line in expected[1])


@pytest.mark.parametrize("ref", ["HEAD", "origin/main"])
def test_a_base_that_is_head_has_a_notice(tmp_path: Path, ref: str) -> None:
    """A run after a push to main has this state. Only an uncommitted change can fail the gate."""
    repo = tmp_path / "repo"
    config = write_project(repo, {"qa": suite()}, correct=18)
    commit_base(repo)
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    notice = f"  notice   base ref `{ref}` is the same commit as HEAD; only uncommitted changes are compared"
    findings, lines = check(config, base_ref=ref)
    assert exit_code(findings) == 0
    assert lines[4:] == ["", notice, "", "result: exit 0 OK"]
    findings, lines = check(write_project(repo, {"qa": suite()}, correct=16), base_ref=ref)
    assert exit_code(findings) == 1
    assert notice in lines


def test_a_base_that_is_head_with_no_score_file_has_both_lines(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README").write_text("x", encoding="utf-8")
    commit_base(repo)
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _, lines = check(write_project(repo, {"qa": suite()}))
    starts = [line.split()[0] if line else "" for line in lines[-5:]]
    assert starts == ["warning", "notice", "notice", "", "result:"]
    assert lines[-3] == "  notice   recordings changed from the base: 20 added (qa 20)"


# --- exit 2: a base that cannot be read is never a pass ---


def test_ref_that_does_not_resolve_is_exit_2_with_the_fix(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    config = write_project(repo, {"qa": suite()})
    git(repo, "init", "-q")
    assert usage_error(config) == (
        "error: base ref `origin/main` not found. Use `actions/checkout` with `fetch-depth: 0`,"
        " or run: git fetch --no-tags --depth=1 origin +refs/heads/main:refs/remotes/origin/main"
    )


def test_ref_that_does_not_resolve_wins_over_a_missing_recording(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    config = write_project(repo, {"qa": suite()})
    commit_base(repo)
    (repo / ".evalpin" / "recordings" / "qa" / "c-00.json").unlink()
    assert "base ref `v9` not found" in usage_error(config, "v9")


def test_empty_flag_is_exit_2(tmp_path: Path) -> None:
    """``--base-ref "$BASE"`` with no value must not turn the comparison off."""
    config = write_project(tmp_path / "repo", {"qa": suite()})
    assert "is not valid" in usage_error(config, "")


def test_no_git_repository_is_exit_2(tmp_path: Path) -> None:
    config = write_project(tmp_path / "repo", {"qa": suite()})
    assert "not a git repository" in usage_error(config)


def test_git_failure_in_a_repository_gives_the_cause_and_not_the_wrong_fix(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    config = write_project(repo, {"qa": suite()})
    commit_base(repo)
    (repo / ".git" / "config").write_text("[broken", encoding="utf-8")
    error = usage_error(config)
    assert "bad config line" in error
    assert error.endswith("Correct the cause that git gives, then run evalpin again.")
    assert "Run evalpin in a git repository" not in error


def test_folder_of_another_owner_gives_the_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A container job can have this. The test variable of git simulates the other owner."""
    repo = tmp_path / "repo"
    config = write_project(repo, {"qa": suite()})
    commit_base(repo)
    env = {
        **baseref._child_env(),
        "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1",
        "GIT_CONFIG_NOSYSTEM": "1",  # the CI runner has safe.directory = * for the system
    }
    monkeypatch.setattr(baseref, "_child_env", lambda: env)
    error = usage_error(config)
    assert "dubious ownership" in error
    assert "Run evalpin in a git repository" not in error


def test_git_messages_do_not_depend_on_the_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    monkeypatch.setenv("LANGUAGE", "de")
    assert baseref._child_env()["LC_ALL"] == "C"
    config = write_project(tmp_path / "repo", {"qa": suite()})
    assert usage_error(config).endswith("Run evalpin in a git repository.")


def test_no_git_program_is_exit_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = write_project(tmp_path / "repo", {"qa": suite()})
    monkeypatch.setenv("PATH", "")
    assert "git is not installed" in usage_error(config)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            '{"format_version": 2, "new": 0.5}',
            "error: .evalpin/scores.json on origin/main: the score file has format_version 2, and "
            "this evalpin reads format_version 1. Use the evalpin version that the base branch "
            "uses.",
            id="version",
        ),
        pytest.param("<<<<<<< HEAD", "the score file cannot be read", id="conflict-mark"),
        pytest.param("", "the score file cannot be read", id="empty"),
        pytest.param('{"format_version": 1}', "the score file cannot be read", id="no-suites"),
    ],
)
def test_base_file_that_cannot_be_read_is_exit_2(tmp_path: Path, text: str, expected: str) -> None:
    repo = tmp_path / "repo"
    write_project(repo, {"qa": suite()})
    score_file_path(repo).write_text(text, encoding="utf-8")
    commit_base(repo)
    score_file_path(repo).unlink()
    error = usage_error(write_project(repo, {"qa": suite()}))
    assert expected in error
    assert ".evalpin/scores.json on origin/main" in error
    assert "base branch" in error


# --- the real command ---


def evalpin_check(cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "evalpin", "check", "--config", f"{SUB}/evalpin.yaml"],
        cwd=cwd,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_command_on_a_pull_request_checkout(tmp_path: Path) -> None:
    """The full loop of CI: a full clone gives exit 1, and a shallow clone gives exit 2."""
    origin = tmp_path / "origin"
    write_project(origin / SUB, {"qa": suite()}, correct=18)
    commit_base(origin)
    git(origin, "checkout", "-q", "-b", "feature")
    write_project(origin / SUB, {"qa": suite()}, correct=16)
    git(origin, "commit", "-q", "-a", "-m", "change")
    for name, depth in (("full", ()), ("shallow", ("--depth=1",))):
        git(tmp_path, "clone", "-q", *depth, "--branch", "feature", origin.as_uri(), name)

    full = evalpin_check(tmp_path / "full", GITHUB_BASE_REF="main")
    assert (full.returncode, full.stderr) == (1, "")
    assert f"{DROP}\n" in full.stdout

    shallow = evalpin_check(tmp_path / "shallow", GITHUB_BASE_REF="main")
    assert (shallow.returncode, shallow.stdout) == (2, "")
    assert "base ref `origin/main` not found" in shallow.stderr
    assert "git fetch --no-tags --depth=1 origin" in shallow.stderr


def test_command_with_a_pushed_tag_that_has_the_name_of_the_base_branch(tmp_path: Path) -> None:
    """A clone gets all tags. A tag on the head of the pull request must not turn the gate off."""
    origin = tmp_path / "origin"
    write_project(origin / SUB, {"qa": suite()}, correct=18)
    commit_base(origin)
    git(origin, "checkout", "-q", "-b", "feature")
    write_project(origin / SUB, {"qa": suite()}, correct=16)
    git(origin, "commit", "-q", "-a", "-m", "change")
    git(origin, "tag", "origin/main")
    git(tmp_path, "clone", "-q", "--branch", "feature", origin.as_uri(), "clone")
    git(tmp_path / "clone", "show-ref", "--verify", "refs/tags/origin/main")
    result = evalpin_check(tmp_path / "clone", GITHUB_BASE_REF="main")
    assert (result.returncode, result.stderr) == (1, "")
    assert f"{DROP}\n" in result.stdout
