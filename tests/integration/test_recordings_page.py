"""The examples of ``docs/recordings.md`` run, and each row of its table is correct (#76)."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest

from evalpin import cli

ROOT: Final = Path(__file__).resolve().parents[2]
TEXT: Final = (ROOT / "docs" / "recordings.md").read_text(encoding="utf-8")
BLOCKS: Final[dict[str, str]] = dict(
    re.findall(r"<!-- ([a-z]+: \S+) -->\n```[a-z]+\n(.*?)```\n", TEXT, re.S)
)
CONFIG: Final = "evalpin.yaml"
PROMPT: Final = "prompts/qa.yaml"
CASES: Final = "cases/qa.jsonl"
NEW_CASE: Final = BLOCKS["lines: case"]
# Each change of the table: the file, the old text, and the new text.
CHANGES: Final = {
    "A word in the prompt": (PROMPT, "Answer briefly", "Answer shortly"),
    "The model": (CONFIG, "model: demo-model", "model: other-model"),
    "A parameter in `params`": (
        CONFIG,
        "    model: demo-model\n",
        "    model: demo-model\n    params: {temperature: 0}\n",
    ),
    "A value in the `vars` of one case that the prompt uses": (
        CASES,
        "What is the capital",
        "Tell me the capital",
    ),
    "A new case": (CASES, '{"id": "q-1"', NEW_CASE + '{"id": "q-1"'),
    "A new `id` for a case": (CASES, '"q-1"', '"q-9"'),
    "A new name for the suite": (CONFIG, "name: qa", "name: qb"),
    "The `expected` text of a case": (CASES, '"Mercury"', '"Venus"'),
    "The type of the grader, for example `exact` to `contains`": (
        CONFIG,
        "type: exact",
        "type: contains",
    ),
    "A limit in the gate": (CONFIG, "min: 0.7", "min: 0.6"),
    "The order of the cases": (CASES, "", ""),  # see ``change``
    "A comment in the prompt file": (PROMPT, "messages:", "# a comment\nmessages:"),
}


def rows() -> list[list[str]]:
    table = re.search(r"<!-- example: changes -->\n((?:\|.*\n)+)", TEXT)
    assert table is not None
    return [[c.strip() for c in row.strip("|").split("|")] for row in table[1].splitlines()[2:]]


def change(name: str) -> None:
    path, old, new = CHANGES[name]
    text = Path(path).read_text(encoding="utf-8")
    if name == "The order of the cases":
        lines = text.splitlines(keepends=True)
        Path(path).write_text("".join(reversed(lines)), encoding="utf-8")
        return
    assert text.count(old) == 1
    Path(path).write_text(text.replace(old, new), encoding="utf-8")


@pytest.fixture(autouse=True)
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the current folder the project of ``evalpin init``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    assert cli.main(["init"]) == 0


def add_a_judge() -> None:
    config = Path(CONFIG)
    text = config.read_text(encoding="utf-8")
    judge = (
        'providers:\n  judge:\n    type: fake\n    default_reply: \'{"score": 2, "reason": "x"}\'\n'
    )
    grader = (
        "      - id: tone\n"
        "        type: llm-rubric\n"
        "        provider: judge\n"
        "        model: judge-1\n"
        "        options: {rubric: '2 is polite, 1 is not.', scale: 2}\n"
    )
    config.write_text(text.replace("providers:\n", judge) + grader, encoding="utf-8")


def files() -> set[str]:
    return {path.as_posix() for path in Path(".evalpin/recordings").rglob("*.json")}


def test_the_page_has_each_change_and_a_marker_for_each_block() -> None:
    assert [row[0] for row in rows()] == list(CHANGES)
    assert TEXT.count("\n```") == 2 * len(BLOCKS)


@pytest.mark.parametrize(("name", "state", "command"), rows(), ids=lambda text: str(text)[:30])
def test_a_change(name: str, state: str, command: str, capsys: pytest.CaptureFixture[str]) -> None:
    """``check`` finds the state of the page, and the command of the page makes it pass again."""
    change(name)
    capsys.readouterr()
    code = cli.main(["check"])
    output = capsys.readouterr().out
    count = re.search(r"\((\d+) stale, (\d+) missing", output)
    stale, missing = (int(count[1]), int(count[2])) if count else (0, 0)
    expected = {
        "4 stale": (4, 0),
        "1 stale": (1, 0),
        "1 missing": (0, 1),
        "4 missing": (0, 4),
        "All fresh": (0, 0),
    }
    assert (stale, missing) == expected[state]
    assert code == (0 if command == "Nothing" else 3)
    if command != "Nothing":
        before = files()
        assert cli.main(command.strip("`").split()[1:]) == 0
        gone = before - files()
        assert bool(gone) == ("--prune" in command)
        capsys.readouterr()
        assert cli.main(["check"]) == 0
        assert "orphan" not in capsys.readouterr().out


def test_the_example_of_stale_and_missing(capsys: pytest.CaptureFixture[str]) -> None:
    prompt = Path(PROMPT)
    text = prompt.read_text(encoding="utf-8")
    prompt.write_text(text.replace("Answer briefly.", "Answer in one word."), encoding="utf-8")
    with Path(CASES).open("a", encoding="utf-8") as file:
        file.write(NEW_CASE)
    capsys.readouterr()
    assert cli.main(["check"]) == 3
    output = capsys.readouterr().out
    assert BLOCKS["output: stale"] in output
    assert "qa/exact-answer" not in output  # no score
    assert cli.main(["record"]) == 0
    assert "5 calls" in capsys.readouterr().out
    assert cli.main(["record"]) == 0  # a second run makes no call
    assert "0 calls, $0.00" in capsys.readouterr().out
    assert cli.main(["check"]) == 0
    capsys.readouterr()
    assert cli.main(["record", "--all"]) == 0
    assert "5 calls" in capsys.readouterr().out


def test_the_parts_of_a_recording() -> None:
    recording = json.loads(Path(".evalpin/recordings/qa/q-1.json").read_text(encoding="utf-8"))
    table = TEXT[TEXT.index("| Part | Content |") : TEXT.index("The file has no date")]
    assert set(re.findall(r"`(\w+)`", table)) == set(recording) - {
        "evalpin_version",
        "format_version",
    }


def test_a_recording_with_a_changed_request_is_stale(capsys: pytest.CaptureFixture[str]) -> None:
    path = Path(".evalpin/recordings/qa/q-1.json")
    text = path.read_text(encoding="utf-8")
    assert text.count("Answer briefly.") == 1
    path.write_text(text.replace("Answer briefly.", "Answer."), encoding="utf-8")
    capsys.readouterr()
    assert cli.main(["check"]) == 3
    assert "Somebody edited this by hand." in capsys.readouterr().out


@pytest.mark.parametrize(
    ("path", "old", "new", "stale"),
    [
        (CONFIG, "2 is polite", "2 is very polite", 4),
        (CASES, '"Mercury"', '"Venus"', 1),
        (CONFIG, "model: judge-1", "model: judge-2", 4),
    ],
)
def test_a_judge_gets_more_than_the_reply(
    capsys: pytest.CaptureFixture[str], path: str, old: str, new: str, stale: int
) -> None:
    """The grades are stale, and the replies stay fresh."""
    add_a_judge()
    assert cli.main(["record"]) == 0
    before = files()
    assert len(before) == 8
    changed = Path(path)
    text = changed.read_text(encoding="utf-8")
    assert text.count(old) == 1
    changed.write_text(text.replace(old, new), encoding="utf-8")
    capsys.readouterr()
    assert cli.main(["check"]) == 3
    assert f"({stale} stale, 0 missing" in capsys.readouterr().out
    assert cli.main(["record"]) == 0
    assert f"{stale} call" in capsys.readouterr().out


def test_each_state_has_the_exit_code_of_the_page() -> None:
    table = dict(re.findall(r"^\| (Fresh|Stale|Missing) \|.*\| ([^|]+) \|$", TEXT, re.M))
    assert table == {"Fresh": "It uses the reply", "Stale": "Exit 3", "Missing": "Exit 3"}
    path = Path(".evalpin/recordings/qa/q-1.json")
    path.write_text("{", encoding="utf-8")  # evalpin cannot read it
    assert cli.main(["check"]) == 3
    path.unlink()
    assert cli.main(["check"]) == 3
    path.symlink_to("q-2.json")
    assert "A symbolic link in the place of a recording is exit 2." in TEXT
    assert cli.main(["check"]) == 2


def test_a_new_judge_needs_a_run_of_record(capsys: pytest.CaptureFixture[str]) -> None:
    add_a_judge()
    capsys.readouterr()
    assert cli.main(["check", "--write-scores"]) == 3
    assert "(0 stale, 4 missing" in capsys.readouterr().out
    assert cli.main(["record"]) == 0
    assert cli.main(["check"]) == 0


def test_a_value_that_the_prompt_does_not_use_changes_nothing() -> None:
    path = Path(CASES)
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('"vars": {', '"vars": {"note": "x", ', 1), encoding="utf-8")
    assert cli.main(["check"]) == 0


def git(*argv: str) -> None:
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
    subprocess.run(["git", *identity, *argv], check=True, capture_output=True)  # noqa: S603, S607


def ci() -> list[int]:
    """Run ``check`` and then the steps of the page, until one fails, and return the exit codes."""
    steps = [shlex.split(s) for s in re.findall(r"^ +- run: (.+)$", BLOCKS["steps: ci"], re.M)]
    assert [step[0] for step in steps] == ["python", "git"]
    steps[0][0] = sys.executable
    codes: list[int] = []
    for step in [[sys.executable, "-m", "evalpin", "check"], *steps]:
        if not any(codes):
            codes.append(subprocess.run(step, capture_output=True, check=False).returncode)  # noqa: S603
    return codes


def test_ci_finds_a_forgotten_script_for_retrieved_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))  # no git config of the user
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    Path("add_context.py").write_text(BLOCKS["file: add_context.py"], encoding="utf-8")
    Path("my_search.py").write_text(
        "from pathlib import Path\n\n\n"
        "def search(question):\n"
        '    return Path("facts.txt").read_text(encoding="utf-8").strip()\n',
        encoding="utf-8",
    )
    Path(".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    facts = Path("facts.txt")
    facts.write_text("A week has 7 days.\u2028Caf\u00e9.\n", encoding="utf-8")
    prompt = Path(PROMPT)
    text = prompt.read_text(encoding="utf-8")
    assert text.count("Answer briefly.") == 1
    prompt.write_text(
        text.replace("Answer briefly.", "Answer briefly. {{ context }}"), encoding="utf-8"
    )
    subprocess.run([sys.executable, "add_context.py"], check=True)
    assert cli.main(["record"]) == 0
    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    assert ci() == [0, 0, 0]

    # The documents change, and nobody runs the script.
    facts.write_text("A week has 5 days.\n", encoding="utf-8")
    git("commit", "-q", "-a", "-m", "new facts")
    assert ci() == [0, 0, 1]  # ``check`` is green, and the page warns about this

    # The script ran now, so ``check`` finds the old recordings.
    git("commit", "-q", "-a", "-m", "new cases")
    capsys.readouterr()
    assert ci() == [3]
    assert cli.main(["check"]) == 3
    assert "4 stale" in capsys.readouterr().out
    assert cli.main(["record"]) == 0
    git("add", "-A")
    git("commit", "-q", "-m", "new recordings")
    assert ci() == [0, 0, 0]
