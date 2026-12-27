"""The Markdown report of ``evalpin check`` as a real process in a real git repository (#29)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

import pytest
from markdown_it import MarkdownIt

from evalpin import cli, report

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
        "| **FAIL** (over max_drop) | `qa/exact-answer` | 0.5000 | 1.0000 | -0.5000 | 0.9000 "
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
    assert "- ``notice: no base ref; only `min` is checked``\n" in text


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


@pytest.mark.parametrize("name", ["render", "deliver"])
def test_bug_in_the_report_keeps_the_exit_code_of_the_gate(
    repo: Path,
    tmp_path: Path,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(*_args: object) -> NoReturn:
        raise TypeError("boom")

    below_min(repo)
    monkeypatch.setattr(report, name, broken)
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
