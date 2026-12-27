"""The files and the commands of ``docs/recipes.md`` run, and their output is correct (#75)."""

from __future__ import annotations

import ast
import json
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


def commit(folder: Path) -> None:
    start(folder, "git add .", 0)
    start(folder, "git -c user.name=t -c user.email=t@example.invalid commit -q -m text", 0)


def test_each_block_has_a_marker() -> None:
    assert TEXT.count("\n```") == 2 * len(BLOCKS)


def add_the_suite(folder: Path) -> None:
    """Make a branch from the example project, and add the suite of the page."""
    start(folder, "evalpin init", 0)
    start(folder, "git init -q -b main", 0)
    commit(folder)
    start(folder, "git switch -q -c new-suite", 0)
    write(folder, "cases/unknown.jsonl")
    with (folder / "evalpin.yaml").open("a", encoding="utf-8", newline="\n") as file:
        file.write(BLOCKS["lines: suite"])


def test_add_a_suite(folder: Path) -> None:
    add_the_suite(folder)
    assert BLOCKS["output: suite"] in run(folder, "suite")


def test_the_statements_about_a_new_suite(folder: Path) -> None:
    """Each point of the list below the output of the recipe."""
    add_the_suite(folder)
    assert "(2 of 2 recordings written, 2 calls, " in start(folder, "evalpin record", 0)

    commit(folder)
    assert "warning:" not in start(folder, "evalpin check --base-ref main", 0)
    config = folder / "evalpin.yaml"
    before = config.read_text(encoding="utf-8")
    config.write_text(before + "          max_drop: 0.1\n", encoding="utf-8", newline="\n")
    start(folder, "evalpin record", 0)
    warning = "warning: unknown/says-so: no base score; `max_drop` is not checked"
    assert warning in start(folder, "evalpin check --base-ref main", 0)

    prompt = folder / "prompts" / "qa.yaml"
    text = prompt.read_text(encoding="utf-8")
    prompt.write_text(text.replace("Answer briefly", "Answer"), encoding="utf-8", newline="\n")
    assert "result: exit 3 STALE (6 stale, 0 missing)" in start(folder, "evalpin check", 3)
    prompt.write_text(text, encoding="utf-8", newline="\n")

    config.write_text(before.replace(BLOCKS["lines: suite"], ""), encoding="utf-8", newline="\n")
    start(folder, "evalpin record --prune", 0)
    assert not list((folder / ".evalpin" / "recordings").glob("unknown/*"))
    start(folder, "evalpin check", 0)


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
    commit(folder)
    documents = folder / "documents.txt"
    first, second = documents.read_text(encoding="utf-8").splitlines(keepends=True)
    assert first != BLOCKS["lines: document"]
    documents.write_text(BLOCKS["lines: document"] + second, encoding="utf-8", newline="\n")
    run(folder, "forgotten")
    assert BLOCKS["output: changed"] in run(folder, "changed")


def test_move_a_test_from_vcrpy(folder: Path) -> None:
    """The old test and the case ask the same question, and the case passes with each grader."""
    case, old = json.loads(BLOCKS["lines: case"]), BLOCKS["old: test"]
    ast.parse(old)
    assert f'assert "{case["expected"]}" in ask("{case["vars"]["question"]}")' in old
    start(folder, "evalpin init", 0)
    with (folder / "cases" / "qa.jsonl").open("a", encoding="utf-8", newline="\n") as file:
        file.write(BLOCKS["lines: case"])
    config = folder / "evalpin.yaml"
    text = config.read_text(encoding="utf-8")
    graders = "    graders:\n"
    more = (
        "      - {id: has-it, type: contains}\n"
        "      - {id: finds-it, type: regex, options: {pattern: '^Paris$'}}\n"
    )
    assert text.count(graders) == 1
    config.write_text(text.replace(graders, graders + more), encoding="utf-8", newline="\n")
    prompt = folder / "prompts" / "qa.yaml"
    assert "{{ question }}" in prompt.read_text(encoding="utf-8")

    output = run(folder, "move")
    assert "(1 of 1 recording written, 1 call, " in output
    # 4 of the 5 replies are right. The pattern finds the 2 replies "Paris".
    for grader, score in (("exact-answer", "0.8000"), ("has-it", "0.8000"), ("finds-it", "0.4000")):
        assert re.search(rf"qa/{grader} +{score} ", output)

    # evalpin finds a changed prompt from the files.
    changed = prompt.read_text(encoding="utf-8").replace("Answer briefly", "Answer")
    prompt.write_text(changed, encoding="utf-8", newline="\n")
    assert "STALE (5 stale, 0 missing)" in start(folder, "evalpin check", 3)
