"""The files and the commands of ``docs/write-a-rubric.md`` run, and their output is correct (#100)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Final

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
    files = [name for name in BLOCKS if name.startswith("file: ")]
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
