"""No text of a real process shows a registered secret (03 section 9.2)."""

from __future__ import annotations

import subprocess
import sys

CANARY = "sk-canary-0123456789abcdef01234567"

SCRIPT = f"""
import logging, sys, threading, warnings
from evalpin import cli, errors

KEY = {CANARY!r}

class Broken:
    def __del__(self):
        raise RuntimeError("unraisable " + KEY)

def fail():
    raise RuntimeError("thread " + KEY)

def app(**kwargs):
    errors.register_secret(KEY)
    print("print " + KEY)
    warnings.warn("warning " + KEY)
    logging.getLogger("lib").error("log %s", KEY)
    thread = threading.Thread(target=fail)
    thread.start()
    thread.join()
    broken = Broken()
    del broken
    return 0

cli.app = app
code = cli.run()
late = Broken()
del late
raise RuntimeError("uncaught " + KEY)
"""


def test_no_stream_shows_the_secret() -> None:
    result = subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-c", SCRIPT], capture_output=True, text=True, check=False, timeout=60
    )
    assert result.returncode == 1
    assert result.stdout == "print ***\n"
    for source in ("warning", "log", "thread", "unraisable", "uncaught"):
        assert f"{source} ***" in result.stderr
    assert result.stderr.count("unraisable ***") == 2
    assert "sk-canary" not in result.stdout + result.stderr
