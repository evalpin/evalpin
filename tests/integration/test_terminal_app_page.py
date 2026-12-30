"""The commands, the screen, and the keys of ``docs/terminal-app.md``. They need the extra ``ui``."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

pytest.importorskip("textual", reason="needs the extra `ui`")

from evalpin import cli
from evalpin.ui import screen, start
from evalpin.ui.screen import ResultApp

if TYPE_CHECKING:
    from evalpin.check_result import CheckResult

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
def result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CheckResult:
    """Do the steps of the page. Return what the command of the page gives to the screen."""
    (tmp_path / ".gitconfig").write_text(
        "[user]\nname = test\nemail = test@example.invalid\n", encoding="utf-8"
    )
    assert BLOCKS["commands: example"].splitlines()[1] == "cd demo"
    run(tmp_path, "example")
    run(tmp_path, "change")
    seen: list[CheckResult] = []
    monkeypatch.setattr(start, "refuse_start", lambda _environ: None)  # a test has no terminal
    monkeypatch.setattr(screen, "show", seen.append)
    monkeypatch.chdir(tmp_path / "demo")
    (command,) = BLOCKS["commands: app"].splitlines()
    program, *args = shlex.split(command)
    assert program == "evalpin"
    assert cli.main(args) == 0
    (found,) = seen
    return found


def screens(result: CheckResult, *steps: str) -> list[str]:
    """Return the screen at the start and after each step. A step is keys with spaces."""
    app = ResultApp(result)

    def rows() -> str:
        strips = app.screen._compositor.render_strips()
        return "\n".join(strip.text.rstrip() for strip in strips)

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
        "screen: start",
    }


@pytest.mark.skipif(sys.platform == "win32", reason="the commands are for bash")
def test_the_example_gives_the_screen_and_the_search_of_the_page(result: CheckResult) -> None:
    assert "press `/` and write `sun`" in TEXT
    first, second, typed, kept, back = screens(result, "down", "slash s u n", "enter", "escape")
    assert on_the_page(first) == BLOCKS["screen: start"]
    assert "│ qa/q-2" in first
    assert "│ qa/q-4" in second
    assert names_in_the_list(first) == names_in_the_list(back) == ["qa/q-2", "qa/q-4"]
    assert names_in_the_list(typed) == names_in_the_list(kept) == ["qa/q-4"]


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
    assert sorted(found) == sorted([*(names.get(key, key) for key in keys), "ctrl+q"])
