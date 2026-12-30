"""The screen of ``evalpin ui``: with no terminal, and as a real process in a terminal."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

pytest.importorskip("textual", reason="needs the extra `ui`")

from textual.widgets import Static

from evalpin import cli
from evalpin.config import load_project
from evalpin.errors import register_secret
from evalpin.run_check import collect
from evalpin.ui import screen
from evalpin.ui.screen import ResultApp

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from evalpin.check_result import CheckResult

QUICKSTART = Path(__file__).parents[2] / "examples" / "quickstart"
FAILS = "✕ FAIL  qa has the score 0.7500. It needs 0.9000 or more."
LOCAL = "value-of-a-local-variable"


@pytest.fixture
def allow_loopback() -> bool:
    """Windows has no socket pair, so each loop of asyncio connects to its own computer there."""
    return sys.platform == "win32"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Return the example with a higher limit, so that its score 0.7500 fails."""
    root = Path(shutil.copytree(QUICKSTART, tmp_path / "quickstart"))
    replace(root, "min: 0.7", "min: 0.9")
    assert cli.main(["check", "--config", str(root / "evalpin.yaml"), "--write-scores"]) == 1
    return root


def replace(root: Path, old: str, new: str) -> None:
    path = root / "evalpin.yaml"
    text = path.read_text("utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), "utf-8")


def result_of(root: Path) -> CheckResult:
    return collect(load_project(root / "evalpin.yaml", suites=()), (), None)


def text_of(app: ResultApp) -> str:
    return str(app.query_one("#result", Static).render())


def with_pilot(app: ResultApp, use: Callable[[Any], Any], size: tuple[int, int] = (100, 30)) -> Any:
    async def run() -> Any:
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            return await use(pilot)

    return asyncio.run(run())


# ------------------------------------------------------------------ with no terminal


def test_the_screen_has_the_rows_of_check(project: Path) -> None:
    app = ResultApp(result_of(project))

    async def use(pilot: Any) -> tuple[str, str]:
        wide = text_of(app)
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        return wide, text_of(app)

    wide, small = with_pilot(app, use, (120, 30))
    for text, width in ((wide, 100), (small, 76)):
        assert text.startswith(FAILS)
        assert '"Venus"' in text
        assert "0.9000" in text
        assert max(map(len, text.split("\n"))) <= width
    assert max(map(len, wide.split("\n"))) > 76


@pytest.mark.parametrize("key", ["q", "ctrl+q"])
def test_both_keys_use_our_own_action(
    project: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    assert "action_quit" in vars(ResultApp)  # not the one of Textual
    calls: list[str] = []

    async def own(self: ResultApp) -> None:
        calls.append(key)
        self.exit()

    monkeypatch.setattr(ResultApp, "action_quit", own)
    with_pilot(ResultApp(result_of(project)), lambda pilot: pilot.press(key))
    assert calls == [key]


def test_the_command_palette_is_off(project: Path) -> None:
    app = ResultApp(result_of(project))

    async def use(pilot: Any) -> int:
        await pilot.press("ctrl+p")
        await pilot.pause()
        return len(app.screen_stack)

    assert with_pilot(app, use) == 1
    assert app.bug is None


def test_a_text_of_the_project_is_not_markup_and_has_no_control_character(project: Path) -> None:
    hostile = "[@click=app.quit]x[/] [red]y[/red] \x1b]0;title\x07"
    path = project / "cases/qa.jsonl"
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    rows[-1]["expected"] = hostile
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), "utf-8")
    shown = with_pilot(app := ResultApp(result_of(project)), lambda _pilot: _text(app))
    assert "[@click=app.quit]x[/] [red]y[/red] \\u001b]0;title\\u0007" in shown
    assert "\x1b" not in shown


async def _text(app: ResultApp) -> str:
    return text_of(app)


def test_a_registered_key_is_hidden(project: Path) -> None:
    register_secret("Venus")
    shown = with_pilot(app := ResultApp(result_of(project)), lambda _pilot: _text(app))
    assert '"***"' in shown
    assert "Venus" not in shown


# ------------------------------------------------------------------ in a terminal

posix = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no pty")

# Put a bug into one method, and then start the real command.
WITH_A_BUG = f"""
import sys
from evalpin import cli
from evalpin.ui import screen

def broken(self, *args):
    local = "{LOCAL}"
    raise RuntimeError("broken part")

def in_a_worker(self):
    self.run_worker(lambda: broken(self), thread=True)

def in_the_thread_for_the_keys(self):
    from textual.drivers.linux_driver import LinuxDriver
    LinuxDriver.run_input_thread = broken

def hang(self):
    import time
    print("the app hangs", file=sys.__stderr__, flush=True)
    time.sleep(60)

def with_an_error_of_evalpin(self):
    from evalpin.errors import UsageError
    raise UsageError("broken part")

where = sys.argv[1]
if where == "keys":
    in_the_thread_for_the_keys(None)
functions = {{"hang": hang, "worker": in_a_worker, "usage": with_an_error_of_evalpin}}
name = where if where not in functions else "on_mount"
if where != "keys":
    setattr(screen.ResultApp, name, functions.get(where, broken))
sys.exit(cli.main(sys.argv[2:]))
"""


class Terminal:
    """A real process in a terminal of 30 x 100. ``text`` is all output until now."""

    def __init__(self, project: Path, *command: str, **more: str) -> None:
        import fcntl
        import pty
        import struct
        import termios

        self.parent, self.child = pty.openpty()
        fcntl.ioctl(self.child, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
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

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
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


@posix
@pytest.mark.parametrize("key", ["q", "\x11"])
def test_a_key_closes_the_app_with_exit_0_for_a_result_that_fails(
    terminal: Callable[..., Terminal], project: Path, key: str
) -> None:
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    assert cli.main(["check", "--config", str(project / "evalpin.yaml")]) == 1
    app = terminal("-m", "evalpin", "ui")
    app.shows("✕ FAIL")
    app.press(key)
    assert app.end() == 0
    assert app.after == ""
    assert {path: path.read_bytes() for path in project.rglob("*") if path.is_file()} == before


@posix
def test_no_variable_presses_a_key_or_writes_a_file(
    terminal: Callable[..., Terminal], project: Path
) -> None:
    app = terminal(
        "-m",
        "evalpin",
        "ui",
        TEXTUAL_PRESS="q",
        TEXTUAL_LOG=str(project / "log.txt"),
        TEXTUAL_DRIVER="no.such:Driver",
        TEXTUAL_SCREENSHOT="0",
    )
    app.shows("✕ FAIL")
    time.sleep(1)  # Textual presses the keys directly after the start
    assert app.process.poll() is None
    app.press("q")
    assert app.end() == 0
    assert not (project / "log.txt").exists()
    assert not list(project.glob("*.svg"))


@posix
@pytest.mark.parametrize(
    "where", ["__init__", "compose", "on_mount", "draw", "action_quit", "worker", "usage", "keys"]
)
def test_a_bug_gives_exit_70_and_our_message(terminal: Callable[..., Terminal], where: str) -> None:
    app = terminal("-c", WITH_A_BUG, where, "ui")
    if where == "action_quit":
        app.shows("✕ FAIL")
        app.press("q")
    assert app.end() == 70
    lines = app.after.split("\n")
    assert len(lines) == 1, app.after
    kinds = {"usage": "UsageError", "keys": "TerminalReadError: RuntimeError"}
    kind = kinds.get(where, "RuntimeError")
    assert lines[0].startswith(f"internal error: {kind}: broken part. This is a bug in evalpin.")
    assert LOCAL not in app.text
    assert "Traceback" not in app.text


@posix
def test_verbose_adds_our_traceback_with_no_values(terminal: Callable[..., Terminal]) -> None:
    app = terminal("-c", WITH_A_BUG, "on_mount", "--verbose", "ui")
    assert app.end() == 70
    first, *lines = app.after.split("\n")
    assert first.startswith("internal error: RuntimeError: broken part.")
    assert lines[0] == "  | Traceback (most recent call last):"
    assert lines[-1] == "  | RuntimeError: broken part"
    assert all(line.startswith("  |") for line in lines)
    assert LOCAL not in app.text


@posix
def test_verbose_says_where_the_thread_for_the_keys_stopped(
    terminal: Callable[..., Terminal],
) -> None:
    app = terminal("-c", WITH_A_BUG, "keys", "--verbose", "ui")
    assert app.end() == 70
    _, *lines = app.after.split("\n")
    assert all(line.startswith("  |") for line in lines)
    assert any(line.endswith("in broken") for line in lines), lines
    assert LOCAL not in app.text


@posix
def test_the_app_uses_the_colors_of_the_theme_and_no_color_with_no_color(
    terminal: Callable[..., Terminal],
) -> None:
    """The codes 30 to 37 and 90 to 97 are the 16 colors. 38 and 48 start all other colors."""
    found = {}
    for value in ("", "1"):
        more = {"NO_COLOR": value} if value else {}
        app = terminal("-m", "evalpin", "ui", COLORTERM="truecolor", **more)
        app.shows("✕ FAIL")
        app.press("q")
        assert app.end() == 0
        codes = re.findall(r"\x1b\[([0-9;]*)m", app.text)
        found[value] = {int(code) for part in codes for code in part.split(";") if code}
    front = {*range(30, 38), *range(90, 98)}
    assert found[""] & front
    assert not found["1"] & front
    for used in found.values():
        assert not used & {38, 48, *range(40, 48), *range(100, 108)}


@posix
def test_ctrl_c_as_a_key_does_not_stop_the_app(terminal: Callable[..., Terminal]) -> None:
    app = terminal("-m", "evalpin", "ui")
    app.shows("✕ FAIL")
    app.press("\x03")
    time.sleep(1)
    assert app.process.poll() is None
    app.press("q")
    assert app.end() == 0


@posix
def test_ctrl_c_from_outside_ends_with_130_and_a_normal_terminal(
    terminal: Callable[..., Terminal],
) -> None:
    import signal

    app = terminal("-m", "evalpin", "ui")
    app.shows("✕ FAIL")
    app.process.send_signal(signal.SIGINT)
    assert app.end() == 130
    assert app.after == "interrupted"


@posix
def test_a_second_signal_stops_an_app_that_does_not_answer(
    terminal: Callable[..., Terminal],
) -> None:
    import signal

    app = terminal("-c", WITH_A_BUG, "hang", "ui")
    app.shows("the app hangs")
    app.process.send_signal(signal.SIGINT)
    time.sleep(0.2)
    app.process.send_signal(signal.SIGINT)  # too early: an app that answers is not broken off
    time.sleep(2)
    assert app.process.poll() is None
    app.process.send_signal(signal.SIGINT)
    assert app.end() == 130


# Send signals to the own process at an exact place.
SIGNALS = """
import functools, os, signal, sys
from evalpin import cli
from evalpin.ui.screen import ResultApp

where, number = sys.argv[1], int(sys.argv[2])
real = getattr(ResultApp, where)

@functools.wraps(real)  # Textual looks at the parameters
def with_signals(self, *args):
    for _ in range(number):
        os.kill(os.getpid(), signal.SIGINT)
    return real(self, *args)

setattr(ResultApp, where, with_signals)
sys.exit(cli.main(sys.argv[3:]))
"""


@posix
@pytest.mark.parametrize("number", ["1", "3"])
@pytest.mark.parametrize("where", ["compose", "on_mount", "draw", "exit", "_close_all"])
def test_a_signal_at_each_time_ends_with_130(
    terminal: Callable[..., Terminal], where: str, number: str
) -> None:
    """Before the screen is open, while it opens, and while it closes."""
    app = terminal("-c", SIGNALS, where, number, "ui")
    if where in ("exit", "_close_all"):
        app.shows("✕ FAIL")
        app.press("q")
    assert app.end() == 130
    assert app.after == "interrupted"


@posix
@pytest.mark.parametrize("problem", ["config", "base", "CI", "dumb"])
def test_a_problem_is_exit_2_before_any_screen(
    terminal: Callable[..., Terminal], project: Path, problem: str
) -> None:
    args, more = ["-m", "evalpin", "ui"], {}
    if problem == "config":
        replace(project, "version: 1", "version: 7")
    elif problem == "base":
        args += ["--base-ref", "origin/not-there"]
    elif problem == "dumb":
        more["TERM"] = "dumb"
    else:
        more["CI"] = "true"
    app = terminal(*args, **more)
    assert app.end() == 2
    assert app.text.startswith("error: ")
    assert "\x1b" not in app.text


LONG_KEY = "".join(f"{n * n:x}" for n in range(90, 104))
KEYS = """\
  local:
    type: openai-compatible
    base_url: http://localhost:9/v1
    api_key_env: LOCAL_KEY
"""


@posix
def test_the_keys_of_the_config_are_hidden_from_the_start(
    terminal: Callable[..., Terminal], project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``check`` loads no key, so it shows the text. A short key hides letters of a reply too."""
    replace(project, "\nsuites:\n", f"{KEYS}\nsuites:\n")
    assert cli.main(["check", "--config", str(project / "evalpin.yaml")]) == 1
    assert 'got "Venus"' in capsys.readouterr().out
    # A long line is cut near the change, and a part of the key must not stay.
    path = project / "prompts/qa.yaml"
    long = f"{'Answer briefly. ' * 9}{LONG_KEY}"
    path.write_text(path.read_text("utf-8").replace("Answer briefly.", f"{long} Now.{long * 2}"))
    app = terminal("-m", "evalpin", "ui", LOCAL_KEY=LONG_KEY)
    app.shows("STALE")
    app.press("q")
    assert app.end() == 0
    assert "***" in app.text
    assert not [i for i in range(len(LONG_KEY) - 5) if LONG_KEY[i : i + 6] in app.text]
    path.write_text(path.read_text("utf-8").replace(f"{long} Now.{long * 2}", "Answer briefly."))
    for key, shown in (("Venus", '"***"'), ("n", '"Ve***us"')):
        app = terminal("-m", "evalpin", "ui", LOCAL_KEY=key)
        app.shows(shown)
        app.press("q")
        assert app.end() == 0
        plain = re.sub(r"\x1b\[[0-9;]*m", "", app.text)
        assert "Venus" not in plain
        for number in ("0.7500", "0.9000", "1 wrong reply"):
            assert number in plain


def test_the_bug_of_a_test_is_visible(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``run_test`` raises the bug, so a test of the screen cannot pass with one."""

    def broken(_self: ResultApp, _window: int) -> None:
        raise ZeroDivisionError

    monkeypatch.setattr(screen.ResultApp, "draw", broken)
    with pytest.raises(ZeroDivisionError):
        with_pilot(ResultApp(result_of(project)), lambda _pilot: asyncio.sleep(0))
