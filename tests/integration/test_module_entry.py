"""``python -m evalpin --version`` runs in a separate process."""

from __future__ import annotations

import os
import shutil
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


@pytest.mark.parametrize(
    ("args", "file", "old", "new", "code"),
    [
        (["--help"], "evalpin.yaml", "", "", 0),
        (["check"], "evalpin.yaml", "", "", 0),
        (["check"], "evalpin.yaml", "min: 0.7", "min: 0.8", 1),
        (["check"], "cases/qa.jsonl", "France", "Spain", 3),
    ],
    ids=["help", "ok", "gate-failed", "stale"],
)
def test_python_dash_m_into_a_closed_pipe_keeps_the_exit_code(
    args: list[str], file: str, old: str, new: str, code: int, tmp_path: Path
) -> None:
    project = tmp_path / "project"
    shutil.copytree(Path(__file__).parents[2] / "examples/quickstart", project)
    text = (project / file).read_text(encoding="utf-8")
    assert old in text
    (project / file).write_text(text.replace(old, new) if old else text, encoding="utf-8")
    env = {name: value for name, value in os.environ.items() if name != "GITHUB_BASE_REF"}
    command = [sys.executable, "-m", "evalpin"]
    if code == 1:  # the score file has the new `min` too, or `check` gives exit 3
        subprocess.run([*command, "record"], cwd=project, env=env, check=False, timeout=60)  # noqa: S603
    read_end, write_end = os.pipe()
    os.close(read_end)  # the reader is gone before the child writes
    try:
        result = subprocess.run(  # noqa: S603 - fixed command, arguments come from the tests
            [*command, *args],
            cwd=project,
            env=env,
            stdout=write_end,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=60,
        )
    finally:
        os.close(write_end)
    assert result.returncode == code, result.stderr
    assert "Traceback" not in result.stderr
    assert "error: " not in result.stderr


@pytest.mark.parametrize("args", [["--version"], ["--help"], ["check"], ["record"]])
def test_python_dash_m_stdout_on_a_full_disk_exits_2(args: list[str], tmp_path: Path) -> None:
    """It is not a bug of evalpin, so no message says that. The job summary does not say it too."""
    full = Path("/dev/full")
    if not full.exists():
        pytest.skip("no /dev/full on this system")
    project = tmp_path / "project"
    shutil.copytree(Path(__file__).parents[2] / "examples/quickstart", project)
    summary = tmp_path / "summary.md"
    with full.open("wb") as stdout:
        result = subprocess.run(  # noqa: S603 - fixed command, arguments come from the tests
            [sys.executable, "-m", "evalpin", *args],
            cwd=project,
            env={**os.environ, "GITHUB_STEP_SUMMARY": str(summary)},
            stdout=stdout,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=60,
        )
    line = (
        "error: cannot write to the standard output. No space left on device. "
        "Make free space, or send the output to a different place.\n"
    )
    assert (result.returncode, result.stderr) == (2, line)
    if args == ["check"]:
        text = summary.read_text(encoding="utf-8")
        assert text.startswith("## evalpin check: exit 2 USAGE_ERROR\n")
        assert line in text


@pytest.mark.parametrize("full_disk", [True, False])
@pytest.mark.parametrize(
    ("args", "code"),
    [
        (["check", "--config", "missing.yaml"], 2),
        (["--verbose", "record", "--config", "missing.yaml"], 2),
        (["nonsense"], 2),
        (["check"], 0),
    ],
)
def test_a_stderr_that_takes_no_text_keeps_the_exit_code(
    args: list[str], code: int, tmp_path: Path, *, full_disk: bool
) -> None:
    """Python flushes stderr at its end too. An error there would give exit 120."""
    project = tmp_path / "project"
    shutil.copytree(Path(__file__).parents[2] / "examples/quickstart", project)
    if full_disk:
        if not Path("/dev/full").exists():
            pytest.skip("no /dev/full on this system")
        stderr = os.open("/dev/full", os.O_WRONLY)
    else:
        read_end, stderr = os.pipe()
        os.close(read_end)
    try:
        result = subprocess.run(  # noqa: S603 - fixed command, arguments come from the tests
            [sys.executable, "-m", "evalpin", *args],
            cwd=project,
            env={name: value for name, value in os.environ.items() if name != "GITHUB_BASE_REF"},
            stdout=subprocess.DEVNULL,
            stderr=stderr,
            check=False,
            timeout=60,
        )
    finally:
        os.close(stderr)
    assert result.returncode == code


def _script() -> Path:
    script = Path(sys.executable).parent / ("evalpin.exe" if sys.platform == "win32" else "evalpin")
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
    assert result.stdout == f"evalpin {version('evalpin')}{os.linesep}".encode()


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
