"""``evalpin record`` and ``evalpin check`` as real processes with the fake provider."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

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


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
    (root / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: 'Answer briefly. {{ q }}?'}\n", encoding="utf-8"
    )
    write_cases(root, TWO_PLUS_TWO, THREE_PLUS_THREE)
    return root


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
    assert "MISSING qa/q-001\nMISSING qa/q-002\n" in first.stdout

    recorded = evalpin(project, "record")
    assert recorded.returncode == 0
    assert "calls: 2, cost: $0.00" in recorded.stdout
    files = tree(project)
    assert {name for name in files if name.startswith(".evalpin/")} == {
        ".evalpin/recordings/qa/q-001.json",
        ".evalpin/recordings/qa/q-002.json",
        ".evalpin/scores.json",
    }

    passed = evalpin(project, "check")
    assert passed.returncode == 0
    assert passed.stderr == ""
    assert "  exact-answer 1.0000 >= min 0.9000 PASS\n" in passed.stdout
    assert evalpin(project, "record").returncode == 0
    assert tree(project) == files


def test_failed_gate_exits_1(project: Path) -> None:
    write_cases(project, TWO_PLUS_TWO, THREE_PLUS_THREE, WRONG_ANSWER)
    assert evalpin(project, "record").returncode == 0
    result = evalpin(project, "check")
    assert result.returncode == 1
    assert "  exact-answer 0.6667 < min 0.9000 FAIL\n" in result.stdout


def test_usage_error_exits_2(project: Path) -> None:
    result = evalpin(project, "check", "--suite", "nope")
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith('error: unknown suite "nope".')


def test_changed_prompt_exits_3(project: Path) -> None:
    assert evalpin(project, "record").returncode == 0
    (project / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: '{{ q }}'}\n", encoding="utf-8"
    )
    result = evalpin(project, "check")
    assert result.returncode == 3
    assert "STALE qa/q-001: " in result.stdout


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
    part: str, command: str, project: Path, tmp_path: Path
) -> None:
    # A fork can plant a link. The target is valid, so only the link can cause the error.
    assert evalpin(project, "record").returncode == 0
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.move(project / part, outside / "target")
    (project / part).symlink_to(outside / "target")
    before = tree(outside)
    result = evalpin(project, command)
    assert result.returncode == 2
    assert f"{part}: is a symbolic link. " in result.stderr
    assert tree(outside) == before


@pytest.mark.parametrize("command", ["check", "record"])
def test_recording_of_another_version_exits_2_and_stays(project: Path, command: str) -> None:
    # q-001 has no recording, so a run that does not stop first would call the provider for it.
    folder = project / ".evalpin" / "recordings" / "qa"
    folder.mkdir(parents=True)
    (folder / "q-002.json").write_text('{"format_version": 2, "new": 0.5}\n', encoding="utf-8")
    before = tree(project)
    result = evalpin(project, command)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "q-002.json: the recording has format_version 2, " in result.stderr
    assert tree(project) == before


@pytest.mark.parametrize("command", ["check", "record"])
def test_key_in_place_of_the_variable_name_exits_2_and_is_not_shown(
    project: Path, command: str
) -> None:
    provider = (
        "providers:\n  live:\n    type: openai-compatible\n"
        "    base_url: https://api.example.com/v1\n    api_key_env: sk-canary-0123\n"
    )
    (project / "evalpin.yaml").write_text(
        CONFIG.replace("providers:\n", provider), encoding="utf-8"
    )
    result = evalpin(project, command)
    assert result.returncode == 2
    assert "providers.live.api_key_env: must be the name of an environment variable" in (
        result.stderr
    )
    assert "canary" not in result.stdout + result.stderr


def test_template_include_exits_2(project: Path) -> None:
    (project / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: '{% include \"evalpin.yaml\" %}'}\n",
        encoding="utf-8",
    )
    result = evalpin(project, "check")
    assert result.returncode == 2
    assert "prompt.yaml: messages[0].content: " in result.stderr
