"""Shared fixtures. Every test runs with no GITHUB_* variable and no network."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Any, Final

import pytest
from hypothesis import settings

from evalpin.errors import clear_secrets

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

# On a busy computer, one example can take longer than the default limit of 200 ms. Everything else
# stays as it is in the active profile, which is "ci" on a CI runner. Each settings() inherits this.
settings.register_profile("evalpin", settings(), deadline=None)
settings.load_profile("evalpin")


@pytest.fixture(autouse=True)
def _clear_github_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove each variable that changes the output, so a test on a CI runner sees a clean environment."""
    for name in list(os.environ):
        if name.startswith("GITHUB_") or name in ("NO_COLOR", "FORCE_COLOR"):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def _clean_secrets() -> Iterator[None]:
    """Empty the secret registry before and after each test."""
    clear_secrets()
    yield
    clear_secrets()


LOOPBACK: Final = ("127.0.0.1", "::1", "localhost")


class NetworkBlockedError(RuntimeError):
    """A test tried to use the network."""


@pytest.fixture
def allow_loopback() -> bool:
    """Tell if a test can connect to this computer. A folder with a local server overrides it."""
    return False


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch, allow_loopback: bool) -> None:
    """Block the network in the process of the test. ``test_check_isolation`` covers a child."""

    def guard(real: Callable[..., Any], host_of: Callable[..., object]) -> Callable[..., Any]:
        def guarded(*args: Any, **kwargs: Any) -> Any:
            host = host_of(*args)
            if allow_loopback and host in LOOPBACK:
                return real(*args, **kwargs)
            message = f"the network is blocked in tests: {host}"
            raise NetworkBlockedError(message)

        return guarded

    for name in ("connect", "connect_ex"):
        real = getattr(socket.socket, name)
        monkeypatch.setattr(socket.socket, name, guard(real, lambda _sock, address: address[0]))
    monkeypatch.setattr(socket, "getaddrinfo", guard(socket.getaddrinfo, lambda host, *_args: host))


class Terminal:
    """A real process in a terminal of 30 x 100. ``text`` is all output until now."""

    def __init__(self, project: Path, *command: str, **more: str) -> None:
        import pty
        import termios

        self.parent, self.child = pty.openpty()
        self.resize(100, 30)
        self.before = termios.tcgetattr(self.child)
        keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "PYTHONPATH")}
        env = keep | {"PYTHONUTF8": "1", "TERM": "xterm-256color"} | more
        self.process = subprocess.Popen(  # noqa: S603 - fixed commands
            [sys.executable, *command],
            cwd=project,
            env=env,
            stdin=self.child,
            stdout=self.child,
            stderr=self.child,
        )
        os.set_blocking(self.parent, False)
        self.text = ""

    def resize(self, columns: int, rows: int) -> None:
        import fcntl
        import struct
        import termios

        fcntl.ioctl(self.child, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))

    def read(self) -> str:
        with_more = True
        while with_more:
            try:
                part = os.read(self.parent, 65536)
            except BlockingIOError:
                part = b""
            self.text += part.decode("utf-8", "replace")
            with_more = bool(part)
        return self.text

    def until(self, found: Callable[[], bool], seconds: float = 12) -> None:
        end = time.monotonic() + seconds
        while not found():
            self.read()
            assert time.monotonic() < end, self.text[-3000:]
            time.sleep(0.02)

    def shows(self, text: str) -> None:
        self.until(lambda: text in re.sub(r"\x1b\[[0-9;]*m", "", self.text))

    def press(self, key: str) -> None:
        os.write(self.parent, key.encode())

    def end(self) -> int:
        """Return the exit code. The terminal must be as before the start."""
        import termios

        self.until(lambda: self.process.poll() is not None)
        self.read()
        assert termios.tcgetattr(self.child) == self.before
        if "\x1b[?1049h" in self.text:
            assert self.text.rindex("\x1b[?1049l") > self.text.rindex("\x1b[?1049h")
            assert self.text.rindex("\x1b[?25h") > self.text.rindex("\x1b[?25l")
        return self.process.wait()

    @property
    def after(self) -> str:
        """Return the plain text after the app."""
        last = self.text.rpartition("\x1b[?1049l")[2]
        last = re.sub(r"\x1b\][^\x07]*\x07", "", last)  # the shape of the mouse pointer
        return re.sub(r"\x1b\[[<>=?0-9;]*[a-zA-Z]", "", last).replace("\r", "").strip("\n")

    def hang_up(self) -> None:
        """Close the terminal, as a person who closes the window."""
        os.close(self.parent)
        self.parent = -1

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        if self.parent >= 0:
            os.close(self.parent)
        os.close(self.child)


@pytest.fixture
def terminal(project: Path) -> Iterator[Callable[..., Terminal]]:
    opened: list[Terminal] = []

    def start(*command: str, **more: str) -> Terminal:
        opened.append(Terminal(project, *command, **more))
        return opened[-1]

    yield start
    for item in opened:
        item.close()
