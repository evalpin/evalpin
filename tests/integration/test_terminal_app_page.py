"""The commands, the screen, and the keys of ``docs/terminal-app.md``. They need the extra ``ui``."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest

pytest.importorskip("textual", reason="needs the extra `ui`")

from evalpin import cli
from evalpin.ui import screen, start
from evalpin.ui.live import QUIET_S
from evalpin.ui.screen import ResultApp

if TYPE_CHECKING:
    from collections.abc import Callable

    from evalpin.check_result import CheckResult

    Opened = tuple[CheckResult, start.Runs]

DOCS: Final = Path(__file__).resolve().parents[2] / "docs"
TEXT: Final = (DOCS / "terminal-app.md").read_text(encoding="utf-8")
BLOCKS: Final[dict[str, str]] = dict(
    re.findall(r"<!-- ([a-z]+: \S+) -->\n```[a-z]+\n(.*?)```\n", TEXT, re.S)
)
SIZE: Final = (100, 28)
MARGIN: Final = "  "


def run(folder: Path, name: str) -> None:
    """Run each command of a block. A comment has its exit code, or the code is 0."""
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]])
    for line in BLOCKS[f"commands: {name}"].splitlines():
        if line.startswith("cd "):  # the shell of the next command does not know it
            continue
        command, _, code = line.partition("# exit ")
        cwd = folder / "demo" if (folder / "demo").exists() else folder
        done = subprocess.run(  # noqa: S603  # text of the page
            ["bash", "-c", command],  # noqa: S607
            cwd=cwd,
            env={"PATH": path, "HOME": str(folder), "GIT_CONFIG_NOSYSTEM": "1"},
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert done.returncode == int(code or 0), line + done.stdout + done.stderr


@pytest.fixture
def open_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], Opened]:
    """Do the first steps of the page. Return what a command of the page gives to the screen."""
    (tmp_path / ".gitconfig").write_text(
        "[user]\nname = test\nemail = test@example.invalid\n", encoding="utf-8"
    )
    assert BLOCKS["commands: example"].splitlines()[1] == "cd demo"
    run(tmp_path, "example")
    run(tmp_path, "change")
    seen: list[Opened] = []
    monkeypatch.setattr(start, "refuse_start", lambda _environ: None)  # a test has no terminal
    monkeypatch.setattr(screen, "show", lambda result, runs: seen.append((result, runs)))
    monkeypatch.chdir(tmp_path / "demo")

    def use(command: str) -> Opened:
        program, *args = shlex.split(command)
        assert program == "evalpin"
        assert cli.main(args) == 0
        return seen[-1]

    return use


def rows_of(app: ResultApp) -> str:
    strips = app.screen._compositor.render_strips()
    return "\n".join(strip.text.rstrip() for strip in strips)


def screens(app: ResultApp, *steps: str) -> list[str]:
    """Return the screen at the start and after each step. A step is keys with spaces."""

    def rows() -> str:
        return rows_of(app)

    async def use() -> list[str]:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            shown = [rows()]
            for step in steps:
                await pilot.press(*step.split())
                await pilot.pause()
                shown.append(rows())
            return shown

    return asyncio.run(use())


def on_the_page(shown: str) -> str:
    """Return the screen with no margin. Of several empty rows, only the first one is on the page."""
    lines: list[str] = []
    for row in shown.strip("\n").split("\n"):
        line = row.removeprefix(MARGIN)
        if line.strip() in ("", "│") and lines and lines[-1] == line:
            continue
        lines.append(line)
    return "\n".join(lines) + "\n"


def names_in_the_list(shown: str) -> list[str]:
    left = [row.partition("│")[0] for row in shown.split("\n") if "│" in row]
    return [name for row in left for name in re.findall(r"qa/q-\d", row)]


def test_each_block_has_a_marker() -> None:
    assert TEXT.count("\n```") == 2 * len(BLOCKS)
    assert set(BLOCKS) == {
        "commands: example",
        "commands: change",
        "commands: app",
        "commands: again",
        "screen: start",
        "screen: question",
    }


@pytest.mark.skipif(sys.platform == "win32", reason="the commands are for bash")
def test_the_example_gives_the_screen_and_the_search_of_the_page(
    open_app: Callable[[str], Opened],
) -> None:
    assert "press `/` and write `sun`" in TEXT
    app = ResultApp(*open_app(BLOCKS["commands: app"]))
    first, second, typed, kept, back = screens(app, "down", "slash s u n", "enter", "escape")
    assert on_the_page(first) == BLOCKS["screen: start"]
    assert "│ qa/q-2" in first
    assert "│ qa/q-4" in second
    assert names_in_the_list(first) == names_in_the_list(back) == ["qa/q-2", "qa/q-4"]
    assert names_in_the_list(typed) == names_in_the_list(kept) == ["qa/q-4"]


@pytest.mark.skipif(sys.platform == "win32", reason="the commands are for bash")
def test_the_example_asks_before_it_records_again(
    tmp_path: Path, open_app: Callable[[str], Opened]
) -> None:
    change, command = BLOCKS["commands: again"].splitlines()
    subprocess.run(["bash", "-c", change], cwd=tmp_path / "demo", check=True)  # noqa: S603, S607
    app = ResultApp(*open_app(command))
    asked: list[str] = []

    async def until(pilot: Any, found: Callable[[], bool]) -> None:
        end = time.monotonic() + 10
        while not found():
            assert time.monotonic() < end, rows_of(app)
            await pilot.pause(0.02)

    async def use() -> str:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            assert "r record" in rows_of(app)
            await pilot.press("r")
            await until(pilot, lambda: app.confirm is not None)
            asked.append(rows_of(app))
            await pilot.pause(QUIET_S + 0.1)
            await pilot.press("y")
            await until(pilot, lambda: app.live is None)
            await pilot.press("escape")
            return rows_of(app)

    after = asyncio.run(use())
    assert on_the_page(asked[0]) == BLOCKS["screen: question"]
    assert "STALE" not in after
    assert "r record" not in after


@pytest.mark.parametrize("page", ["terminal-app.md", "reference.md"])
def test_the_table_has_each_key_of_the_app(page: str) -> None:
    text = (DOCS / page).read_text(encoding="utf-8")
    ((table),) = re.findall(r"\| Key \| What it does \|\n\|[-|]+\|\n((?:\|.*\n)+)", text)
    found = [key for row in table.splitlines() for key in re.findall(r"`(.+?)`", row.split("|")[1])]
    names = {"question_mark": "?", "escape": "esc", "pagedown": "pgdn", "pageup": "pgup"}
    names |= {"up": "↑", "down": "↓", "slash": "/"}
    keys = [
        key for item in ResultApp.BINDINGS if isinstance(item, tuple) for key in item[0].split(",")
    ]
    assert len(keys) > 10
    of_a_run = ["s", "esc"]  # `esc` is there two times: it goes back, and it stops a run
    assert sorted(found) == sorted([*(names.get(key, key) for key in keys), "ctrl+q", *of_a_run])
