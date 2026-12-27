"""The key and the output do not depend on the locale or on environment variables (#83)."""

from __future__ import annotations

import json
import os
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
    rules: [{match: Größe, reply: "Größe: 10 €"}]
    default_reply: 你好 🙂
suites:
  - name: qa
    provider: demo
    model: modèle-1
    params: {temperature: 0.1, stop: ["é", "z"], metadata: {ü: 1, a: 2.50}}
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - {id: same, type: exact, gate: {min: 0.5}}
      - {id: has, type: contains}
"""
PROMPT = """\
messages:
  - {role: user, content: "{{ q | upper }} {{ q }} {{ n }} {{ d | dictsort }} {{ d }}"}
"""
CASES = [
    {
        "id": "q-1",
        "vars": {"q": "Größe", "n": 1.5, "d": {"ß": 1, "I": 2}},
        "expected": "Größe: 10 €",
    },
    {"id": "q-2", "vars": {"q": "İı\u2028", "n": 1e22, "d": {}}, "expected": "straße"},
]

UTF_8 = {"LC_ALL": "C.UTF-8", "PYTHONHASHSEED": "1"}
# A name of a locale that is not installed changes nothing, so the test needs no installed locale.
SAME_OUTPUT = {
    "C": {"LC_ALL": "C", "PYTHONHASHSEED": "2"},
    "no-locale": {"PYTHONHASHSEED": "3"},
    "turkish": {"LC_ALL": "tr_TR.UTF-8", "LANGUAGE": "tr"},
    "time-zone": {**UTF_8, "TZ": "Asia/Kolkata"},
    "other": {
        **UTF_8,
        "COLUMNS": "20",
        "LINES": "5",
        "EVALPIN_MODEL": "x",
        "USER": "x",
        "PAGER": "x",
    },
}
# Python then uses ASCII for the terminal (on Windows, the code page) and for a file with no encoding.
ASCII = {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
GIT_CONFIG = """\
[core]
    autocrlf = true
    quotePath = false
[diff]
    noprefix = true
    external = false
    renames = copies
[color]
    ui = always
"""


def commit(root: Path, *branch: str) -> None:
    """Commit all files to a new branch. This does not read the git config of the user."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    for role in ("AUTHOR", "COMMITTER"):
        env |= {
            f"GIT_{role}_NAME": "Test",
            f"GIT_{role}_EMAIL": "test@example.invalid",
            f"GIT_{role}_DATE": "2026-01-01T00:00:00Z",
        }
    for args in (branch, ("add", "."), ("commit", "-q", "-m", "text")):
        subprocess.run(["git", *args], cwd=root, env=env, check=True, timeout=60)  # noqa: S603, S607


def run(root: Path, environment: dict[str, str]) -> tuple[dict[str, bytes], list[bytes]]:
    """Run ``record`` and ``check``, change files, and run ``check`` again. Return the files and the output."""
    root.mkdir()
    (root / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
    (root / "prompt.yaml").write_text(PROMPT, encoding="utf-8")
    lines = [json.dumps(case, ensure_ascii=False) + "\n" for case in CASES]
    (root / "cases.jsonl").write_text("".join(lines), encoding="utf-8")
    dropped = ("LC_", "LANG", "PYTHONUTF8", "PYTHONIOENCODING", "GITHUB_", "GIT_", "TZ")
    env = {k: v for k, v in os.environ.items() if not k.startswith(dropped)} | environment
    output: list[bytes] = []

    def evalpin(*args: str) -> int:
        result = subprocess.run(  # noqa: S603 - fixed command, no user input
            [sys.executable, "-m", "evalpin", *args],
            cwd=root,
            env=env,
            capture_output=True,
            check=False,
            timeout=60,
        )
        output.extend((result.stdout, result.stderr))
        return result.returncode

    assert evalpin("record") == 0, output
    commit(root, "init", "-q", "-b", "main")
    check = ("check", "--base-ref", "main")
    assert evalpin(*check, "--report-md", "good.md", "--report-json", "good.json") == 0, output
    changed = PROMPT.replace("upper", "lower")
    (root / "prompt.yaml").write_text(changed, encoding="utf-8")
    recordings = root / ".evalpin/recordings/qa"
    (recordings / "q-2.json").rename(recordings / "q-3.json")
    commit(root, "checkout", "-q", "-b", "change")
    assert evalpin(*check, "--report-md", "stale.md", "--report-json", "stale.json") == 3, output
    files = {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }
    return files, output


@pytest.fixture(scope="module")
def expected(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict[str, bytes], list[bytes]]:
    files, output = run(tmp_path_factory.mktemp("utf-8") / "project", UTF_8)
    assert ".evalpin/recordings/qa/q-1.json" in files
    assert ".evalpin/scores.json" in files
    assert len(files) == 10
    assert b"q-3.json" in files["stale.md"]  # git found the recording that the branch added
    return files, output


@pytest.mark.parametrize("name", SAME_OUTPUT)
def test_the_files_and_the_output_are_the_same(
    tmp_path: Path, expected: tuple[dict[str, bytes], list[bytes]], name: str
) -> None:
    assert run(tmp_path / "project", SAME_OUTPUT[name]) == expected


def test_the_git_config_of_the_user_changes_nothing(
    tmp_path: Path, expected: tuple[dict[str, bytes], list[bytes]]
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(GIT_CONFIG, encoding="utf-8")
    assert run(tmp_path / "project", {**UTF_8, "HOME": str(home)}) == expected


def test_the_files_are_the_same_if_python_does_not_use_utf_8(
    tmp_path: Path, expected: tuple[dict[str, bytes], list[bytes]]
) -> None:
    """The output can have other characters then, because the terminal cannot show each one."""
    files, _ = run(tmp_path / "project", ASCII)
    assert files == expected[0]
