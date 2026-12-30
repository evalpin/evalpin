"""Command-line shell of evalpin: the typer app, the top-level handler, and exit codes.

Exit codes are the public contract of evalpin. Every outcome of ``main``
maps to one code, every error prints in the one line form of ``evalpin.errors``, and no
Python traceback reaches the user.
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
import signal
import stat
import sys
import threading
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, TextIO, cast

import typer
from rich.console import Console

# private: typer 0.29.3 does not export them
from typer._click.exceptions import ClickException, NoSuchOption

from evalpin import __version__, errors

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from types import FrameType

    from evalpin.check_result import CheckResult

_PROG_NAME = "evalpin"
_INTERRUPTED_TEXT = "interrupted"
_CONFIG = Path("evalpin.yaml")
_COMMANDS = ("check", "record", "init", "ui")
_VERBOSE = ("--verbose", "-v")
_WINDOWS = os.name == "nt"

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


def _safe_text(text: str, encoding: str = "utf-8") -> str:
    """Return the text that may leave the process: redacted, with no GitHub command, encodable.

    A character that the encoding does not have becomes a visible escape, so the strict stdout
    never raises UnicodeEncodeError. Examples: a lone surrogate (a path from git with bytes that
    are not UTF-8) is ``\\udcxx``, and ``\u00e9`` is ``\\xe9`` on an ASCII stdout.
    """
    safe = errors.escape_commands(errors.redact(text))
    try:
        safe.encode(encoding)
    except UnicodeEncodeError:
        return safe.encode(encoding, "backslashreplace").decode(encoding)
    return safe


def _write_stdout(text: str) -> None:
    """Write one line to stdout. A closed pipe never changes the exit code."""
    try:
        _console(stderr=False).print(_safe_text(text))
    except BrokenPipeError:
        _redirect_stdout_to_devnull()
    except OSError as exc:
        # A full disk is a real failure (exit 2). Point stdout at the null device first, so
        # the flush of the interpreter at exit cannot fail again and change the code to 120.
        _redirect_stdout_to_devnull()
        raise _stdout_error(exc) from None


def _stdout_error(exc: OSError) -> errors.UsageError:
    """Return the error of a stdout that takes no text, such as a full disk. It is not a bug."""
    return errors.UsageError(
        "cannot write to the standard output",
        why=exc.strerror or type(exc).__name__,
        fix="Make free space, or send the output to a different place.",
    )


def _write_stderr(text: str) -> None:
    """Write one line to stderr. A closed pipe or a full disk never changes the exit code."""
    try:
        _console(stderr=True).print(_safe_text(text))
    except OSError:
        # Python flushes stderr at its end. The flush must not fail again, or the code is 120.
        _point_at_devnull(sys.stderr)


def _point_at_devnull(stream: TextIO) -> None:
    """Let the file of a broken stream be os.devnull. A stream with no file stays as it is."""
    with (
        contextlib.suppress(AttributeError, OSError, ValueError),
        Path(os.devnull).open("wb") as null,
    ):
        os.dup2(null.fileno(), stream.fileno())


def _write_annotation(result: CheckResult) -> None:
    """Write the error annotation of GitHub Actions to stderr, so a pipe of stdout stays clean."""
    from evalpin.styled import is_file  # lazy import: --help does not load it

    stream = cast("object", sys.stderr)
    if isinstance(stream, _SafeStream) and not is_file(sys.stderr):
        try:
            stream.write_annotation(result)
        except OSError:
            # The result does not depend on it. The text can still be in the buffer. Without this,
            # the flush of the interpreter at exit fails again and changes the code to 120.
            with (
                contextlib.suppress(AttributeError, OSError, ValueError),
                Path(os.devnull).open("wb") as devnull,
            ):
                os.dup2(devnull.fileno(), sys.stderr.fileno())


def _redirect_stdout_to_devnull() -> None:
    """Point stdout at os.devnull, so later writes and the flush at exit do not fail."""
    broken = sys.stdout
    sys.stdout = os.fdopen(os.open(os.devnull, os.O_WRONLY), "w")
    _point_at_devnull(broken)


# ---------------------------------------------------------------- commands


def _version_callback(value: bool) -> None:
    if value:
        _write_stdout(f"{_PROG_NAME} {__version__}")
        raise typer.Exit


@app.callback()
def _root(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Print the version and exit.",
        ),
    ] = False,
    verbose: Annotated[
        bool,
        typer.Option(*_VERBOSE, help="Print the traceback of an error. Secrets are hidden."),
    ] = False,
) -> None:
    """Root command. It only owns the global options."""
    del version  # the callback of the option did the work
    if isinstance(ctx.obj, _Run):
        ctx.obj.verbose = verbose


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
        # evalpin only writes this file. On macOS, /dev/stdout is not readable if it is a pipe.
        typer.Option(
            "--report-md", metavar="PATH", readable=False, help="Write the Markdown report."
        ),
    ] = None,
    report_json: Annotated[
        Path | None,
        typer.Option(
            "--report-json", metavar="PATH", help="Write the JSON report.", readable=False
        ),
    ] = None,
    write_scores: Annotated[
        bool,
        typer.Option(
            "--write-scores", help="Write the score file from the recordings. Not for CI."
        ),
    ] = False,
) -> int:
    """Replay recordings, verify them, and apply the gate. This is the CI command."""
    # Import here, so that --version and --help do not load the check pipeline.
    from evalpin.check_styled import pick_form
    from evalpin.run_check import run_check

    findings = run_check(
        config=config,
        suites=suite or [],
        base_ref=base_ref,
        report_md=report_md,
        report_json=report_json,
        write_scores=write_scores,
        emit=_write_stdout,
        form=pick_form(sys.stdout, os.environ),
        annotate=_write_annotation if os.environ.get("GITHUB_ACTIONS") == "true" else None,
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


def _parse_max_calls(text: str) -> int:
    """Parse the call cap. Only plain digits: typer also takes "1_5", which is 15."""
    if re.fullmatch(r"[0-9]{1,18}", text) and (calls := int(text)) > 0:
        return calls
    raise errors.CliUsageError(
        f'invalid value "{text}" for --max-calls',
        fix="Use a whole number of 1 or more, for example --max-calls 200.",
    )


@app.command()
def record(
    ctx: typer.Context,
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
        str | None,
        typer.Option("--max-calls", metavar="N", help="Call cap for this run."),
    ] = None,
    replace_all: Annotated[
        bool,
        typer.Option("--all", help="Replace every recording, also the fresh ones."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Print the highest possible cost. Make no call."),
    ] = False,
    prune: Annotated[
        bool,
        typer.Option("--prune", help="Delete the recordings that no case uses."),
    ] = False,
) -> int:
    """Call providers for stale or missing recordings, or for all. Write recordings and scores."""
    cost = None if max_cost is None else _parse_max_cost(max_cost)
    calls = None if max_calls is None else _parse_max_calls(max_calls)
    # Import here, so that --version, --help and check do not load the record pipeline.
    from evalpin.record_styled import pick_output
    from evalpin.run_record import run_record

    output = pick_output(sys.stdout, sys.stderr, os.environ, _write_stdout)
    error: errors.EvalpinError | None = None
    code = int(errors.ExitCode.INTERNAL_ERROR)
    try:
        run_record(
            config=config,
            suites=suite or [],
            max_cost=cost,
            max_calls=calls,
            environ=os.environ,
            emit=output.show,
            replace_all=replace_all,
            dry_run=dry_run,
            prune=prune,
        )
        code = int(errors.ExitCode.OK)
    except errors.EvalpinError as exc:
        # An error before the plan, or a bug: main() prints it.
        if not output.started or exc.exit_code == errors.ExitCode.INTERNAL_ERROR:
            raise
        error, code = exc, int(exc.exit_code)
    except KeyboardInterrupt:
        code = errors.INTERRUPTED_EXIT_CODE
        raise
    finally:
        # The recordings on disk stay, so each run that has a plan says what it wrote.
        if output.started:
            output.finish(code, error)
            for line in () if error is None else output.error_lines(error):
                _write_stderr(line)
            if error is not None and isinstance(ctx.obj, _Run):
                _report_traceback(error, ctx.obj)
            output.result(code)
    return code


@app.command()
def init(
    folder: Annotated[
        Path,
        typer.Argument(metavar="DIR", help="The folder for the example.", show_default=False),
    ] = Path(),
) -> int:
    """Write a small example project. It needs no API key and no network, and it replaces no file."""
    from evalpin.run_init import run_init

    run_init(folder, _write_stdout)
    return int(errors.ExitCode.OK)


@app.command()
def ui(
    ctx: typer.Context,
    config: Annotated[
        Path, typer.Option("--config", metavar="PATH", help="Config file.")
    ] = _CONFIG,
    suite: Annotated[
        list[str] | None,
        typer.Option(
            "--suite",
            metavar="NAME",
            help="Show only this suite. Repeat the flag for more suites.",
        ),
    ] = None,
    base_ref: Annotated[
        str | None,
        typer.Option("--base-ref", metavar="REF", help="Git ref of the base branch."),
    ] = None,
    max_cost: Annotated[
        str | None,
        typer.Option("--max-cost", metavar="USD", help="Spend cap for each run."),
    ] = None,
    max_calls: Annotated[
        str | None,
        typer.Option("--max-calls", metavar="N", help="Call cap for each run."),
    ] = None,
) -> int:
    """Show the result of check in a terminal app. It needs the extra evalpin[ui]. Not for CI."""
    cost = None if max_cost is None else _parse_max_cost(max_cost)
    calls = None if max_calls is None else _parse_max_calls(max_calls)
    from evalpin.ui.start import run_ui

    bug = run_ui(
        config=config,
        suites=suite or [],
        base_ref=base_ref,
        environ=os.environ,
        write=_write_stderr,
        max_cost=cost,
        max_calls=calls,
    )
    if bug is not None:
        # Not `raise`: an error of a library in the app is a bug too, also if its type has a different code.
        return _report_internal(bug, ctx.obj if isinstance(ctx.obj, _Run) else _Run())
    return int(errors.ExitCode.OK)  # the app is closed. The gate is `check`


# ---------------------------------------------------------------- top-level handler


@dataclass(slots=True)
class _Run:
    """State of one call of main."""

    interrupt_reported: bool = False
    verbose: bool = False


class _SafeStream:
    """A text stream that makes every write safe. All other attributes are the ones of the real stream.

    Every text of the process passes here: the output of the commands, the help of typer, and
    also warnings, log lines and tracebacks, because they all write to ``sys.stderr``. The
    stream keeps an incomplete line until the line or a flush ends it, so a
    secret that arrives in two writes is still found.

    ``error`` is the last write error of the stream. Typer turns an EPIPE on any stream into
    SystemExit(1). Main compares the error that typer converted with the one that stdout kept.
    The same error means that stdout broke (exit code unchanged). Another error means that
    another stream broke (a bug: exit 70). A flag "stdout broke" is not enough: it stays set,
    and then a later EPIPE of a child process gave exit 0.
    """

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self._line = ""
        self.error: OSError | None = None

    def __getattr__(self, name: str) -> object:
        return getattr(self._stream, name)

    def write(self, s: str) -> int:
        self._line += s
        if "\n" in s:
            end = self._line.rindex("\n") + 1
            self._send(end)
        return len(s)

    def write_annotation(self, result: CheckResult) -> None:
        """Write the one line that GitHub must read as a command, so it is not escaped.

        It takes the result and not a text, so no other code can send a command through here.
        ``annotation`` makes sure that no free text is in the line. Secrets are still hidden.
        """
        from evalpin.annotation import error_command  # lazy import: --help does not load it

        if self._line:
            self.write("\n")  # a command must start its line
        if isinstance(below := cast("object", self._stream), _SafeStream):
            below.write_annotation(result)
        elif line := error_command(result):
            self._stream.write(errors.redact(line) + "\n")
            self.flush()

    def writelines(self, lines: Iterable[str]) -> None:
        for line in lines:
            self.write(line)

    def flush(self) -> None:
        """Send the text, but keep an end that can be the first part of a secret.

        The next write can bring the rest. A second flush with the same text sends it, so the
        flush of Python at exit loses nothing. A safe stream below this one (see `run`) gets
        all the text, because it makes the same decision.
        """
        line, end = self._line, len(self._line)
        below_is_safe = isinstance(cast("object", self._stream), _SafeStream)
        if line != self.__dict__.get("_kept") and not below_is_safe:
            needles = errors._all_needles()
            # No secret, complete or not, can span the cut. Each step moves the cut to the left.
            while starts := [
                start
                for needle in needles
                for start in range(max(0, end - len(needle) + 1), end)
                if needle.startswith(line[start : start + len(needle)])
            ]:
                end = min(starts)
        self._kept = line[end:]
        self._send(end)
        try:
            self._stream.flush()
        except OSError as exc:
            raise self._keep(exc) from None

    def _send(self, end: int) -> None:
        text, self._line = self._line[:end], self._line[end:]
        if not text:
            return
        try:
            # A stream with no encoding, such as StringIO, takes every text.
            self._stream.write(_safe_text(text, self._stream.encoding or "utf-8"))
        except OSError as exc:
            raise self._keep(exc) from None

    def _keep(self, exc: OSError) -> OSError:
        """Store the error, and return it. A closed pipe is a ``BrokenPipeError`` on Windows too."""
        if _WINDOWS and exc.errno == errno.EINVAL and self._is_pipe():
            exc = BrokenPipeError(errno.EPIPE, os.strerror(errno.EPIPE))
        self.error = exc
        return exc

    def _is_pipe(self) -> bool:
        try:
            return stat.S_ISFIFO(os.fstat(self._stream.fileno()).st_mode)
        except (AttributeError, OSError, ValueError):  # no file, or a closed file
            return False


def _safe_stream(stream: TextIO | None) -> _SafeStream | None:
    """Wrap a standard stream. Python sets the stream to None when it is closed: then keep None."""
    return None if stream is None else _SafeStream(stream)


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
    fix = f"Run `{command_path} --help`."
    if isinstance(exc, NoSuchOption) and exc.option_name in _VERBOSE:
        # The help of a command does not show this flag, because it is a flag of evalpin.
        after = command_path.removeprefix(_PROG_NAME)
        fix = f"Write it before the command: `{_PROG_NAME} {exc.option_name}{after}`."
    return errors.CliUsageError(_lower_first(exc.format_message()), fix=fix)


def _report_traceback(exc: BaseException, run: _Run) -> None:
    if run.verbose:
        for line in errors.traceback_lines(exc):
            _write_stderr(line)


def _report(exc: errors.EvalpinError, run: _Run) -> int:
    if exc.exit_code == errors.ExitCode.INTERNAL_ERROR:
        # a bare EvalpinError is a bug
        return _report_internal(exc, run)
    for line in errors.error_lines(exc):
        _write_stderr(line)
    _report_traceback(exc, run)
    return int(exc.exit_code)


def _report_internal(exc: BaseException, run: _Run) -> int:
    _write_stderr(errors.internal_error_line(exc))
    _report_traceback(exc, run)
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
    """Run the app with safe streams. Put the real streams back after it."""
    real_stdout, real_stderr = sys.stdout, sys.stderr
    stdout, stderr = _safe_stream(real_stdout), _safe_stream(real_stderr)
    sys.stdout, sys.stderr = cast("TextIO", stdout), cast("TextIO", stderr)
    try:
        return _dispatch(args, run, stdout)
    finally:
        for stream in (stdout, stderr):
            if stream is not None:
                with contextlib.suppress(OSError, ValueError):  # a broken or closed stream
                    stream.flush()
        # _redirect_stdout_to_devnull may have replaced stdout: keep that stream
        if cast("object", sys.stdout) is stdout:
            sys.stdout = real_stdout
        sys.stderr = real_stderr


def _dispatch(args: list[str], run: _Run, stdout: _SafeStream | None) -> int:
    try:
        result = app(args=args, prog_name=_PROG_NAME, standalone_mode=False, obj=run)
    except ClickException as exc:  # UsageError is a ClickException
        return _report(
            _from_click_error(exc, args), _Run()
        )  # a wrong flag is not worth a traceback
    except errors.EvalpinError as exc:
        return _report(exc, run)
    except (KeyboardInterrupt, typer.Abort):
        return _report_interrupt(run)
    except SystemExit as exc:
        # evalpin code never calls sys.exit. Typer does it, after it caught an EPIPE on ANY
        # stream. All command output goes through _write_stdout, which never lets an EPIPE
        # out, so an EPIPE here is typer help output or another stream. Only the error that
        # stdout raised keeps the exit code; another stream is a bug.
        cause = exc.__context__
        if _is_broken_pipe(cause) and stdout is not None and cause is stdout.error:
            return int(errors.ExitCode.OK)
        # Any other exit comes from a library: treat it as an unexpected error. Name the
        # real cause when it is an OS error (for example a broken pipe to a child process).
        return _report_internal(cause if isinstance(cause, OSError) else exc, run)
    except Exception as exc:  # every unexpected error ends here
        if isinstance(exc, OSError) and stdout is not None and exc is stdout.error:
            _redirect_stdout_to_devnull()  # typer wrote the help to a full disk
            return _report(_stdout_error(exc), run)
        return _report_internal(exc, run)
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


def run() -> int:
    """Run evalpin as a process (the ``evalpin`` command and ``python -m evalpin``).

    The safe streams stay until the process ends. So a traceback after ``main`` (an exception
    in a ``__del__`` method, an error at exit) is redacted too.
    """
    sys.stdout = cast("TextIO", _safe_stream(sys.stdout))
    sys.stderr = cast("TextIO", _safe_stream(sys.stderr))
    return main()
