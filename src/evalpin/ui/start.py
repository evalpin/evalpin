"""The start and the end of ``evalpin ui``: the conditions, the result of ``check``, and the runs.

This module does not import Textual. Only `run_ui` loads ``ui/screen.py``, after all conditions are true.
"""

from __future__ import annotations

import re
import sys
import time
from contextlib import suppress
from decimal import Decimal
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Final

from evalpin.errors import UsageError, hide_parts, register_secret

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, MutableMapping, Sequence
    from pathlib import Path
    from typing import TextIO

    from evalpin.check_result import CheckResult
    from evalpin.config import ProviderConfig
    from evalpin.ui.live import LiveRun

# The range of the extra ``ui`` in pyproject.toml. Another package can bring a different version.
FIRST_VERSION: Final = (8, 2, 8)
NEXT_MAJOR: Final = 9
_INSTALL: Final = 'Run: pip install "evalpin[ui]" or: uv tool install "evalpin[ui]"'
_KEPT_VARIABLE: Final = "TEXTUAL_ANIMATIONS"
_SHORT_S: Final = 0.3  # most runs end so fast that a line about the wait has no use
_STEP_S: Final = 0.5  # a wait with no end could stop Ctrl-C on Windows
_LAST_S: Final = 1.0  # after Ctrl-C: a file that is written now becomes complete
_LOOKS: Final = 10  # so often the input must be at its end. With 3, a quick paste can look like it
_BETWEEN_LOOKS_S: Final = 0.005
_WAITS_NO_CALL: Final = (
    "evalpin: the app is closed. This waits for the end of the run. No call is open"
)
_WAITS: Final = (
    "evalpin: the app is closed. This waits for the end of the current call. Ctrl-C does not wait, "
    "but then the reply is lost, and you can pay for it"
)


def run_ui(
    *,
    config: Path,
    suites: Sequence[str],
    base_ref: str | None,
    environ: MutableMapping[str, str],
    write: Callable[[str], None],
    max_cost: Decimal | None = None,
    max_calls: int | None = None,
) -> BaseException | None:
    """Show the result of ``check`` until the user closes the app. Return the bug that stopped it.

    ``write`` gets the lines for the normal terminal after the app. The caps are for each run.

    Raise an ``EvalpinError`` with exit code 2, before any screen, if the app cannot start or if
    ``check`` stops with this code for these files.
    """
    refuse_start(environ)
    remove_variables(environ)
    # Import here, so that a refused start is fast.
    from evalpin import baseref

    runs = Runs(
        config=config,
        suites=suites,
        base_ref=baseref.resolve_base_ref(base_ref, environ),
        environ=environ,
        max_cost=max_cost,
        max_calls=max_calls,
    )
    result = runs.check()

    from evalpin.ui.screen import show

    try:
        bug = show(result, runs)
    except BaseException:  # Ctrl-C, or an error of Textual at the end of the app
        runs.end(write, wait=False)
        raise
    bug_of_run = runs.end(write)
    return bug_of_run if bug is None else bug


class Runs:
    """The project of the app: ``check`` for the files of now, and the runs of ``record``."""

    def __init__(
        self,
        *,
        config: Path,
        suites: Sequence[str],
        base_ref: str | None,
        environ: Mapping[str, str],
        max_cost: Decimal | None = None,
        max_calls: int | None = None,
    ) -> None:
        from evalpin.ui.live import Session

        self._config, self._suites, self._base_ref = config, suites, base_ref
        self._environ, self._max_cost, self._max_calls = environ, max_cost, max_calls
        self._session = Session()  # the money of all runs until the process ends
        self._made: list[LiveRun] = []

    def check(self) -> CheckResult:
        """Return the result for the files that are on disk now."""
        from evalpin.config import load_project
        from evalpin.run_check import collect

        project = load_project(self._config, suites=self._suites)
        # Before the first text of a case or a recording. ``check`` loads no key, so it hides none.
        register_keys(project.loaded.config.providers.values(), self._environ)
        return collect(project, self._suites, self._base_ref)

    def new(self, changed: Callable[[], None]) -> LiveRun:
        """Return a run that did not start. Each one has the same caps, and not what is left."""
        from evalpin.ui.live import LiveRun

        run = LiveRun(
            self._config,
            self._suites,
            self._environ,
            self._session,
            changed,
            max_cost=self._max_cost,
            max_calls=self._max_calls,
        )
        self._made.append(run)
        return run

    def end(self, write: Callable[[str], None], *, wait: bool = True) -> BaseException | None:
        """Wait for the current call after the app, and write the money of the runs.

        With ``wait=False``, or after ``Ctrl-C``, the call does not end, but a write does. Return the
        bug that stopped the last run, or None.
        """
        if not self._made:
            return None

        def say(line: str) -> None:
            with suppress(OSError):  # the terminal is gone, but the reply must come to the disk
                write(line)

        run = self._made[-1]
        run.close()
        try:
            if wait and not run.wait(_SHORT_S):
                say(_WAITS if run.status.calling else _WAITS_NO_CALL)
                while not run.wait(_STEP_S):
                    pass
        finally:
            with suppress(KeyboardInterrupt):  # a second one must not hide the money
                run.wait(_LAST_S)
            for line in self._last_lines():
                say(line)
        return run.status.bug

    def _last_lines(self) -> list[str]:
        """Return the lines of the last run that was not a no, and the money of all runs."""
        from evalpin.ledger import usd

        found = [run.status for run in self._made]
        shown = next((status for status in reversed(found) if status.last_lines()), None)
        if shown is None:
            return []
        # Not from the session: a run can end now, and then it would count two times.
        spent = sum((status.progress.spent_usd for status in found), Decimal(0))
        lines = shown.last_lines()
        if spent > shown.progress.spent_usd:
            lines.append(f"record: spent since the app started: {usd(spent)}")
        return lines


def refuse_start(environ: Mapping[str, str]) -> None:
    """Raise a ``UsageError`` if the extra is not there, in CI, or with no terminal."""
    if (problem := _package_problem()) is not None:
        raise UsageError("`evalpin ui` needs the extra `ui`", why=problem, fix=_INSTALL)
    if environ.get("CI"):
        raise UsageError(
            "`evalpin ui` does not run in CI",
            why="The variable `CI` is set",
            fix="Use `evalpin check`.",
        )
    # Textual draws on stderr on Linux and macOS, and on stdout on Windows. It reads stdin.
    streams = {"input": sys.stdin, "output": sys.stdout, "error": sys.stderr}
    for name, stream in streams.items():
        if not is_terminal(stream):
            raise UsageError(
                "`evalpin ui` needs a terminal",
                why=f"The standard {name} is not a terminal",
                fix="Start it with no pipe and no redirection, or use `evalpin check`.",
            )
    if environ.get("TERM") == "dumb":  # `check` prints plain text there
        raise UsageError(
            "`evalpin ui` needs a terminal",
            why="`TERM` is `dumb`: this terminal cannot show an app",
            fix="Use `evalpin check`.",
        )


def register_keys(providers: Iterable[ProviderConfig], environ: Mapping[str, str]) -> None:
    """Hide the key of each provider in the app, also a key that ``record`` refuses."""
    from evalpin.config import OpenAICompatibleProviderConfig

    for provider in providers:
        if isinstance(provider, OpenAICompatibleProviderConfig):
            key = environ.get(provider.api_key_env, "")
            if key.strip():  # with only spaces, each space of the app would be hidden
                register_secret(key)
                hide_parts(key)


def remove_variables(environ: MutableMapping[str, str]) -> None:
    """Remove the variables of Textual. Some of them press keys, write a file, or load a module."""
    for name in list(environ):
        if name.startswith("TEXTUAL") and name != _KEPT_VARIABLE:
            del environ[name]


def _package_problem() -> str | None:
    """Return why the package cannot be used. This does not import it."""
    try:
        found = version("textual")
    except PackageNotFoundError:
        return "It is not installed"
    numbers = tuple(int(part) for part in re.findall(r"\d+", found)[:3])
    if FIRST_VERSION <= numbers < (NEXT_MAJOR,):
        return None
    first = ".".join(map(str, FIRST_VERSION))
    return f"The app needs Textual {first} or newer, and below {NEXT_MAJOR}, but {found} is there"


def terminal_is_gone(stream: TextIO | None) -> bool:
    """Say if the terminal of the open app was closed. There can be no SIGHUP, as with ``nohup``.

    Linux then says that the stream is no terminal. macOS does not, but the input is at its end:
    ready to read, with nothing in it. One look is not sufficient, because Textual can read a key
    at the same time.
    """
    if stream is None or not is_terminal(stream):
        return True
    if sys.platform == "win32":  # Windows ends the process together with its console
        return False
    import fcntl
    import select
    import termios

    try:
        for _ in range(_LOOKS):
            if not select.select([stream], [], [], 0)[0]:
                return False
            if any(fcntl.ioctl(stream, termios.FIONREAD, bytes(4))):  # the number of bytes
                return False
            time.sleep(_BETWEEN_LOOKS_S)
    except OSError:
        return True
    return True


def is_terminal(stream: TextIO | None) -> bool:
    """Say if this stream is a terminal."""
    try:
        return stream is not None and stream.isatty()
    except ValueError:  # a closed stream
        return False
