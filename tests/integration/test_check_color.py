"""``check`` and ``record`` as a real process: in a terminal, in a pipe, and in the log of a job."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("pty", reason="Windows has no pty")

import fcntl
import pty
import struct
import termios

QUICKSTART = Path(__file__).parents[2] / "examples" / "quickstart"
RESULT = "result: exit 0 OK"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return Path(shutil.copytree(QUICKSTART, tmp_path / "quickstart"))


def environ(**more: str) -> dict[str, str]:
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "VIRTUAL_ENV")}
    return keep | {"PYTHONUTF8": "1", "TERM": "xterm-256color"} | more


def in_terminal(project: Path, columns: int, *command: str, **more: str) -> tuple[int, str]:
    """Run ``check``, or the command, in a terminal with this number of columns."""
    parent, child = pty.openpty()
    fcntl.ioctl(child, termios.TIOCSWINSZ, struct.pack("HHHH", 50, columns, 0, 0))
    process = subprocess.Popen(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-m", "evalpin", *(command or ("check",))],
        cwd=project,
        env=environ(**more),
        stdin=child,
        stdout=child,
        stderr=child,
    )
    os.close(child)
    parts: list[bytes] = []
    while True:
        try:
            part = os.read(parent, 65536)
        except OSError:  # Linux: the other side is closed
            break
        if not part:
            break
        parts.append(part)
    os.close(parent)
    return process.wait(timeout=60), b"".join(parts).decode()


def in_pipe(project: Path, *command: str, **more: str) -> tuple[int, str]:
    done = subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-m", "evalpin", *(command or ("check",))],
        cwd=project,
        env=environ(**more),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    return done.returncode, done.stdout


def test_a_terminal_gets_color_and_the_same_last_line(project: Path) -> None:
    code, text = in_terminal(project, 90)
    assert code == 0
    assert "\x1b[1;32m✓ PASS  \x1b[0m" in text
    assert "━" in text
    assert text.split("\r\n")[-2:] == [RESULT, ""]


def test_a_small_terminal_has_color_and_cuts_nothing(project: Path) -> None:
    """A cut text in less than 72 columns shows too little. The terminal wraps the long lines."""
    code, text = in_terminal(project, 60)
    assert "\x1b[1;32m✓ PASS  \x1b[0m" in text
    plain = re.sub(r"\x1b\[[0-9;]*m", "", text).replace("\r\n", "\n")
    assert (code, plain) == in_pipe(project)


@pytest.mark.parametrize("more", [{"NO_COLOR": "1"}, {"TERM": "dumb"}])
def test_a_terminal_with_no_color_gets_the_text_of_a_pipe(
    project: Path, more: dict[str, str]
) -> None:
    code, text = in_terminal(project, 90, **more)
    assert "\x1b" not in text
    assert (code, text.replace("\r\n", "\n")) == in_pipe(project)


def test_a_pipe_has_no_color_code(project: Path) -> None:
    code, text = in_pipe(project)
    assert code == 0
    assert "\x1b" not in text
    assert text.split("\n")[-2:] == [RESULT, ""]


def test_the_log_of_a_job_has_color_and_a_plain_last_line(project: Path) -> None:
    code, text = in_pipe(project, GITHUB_ACTIONS="true")
    assert code == 0
    assert "\x1b[" in text
    assert text.split("\n")[-2:] == [RESULT, ""]


@pytest.fixture
def stale(project: Path) -> Path:
    prompt = project / "prompts" / "qa.yaml"
    prompt.write_text(prompt.read_text().replace("Answer briefly", "Answer in one word"))
    return project


RECORDED = "result: exit 0 OK (4 of 4 recordings written, 4 calls, $0.00)"
STOPPED = "result: exit 4 BUDGET_EXCEEDED (2 of 4 recordings written, 2 calls, $0.00)"


def test_record_in_a_terminal_has_the_live_line_and_the_result(stale: Path) -> None:
    code, text = in_terminal(stale, 90, "record")
    assert code == 0
    assert "  call 1 of 4  " in text
    assert "✓ DONE  " in text
    assert "\x1b[0J" in text
    assert text.split("\r\n")[-2:] == [RECORDED, ""]


def test_a_stopped_record_in_a_terminal_shows_the_error_before_the_last_line(stale: Path) -> None:
    command = ("record", "--max-calls", "2")
    code, text = in_terminal(stale, 90, *command)
    assert code == 4
    assert (
        text.index("\x1b[1;31merror\x1b[0m")
        < text.index("Run record again to continue.")
        < text.index(STOPPED)
    )
    assert text.split("\r\n")[-2:] == [STOPPED, ""]


@pytest.mark.parametrize("more", [{"NO_COLOR": "1"}, {"TERM": "dumb"}])
def test_record_in_a_terminal_with_no_color_has_no_control_code(
    stale: Path, more: dict[str, str]
) -> None:
    code, text = in_terminal(stale, 90, "record", **more)
    assert code == 0
    assert "\x1b" not in text
    assert text.count("\r\n  ✓ qa/") == 4


def test_record_in_a_pipe_and_in_a_job_has_one_line_for_each_call(stale: Path) -> None:
    code, text = in_pipe(stale, "record", "--max-calls", "2")
    assert code == 4
    assert "\x1b" not in text
    assert text.count("\n  ✓ qa/") == 2
    assert text.split("\n")[-2:] == [STOPPED, ""]
    code, text = in_pipe(stale, "record", GITHUB_ACTIONS="true")
    assert code == 0
    assert text.count("\x1b[1;32m✓\x1b[0m qa/") == 2
    assert "\x1b[0J" not in text
    assert text.split("\n")[-2] == "result: exit 0 OK (2 of 2 recordings written, 2 calls, $0.00)"
