"""The demo: a user copies ``examples/quickstart/`` and runs ``check`` and ``record`` (#15).

Each command runs in its own process, with no API key in the environment.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import evalpin

QUICKSTART = Path(__file__).parents[2] / "examples" / "quickstart"
FILES = [
    ".evalpin/recordings/qa/q-1.json",
    ".evalpin/recordings/qa/q-2.json",
    ".evalpin/recordings/qa/q-3.json",
    ".evalpin/recordings/qa/q-4.json",
    ".evalpin/scores.json",
    "cases/qa.jsonl",
    "evalpin.yaml",
    "prompts/qa.yaml",
]
TITLE = "evalpin check  1 suite, 4 cases, no base branch"
NO_CALLS = "result: exit 0 OK (0 of 0 recordings written, 0 calls, $0.00)"


def run(folder: Path, *args: str) -> tuple[int, list[str], str]:
    """Run evalpin in the folder. Return the exit code, the lines of stdout, and stderr."""
    env = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    result = subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-m", "evalpin", *args],
        cwd=folder,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return result.returncode, result.stdout.splitlines(), result.stderr


def replace(path: Path, old: str, new: str) -> None:
    """Do the edit of one demo step (``sed 's/old/new/'`` in the script)."""
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), encoding="utf-8")


def content(folder: Path) -> dict[str, bytes]:
    files = (path for path in folder.rglob("*") if path.is_file())
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in files}


@pytest.fixture
def demo(tmp_path: Path) -> Path:
    """Copy the example, as step 2 of the demo does."""
    return Path(shutil.copytree(QUICKSTART, tmp_path / "demo"))


def test_the_demo_steps(demo: Path) -> None:
    config, prompt, cases = demo / "evalpin.yaml", demo / "prompts/qa.yaml", demo / "cases/qa.jsonl"

    # 1 and 2: the version, and the copied folder
    assert run(demo, "--version") == (0, [f"evalpin {evalpin.__version__}"], "")
    assert sorted(content(demo)) == FILES

    # 3: the committed example passes
    code, out, err = run(demo, "check")
    assert (code, err) == (0, "")
    assert out[0] == TITLE
    assert out[3] == "PASS   qa/exact-answer  0.7500  0.7000  0.7000  -"
    assert out[-1] == "result: exit 0 OK"

    # 4 and 5: a prompt edit makes every recording stale
    replace(prompt, "Answer briefly", "Answer in one word")
    code, out, _ = run(demo, "check")
    assert code == 3
    assert [line for line in out if line.startswith("STALE ")] == [
        "STALE  all 4 cases of qa: request changed (- in the recording, + now)"
    ]

    # 6 and 7: record makes the 4 calls, and the check passes again
    code, out, err = run(demo, "record")
    assert (code, err) == (0, "")
    assert out[-1] == "result: exit 0 OK (4 of 4 recordings written, 4 calls, $0.00)"
    assert "score  qa/exact-answer  0.7500" in out
    assert run(demo, "check")[0] == 0

    # 8 and 9: the score is below a stricter gate. The score file holds the gate, so the
    # check asks for `record` first. That run makes no call.
    replace(config, "min: 0.7", "min: 0.9")
    assert run(demo, "check")[0] == 3
    code, out, _ = run(demo, "record")
    assert (code, out[-1]) == (0, NO_CALLS)
    code, out, _ = run(demo, "check")
    assert code == 1
    assert "FAIL   qa/exact-answer  0.7500  0.9000  0.9000  -" in out

    # 10: the old gate passes again
    replace(config, "min: 0.9", "min: 0.7")
    assert run(demo, "record")[0] == 0
    assert run(demo, "check")[0] == 0

    # 11: a config that does not exist
    code, out, err = run(demo, "check", "--config", "missing.yaml")
    assert (code, out) == (2, [])
    assert err.startswith("error: ")

    # 12: a new case has no recording
    with cases.open("a", encoding="utf-8") as file:
        file.write('{"id":"q-5","vars":{"question":"New?"},"expected":"x"}\n')
    code, out, _ = run(demo, "check")
    assert code == 3
    assert "MISSING  qa/q-5: no recording" in out


def test_record_on_the_committed_example_changes_no_file(demo: Path) -> None:
    before = content(demo)
    code, out, err = run(demo, "record")
    title = "evalpin record  0 calls, 4 recordings are fresh"
    score = "score  qa/exact-answer  0.7500"
    assert (code, out, err) == (0, [title, "", score, "", NO_CALLS], "")
    assert content(demo) == before


def test_record_writes_the_committed_files_again(demo: Path) -> None:
    """Only the version of evalpin can differ from the committed files."""

    def without_version() -> dict[str, bytes]:
        pattern = rb'"evalpin_version": "[^"]*"'
        return {name: re.sub(pattern, b"", data) for name, data in content(demo).items()}

    before = without_version()
    shutil.rmtree(demo / ".evalpin")
    assert run(demo, "record")[0] == 0
    assert without_version() == before


def test_check_from_the_top_of_the_repository() -> None:
    """The command that the CI job runs. It writes nothing."""
    root = QUICKSTART.parents[1]
    code, out, err = run(root, "check", "--config", "examples/quickstart/evalpin.yaml")
    assert (code, err, out[0]) == (0, "", TITLE)
