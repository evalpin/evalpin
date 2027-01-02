"""``evalpin record`` and ``evalpin check`` as real processes with the fake provider."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from evalpin import cli, paths

CONFIG = """\
version: 1
providers:
  demo:
    type: fake
    rules:
      - {match: "2+2", reply: "4"}
      - {match: "3+3", reply: "6"}
    default_reply: unknown
suites:
  - name: qa
    provider: demo
    model: fake-1
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - {id: exact-answer, type: exact, gate: {min: 0.9}}
"""


def write_cases(root: Path, *cases: tuple[str, str, str]) -> None:
    lines = [json.dumps({"id": i, "vars": {"q": q}, "expected": e}) + "\n" for i, q, e in cases]
    (root / "cases.jsonl").write_text("".join(lines), encoding="utf-8")


TWO_PLUS_TWO = ("q-001", "2+2", "4")
THREE_PLUS_THREE = ("q-002", "3+3", "6")
WRONG_ANSWER = ("q-003", "7+7", "14")


def write_project(root: Path) -> Path:
    root.mkdir()
    (root / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
    (root / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: 'Answer briefly. {{ q }}?'}\n", encoding="utf-8"
    )
    write_cases(root, TWO_PLUS_TWO, THREE_PLUS_THREE)
    return root


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return write_project(tmp_path / "project")


@pytest.fixture(scope="module")
def recorded_once(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = write_project(tmp_path_factory.mktemp("recorded") / "project")
    assert evalpin(root, "record").returncode == 0
    return root


@pytest.fixture
def recorded(recorded_once: Path, tmp_path: Path) -> Path:
    """A project with fresh recordings. It is a copy, because ``record`` is slow."""
    return Path(shutil.copytree(recorded_once, tmp_path / "project"))


def evalpin(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-m", "evalpin", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert "Traceback" not in result.stderr
    return result


def tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_record_then_check_passes_and_writes_nothing_more(project: Path) -> None:
    first = evalpin(project, "check")
    assert first.returncode == 3
    assert "\n  new      all 2 cases of qa\n           There is no recording.\n" in first.stdout

    result_of_record = evalpin(project, "record")
    assert result_of_record.returncode == 0
    assert "(2 of 2 recordings written, 2 calls, $0.00)\n" in result_of_record.stdout
    files = tree(project)
    assert {name for name in files if name.startswith(".evalpin/")} == {
        ".evalpin/recordings/qa/q-001.json",
        ".evalpin/recordings/qa/q-002.json",
        ".evalpin/scores.json",
    }

    passed = evalpin(project, "check")
    assert passed.returncode == 0
    assert passed.stderr == ""
    assert "  ✓ qa/exact-answer  1.0000  ━━━━━━━━━━━━━━━━━━┃━  needs 0.9000\n" in passed.stdout
    assert evalpin(project, "record").returncode == 0
    assert tree(project) == files


def test_failed_gate_exits_1(project: Path) -> None:
    write_cases(project, TWO_PLUS_TWO, THREE_PLUS_THREE, WRONG_ANSWER)
    assert evalpin(project, "record").returncode == 0
    result = evalpin(project, "check")
    assert result.returncode == 1
    assert "  ✕ qa/exact-answer  0.6667  ━━━━━━━━━━━━━─────┃─  needs 0.9000\n" in result.stdout


def test_contains_grader_next_to_an_exact_grader(project: Path) -> None:
    config = CONFIG.replace('reply: "4"', 'reply: "The answer is 4."').replace(
        "gate: {min: 0.9}}\n",
        "gate: {min: 0.5}}\n      - {id: has-answer, type: contains, gate: {min: 1}}\n",
    )
    (project / "evalpin.yaml").write_text(config, encoding="utf-8")
    result_of_record = evalpin(project, "record")
    assert result_of_record.returncode == 0
    scores = "  scores   qa/exact-answer  0.5000\n           qa/has-answer    1.0000\n"
    assert scores in result_of_record.stdout
    result = evalpin(project, "check")
    assert result.returncode == 0
    assert "  ✓ qa/has-answer    1.0000  ━━━━━━━━━━━━━━━━━━━┃  needs 1.0000\n" in result.stdout

    # A new option changes the fingerprint, so the score file is stale. No new call is necessary.
    (project / "evalpin.yaml").write_text(
        config.replace("type: contains,", "type: contains, options: {casefold: true},"),
        encoding="utf-8",
    )
    assert evalpin(project, "check").returncode == 3
    assert ", 0 calls, $0.00)\n" in evalpin(project, "record").stdout
    assert evalpin(project, "check").returncode == 0


def test_usage_error_exits_2(project: Path) -> None:
    result = evalpin(project, "check", "--suite", "nope")
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith('error: unknown suite "nope".')


def test_changed_prompt_exits_3(recorded: Path) -> None:
    (recorded / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: '{{ q }}'}\n", encoding="utf-8"
    )
    result = evalpin(recorded, "check")
    assert result.returncode == 3
    assert "\n  stale    qa/q-001\n" in result.stdout


def test_call_cap_exits_4(project: Path) -> None:
    result = evalpin(project, "record", "--max-calls", "1")
    assert result.returncode == 4
    assert result.stderr.startswith("error: the call cap is reached.")


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symbolic links on this platform")
@pytest.mark.parametrize("command", ["check", "record"])
@pytest.mark.parametrize(
    "part",
    [
        ".evalpin",
        ".evalpin/recordings",
        ".evalpin/recordings/qa",
        ".evalpin/recordings/qa/q-001.json",
        ".evalpin/scores.json",
    ],
)
def test_symbolic_link_exits_2_and_the_target_stays(
    part: str, command: str, recorded: Path, tmp_path: Path
) -> None:
    # A fork can plant a link. The target is valid, so only the link can cause the error.
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.move(recorded / part, outside / "target")
    (recorded / part).symlink_to(outside / "target")
    before = tree(outside)
    result = evalpin(recorded, command)
    assert result.returncode == 2
    assert f"{part}: is a symbolic link. " in result.stderr
    assert tree(outside) == before


def test_template_include_exits_2(project: Path) -> None:
    (project / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: '{% include \"evalpin.yaml\" %}'}\n",
        encoding="utf-8",
    )
    result = evalpin(project, "check")
    assert result.returncode == 2
    assert "prompt.yaml: messages[0].content: " in result.stderr


# --- Windows, on a file system that gives the number 0 for each file ---


def test_recordings_work_with_no_file_numbers(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A recording that evalpin refuses to read costs a new call in each run."""
    real = os.fstat
    monkeypatch.setattr(os, "fstat", lambda fd: os.stat_result([real(fd)[0], 0, *real(fd)[2:10]]))
    monkeypatch.setattr(paths, "_NO_FOLLOW", 0)
    monkeypatch.chdir(project)
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    for command, first_line in (
        ("record", "evalpin record  2 calls"),
        ("record", "✓ DONE  Each recording is fresh."),
        ("check", "✓ PASS  "),
    ):
        code = cli.main([command])
        out, err = capsys.readouterr()
        assert (code, err) == (0, ""), command
        assert out.startswith(first_line)
    recording = project / ".evalpin/recordings/qa/q-001.json"
    recording.rename(project / "moved.json")
    recording.symlink_to(project / "moved.json")
    assert cli.main(["check"]) == 2
    assert "q-001.json: is a symbolic link" in capsys.readouterr().err
