"""``python -m evalpin --version`` runs in a separate process."""

from __future__ import annotations

import os
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest

import evalpin


def test_python_dash_m_prints_the_version() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "evalpin", "--version"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"evalpin {evalpin.__version__}\n"


def _run_module(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed command, arguments come from the tests
        [sys.executable, "-m", "evalpin", *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_python_dash_m_help_exits_0() -> None:
    result = _run_module("--help")
    assert result.returncode == 0, result.stderr
    assert "check" in result.stdout
    assert "record" in result.stdout


def test_python_dash_m_unknown_command_exits_2_without_traceback() -> None:
    result = _run_module("nonsense")
    assert result.returncode == 2
    assert result.stderr.startswith("error: ")
    assert "Traceback" not in result.stderr


def test_python_dash_m_help_into_a_closed_pipe_exits_0() -> None:
    read_end, write_end = os.pipe()
    os.close(read_end)  # the reader is gone before the child writes
    try:
        result = subprocess.run(
            [sys.executable, "-m", "evalpin", "--help"],
            stdout=write_end,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=60,
        )
    finally:
        os.close(write_end)
    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr


def test_python_dash_m_stdout_on_a_full_disk_exits_70() -> None:
    full = Path("/dev/full")
    if not full.exists():
        pytest.skip("no /dev/full on this system")
    with full.open("wb") as stdout:
        result = subprocess.run(
            [sys.executable, "-m", "evalpin", "--version"],
            stdout=stdout,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=60,
        )
    assert result.returncode == 70, result.stderr
    assert "internal error" in result.stderr
    assert "Exception ignored" not in result.stderr
    assert "Traceback" not in result.stderr


def _script() -> Path:
    script = Path(sys.executable).parent / "evalpin"
    if not script.exists():
        pytest.skip("the evalpin console script is not installed next to the interpreter")
    return script


def test_console_script_prints_the_version_bytes() -> None:
    result = subprocess.run(  # noqa: S603 - the installed script, fixed arguments
        [str(_script()), "--version"],
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"evalpin {version('evalpin')}\n".encode()


def test_console_script_unknown_command_exits_2() -> None:
    result = subprocess.run(  # noqa: S603 - the installed script, fixed arguments
        [str(_script()), "nonsense"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 2
    assert result.stderr.startswith("error: ")
