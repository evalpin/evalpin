"""The ``check`` command: its arguments, its result, and its streams. The pipeline is replaced."""

from __future__ import annotations

import errno
import io
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import evalpin.run_check
from evalpin import cli
from evalpin.check_text import plain_lines
from evalpin.errors import Findings

if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (
            [],
            {
                "config": Path("evalpin.yaml"),
                "suites": [],
                "base_ref": None,
                "report_md": None,
                "report_json": None,
                "write_scores": False,
            },
        ),
        (
            [
                *["--config", "x.yaml", "--suite", "b", "--suite", "a"],
                *["--base-ref", "origin/main", "--report-md", "r.md"],
                *["--report-json", "r.json", "--write-scores"],
            ],
            {
                "config": Path("x.yaml"),
                "suites": ["b", "a"],
                "base_ref": "origin/main",
                "report_md": Path("r.md"),
                "report_json": Path("r.json"),
                "write_scores": True,
            },
        ),
    ],
)
def test_arguments_reach_the_pipeline(
    args: list[str], expected: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def run_check(**kwargs: object) -> Findings:
        seen.update(kwargs)
        return Findings()

    monkeypatch.setattr(evalpin.run_check, "run_check", run_check)
    assert cli.main(["check", *args]) == 0
    assert seen.pop("emit") is cli._write_stdout
    assert seen.pop("form") is plain_lines
    assert seen.pop("annotate") is None
    assert seen == expected


@pytest.mark.parametrize(("value", "annotates"), [("true", True), ("false", False), ("", False)])
def test_only_github_actions_gets_the_annotation(
    monkeypatch: pytest.MonkeyPatch, value: str, annotates: bool
) -> None:
    seen: dict[str, object] = {}

    def run_check(**kwargs: object) -> Findings:
        seen.update(kwargs)
        return Findings()

    monkeypatch.setattr(evalpin.run_check, "run_check", run_check)
    monkeypatch.setenv("GITHUB_ACTIONS", value)
    assert cli.main(["check"]) == 0
    assert seen["annotate"] is (cli._write_annotation if annotates else None)


@pytest.mark.parametrize(
    ("findings", "code"),
    [
        (Findings(), 0),
        (Findings(gate_failed=True), 1),
        (Findings(stale=True), 3),
        (Findings(score_file_mismatch=True), 3),
        (Findings(stale=True, gate_failed=True), 3),
    ],
)
def test_findings_become_the_exit_code(
    findings: Findings, code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(evalpin.run_check, "run_check", lambda **_kwargs: findings)
    assert cli.main(["check"]) == code


class _NoReader(io.TextIOBase):
    """A stdout whose reader has gone away, as in ``evalpin check | head -1``."""

    def write(self, s: str) -> int:
        del s
        raise BrokenPipeError(32, "Broken pipe")


def test_failed_gate_stays_a_failure_when_nobody_reads_stdout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run_check(*, emit: Callable[[str], None], **_kwargs: object) -> Findings:
        emit("suite qa (4 cases)")
        emit("result: exit 1 GATE_FAILED")
        return Findings(gate_failed=True)

    monkeypatch.setattr(evalpin.run_check, "run_check", run_check)
    monkeypatch.setattr(sys, "stdout", _NoReader())
    assert cli.main(["check"]) == 1
    sys.stdout.close()  # the null device


class _FailingStdout(io.TextIOBase):
    """A stdout with a real file number, and with one error for each write."""

    def __init__(self, fd: int, code: int) -> None:
        self._fd = fd
        self._code = code

    def fileno(self) -> int:
        return self._fd

    def write(self, s: str) -> int:
        del s
        raise OSError(self._code, os.strerror(self._code))


@pytest.mark.parametrize(
    ("windows", "pipe", "error", "same"),
    [
        (True, True, errno.EINVAL, True),  # Windows gives this error for a closed pipe
        (True, True, errno.ENOSPC, False),
        (True, False, errno.EINVAL, False),
        (False, True, errno.EINVAL, False),
    ],
)
@pytest.mark.parametrize("code", [0, 1, 3])
def test_only_a_closed_pipe_of_windows_makes_einval_harmless(
    windows: bool,
    pipe: bool,
    error: int,
    same: bool,
    code: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run_check(*, emit: Callable[[str], None], **_kwargs: object) -> Findings:
        emit("result")
        return Findings(gate_failed=code == 1, stale=code == 3)

    monkeypatch.setattr(evalpin.run_check, "run_check", run_check)
    monkeypatch.setattr(cli, "_WINDOWS", windows)
    ends = os.pipe() if pipe else (os.open(tmp_path / "out", os.O_WRONLY | os.O_CREAT),)
    try:
        monkeypatch.setattr(sys, "stdout", _FailingStdout(ends[-1], error))
        assert cli.main(["check"]) == (code if same else 2)
        sys.stdout.close()  # the null device
    finally:
        for fd in ends:
            os.close(fd)
