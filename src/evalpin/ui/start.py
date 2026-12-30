"""The start of ``evalpin ui``: the conditions, the environment, and the result of ``check``.

This module does not import Textual. Only `run_ui` loads ``ui/screen.py``, after all conditions are true.
"""

from __future__ import annotations

import re
import sys
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Final

from evalpin.errors import UsageError, hide_parts, register_secret

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, MutableMapping, Sequence
    from pathlib import Path
    from typing import TextIO

    from evalpin.config import ProviderConfig

# The range of the extra ``ui`` in pyproject.toml. Another package can bring a different version.
FIRST_VERSION: Final = (8, 2, 8)
NEXT_MAJOR: Final = 9
_INSTALL: Final = 'Run: pip install "evalpin[ui]" or: uv tool install "evalpin[ui]"'
_KEPT_VARIABLE: Final = "TEXTUAL_ANIMATIONS"


def run_ui(
    *,
    config: Path,
    suites: Sequence[str],
    base_ref: str | None,
    environ: MutableMapping[str, str],
) -> BaseException | None:
    """Show the result of ``check`` until the user closes the app. Return the bug that stopped it.

    Raise an ``EvalpinError`` with exit code 2, before any screen, if the app cannot start or if
    ``check`` stops with this code for these files.
    """
    refuse_start(environ)
    remove_variables(environ)
    # Import here, so that a refused start is fast.
    from evalpin import baseref
    from evalpin.config import load_project
    from evalpin.run_check import collect

    ref = baseref.resolve_base_ref(base_ref, environ)
    project = load_project(config, suites=suites)
    # Before the first text of a case or a recording. ``check`` loads no key, so it hides none.
    register_keys(project.loaded.config.providers.values(), environ)
    result = collect(project, suites, ref)

    from evalpin.ui.screen import show

    return show(result)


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
        if not _is_terminal(stream):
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


def _is_terminal(stream: TextIO | None) -> bool:
    try:
        return stream is not None and stream.isatty()
    except ValueError:  # a closed stream
        return False
