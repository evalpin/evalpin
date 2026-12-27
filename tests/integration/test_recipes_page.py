"""The files and the commands of ``docs/recipes.md`` run, and their output is correct (#75)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest

ROOT: Final = Path(__file__).resolve().parents[2]
TEXT: Final = (ROOT / "docs" / "recipes.md").read_text(encoding="utf-8")
BLOCKS: Final[dict[str, str]] = dict(
    re.findall(r"<!-- ([a-z]+: \S+) -->\n```[a-z]+\n(.*?)```\n", TEXT, re.S)
)
# The page has the names of the commands. The test starts them with the Python that runs it.
PYTHON: Final = {
    "evalpin": [sys.executable, "-m", "evalpin"],
    "pytest": [sys.executable, "-m", "pytest", "-p", "no:cacheprovider"],
    "python": [sys.executable],
    "git": ["git"],
}


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # The folder of a user has no settings of this repository or of its CI job.
    for name in [name for name in os.environ if name.startswith(("GITHUB_", "PYTEST_", "COV_"))]:
        monkeypatch.delenv(name)
    return tmp_path


def write(folder: Path, *names: str) -> None:
    for name in names:
        (folder / name).write_text(BLOCKS[f"file: {name}"], encoding="utf-8", newline="\n")


def start(folder: Path, line: str, code: int) -> str:
    """Run one command, compare its exit code, and return its output."""
    program, *arguments = line.split()
    result = subprocess.run(  # noqa: S603
        [*PYTHON[program], *arguments],
        cwd=folder,
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    assert result.returncode == code, result.stdout + result.stderr
    return result.stdout


def run(folder: Path, name: str) -> str:
    """Run the commands of a block, compare each exit code, and return the output."""
    block = BLOCKS[f"commands: {name}"]
    commands = re.findall(r"^(\S.*?) +# exit (\d)$", block, re.M)
    assert len(commands) == block.count("\n")
    return "".join(start(folder, line, int(code)) for line, code in commands)


def test_each_block_has_a_marker() -> None:
    assert TEXT.count("\n```") == 2 * len(BLOCKS)


def test_add_a_suite(folder: Path) -> None:
    start(folder, "evalpin init", 0)
    write(folder, "cases/unknown.jsonl")
    with (folder / "evalpin.yaml").open("a", encoding="utf-8", newline="\n") as file:
        file.write(BLOCKS["lines: suite"])
    assert BLOCKS["output: suite"] in run(folder, "suite")


def test_next_to_pytest(folder: Path) -> None:
    start(folder, "evalpin init", 0)
    write(folder, "test_replies.py")
    assert "5 passed" in run(folder, "pytest")
    # The page says that the first test finds a folder with no recordings.
    for path in (folder / ".evalpin" / "recordings" / "qa").iterdir():
        path.unlink()
    assert "1 failed, 1 skipped" in start(folder, "pytest test_replies.py", 1)


def test_text_from_a_search(folder: Path) -> None:
    write(folder, "documents.txt", "make_cases.py", "prompt.yaml", "evalpin.yaml")
    run(folder, "search")
    start(folder, "git init -q", 0)
    start(folder, "git add .", 0)
    documents = folder / "documents.txt"
    first, second = documents.read_text(encoding="utf-8").splitlines(keepends=True)
    assert first != BLOCKS["lines: document"]
    documents.write_text(BLOCKS["lines: document"] + second, encoding="utf-8", newline="\n")
    run(folder, "forgotten")  # the index has the old cases, as a commit in CI
    assert BLOCKS["output: changed"] in run(folder, "changed")
