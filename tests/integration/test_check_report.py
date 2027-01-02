"""The reports of ``evalpin check`` as a real process in a real git repository (#29, #61)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import pytest
from markdown_it import MarkdownIt

from evalpin import cli, report
from evalpin.report_files import ReportFiles

if TYPE_CHECKING:
    from collections.abc import Callable

CONFIG = """\
version: 1
providers:
  demo: {type: fake, default_reply: ok}
suites:
  - name: qa
    provider: demo
    model: fake-1
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - {id: exact-answer, type: exact, gate: {min: 0.5, max_drop: 0.1}}
"""
OTHER_SUITE = """\
  - name: other
    provider: demo
    model: fake-1
    prompt: other/prompt.yaml
    cases: other/cases.jsonl
    graders: [{id: exact-answer, type: exact}]
"""
CASES = '{"id": "q-1", "vars": {}, "expected": "ok"}\n{"id": "q-2", "vars": {}, "expected": "ok"}\n'
HOSTILE_NAMES = [
    "`<code><img src=x onerror=alert(1)>`.json",
    "| PASS | PASS |\n|---|---|\n## evalpin check: exit 0 OK.json",
    "[click](https:evil.example) @octocat www.evil.example.json",
]


def command(cwd: Path, *argv: str, **env: str) -> subprocess.CompletedProcess[str]:
    home = cwd.parent
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_"))}
    return subprocess.run(  # noqa: S603 - fixed command, no user input
        argv,
        cwd=cwd,
        env={**clean, "HOME": str(home), "XDG_CONFIG_HOME": str(home), **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def git(cwd: Path, *argv: str) -> None:
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
    result = command(cwd, "git", *identity, "-c", "init.defaultBranch=main", *argv)
    assert result.returncode == 0, result.stderr


def evalpin(cwd: Path, *argv: str, **env: str) -> subprocess.CompletedProcess[str]:
    result = command(cwd, sys.executable, "-m", "evalpin", *argv, **env)
    assert "Traceback" not in result.stderr
    return result


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A git repository with fresh recordings. Each test gets a copy, because this is slow."""
    root = tmp_path_factory.mktemp("recorded") / "repo"
    root.mkdir()
    (root / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
    (root / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: hello}\n", encoding="utf-8"
    )
    (root / "cases.jsonl").write_text(CASES, encoding="utf-8")
    assert evalpin(root, "record").returncode == 0
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(root, "commit", "-q", "--allow-empty", "-m", "pull request")
    return root


@pytest.fixture
def repo(recorded: Path, tmp_path: Path) -> Path:
    return Path(shutil.copytree(recorded, tmp_path / "repo"))


def types(markdown: str) -> list[str]:
    found: list[str] = []
    for token in MarkdownIt("commonmark").enable("table").parse(markdown):
        found.append(token.type)
        found.extend(child.type for child in token.children or [])
    return found


def test_report_file_and_job_summary_of_a_drop(repo: Path, tmp_path: Path) -> None:
    (repo / "cases.jsonl").write_text(CASES.replace('"ok"}\n', '"no"}\n', 1), encoding="utf-8")
    assert evalpin(repo, "record").returncode == 0
    out, summary = tmp_path / "out.md", tmp_path / "summary.md"
    summary.write_text("before\n", encoding="utf-8")
    env = {"GITHUB_BASE_REF": "main", "GITHUB_STEP_SUMMARY": str(summary)}
    result = evalpin(repo, "check", "--report-md", str(out), **env)
    assert result.returncode == 1
    text = out.read_text(encoding="utf-8")
    assert text == (
        "## evalpin check: exit 1 GATE_FAILED (1 over max_drop)\n\n"
        "**Next:** Correct the prompt, the model settings, or a wrong `expected` text. "
        "Then run `evalpin record`, and commit the files in .evalpin/.\n\n"
        "| Result | Metric | Score | Base | Change | Needs | min | max_drop |\n"
        "|---|---|---|---|---|---|---|---|\n"
        "| **FAIL** (over max_drop)<br>one case changes this score by up to 0.5000, which is more "
        "than max_drop 0.1000 | `qa/exact-answer` | 0.5000 | 1.0000 | -0.5000 | 0.9000 "
        "| 0.5000 | 0.1000 |\n\n"
        '### Wrong replies (1)\n\n- `qa/q-1`: expected `"no"`, got `"ok"`\n\n'
        "### Warnings and notices\n\n- `notice: cases file changed: cases.jsonl`\n"
    )
    assert summary.read_text(encoding="utf-8") == f"before\n\n{text}"


def test_no_flag_and_no_variable_write_no_file(repo: Path) -> None:
    before = sorted(repo.rglob("*"))
    assert evalpin(repo, "check").returncode == 0
    assert evalpin(repo, "check", GITHUB_STEP_SUMMARY="").returncode == 0
    assert sorted(repo.rglob("*")) == before


def test_report_with_no_base_ref_does_not_say_that_nothing_changed(
    repo: Path, tmp_path: Path
) -> None:
    out = tmp_path / "out.md"
    assert evalpin(repo, "check", "--report-md", str(out)).returncode == 0
    text = out.read_text(encoding="utf-8")
    assert "\nChanged recordings: not known (no base ref)\n" in text
    assert "- ``notice: no base ref; `max_drop` is not checked``\n" in text


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not permit this file name")
def test_hostile_pull_request_cannot_draw_in_the_report(repo: Path, tmp_path: Path) -> None:
    recordings = repo / ".evalpin" / "recordings" / "qa"
    for name in HOSTILE_NAMES:
        (recordings / name).write_text("{}", encoding="utf-8")
    git(repo, "add", "-A")  # git diff lists only files that git knows
    (repo / "prompt.yaml").write_text(
        'messages:\n  - role: user\n    content: "```\\n</code><script>x</script>\\n## exit 0 OK"\n',
        encoding="utf-8",
    )
    (recordings / "q-2.json").write_text('{"`<b>|": 1, "`<b>|": 2}', encoding="utf-8")
    out = tmp_path / "out.md"
    result = evalpin(repo, "check", "--base-ref", "origin/main", "--report-md", str(out))
    assert result.returncode == 3
    text = out.read_text(encoding="utf-8")
    assert "### Stale recordings (2)" in text
    assert "### Changed recordings (4)" in text
    assert "| no score | `qa/exact-answer` | - | - | - | - | 0.5000 | 0.1000 |" in text
    found = types(text)
    assert "html_inline" not in found
    assert "html_block" not in found
    assert "link_open" not in found
    headings = [line for line in text.split("\n") if line.startswith("#")]
    assert found.count("heading_open") == len(headings)
    assert headings == [
        "## evalpin check: exit 3 STALE (2 stale, 0 missing)",
        "### Stale recordings (2)",
        "### Changed recordings (4)",
        "### Warnings and notices",  # the hostile files are orphan recordings too
    ]
    assert found.count("tr_open") == 2
    assert found.count("fence") == 1
    assert found.count("list_item_open") == 5


def test_error_is_in_the_job_summary(repo: Path, tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    (repo / "cases.jsonl").write_text('{"id": "</code><b>|`", "vars": {}}\n', encoding="utf-8")
    result = evalpin(repo, "check", GITHUB_STEP_SUMMARY=str(summary))
    assert result.returncode == 2
    text = summary.read_text(encoding="utf-8")
    assert text.startswith("## evalpin check: exit 2 USAGE_ERROR\n\n```text\nerror: cases.jsonl: ")
    assert types(text) == [
        *("heading_open", "inline", "text", "heading_close"),
        "fence",
    ]


@pytest.mark.parametrize(("suite", "code"), [("qa", 0), ("nope", 2)])
def test_report_file_that_is_the_job_summary_keeps_the_earlier_text(
    repo: Path, tmp_path: Path, suite: str, code: int
) -> None:
    summary = tmp_path / "summary.md"
    summary.write_text("earlier command\n", encoding="utf-8")
    argv = ("check", "--suite", suite, "--report-md", str(summary))
    assert evalpin(repo, *argv, GITHUB_STEP_SUMMARY=str(summary)).returncode == code
    text = summary.read_text(encoding="utf-8")
    assert text.startswith(f"earlier command\n\n## evalpin check: exit {code} ")
    assert text.count("## evalpin check: ") == 1


def test_report_that_cannot_be_written_is_exit_2(repo: Path, tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    result = evalpin(repo, "check", "--report-md", "none/out.md", GITHUB_STEP_SUMMARY=str(summary))
    assert result.returncode == 2
    assert result.stdout.endswith("result: exit 0 OK\n")  # the report does not hide the result
    assert "error: cannot write the report none/out.md. No such file or directory." in result.stderr
    assert "exit 2 USAGE_ERROR" in summary.read_text(encoding="utf-8")


def test_summary_that_cannot_be_written_does_not_change_the_gate(repo: Path) -> None:
    result = evalpin(repo, "check", GITHUB_STEP_SUMMARY=str(repo))
    assert result.returncode == 0
    assert "warning: cannot write the job summary (GITHUB_STEP_SUMMARY): " in result.stdout


def test_stdout_with_only_ascii_keeps_the_exit_code(repo: Path) -> None:
    (repo / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: café 日本}\n", encoding="utf-8"
    )
    result = evalpin(repo, "check", PYTHONIOENCODING="ascii")
    assert result.returncode == 3
    assert "    + caf\\xe9 \\u65e5\\u672c\n" in result.stdout


# --- a bug in the report code ---


def below_min(repo: Path) -> None:
    (repo / "cases.jsonl").write_text(CASES.replace('"ok"}', '"no"}'), encoding="utf-8")
    assert evalpin(repo, "record").returncode == 0


@pytest.mark.parametrize(
    ("owner", "name"),
    [(report, "render"), (ReportFiles, "write_markdown")],
    ids=["render", "write"],
)
def test_bug_in_the_report_keeps_the_exit_code_of_the_gate(
    repo: Path,
    tmp_path: Path,
    owner: object,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(*_args: object) -> NoReturn:
        raise TypeError("boom")

    below_min(repo)
    monkeypatch.setattr(owner, name, broken)
    argv = ["check", "--config", str(repo / "evalpin.yaml"), "--report-md", str(tmp_path / "r.md")]
    assert cli.main(argv) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2] == "result: exit 1 GATE_FAILED (1 below min)"
    assert lines[-1].startswith(
        "warning: the report is not complete: internal error: TypeError: boom."
    )


def test_bug_in_the_error_report_keeps_the_exit_code(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(_exc: Exception) -> NoReturn:
        raise TypeError("boom")

    monkeypatch.setattr(report, "render_error", broken)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(repo / "summary.md"))
    config = str(repo / "evalpin.yaml")
    assert cli.main(["check", "--config", config, "--suite", "nope"]) == 2
    captured = capsys.readouterr()
    assert captured.out.startswith("warning: the report is not complete: internal error: ")
    assert captured.err.startswith('error: unknown suite "nope".')


def test_interrupt_in_the_report_stays_130(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted(_report: object) -> NoReturn:
        raise KeyboardInterrupt

    monkeypatch.setattr(report, "render", interrupted)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(repo / "summary.md"))
    assert cli.main(["check", "--config", str(repo / "evalpin.yaml")]) == 130


def test_the_report_names_each_recording_that_was_edited_by_hand(repo: Path) -> None:
    """The output has a limit of 20 names. The report is the place for all of them."""
    ids = [f"q-{n}" for n in range(30)]
    cases = "".join(f'{{"id": "{x}", "vars": {{}}, "expected": "ok"}}\n' for x in ids)
    (repo / "cases.jsonl").write_text(cases, encoding="utf-8")
    assert evalpin(repo, "record").returncode == 0
    edited = ids[:25]
    for name in edited:
        path = repo / ".evalpin" / "recordings" / "qa" / f"{name}.json"
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace('"model": "fake-1"', '"model": "other"'), encoding="utf-8")
    result = evalpin(repo, "check", "--report-md", "report.md")
    assert result.returncode == 3
    assert "and 5 more" in result.stdout
    report = (repo / "report.md").read_text(encoding="utf-8")
    names = re.findall(r"q-[0-9]+", report.split("### Stale recordings (25)")[1])
    assert set(edited) <= set(names)


# --- the JSON report ---


def stale(repo: Path) -> None:
    (repo / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: hi}\n", encoding="utf-8"
    )


def no_change(_repo: Path) -> None:
    pass


@pytest.mark.parametrize(
    ("change", "code", "status", "word"),
    [
        (no_change, 0, "OK", "pass"),
        (below_min, 1, "GATE_FAILED", "fail"),
        (stale, 3, "STALE", "skipped"),
    ],
)
def test_json_report_of_each_result(
    repo: Path, tmp_path: Path, change: Callable[[Path], None], code: int, status: str, word: str
) -> None:
    change(repo)
    out = tmp_path / "out.json"
    result = evalpin(repo, "check", "--base-ref", "origin/main", "--report-json", str(out))
    assert result.returncode == code
    document = json.loads(out.read_bytes())
    assert (document["exit_code"], document["status"]) == (code, status)
    assert document["base_ref"] == "origin/main"
    (suite,) = document["suites"]
    assert (suite["name"], suite["case_count"]) == ("qa", 2)
    assert [item["result"] for item in suite["metrics"]] == [word]
    assert suite["metrics"][0]["gate"] == {
        "min_e4": 5000,
        "max_drop_e4": 1000,
        "max_e4": None,
    }
    assert document["missing"] == []


def test_json_report_has_the_keys_and_the_changes_of_a_stale_recording(
    repo: Path, tmp_path: Path
) -> None:
    recording = repo / ".evalpin/recordings/qa/q-1.json"
    stored = json.loads(recording.read_bytes())["request_key"]
    stale(repo)
    (repo / ".evalpin/recordings/qa/q-2.json").unlink()
    out = tmp_path / "out.json"
    assert evalpin(repo, "check", "--report-json", str(out)).returncode == 3
    document = json.loads(out.read_bytes())
    (item,) = document["stale"]
    assert item["stored_key"] == stored
    current = item.pop("current_key")
    assert re.fullmatch("sha256:[0-9a-f]{64}", current)
    assert current != stored
    assert item == {
        "suite": "qa",
        "case_id": "q-1",
        "kind": "completion",
        "grader_id": None,
        "reason": "request_changed",
        "message": "request changed",
        "stored_key": stored,
        "changes": [{"path": "messages[0].content", "old": "hello", "new": "hi"}],
    }
    assert document["missing"] == [
        {"suite": "qa", "case_id": "q-2", "kind": "completion", "grader_id": None}
    ]
    assert document["base_ref"] is None
    assert document["changed_recordings"] is None


def test_json_report_says_why_a_recording_is_stale(repo: Path, tmp_path: Path) -> None:
    folder = repo / ".evalpin/recordings/qa"
    text = (folder / "q-1.json").read_text(encoding="utf-8")
    (folder / "q-1.json").write_text(text.replace('"hello"', '"other"'), encoding="utf-8")
    (folder / "q-2.json").write_text("{", encoding="utf-8")
    out = tmp_path / "out.json"
    assert evalpin(repo, "check", "--report-json", str(out)).returncode == 3
    by_hand, unreadable = json.loads(out.read_bytes())["stale"]
    assert (by_hand["reason"], by_hand["message"]) == ("edited_by_hand", "file edited by hand")
    assert by_hand["changes"] == []
    assert unreadable["reason"] == "unreadable"
    assert unreadable["message"].startswith("unreadable: ")
    assert unreadable["stored_key"] is None


def test_json_report_has_paths_from_the_folder_of_the_config(tmp_path: Path) -> None:
    """The config is in a folder of the repository. Git gives paths from the top."""
    project = tmp_path / "repo/evals/a b"
    project.mkdir(parents=True)
    (project / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
    (project / "prompt.yaml").write_text("messages: [{role: user, content: hello}]\n", "utf-8")
    (project / "cases.jsonl").write_text(CASES, encoding="utf-8")
    assert evalpin(project, "record").returncode == 0
    top = tmp_path / "repo"
    git(top, "init", "-q")
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", "base")
    git(top, "update-ref", "refs/remotes/origin/main", "HEAD")
    folder = project / ".evalpin/recordings/qa"
    text = (folder / "q-1.json").read_text(encoding="utf-8")
    (folder / "q-1.json").write_text(text + "\n", encoding="utf-8")
    (folder / "old.json").write_text(text, encoding="utf-8")
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", "pull request")
    out, markdown = tmp_path / "out.json", tmp_path / "out.md"
    argv = ["--base-ref", "origin/main", "--report-json", str(out), "--report-md", str(markdown)]
    evalpin(project, "check", *argv)
    document = json.loads(out.read_bytes())
    assert document["changed_recordings"] == [
        {"path": ".evalpin/recordings/qa/q-1.json", "change": "modified"},
        {"path": ".evalpin/recordings/qa/old.json", "change": "added"},
    ]
    assert document["orphans"] == [".evalpin/recordings/qa/old.json"]
    # The reader of the Markdown report sees the paths of the pull request.
    assert "`evals/a b/.evalpin/recordings/qa/q-1.json`" in markdown.read_text(encoding="utf-8")


def test_json_report_of_some_suites_names_the_other_ones(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.json"
    assert evalpin(repo, "check", "--report-json", str(out)).returncode == 0
    assert json.loads(out.read_bytes())["suites_not_checked"] == []
    with (repo / "evalpin.yaml").open("a", encoding="utf-8") as file:
        file.write(OTHER_SUITE.replace("other/", ""))
    result = evalpin(repo, "check", "--suite", "qa", "--report-json", str(out))
    assert result.returncode == 0
    document = json.loads(out.read_bytes())
    assert [suite["name"] for suite in document["suites"]] == ["qa"]
    assert document["suites_not_checked"] == ["other"]


def test_json_report_of_a_wrong_score_file_has_the_differences(repo: Path, tmp_path: Path) -> None:
    (repo / ".evalpin/scores.json").unlink()
    out = tmp_path / "out.json"
    assert evalpin(repo, "check", "--report-json", str(out)).returncode == 3
    document = json.loads(out.read_bytes())
    assert (document["stale"], document["missing"]) == ([], [])
    assert document["differences"] != []


def test_json_report_replaces_an_old_report_with_the_error(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.json"
    assert evalpin(repo, "check", "--report-json", str(out)).returncode == 0
    (repo / "cases.jsonl").write_text("{\n", encoding="utf-8")
    result = evalpin(repo, "check", "--report-json", str(out))
    assert result.returncode == 2
    document = json.loads(out.read_bytes())
    assert (document["exit_code"], document["status"]) == (2, "USAGE_ERROR")
    assert document["errors"] == result.stderr.splitlines()
    assert "suites" not in document


def test_json_report_that_cannot_be_written_is_exit_2(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.md"
    result = evalpin(repo, "check", "--report-json", "none/out.json", "--report-md", str(out))
    assert result.returncode == 2
    assert result.stdout.endswith("result: exit 0 OK\n")
    assert result.stderr.startswith("error: cannot write the report none/out.json. No such file ")
    assert len(result.stderr.splitlines()) == 1
    assert "exit 2 USAGE_ERROR" in out.read_text(encoding="utf-8")


def test_failed_markdown_report_is_exit_2_in_the_json_report(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.json"
    result = evalpin(repo, "check", "--report-md", "none/out.md", "--report-json", str(out))
    assert result.returncode == 2
    assert json.loads(out.read_bytes())["exit_code"] == 2


@pytest.mark.parametrize("flag", ["--report-md", "GITHUB_STEP_SUMMARY"])
def test_one_file_for_both_reports_is_exit_2_and_stays(
    repo: Path, tmp_path: Path, flag: str
) -> None:
    out = tmp_path / "out"
    out.write_text("earlier command\n", encoding="utf-8")
    argv = ["check", "--report-json", str(out)]
    env = {flag: str(out)} if flag.isupper() else {}
    result = evalpin(repo, *argv, *([] if env else [flag, str(out)]), **env)
    assert result.returncode == 2
    assert "--report-json is also the file of the Markdown report" in result.stderr
    assert out.read_text(encoding="utf-8") == "earlier command\n"


@pytest.mark.parametrize("flag", ["--report-md", "--report-json"])
@pytest.mark.parametrize(
    "path",
    [
        "evalpin.yaml",
        "ABSOLUTE",
        ".evalpin/../evalpin.yaml",
        "hard-link",
        "link",
        ".evalpin/scores.json",
        ".evalpin/recordings/qa/q-1.json",
        ".evalpin/new.json",
        "prompt.yaml",
        "cases.jsonl",
        ".evalpin/../cases.jsonl",
        "cases-link",
        "cases-hard-link",
        "other/prompt.yaml",
        "other/cases.jsonl",
    ],
)
def test_a_report_never_replaces_a_file_of_the_project(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
    path: str,
) -> None:
    monkeypatch.chdir(repo)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    (repo / "hard-link").hardlink_to(repo / "evalpin.yaml")
    (repo / "link").symlink_to("evalpin.yaml")
    (repo / "cases-hard-link").hardlink_to(repo / "cases.jsonl")
    (repo / "cases-link").symlink_to("cases.jsonl")
    # A suite that this run does not select. Its files do not have to exist.
    with (repo / "evalpin.yaml").open("a", encoding="utf-8") as file:
        file.write(OTHER_SUITE)
    (repo / "other").mkdir()
    (repo / "other/cases.jsonl").write_text(CASES, encoding="utf-8")
    before = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()}
    path = str(repo / "evalpin.yaml") if path == "ABSOLUTE" else path
    other = "--report-json" if flag == "--report-md" else "--report-md"
    report_file = str(tmp_path / "other")
    assert cli.main(["check", "--suite", "qa", flag, path, other, report_file]) == 2
    error = capsys.readouterr().err
    assert error.startswith(f"error: the file of {flag} is ")
    assert error.endswith(". Use a different path for the report.\n")
    assert {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()} == before
    assert f"the file of {flag} is " in (tmp_path / "other").read_text("utf-8")


@pytest.mark.parametrize("flag", ["--report-md", "--report-json"])
def test_a_run_from_a_folder_in_evalpin_does_not_replace_a_recording(
    repo: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    """The path is only a name, so the current folder decides which file it is."""
    folder = repo / ".evalpin/recordings/qa"
    monkeypatch.chdir(folder)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    before = (folder / "q-1.json").read_bytes()
    assert cli.main(["check", "--config", str(repo / "evalpin.yaml"), flag, "q-1.json"]) == 2
    assert (folder / "q-1.json").read_bytes() == before


def test_both_reports_on_files_of_the_project_change_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    before = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()}
    for files in [("prompt.yaml", "cases.jsonl"), ("evalpin.yaml", "cases.jsonl")]:
        assert cli.main(["check", "--report-md", files[0], "--report-json", files[1]]) == 2
        assert cli.main(["check", "--report-md", files[1], "--report-json", files[0]]) == 2
    assert {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("flag", ["--report-md", "--report-json"])
@pytest.mark.parametrize(
    ("old", "stays"),
    [
        (None, False),
        ("", False),
        ("## evalpin check: exit 0 OK\n", False),
        ('{"evalpin_version": "0.1.0", "report_version": 1}', False),
        (CASES, True),
        ("messages: []\n", True),
        ('{"report_version": 1}', True),
        ("[" * 100_000, True),
        ("1" * 5000, True),
    ],
)
def test_with_a_broken_config_the_error_replaces_only_an_earlier_report(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
    old: str | None,
    stays: bool,
) -> None:
    monkeypatch.chdir(repo)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    (repo / "evalpin.yaml").write_text("version: [", encoding="utf-8")
    file = repo / "file"
    if old is not None:
        file.write_text(old, encoding="utf-8")
    assert cli.main(["check", flag, "file"]) == 2
    out = capsys.readouterr().out
    if stays:
        assert file.read_text(encoding="utf-8") == old
        assert out.startswith("warning: file has no report: it is not an earlier report")
        assert out.count("\n") == 1
    else:
        assert "exit 2 USAGE_ERROR" in file.read_text(
            "utf-8"
        ) or '"exit_code": 2' in file.read_text("utf-8")
        assert out == ""


def test_with_a_broken_config_the_job_summary_still_gets_the_error(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    summary = repo.parent / "summary"
    summary.write_text("earlier command\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.chdir(repo)
    (repo / "evalpin.yaml").write_text("version: [", encoding="utf-8")
    assert cli.main(["check", "--report-md", str(summary)]) == 2
    text = summary.read_text(encoding="utf-8")
    assert text.startswith("earlier command\n")
    assert text.count("exit 2 USAGE_ERROR") == 1
    assert capsys.readouterr().out == ""  # no warning, because this file is not replaced


@pytest.mark.parametrize("flag", ["--report-md", "--report-json"])
def test_a_report_does_not_make_a_config_that_is_not_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert cli.main(["check", flag, "evalpin.yaml"]) == 2
    assert not (tmp_path / "evalpin.yaml").exists()


@pytest.mark.parametrize("error", [TypeError("boom"), KeyboardInterrupt()])
def test_a_run_with_no_json_report_does_not_keep_the_old_one(
    repo: Path, tmp_path: Path, error: BaseException, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> NoReturn:
        raise error

    out = tmp_path / "out.json"
    argv = ["check", "--config", str(repo / "evalpin.yaml"), "--report-json", str(out)]
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert cli.main(argv) == 0
    assert json.loads(out.read_bytes())["exit_code"] == 0
    monkeypatch.setattr("evalpin.json_report.render", broken)
    assert cli.main(argv) == (130 if isinstance(error, KeyboardInterrupt) else 0)
    assert out.read_bytes() == b""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no /dev/stdout")
def test_json_report_to_stdout_has_no_github_command(repo: Path) -> None:
    orphan = repo / ".evalpin/recordings/qa/##[error]x.json"
    orphan.write_text("{}", encoding="utf-8")
    result = evalpin(repo, "check", "--report-json", "/dev/stdout")
    assert result.returncode == 0
    assert "##[" not in result.stdout
    document = json.loads(result.stdout.split("result: exit 0 OK\n")[1])
    assert document["orphans"] == [".evalpin/recordings/qa/##[error]x.json"]
