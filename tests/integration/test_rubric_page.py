"""The files and the commands of ``docs/write-a-rubric.md`` run, and their output is correct (#100)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest

ROOT: Final = Path(__file__).resolve().parents[2]
TEXT: Final = (ROOT / "docs" / "write-a-rubric.md").read_text(encoding="utf-8")
BLOCKS: Final[dict[str, str]] = dict(
    re.findall(r"<!-- ([a-z]+: \S+) -->\n```[a-z]+\n(.*?)```\n", TEXT, re.S)
)


def run(folder: Path, name: str) -> str:
    """Run the commands of a block, compare each exit code, and return the output."""
    output = ""
    commands = re.findall(r"^evalpin (\w+) +# exit (\d)$", BLOCKS[f"commands: {name}"], re.M)
    assert len(commands) == BLOCKS[f"commands: {name}"].count("\n")
    for command, code in commands:
        result = subprocess.run(  # noqa: S603
            [sys.executable, "-m", "evalpin", command],
            cwd=folder,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=60,
        )
        assert result.returncode == int(code), result.stdout + result.stderr
        output += result.stdout
    return output


def test_the_example_of_the_page(tmp_path: Path) -> None:
    files = [name for name in BLOCKS if name.startswith("file: ") and "/" not in name]
    assert len(files) == 3
    assert TEXT.count("\n```") == 2 * len(BLOCKS)  # each block has a marker
    for name in files:
        (tmp_path / name.removeprefix("file: ")).write_text(BLOCKS[name], encoding="utf-8")
    assert BLOCKS["output: check"] in run(tmp_path, "first")
    assert (tmp_path / ".evalpin/recordings/support/late.next-step.json").is_file()

    config = tmp_path / "evalpin.yaml"
    before = config.read_text(encoding="utf-8")
    place = "            The length of the reply"
    assert before.count(place) == 1
    config.write_text(before.replace(place, BLOCKS["line: rubric"] + place), encoding="utf-8")
    output = run(tmp_path, "second")
    assert BLOCKS["output: stale"] in output
    assert "3 of 3 recordings written" in output


def judge_test(folder: Path) -> Path:
    """Write the files of the part "Test your judge", and return the config."""
    for name in ("prompt.yaml", "cases.jsonl"):
        (folder / name).write_text(BLOCKS[f"file: {name}"], encoding="utf-8")
    config = folder / "evalpin.yaml"
    config.write_text(BLOCKS["file: judge-test/evalpin.yaml"], encoding="utf-8")
    return config


def test_the_two_suites_show_the_direction_of_a_wrong_grade(tmp_path: Path) -> None:
    config = judge_test(tmp_path)
    assert BLOCKS["output: judge"] in run(tmp_path, "judge")

    rubric = re.findall(
        r"^          rubric: \|\n((?: {12}.*\n)+)", BLOCKS["file: evalpin.yaml"], re.M
    )
    text = config.read_text(encoding="utf-8")
    assert text.count(rubric[0]) == 2  # both suites have the rubric of the project

    # Now a judge that is too strict: it gives no reply the best grade.
    config.write_text(text.replace('"score": 3', '"score": 2'), encoding="utf-8")
    output = run(tmp_path, "judge")
    assert re.search(r"^FAIL +good/next-step +0\.0000 ", output, re.M)
    assert re.search(r"^PASS +bad/next-step +0\.0000 ", output, re.M)


@pytest.mark.parametrize("seeds", [("", "", ""), ("1", "2", "3")])
def test_three_equal_judges_ask_three_times(tmp_path: Path, seeds: tuple[str, ...]) -> None:
    config = judge_test(tmp_path)
    providers, suites = config.read_text(encoding="utf-8").split("suites:\n")
    suite, grader = suites[suites.index("  - name: bad") :].split("      - id: next-step\n")
    for name, seed in zip(("next-step", "next-step-2", "next-step-3"), seeds, strict=True):
        params = f"        params: {{seed: {seed}}}\n" if seed else ""
        suite += f"      - id: {name}\n{params}{grader}"
    config.write_text(f"{providers}suites:\n{suite}", encoding="utf-8")
    output = run(tmp_path, "judge")
    assert "12 of 12 recordings written, 12 calls" in output  # 3 replies, and 3 grades for each
    assert len(list((tmp_path / ".evalpin/recordings/bad").glob("*.next-step*.json"))) == 9
    assert len(re.findall(r"^FAIL +bad/next-step\S* +0\.3333 ", output, re.M)) == 3
