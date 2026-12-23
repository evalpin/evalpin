"""``evalpin check`` as a real process: in a terminal, in a pipe, and in the log of a job."""

from __future__ import annotations

import os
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


def in_terminal(project: Path, columns: int, **more: str) -> tuple[int, str]:
    """Run ``check`` in a terminal with this number of columns. Return the exit code and the text."""
    parent, child = pty.openpty()
    fcntl.ioctl(child, termios.TIOCSWINSZ, struct.pack("HHHH", 50, columns, 0, 0))
    process = subprocess.Popen(
        [sys.executable, "-m", "evalpin", "check"],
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


def in_pipe(project: Path, **more: str) -> tuple[int, str]:
    done = subprocess.run(
        [sys.executable, "-m", "evalpin", "check"],
        cwd=project,
        env=environ(**more),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    return done.returncode, done.stdout


def test_a_terminal_gets_the_picture_and_the_same_last_line(project: Path) -> None:
    code, text = in_terminal(project, 90, COLORTERM="truecolor")
    assert code == 0
    assert "\x1b[38;2;" in text
    assert "▀" in text
    assert text.split("\r\n")[-2:] == [RESULT, ""]


@pytest.mark.parametrize(
    ("columns", "more"),
    [
        (60, {"COLORTERM": "truecolor"}),
        (90, {}),
        (90, {"COLORTERM": "truecolor", "NO_COLOR": "1"}),
        (90, {"COLORTERM": "truecolor", "TERM": "dumb"}),
    ],
)
def test_other_terminals_get_the_text_of_a_pipe(
    project: Path, columns: int, more: dict[str, str]
) -> None:
    code, text = in_terminal(project, columns, **more)
    assert "\x1b" not in text
    assert (code, text.replace("\r\n", "\n")) == in_pipe(project)


def test_a_pipe_has_no_color_code(project: Path) -> None:
    code, text = in_pipe(project, COLORTERM="truecolor")
    assert code == 0
    assert "\x1b" not in text
    assert text.split("\n")[-2:] == [RESULT, ""]


def test_the_log_of_a_job_has_labels_and_a_plain_last_line(project: Path) -> None:
    code, text = in_pipe(project, GITHUB_ACTIONS="true")
    assert code == 0
    assert "\x1b[" in text
    assert text.split("\n")[-2:] == [RESULT, ""]
