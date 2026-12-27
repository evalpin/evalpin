"""Run regular expressions in a child process with limits for time and memory (#93).

A pattern and a reply can come from a fork, and a small pattern can run for years. The child
process gets only the variables of ``PASSED_ON``, so it never sees an API key.
"""

import json
import os
import re
import signal
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

EACH_S: Final = 2  # CPU time for one pattern or one match
TOTAL_S: Final = 60  # CPU time for one process
CLOCK_S: Final = 180  # a process that waits uses no CPU time
CLOCK_ONLY_S: Final = 60  # the only limit on a system with no limit for CPU time
GRACE_S: Final = 5  # the parent stops the process first, because it knows the case
# Windows does not have the functions that set the limits for CPU time and memory.
HAS_LIMITS: Final = hasattr(signal, "setitimer")
# Python cannot start without them: the folder of a shared libpython, and the folder of Windows.
PASSED_ON: Final = ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "SYSTEMROOT")
MEMORY_BYTES: Final = 1024**3
_NO_MEMORY: Final = 9  # NO_MEMORY of regex_child.py
_CHILD: Final = Path(__file__).with_name("regex_child.py")

FLAGS: Final = {"dotall": re.DOTALL, "ignorecase": re.IGNORECASE, "multiline": re.MULTILINE}


class RegexStoppedError(Exception):
    """The process gave no complete result. ``done`` is the number of answers before the stop."""

    def __init__(self, problem: str, done: int) -> None:
        super().__init__(problem)
        self.problem = problem
        self.done = done


def _stop_reason(code: int) -> str:
    if HAS_LIMITS and code == -signal.SIGPROF:
        return f"the pattern needs more than {EACH_S} s of CPU time"
    if HAS_LIMITS and code == -signal.SIGXCPU:
        return f"the pattern needs more than {TOTAL_S} s of CPU time for all replies"
    if code == _NO_MEMORY:
        return f"the pattern needs more than {MEMORY_BYTES // 1024**3} GiB of memory"
    if code < 0:
        return f"the process of the pattern stopped with signal {-code}"
    return f"the process of the pattern stopped with exit code {code}"


def _answers(output: bytes) -> list[object]:
    """Return the complete answers. A line with no end is not an answer."""
    lines = output.split(b"\n")[:-1]
    try:
        return [json.loads(line) for line in lines]
    except ValueError:
        raise RegexStoppedError("the process of the pattern gave a bad answer", 0) from None


def _run(patterns: Sequence[tuple[str, int]], texts: Sequence[str], *, full: bool) -> list[object]:
    clock = CLOCK_S if HAS_LIMITS else CLOCK_ONLY_S
    job = {
        "patterns": patterns,
        "texts": texts,
        "fullmatch": full,
        "cpu": {"each_s": EACH_S, "total_s": TOTAL_S, "memory": MEMORY_BYTES}
        if HAS_LIMITS
        else None,
        "clock_s": clock + GRACE_S,
    }
    try:
        result = subprocess.run(  # noqa: S603 - a fixed command; the pattern goes to stdin
            [sys.executable, "-I", "-S", "-W", "ignore", str(_CHILD)],
            input=json.dumps(job).encode("ascii"),
            capture_output=True,
            check=False,
            close_fds=True,
            env={name: os.environ[name] for name in PASSED_ON if name in os.environ},
            timeout=clock,
        )
    except subprocess.TimeoutExpired as exc:
        problem = f"the process of the pattern did not end in {clock} s"
        raise RegexStoppedError(problem, len(_answers(exc.stdout or b""))) from None
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        problem = f"the process of the pattern cannot start ({reason})"
        raise RegexStoppedError(problem, 0) from None
    answers = _answers(result.stdout)
    if result.returncode != 0:
        raise RegexStoppedError(_stop_reason(result.returncode), len(answers))
    if len(answers) != len(patterns) + len(texts):
        raise RegexStoppedError("the process of the pattern gave a wrong number of answers", 0)
    return answers


def pattern_errors(patterns: Sequence[str]) -> list[str | None]:
    """Compile each pattern. Return ``None`` or the error text for each.

    Raise ``RegexStoppedError`` if one of them needs too much time or memory.
    """
    answers = _run([(pattern, 0) for pattern in patterns], (), full=False)
    errors = [answer for answer in answers if answer is None or isinstance(answer, str)]
    if len(errors) != len(patterns):
        raise RegexStoppedError("the process of the pattern gave a bad answer", 0)
    return errors


def matches(pattern: str, flags: Sequence[str], texts: Sequence[str], *, full: bool) -> list[bool]:
    """Return for each text whether the pattern matches it. ``done`` counts the texts."""
    value = 0
    for name in flags:
        value |= FLAGS[name]
    try:
        first, *rest = _run([(pattern, value)], texts, full=full)
    except RegexStoppedError as exc:
        raise RegexStoppedError(exc.problem, exc.done - 1) from None
    results = [answer for answer in rest if isinstance(answer, bool)]
    if first is not None or len(results) != len(texts):
        raise RegexStoppedError("the process of the pattern gave a bad answer", -1)
    return results
