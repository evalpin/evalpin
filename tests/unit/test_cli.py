"""The CLI shell: help, version, exit codes, one error line form, and no traceback."""

from __future__ import annotations

import ast
import contextlib
import errno
import io
import signal
import subprocess
import sys
import threading
import traceback
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import pytest
import typer
from typer._click.exceptions import ClickException

import evalpin.run_check
from evalpin import cli, errors

if TYPE_CHECKING:
    from collections.abc import Callable

ISSUES_URL = "https://github.com/evalpin/evalpin/issues"
CANARY = "sk-canary-0123456789abcdef01234567"
BOX_CHARS = "┌┐└┘│─╭╮╰╯┃━"
LATER_FLAGS = ["--write-scores", "--verbose"]


def _replace_check(monkeypatch: pytest.MonkeyPatch, action: Callable[[], object]) -> None:
    """Replace the pipeline of ``check``. The command finds it at call time."""

    def run_check(**_kwargs: object) -> object:
        return action()

    monkeypatch.setattr(evalpin.run_check, "run_check", run_check)


def _inject(monkeypatch: pytest.MonkeyPatch, exc: BaseException) -> None:
    def action() -> NoReturn:
        raise exc

    _replace_check(monkeypatch, action)


# ---------------------------------------------------------------- version and help


def test_version_prints_the_package_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--version"]) == 0
    captured = capsys.readouterr()
    assert captured.out == f"evalpin {version('evalpin')}\n"
    assert captured.err == ""


def test_version_and_help_work_with_a_registered_secret(
    capsys: pytest.CaptureFixture[str],
) -> None:
    errors.register_secret(CANARY)
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out == f"evalpin {version('evalpin')}\n"
    assert cli.main(["--help"]) == 0
    captured = capsys.readouterr()
    assert "A pull-request gate for LLM changes" in captured.out
    assert "check" in captured.out
    assert captured.err == ""


def test_registered_value_error_does_not_change_the_exit_code(
    capsys: pytest.CaptureFixture[str],
) -> None:
    errors.register_secret("error")
    assert cli.main(["--no-such-flag"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("***: ")
    assert "error" not in captured.err


def test_short_version_flag_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    # 02 section 5.1 names only --version
    assert cli.main(["-V"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")
    assert captured.err.endswith(" Run `evalpin --help`.\n")


def test_main_reads_sys_argv_when_argv_is_none(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["evalpin", "--version"])
    assert cli.main() == 0
    assert capsys.readouterr().out == f"evalpin {version('evalpin')}\n"


def test_help_lists_the_commands_in_plain_text(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "check" in out
    assert "record" in out
    assert "A pull-request gate for LLM changes" in out
    assert not any(char in out for char in BOX_CHARS)


@pytest.mark.parametrize(
    ("command", "wanted", "unwanted"),
    [
        (
            "check",
            ["--config", "--suite", "--base-ref", "--report-md", "--report-json"],
            ["--max-cost", "--max-calls", "--all", "--dry-run", "--prune"],
        ),
        (
            "record",
            ["--config", "--suite", "--max-cost", "--max-calls", "--all", "--dry-run", "--prune"],
            ["--base-ref", "--report-md", "--report-json"],
        ),
    ],
)
def test_command_help_lists_only_the_v0_1_0_flags(
    command: str, wanted: list[str], unwanted: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([command, "--help"]) == 0
    out = capsys.readouterr().out
    for flag in wanted:
        assert flag in out
    for flag in [*unwanted, *LATER_FLAGS]:
        assert flag not in out
    assert not any(char in out for char in BOX_CHARS)


# ---------------------------------------------------------------- usage errors


def test_no_arguments_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: ")
    assert "missing command" in err
    assert err.count("\n") == 1


@pytest.mark.parametrize(
    ("args", "help_hint"),
    [
        (["nonsense"], "Run `evalpin --help`."),
        (["--bogus"], "Run `evalpin --help`."),
        (["check", "--bogus"], "Run `evalpin check --help`."),
        (["record", "--max-calls", "0"], "Run `evalpin record --help`."),
        (["record", "--max-calls", "x"], "Run `evalpin record --help`."),
        (["check", "--config"], "Run `evalpin check --help`."),
        (["record", "--config"], "Run `evalpin record --help`."),
        (["init", "--force"], "Run `evalpin init --help`."),
        (["init", "a", "b"], "Run `evalpin init --help`."),
    ],
)
def test_bad_command_line_gives_exit_2_in_one_line(
    args: list[str], help_hint: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(args) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")
    assert captured.err.endswith(f" {help_hint}\n")
    assert captured.err.count("\n") == 1
    assert "Traceback" not in captured.err


def test_unknown_command_names_the_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["nonsense"]) == 2
    assert "no such command 'nonsense'" in capsys.readouterr().err


# ---------------------------------------------------------------- injected errors


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (errors.UsageError("bad input"), 2),
        (errors.BudgetExceeded("spend cap reached"), 4),
        (errors.ProviderFailure("provider call failed", cause=RuntimeError("down")), 5),
    ],
)
def test_evalpin_errors_map_to_their_exit_code(
    exc: errors.EvalpinError,
    code: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _inject(monkeypatch, exc)
    assert cli.main(["check"]) == code
    captured = capsys.readouterr()
    assert captured.err == "\n".join(errors.error_lines(exc)) + "\n"
    assert captured.err.startswith("error: ")
    assert "Traceback" not in captured.err


def test_config_error_prints_one_line_for_each_issue_in_order(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    issues = [
        errors.ConfigIssue(
            file="evalpin.yaml",
            path="suites[0].graders[1].id",
            problem='duplicate id "exact-answer". Use a unique id.',
        ),
        errors.ConfigIssue(file="cases/qa.jsonl", path="line 7", problem="invalid JSON"),
    ]
    _inject(monkeypatch, errors.ConfigError(issues))
    assert cli.main(["check"]) == 2
    assert capsys.readouterr().err == (
        'error: evalpin.yaml: suites[0].graders[1].id: duplicate id "exact-answer". '
        "Use a unique id.\n"
        "error: cases/qa.jsonl: line 7: invalid JSON\n"
    )


def test_unexpected_exception_exits_70_without_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _inject(monkeypatch, RuntimeError("boom"))
    assert cli.main(["check"]) == 70
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("internal error: RuntimeError: boom.")
    assert ISSUES_URL in captured.err
    assert "Traceback" not in captured.err
    assert captured.err.count("\n") == 1


def test_system_exit_from_a_library_exits_70(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _inject(monkeypatch, SystemExit(3))
    assert cli.main(["check"]) == 70
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("internal error: SystemExit: 3.")
    assert "This is a bug in evalpin" in captured.err
    assert captured.err.count("\n") == 1


def test_click_exception_without_a_context_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _inject(monkeypatch, ClickException("bad thing"))
    assert cli.main(["check"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "error: bad thing. Run `evalpin check --help`.\n"


@pytest.mark.parametrize(
    ("args", "command_path"),
    [
        ([], "evalpin"),
        (["nonsense"], "evalpin"),
        (["--config", "check"], "evalpin"),
        (["check", "--config"], "evalpin check"),
        (["record"], "evalpin record"),
    ],
)
def test_help_hint_without_a_context_names_the_first_argument_if_it_is_a_command(
    args: list[str], command_path: str
) -> None:
    error = cli._from_click_error(ClickException("bad thing"), args)
    assert error.fix == f"Run `{command_path} --help`."


def test_bare_evalpin_error_prints_the_internal_error_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _inject(monkeypatch, errors.EvalpinError("x"))
    assert cli.main(["check"]) == 70
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"internal error: EvalpinError: x. This is a bug in evalpin. Report it at {ISSUES_URL}.\n"
    )
    assert captured.err.count("\n") == 1


def test_error_with_every_part_empty_prints_unknown_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _inject(monkeypatch, errors.UsageError(""))
    assert cli.main(["check"]) == 2
    assert capsys.readouterr().err == "error: unknown error.\n"


def test_bad_str_of_an_unexpected_error_still_exits_70(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class BadStrError(Exception):
        def __str__(self) -> str:
            raise RuntimeError("boom")

    _inject(monkeypatch, BadStrError())
    assert cli.main(["check"]) == 70
    assert capsys.readouterr().err.startswith("internal error: BadStrError. This is a bug")


def test_escape_character_in_an_argument_is_shown_as_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["\x1b[31mred"]) == 2
    err = capsys.readouterr().err
    assert "\\x1b[31mred" in err
    assert "\x1b" not in err
    assert err.count("\n") == 1


# ---------------------------------------------------------------- interrupts


def test_sigint_exits_130_reports_once_and_restores_the_handler(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def action() -> NoReturn:
        signal.raise_signal(signal.SIGINT)  # on Windows, os.kill ends the process
        raise AssertionError("the SIGINT handler must raise KeyboardInterrupt")  # pragma: no cover

    _replace_check(monkeypatch, action)
    before = signal.getsignal(signal.SIGINT)
    assert cli.main(["check"]) == errors.INTERRUPTED_EXIT_CODE == 130
    assert signal.getsignal(signal.SIGINT) is before
    err = capsys.readouterr().err
    assert err == "interrupted\n"
    assert "Traceback" not in err


@pytest.mark.parametrize("exc", [KeyboardInterrupt(), typer.Abort()])
def test_interrupt_without_the_handler_is_reported_once(
    exc: BaseException, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _inject(monkeypatch, exc)
    assert cli.main(["check"]) == 130
    assert capsys.readouterr().err == "interrupted\n"


def test_handler_is_not_installed_outside_the_main_thread() -> None:
    results: list[int] = []
    before = signal.getsignal(signal.SIGINT)
    worker = threading.Thread(target=lambda: results.append(cli.main(["--version"])))
    worker.start()
    worker.join(timeout=30)
    assert results == [0]
    assert signal.getsignal(signal.SIGINT) is before


# ---------------------------------------------------------------- broken pipe


class _BrokenStdout(io.TextIOBase):
    """A stdout whose reader has gone away. ``gone`` is set to False before the test ends."""

    gone = True
    fail_write = True

    def write(self, s: str) -> int:
        if self.fail_write:
            raise BrokenPipeError(32, "Broken pipe")
        return len(s)

    def flush(self) -> None:
        if self.gone:
            raise BrokenPipeError(32, "Broken pipe")


def test_broken_pipe_on_stdout_keeps_the_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = _BrokenStdout()
    monkeypatch.setattr(sys, "stdout", broken)
    assert cli.main(["--version"]) == 0
    broken.gone = False
    replacement = sys.stdout
    assert not isinstance(replacement, _BrokenStdout)
    replacement.write("later writes go to the null device\n")
    replacement.close()


def test_broken_pipe_on_the_flush_of_stdout_keeps_the_exit_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = _BrokenStdout()
    broken.fail_write = False
    monkeypatch.setattr(sys, "stdout", broken)
    assert cli.main(["--version"]) == 0
    broken.gone = False
    sys.stdout.close()


@pytest.mark.parametrize("argv", [["--help"], ["check", "--help"], ["record", "--help"]])
@pytest.mark.parametrize("fail_write", [True, False])
def test_broken_pipe_during_help_returns_0(
    argv: list[str], fail_write: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    # typer catches the EPIPE of its own output and calls sys.exit(1). The EPIPE passes the
    # stdout proxy (write or flush), so main knows that stdout is the broken stream: exit 0.
    broken = _BrokenStdout()
    broken.fail_write = fail_write
    monkeypatch.setattr(sys, "stdout", broken)
    assert cli.main(argv) == 0
    broken.gone = False


def test_stdout_is_restored_after_main(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stream)
    assert cli.main(["--version"]) == 0
    assert sys.stdout is stream
    assert stream.getvalue() == f"evalpin {version('evalpin')}\n"


# Windows gives EINVAL for a pipe that is closed.
_PIPE_ERROR = "OSError" if sys.platform == "win32" else "BrokenPipeError"


def _epipe_to_a_dead_child() -> NoReturn:
    """Write 100 KB to a child that has already exited. This raises ``_PIPE_ERROR``."""
    child = subprocess.Popen([sys.executable, "-c", "pass"], stdin=subprocess.PIPE)
    assert child.stdin is not None
    child.wait(timeout=60)
    try:
        child.stdin.write(b"x" * 100_000)
        child.stdin.flush()
    finally:
        with contextlib.suppress(OSError):
            child.stdin.close()
    raise AssertionError("the write must fail")  # pragma: no cover


def test_broken_pipe_to_a_child_process_is_an_internal_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The review probe: typer turns this EPIPE into SystemExit(1). Stdout is fine, so not 0.
    _replace_check(monkeypatch, _epipe_to_a_dead_child)
    assert cli.main(["check"]) == 70
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"internal error: {_PIPE_ERROR}")
    assert "SystemExit" not in captured.err
    assert captured.err.count("\n") == 1


@pytest.mark.parametrize("fail_write", [True, False])
def test_dead_child_after_a_broken_stdout_is_an_internal_error_not_a_pass(
    fail_write: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # "evalpin check | head -1", and then a pipe to a child process breaks. The first EPIPE
    # (stdout) is handled and must not turn the second one into a pass.
    broken = _BrokenStdout()
    broken.fail_write = fail_write

    def action() -> NoReturn:
        cli._write_stdout("a line of the report")
        _epipe_to_a_dead_child()

    monkeypatch.setattr(sys, "stdout", broken)
    _replace_check(monkeypatch, action)
    assert cli.main(["check"]) == 70
    broken.gone = False
    sys.stdout.close()  # the null device
    assert capsys.readouterr().err.startswith(f"internal error: {_PIPE_ERROR}")


def test_epipe_raised_by_a_command_is_an_internal_error_not_a_pass(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _inject(monkeypatch, BrokenPipeError(errno.EPIPE, "Broken pipe"))
    assert cli.main(["check"]) == 70
    assert capsys.readouterr().err.startswith("internal error: BrokenPipeError")


class _FullStdout(io.TextIOBase):
    """A stdout on a full disk. ``failing`` is set to False before the test ends."""

    failing = True

    def write(self, s: str) -> int:
        del s
        raise OSError(errno.ENOSPC, "No space left on device")

    def flush(self) -> None:
        if self.failing:
            raise OSError(errno.ENOSPC, "No space left on device")


def test_stdout_write_failure_other_than_epipe_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    full = _FullStdout()
    monkeypatch.setattr(sys, "stdout", full)
    assert cli.main(["--version"]) == 2
    captured = capsys.readouterr()
    assert captured.err == (
        "error: cannot write to the standard output. No space left on device. "
        "Make free space, or send the output to a different place.\n"
    )
    # stdout now points at the null device, so the flush at exit cannot fail
    replacement = sys.stdout
    assert replacement is not full
    full.failing = False
    replacement.write("later writes go to the null device\n")
    replacement.flush()
    replacement.close()


def test_safe_text_redacts_before_it_escapes_a_command() -> None:
    """Else the escaped key is different from the registered key, and the output shows it."""
    key = "made-up::value::of-this-test"
    errors.register_secret(key)
    try:
        assert cli._safe_text(f"a {key} ##[group]b") == "a *** ##\\[group]b"
    finally:
        errors.clear_secrets()


def test_os_error_that_is_not_from_stdout_stays_a_bug(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(**_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("evalpin.run_check.run_check", broken)
    assert cli.main(["check"]) == 70
    assert capsys.readouterr().err.startswith("internal error: OSError: [Errno 28] No space left")


def test_all_command_output_goes_through_write_stdout() -> None:
    # The rule behind the broken-pipe logic of _run_app: no module calls echo or secho.
    source_dir = Path(cli.__file__).parent
    files = sorted(source_dir.glob("*.py"))
    assert source_dir / "cli.py" in files
    found = {
        f"{path.name}:{line}"
        for path in files
        for line in _echo_calls(path.read_text(encoding="utf-8"))
    }
    assert not found, f"use cli._write_stdout, not echo or secho: {sorted(found)}"


def _echo_calls(source: str) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name in {"echo", "secho"}:
                lines.append(node.lineno)
    return lines


def test_the_echo_scan_finds_calls() -> None:
    sample = "import typer\nfrom click import echo\ntyper.echo('a')\necho('b')\nx.secho('c')\n"
    assert _echo_calls(sample) == [3, 4, 5]
    assert _echo_calls("print_line('a')\n_write_stdout('b')\n") == []


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (BrokenPipeError(errno.EPIPE, "Broken pipe"), True),
        (OSError(errno.EPIPE, "Broken pipe"), True),
        (OSError(errno.ENOENT, "No such file"), False),
        (RuntimeError("x"), False),
        (None, False),
    ],
)
def test_broken_pipe_test_accepts_only_epipe(exc: BaseException | None, expected: bool) -> None:
    assert cli._is_broken_pipe(exc) is expected


# ---------------------------------------------------------------- command results


def test_integer_result_of_a_command_is_the_exit_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = typer.Typer()

    @other.command()
    def go() -> int:
        return 3

    monkeypatch.setattr(cli, "app", other)
    assert cli.main([]) == 3


# ---------------------------------------------------------------- secrets and encoding


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (errors.UsageError(f"bad key {CANARY}", where=CANARY, why=CANARY, fix=CANARY), 2),
        (errors.ConfigError([errors.ConfigIssue("evalpin.yaml", "key", f"bad {CANARY}")]), 2),
        (RuntimeError(f"boom {CANARY}"), 70),
        (RuntimeError("x" * 195 + CANARY), 70),
    ],
)
def test_no_output_holds_a_registered_secret(
    exc: BaseException,
    code: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    errors.register_secret(CANARY)
    _inject(monkeypatch, exc)
    assert cli.main(["check"]) == code
    captured = capsys.readouterr()
    assert CANARY not in captured.out
    assert CANARY not in captured.err
    assert "sk-canary" not in captured.err
    assert captured.out == ""
    assert captured.err.startswith("error: " if code == 2 else "internal error: ")


def test_write_stdout_redacts(capsys: pytest.CaptureFixture[str]) -> None:
    errors.register_secret(CANARY)
    cli._write_stdout(f"key is Bearer {CANARY} and {CANARY}")
    assert capsys.readouterr().out == "key is *** and ***\n"


def test_write_stderr_redacts(capsys: pytest.CaptureFixture[str]) -> None:
    errors.register_secret(CANARY)
    cli._write_stderr(f"interrupted {CANARY}")
    assert capsys.readouterr().err == "interrupted ***\n"


def test_write_stdout_shows_a_lone_surrogate_as_text(capsys: pytest.CaptureFixture[str]) -> None:
    cli._write_stdout("a\udcffb")
    assert capsys.readouterr().out == "a\\udcffb\n"


def test_write_stderr_shows_a_lone_surrogate_as_text(capsys: pytest.CaptureFixture[str]) -> None:
    cli._write_stderr("a\udcffb")
    assert capsys.readouterr().err == "a\\udcffb\n"


@pytest.mark.parametrize(
    ("encoding", "shown"),
    [
        ("ascii", "caf\\xe9 \\u65e5 \\U0001f600"),
        ("latin-1", "caf\u00e9 \\u65e5 \\U0001f600"),
        ("cp1252", "caf\u00e9 \\u65e5 \\U0001f600"),
        ("utf-8", "caf\u00e9 \u65e5 \U0001f600"),
    ],
)
def test_character_that_stdout_cannot_print_is_escaped(
    monkeypatch: pytest.MonkeyPatch, encoding: str, shown: str
) -> None:
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding=encoding, newline="\n"))

    def run_check(*, emit: Callable[[str], None], **_kwargs: object) -> errors.Findings:
        emit("caf\u00e9 \u65e5 \U0001f600")
        return errors.Findings()

    monkeypatch.setattr(evalpin.run_check, "run_check", run_check)
    assert cli.main(["check"]) == 0
    assert raw.getvalue().decode(encoding) == f"{shown}\n"


def test_lone_surrogate_in_an_error_keeps_the_exit_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _inject(monkeypatch, errors.UsageError("bad path", where="dir/a\udcffb"))
    assert cli.main(["check"]) == 2
    assert capsys.readouterr().err == "error: dir/a\\udcffb: bad path.\n"


def test_usage_error_text_keeps_a_capital_letter_before_a_capital_letter() -> None:
    assert cli._lower_first("No such option") == "no such option"
    assert cli._lower_first("URL is bad") == "URL is bad"
    assert cli._lower_first("x") == "x"


# ---------------------------------------------------------------- safe streams


def _command(monkeypatch: pytest.MonkeyPatch, action: Callable[[], object]) -> None:
    """Replace the app, so that ``main`` runs the action."""

    def app(**_kwargs: object) -> int:
        action()
        return 0

    monkeypatch.setattr(cli, "app", app)


@pytest.mark.parametrize(
    "action",
    [
        lambda: sys.stdout.write(f"key {CANARY}\n"),
        lambda: sys.stdout.writelines(["key ", CANARY, "\n"]),
        lambda: (sys.stdout.write("key " + CANARY[:9]), sys.stdout.write(CANARY[9:] + "\n")),
        lambda: sys.stdout.write(f"key {CANARY}"),
    ],
)
def test_direct_write_to_stdout_is_redacted(
    action: Callable[[], object],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    errors.register_secret(CANARY)
    _command(monkeypatch, action)
    assert cli.main([]) == 0
    assert capsys.readouterr().out.rstrip("\n") == "key ***"


def test_traceback_on_stderr_is_redacted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # tests/integration/test_redacted_streams.py covers warnings, logs and the hooks of Python
    errors.register_secret(CANARY)
    _command(monkeypatch, lambda: traceback.print_exception(ValueError(f"bad {CANARY}")))
    assert cli.main([]) == 0
    assert capsys.readouterr().err == "ValueError: bad ***\n"


def test_closed_streams_do_not_change_the_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    # Python sets a standard stream to None when its file descriptor is closed.
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert cli.main(["--version"]) == 0
    assert cli.main(["nonsense"]) == 2


def test_run_keeps_the_safe_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    stdout, stderr = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)
    monkeypatch.setattr(sys, "argv", ["evalpin", "--version"])
    assert cli.run() == 0
    errors.register_secret(CANARY)
    sys.stdout.write(f"late {CANARY}\n")
    sys.stderr.write(f"late {CANARY}\n")
    assert stdout.getvalue() == f"evalpin {version('evalpin')}\nlate ***\n"
    assert stderr.getvalue() == "late ***\n"
