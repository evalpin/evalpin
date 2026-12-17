"""Command-line shell of evalpin: the typer app, the top-level handler, and exit codes.

Exit codes are the public contract of evalpin (02 section 5.7). Every outcome of ``main``
maps to one code, every error prints in the one line form of ``evalpin.errors``, and no
Python traceback reaches the user (03 sections 8.3 to 8.5).
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
import signal
import sys
import threading
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, TextIO, cast

import typer
from rich.console import Console
from typer._click.exceptions import ClickException  # private: typer 0.29.3 does not export it

from evalpin import __version__, errors

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import FrameType

_PROG_NAME = "evalpin"
_INTERRUPTED_TEXT = "interrupted"
_CONFIG = Path("evalpin.yaml")
_COMMANDS = ("check", "record")

app = typer.Typer(
    name=_PROG_NAME,
    help="A pull-request gate for LLM changes: replay pinned recordings with zero provider calls.",
    add_completion=False,
    pretty_exceptions_enable=False,
    rich_markup_mode=None,
)


# ---------------------------------------------------------------- output


class _PlainConsole(Console):
    """A console that lets BrokenPipeError out. Rich would raise SystemExit(1), which is GATE_FAILED."""

    def on_broken_pipe(self) -> None:
        raise BrokenPipeError


def _console(*, stderr: bool) -> Console:
    """Return a plain console. It has no file, so it finds sys.stdout or sys.stderr at write time."""
    return _PlainConsole(markup=False, highlight=False, emoji=False, soft_wrap=True, stderr=stderr)


def _write_stdout(text: str) -> None:
    """Write one line to stdout. A closed pipe never changes the exit code (03 section 8.3)."""
    try:
        _console(stderr=False).print(text)
    except BrokenPipeError:
        _redirect_stdout_to_devnull()
    except OSError:
        # A full disk is a real failure (exit 70). Point stdout at the null device first, so
        # the flush of the interpreter at exit cannot fail again and change the code to 120.
        _redirect_stdout_to_devnull()
        raise


def _write_stderr(text: str) -> None:
    """Write one line to stderr. A closed stderr is ignored."""
    with contextlib.suppress(BrokenPipeError):
        _console(stderr=True).print(text)


def _redirect_stdout_to_devnull() -> None:
    """Point stdout at os.devnull, so later writes and the flush at exit do not fail."""
    broken = sys.stdout
    devnull = os.fdopen(os.open(os.devnull, os.O_WRONLY), "w")
    sys.stdout = devnull
    with contextlib.suppress(AttributeError, OSError, ValueError):
        os.dup2(devnull.fileno(), broken.fileno())


# ---------------------------------------------------------------- commands


def _version_callback(value: bool) -> None:
    if value:
        _write_stdout(f"{_PROG_NAME} {__version__}")
        raise typer.Exit


@app.callback()
def _root(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Print the version and exit.",
        ),
    ] = False,
) -> None:
    """Root command. It only owns the global options."""
    del version  # the callback of the option did the work


@app.command()
def check(
    config: Annotated[
        Path, typer.Option("--config", metavar="PATH", help="Config file.")
    ] = _CONFIG,
    suite: Annotated[
        list[str] | None,
        typer.Option(
            "--suite",
            metavar="NAME",
            help="Check only this suite. Repeat the flag for more suites.",
        ),
    ] = None,
    base_ref: Annotated[
        str | None,
        typer.Option("--base-ref", metavar="REF", help="Git ref of the base branch."),
    ] = None,
    report_md: Annotated[
        Path | None,
        typer.Option("--report-md", metavar="PATH", help="Write the Markdown report."),
    ] = None,
) -> int:
    """Replay recordings, verify them, and apply the gate. This is the CI command."""
    # Import here, so that --version and --help do not load the check pipeline.
    from evalpin.run_check import run_check

    findings = run_check(
        config=config,
        suites=suite or [],
        base_ref=base_ref,
        report_md=report_md,
        emit=_write_stdout,
    )
    return int(errors.exit_code(findings))  # main() returns the result of the command


def _parse_max_cost(text: str) -> Decimal:
    """Parse the spend cap. Only plain decimal digits: ``Decimal`` also takes "NaN" and "1_5"."""
    if re.fullmatch(r"[0-9]+(\.[0-9]+)?", text) and (cost := Decimal(text)) > 0:
        return cost
    raise errors.CliUsageError(
        f'invalid value "{text}" for --max-cost',
        fix="Use a number of US dollars above 0, for example --max-cost 1.50.",
    )


@app.command()
def record(
    config: Annotated[
        Path, typer.Option("--config", metavar="PATH", help="Config file.")
    ] = _CONFIG,
    suite: Annotated[
        list[str] | None,
        typer.Option(
            "--suite",
            metavar="NAME",
            help="Record only this suite. Repeat the flag for more suites.",
        ),
    ] = None,
    max_cost: Annotated[
        str | None,
        typer.Option("--max-cost", metavar="USD", help="Spend cap for this run."),
    ] = None,
    max_calls: Annotated[
        int | None,
        typer.Option("--max-calls", metavar="N", min=1, help="Call cap for this run."),
    ] = None,
) -> None:
    """Call providers for stale or missing recordings. Write recordings and scores."""
    cost = None if max_cost is None else _parse_max_cost(max_cost)
    # Import here, so that --version, --help and check do not load the record pipeline.
    from evalpin.run_record import run_record

    run_record(
        config=config,
        suites=suite or [],
        max_cost=cost,
        max_calls=max_calls,
        environ=os.environ,
        emit=_write_stdout,
    )


# ---------------------------------------------------------------- top-level handler


@dataclass(slots=True)
class _Run:
    """State of one call of main."""

    interrupt_reported: bool = False
    stdout_error: OSError | None = None  # the last EPIPE that stdout raised


class _StdoutProxy:
    """A stdout that keeps its last EPIPE. All other attributes are the ones of the real stream.

    Typer turns an EPIPE on any stream into SystemExit(1). Main compares the error that typer
    converted with the kept one. The same error means that stdout broke (exit code unchanged).
    Another error means that another stream broke (a bug: exit 70). A flag "stdout broke" is
    not enough: it stays set, and then a later EPIPE of a child process gave exit 0.
    """

    def __init__(self, stream: TextIO, run: _Run) -> None:
        self._stream = stream
        self._run = run

    def __getattr__(self, name: str) -> object:
        return getattr(self._stream, name)

    def _mark(self, exc: OSError) -> None:
        if _is_broken_pipe(exc):
            self._run.stdout_error = exc

    def write(self, s: str) -> int:
        try:
            return self._stream.write(s)
        except OSError as exc:
            self._mark(exc)
            raise

    def flush(self) -> None:
        try:
            self._stream.flush()
        except OSError as exc:
            self._mark(exc)
            raise


def _lower_first(message: str) -> str:
    """Lower-case the first letter when the second letter is lower case ("No such" -> "no such")."""
    if len(message) > 1 and message[0].isupper() and message[1].islower():
        return message[0].lower() + message[1:]
    return message


def _from_click_error(exc: ClickException, args: list[str]) -> errors.CliUsageError:
    """Turn a click error into exit 2. Only UsageError has a ``ctx``; others get the root help.

    Without a context, or with the root context, the help is the one of the command that is
    the first argument, when it is a known command.
    """
    ctx = getattr(exc, "ctx", None)
    if ctx is not None and ctx.parent is not None:
        command_path = ctx.command_path
    elif args and args[0] in _COMMANDS:
        command_path = f"{_PROG_NAME} {args[0]}"
    else:
        command_path = _PROG_NAME
    return errors.CliUsageError(
        _lower_first(exc.format_message()), fix=f"Run `{command_path} --help`."
    )


def _report(exc: errors.EvalpinError) -> int:
    if exc.exit_code == errors.ExitCode.INTERNAL_ERROR:
        # a bare EvalpinError is a bug: print the bug-report line (03 section 8.5)
        _write_stderr(errors.internal_error_line(exc))
        return int(exc.exit_code)
    for line in errors.error_lines(exc):
        _write_stderr(line)
    return int(exc.exit_code)


def _report_internal(exc: BaseException) -> int:
    _write_stderr(errors.internal_error_line(exc))
    return int(errors.ExitCode.INTERNAL_ERROR)


def _is_broken_pipe(exc: BaseException | None) -> bool:
    return isinstance(exc, BrokenPipeError) or (
        isinstance(exc, OSError) and exc.errno == errno.EPIPE
    )


def _report_interrupt(run: _Run) -> int:
    if not run.interrupt_reported:
        run.interrupt_reported = True
        _write_stderr(_INTERRUPTED_TEXT)
    return errors.INTERRUPTED_EXIT_CODE


def _install_sigint_handler(
    run: _Run,
) -> Callable[[int, FrameType | None], object] | int | None:
    """Install the SIGINT handler (main thread only). Return the old handler, or None."""
    if threading.current_thread() is not threading.main_thread():
        return None

    def handler(signum: int, frame: FrameType | None) -> None:
        del signum, frame
        _report_interrupt(run)
        raise KeyboardInterrupt

    return signal.signal(signal.SIGINT, handler)


def _run_app(args: list[str], run: _Run) -> int:
    """Run the app with a stdout proxy, so a broken stdout can be told from another broken pipe."""
    real_stdout = sys.stdout
    proxy = cast("TextIO", _StdoutProxy(real_stdout, run))
    sys.stdout = proxy
    try:
        return _dispatch(args, run)
    finally:
        # _redirect_stdout_to_devnull may have replaced the proxy: keep that stream
        if sys.stdout is proxy:
            sys.stdout = real_stdout


def _dispatch(args: list[str], run: _Run) -> int:
    try:
        result = app(args=args, prog_name=_PROG_NAME, standalone_mode=False)
    except ClickException as exc:  # UsageError is a ClickException
        return _report(_from_click_error(exc, args))
    except errors.EvalpinError as exc:
        return _report(exc)
    except (KeyboardInterrupt, typer.Abort):
        return _report_interrupt(run)
    except SystemExit as exc:
        # evalpin code never calls sys.exit. Typer does it, after it caught an EPIPE on ANY
        # stream. All command output goes through _write_stdout, which never lets an EPIPE
        # out, so an EPIPE here is typer help output or another stream. Only the error that
        # stdout raised keeps the exit code (03 section 8.3); another stream is a bug.
        cause = exc.__context__
        if cause is not None and cause is run.stdout_error:
            return int(errors.ExitCode.OK)
        # Any other exit comes from a library: treat it as an unexpected error. Name the
        # real cause when it is an OS error (for example a broken pipe to a child process).
        return _report_internal(cause if isinstance(cause, OSError) else exc)
    except Exception as exc:  # the only broad handler of the package (03 section 8.5)
        return _report_internal(exc)
    else:
        code = result if isinstance(result, int) else int(errors.ExitCode.OK)
    if code == errors.INTERRUPTED_EXIT_CODE:
        # typer turns a KeyboardInterrupt into Exit(130) before it reaches this function
        return _report_interrupt(run)
    return code


def main(argv: list[str] | None = None) -> int:
    """Run evalpin with ``argv`` (default: ``sys.argv[1:]``). Return the process exit code."""
    args = sys.argv[1:] if argv is None else list(argv)
    run = _Run()
    previous = _install_sigint_handler(run)
    try:
        return _run_app(args, run)
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)
