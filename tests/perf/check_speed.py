"""Measure the time of ``evalpin check`` with 1,000 cases: ``uv run python tests/perf/check_speed.py``.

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

CASES = 1000  # for more cases, record needs a higher call cap: --max-calls
RUNS = 5
LIMIT_S = 5.0  # about 3 times the median on a busy computer in December 2026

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


def write_project(folder: Path) -> None:
    (folder / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
    (folder / "prompt.yaml").write_text(PROMPT, encoding="utf-8")
    with (folder / "cases.jsonl").open("w", encoding="utf-8") as file:
        for number in range(CASES):
            text = f"Question {number}. " + "Is this a long text? " * 100  # about 2 KB
            case = {
                "id": f"case-{number}",
                "vars": {"text": text},
                "expected": "The answer is yes.",
            }
            file.write(json.dumps(case) + "\n")


def evalpin(folder: Path, command: str) -> float:
    """Run the command in a new process, and return its time in seconds."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
    start = time.perf_counter()
    subprocess.run(  # noqa: S603 - fixed command
        [sys.executable, "-m", "evalpin", command],
        cwd=folder,
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    return time.perf_counter() - start


def main() -> int:
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        write_project(folder)
        evalpin(folder, "record")
        evalpin(folder, "check")  # fills the file cache
        times = [evalpin(folder, "check") for _ in range(RUNS)]
    median = statistics.median(times)
    text = (
        f"`evalpin check` with {CASES} cases: median {median:.2f} s of {RUNS} runs "
        f"({min(times):.2f} s to {max(times):.2f} s). The job fails above {LIMIT_S:.0f} s.\n"
    )
    sys.stdout.write(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as file:
            file.write(text)
    return 1 if median > LIMIT_S else 0


if __name__ == "__main__":
    sys.exit(main())
