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


def add_the_moved_case(folder: Path, line: str, graders: str = "") -> None:
    """Put the case in the suite of the first recipe, which has ``min: 1.0``."""
    suite, start_of_list = BLOCKS["lines: suite"], "    graders:\n"
    assert suite.count("min: 1.0") == suite.count(start_of_list) == 1
    (folder / "cases" / "unknown.jsonl").write_text(line, encoding="utf-8", newline="\n")
    with (folder / "evalpin.yaml").open("a", encoding="utf-8", newline="\n") as file:
        file.write(suite.replace(start_of_list, start_of_list + graders))


def test_move_a_test_from_vcrpy(folder: Path) -> None:
    """The old test and the case ask the same question, and the case passes with each grader."""
    case, old = json.loads(BLOCKS["lines: case"]), BLOCKS["old: test"]
    ast.parse(old)
    assert f'assert "{case["expected"]}" in ask("{case["vars"]["question"]}")' in old
    start(folder, "evalpin init", 0)
    more = (
        "      - {id: is-it, type: exact}\n"
        "      - {id: finds-it, type: regex, options: {pattern: '^Paris$'}}\n"
    )
    add_the_moved_case(folder, BLOCKS["lines: case"], more)
    output = run(folder, "move")
    assert "(1 of 1 recording written, 1 call, " in output
    assert re.search(r"PASS +unknown/says-so +1\.0000 ", output)
    for grader in ("is-it", "finds-it"):
        assert re.search(rf"unknown/{grader} +1\.0000 ", output)

    # evalpin finds a changed prompt from the files.
    prompt = folder / "prompts" / "qa.yaml"
    text = prompt.read_text(encoding="utf-8")
    assert "{{ question }}" in text
    prompt.write_text(text.replace("Answer briefly", "Answer"), encoding="utf-8", newline="\n")
    assert "STALE (5 stale, 0 missing)" in start(folder, "evalpin check", 3)


def test_a_wrong_reply_to_a_moved_case_needs_a_minimum_of_1(folder: Path) -> None:
    """With a lower ``min``, ``check`` passes. The old test failed, so the page asks for 1.0."""
    start(folder, "evalpin init", 0)
    config = folder / "evalpin.yaml"
    text = config.read_text(encoding="utf-8").replace("reply: Venus", "reply: Mercury")
    config.write_text(text, encoding="utf-8", newline="\n")
    wrong = BLOCKS["lines: case"].replace("Paris", "Rome")
    cases = folder / "cases" / "qa.jsonl"
    before = cases.read_text(encoding="utf-8")
    cases.write_text(before + wrong, encoding="utf-8", newline="\n")
    start(folder, "evalpin record --all", 0)
    assert re.search(r"PASS +qa/exact-answer +0\.8000 ", start(folder, "evalpin check", 0))

    cases.write_text(before, encoding="utf-8", newline="\n")
    add_the_moved_case(folder, wrong)
    start(folder, "evalpin record --prune", 0)
    output = start(folder, "evalpin check", 1)
    assert re.search(r"PASS +qa/exact-answer +1\.0000 ", output)
    assert re.search(r"FAIL +unknown/says-so +0\.0000 ", output)
    assert 'capital  expected "Rome"  got "Paris"' in output
    assert "`min: 1.0`" in TEXT[TEXT.index("## Move a test") : TEXT.index("delete the old test")]
