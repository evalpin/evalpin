"""Measure the time of ``evalpin check``: ``uv run python tests/perf/check_speed.py``.

The time with 1,000 cases has a limit in seconds. The time with 10,000 cases must be less than 10 times
that time, so that the time for each case does not increase with the number of cases.

The project is made in a temporary folder with the ``fake`` provider, so the run needs no API key and
no network. pytest does not collect this file, because a time on a busy computer is not a test result.
"""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CASES, RUNS = 1000, 5
MANY_CASES, MANY_RUNS = 10 * CASES, 3
LIMIT_S = 5.0  # about 3 times the median on a busy computer in December 2026
MAX_FACTOR = 10

CONFIG = """\
version: 1
providers:
  demo: {type: fake, default_reply: The answer is yes.}
suites:
  - name: speed
    provider: demo
    model: demo-model
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - {id: exact-answer, type: exact, gate: {min: 1.0}}
      - {id: contains-answer, type: contains, gate: {min: 1.0}}
"""
PROMPT = """\
messages:
  - role: user
    content: "{{ text }}"
"""


def write_project(folder: Path, cases: int) -> None:
    (folder / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
    (folder / "prompt.yaml").write_text(PROMPT, encoding="utf-8")
    with (folder / "cases.jsonl").open("w", encoding="utf-8") as file:
        for number in range(cases):
            # About 1 KB. A cases file can have 16 MiB, and 10,000 cases must fit in it.
            text = f"Question {number}. " + "Is this a long text? " * 50
            case = {
                "id": f"case-{number}",
                "vars": {"text": text},
                "expected": "The answer is yes.",
            }
            file.write(json.dumps(case) + "\n")


def evalpin(folder: Path, *command: str) -> float:
    """Run the command in a new process, and return its time in seconds."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
    start = time.perf_counter()
    subprocess.run(  # noqa: S603 - fixed command
        [sys.executable, "-m", "evalpin", *command],
        cwd=folder,
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    return time.perf_counter() - start


def measure(cases: int, runs: int) -> list[float]:
    """Return the times of ``evalpin check`` in a new project."""
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        write_project(folder, cases)
        evalpin(folder, "record", "--max-calls", str(cases))
        evalpin(folder, "check")  # fills the file cache
        return [evalpin(folder, "check") for _ in range(runs)]


def describe(cases: int, times: list[float]) -> str:
    return (
        f"`evalpin check` with {cases:,} cases: median {statistics.median(times):.2f} s of "
        f"{len(times)} runs ({min(times):.2f} s to {max(times):.2f} s)."
    )


def main() -> int:
    few, many = measure(CASES, RUNS), measure(MANY_CASES, MANY_RUNS)
    median = statistics.median(few)
    factor = statistics.median(many) / median
    text = (
        f"{describe(CASES, few)} The job fails above {LIMIT_S:.0f} s.\n\n"
        f"{describe(MANY_CASES, many)} This is {factor:.1f} times the median with {CASES:,} cases. "
        f"The job fails at {MAX_FACTOR} times or more.\n"
    )
    sys.stdout.write(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as file:
            file.write(text)
    return 1 if median > LIMIT_S or factor >= MAX_FACTOR else 0


if __name__ == "__main__":
    sys.exit(main())
