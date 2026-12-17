"""A flush between two writes of a secret does not show the secret, and no text is lost."""

from __future__ import annotations

import io
import subprocess
import sys

import pytest

from evalpin import cli
from evalpin.errors import register_secret

KEY = "sk-canary-0123456789"  # gitleaks:allow  (a fake key for tests)


@pytest.mark.parametrize("prefix", ["", "Bearer "])
@pytest.mark.parametrize("cut", range(1, len(KEY)))
def test_a_secret_with_a_flush_inside_is_redacted(prefix: str, cut: int) -> None:
    register_secret(KEY)
    real = io.StringIO()
    stream = cli._SafeStream(real)
    secret = prefix + KEY
    for part in ("a " + secret[:cut], secret[cut:], " b\n"):
        stream.write(part)
        stream.flush()
    assert real.getvalue() == "a *** b\n"


def test_a_secret_with_a_flush_after_each_character_is_redacted() -> None:
    register_secret(KEY)
    real = io.StringIO()
    stream = cli._SafeStream(real)
    for character in f"a {KEY} b\n":
        stream.write(character)
        stream.flush()
    assert real.getvalue() == "a *** b\n"


def test_the_kept_end_does_not_cut_a_complete_secret() -> None:
    # The last "ab" can start the secret again, but it is also the end of a complete one.
    register_secret("ab-cd-ab")
    real = io.StringIO()
    stream = cli._SafeStream(real)
    stream.write("x ab-cd-ab")
    stream.flush()
    assert real.getvalue() == "x "
    stream.write("\n")
    assert real.getvalue() == "x ***\n"


def test_a_flush_sends_all_other_text_at_once() -> None:
    register_secret(KEY)
    real = io.StringIO()
    stream = cli._SafeStream(real)
    stream.write("50 % done")
    stream.flush()
    assert real.getvalue() == "50 % done"


def test_a_second_flush_sends_the_kept_end() -> None:
    register_secret(KEY)
    real = io.StringIO()
    stream = cli._SafeStream(real)
    stream.write("tasks")  # the last "s" can start the key
    stream.flush()
    assert real.getvalue() == "task"
    stream.flush()
    assert real.getvalue() == "tasks"


SCRIPT = f"""
import sys
from evalpin import cli, errors

def app(**kwargs):
    errors.register_secret({KEY!r})
    for stream in (sys.stdout, sys.stderr):
        stream.write({KEY[:10]!r})
        stream.flush()
        stream.write({KEY[10:]!r} + " tasks")
    return 0

cli.app = app
sys.exit(cli.run())
"""


def test_a_process_loses_no_text_at_exit() -> None:
    result = subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-c", SCRIPT], capture_output=True, text=True, check=False, timeout=60
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "*** tasks", "*** tasks")
