"""The child process of the ``regex`` grader. ``regex_process.py`` starts this file.

The kernel ends this process when a pattern uses too much time. A limit inside the process does not
work: the ``re`` engine looks for signals only one time in some thousand steps, and one step can
read the complete text. evalpin sets no such limit on Windows, and there the parent ends the process.
This file uses only the standard library, because it runs with ``-I -S``.
"""

import contextlib
import faulthandler
import json
import re
import signal
import sys

if sys.platform != "win32":
    import resource

NO_MEMORY = 9


def _limit(kind: int, value: int) -> None:
    """Set the soft limit. Never go above the hard limit, and never change it."""
    _, hard = resource.getrlimit(kind)
    soft = value if hard == resource.RLIM_INFINITY else min(value, hard)
    resource.setrlimit(kind, (soft, hard))


def _set_limits(total_s: int, memory: int) -> None:
    for number in (signal.SIGPROF, signal.SIGXCPU):  # a parent can ignore or block them
        signal.signal(number, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_SETMASK, [])
    _limit(resource.RLIMIT_CORE, 0)
    _limit(resource.RLIMIT_CPU, total_s)
    with contextlib.suppress(OSError, ValueError):  # macOS can refuse this limit
        _limit(resource.RLIMIT_AS, memory)


def _answer(value: object) -> None:
    sys.stdout.write(json.dumps(value) + "\n")
    sys.stdout.flush()  # the parent counts the answers of a process that was stopped


def main() -> None:
    """Read one job from stdin. Write one line for each pattern, then one for each text.

    The answer for a pattern is ``null`` or the text of its error. The answer for a text is
    ``true`` or ``false``. The texts belong to the last pattern.
    """
    job = json.load(sys.stdin)
    cpu = job["cpu"]
    if cpu is None:
        # For a parent that is gone. The guard is a thread in C, so the engine cannot stop it.
        faulthandler.dump_traceback_later(job["clock_s"], exit=True)
    else:
        _set_limits(cpu["total_s"], cpu["memory"])
    found = None
    for pattern, flags in job["patterns"]:
        if cpu is not None:
            signal.setitimer(signal.ITIMER_PROF, cpu["each_s"])
        try:
            compiled = re.compile(pattern, flags)
        except (re.error, OverflowError, RecursionError, ValueError) as exc:
            _answer(str(exc) or type(exc).__name__)
        else:
            found = compiled.fullmatch if job["fullmatch"] else compiled.search
            _answer(None)
    for text in job["texts"]:
        if cpu is not None:
            signal.setitimer(signal.ITIMER_PROF, cpu["each_s"])
        _answer(found is not None and found(text) is not None)


if __name__ == "__main__":
    try:
        main()
    except MemoryError:
        sys.exit(NO_MEMORY)
