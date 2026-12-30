"""The start of ``evalpin ui``. These tests also run with no Textual, as in a normal installation."""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import tomllib
from decimal import Decimal
from importlib.metadata import PackageNotFoundError, requires
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from evalpin import cli
from evalpin.errors import UsageError
from evalpin.ui import start

ROOT = Path(__file__).parents[2]


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def ready(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make each condition for the start true."""
    monkeypatch.setattr(start, "version", lambda _name: "8.2.8")
    # Not the real `sys`: pytest puts its own streams there after this fixture.
    streams = {name: Terminal() for name in ("stdin", "stdout", "stderr")}
    monkeypatch.setattr(start, "sys", SimpleNamespace(**streams))


def refusal(environ: dict[str, str] | None = None) -> str:
    with pytest.raises(UsageError) as caught:
        start.refuse_start(environ or {})
    return str(caught.value)


@pytest.mark.usefixtures("ready")
def test_a_dumb_terminal_is_no_terminal() -> None:
    assert refusal({"TERM": "dumb"}) == (
        "error: `evalpin ui` needs a terminal. `TERM` is `dumb`: this terminal cannot show an app. "
        "Use `evalpin check`."
    )


@pytest.mark.usefixtures("ready")
def test_the_app_starts_if_each_condition_is_true() -> None:
    start.refuse_start({"CI": "", "TERM": "xterm"})


def test_without_the_extra_the_command_says_how_to_install_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def missing(name: str) -> str:
        raise PackageNotFoundError(name)

    monkeypatch.setattr(start, "version", missing)
    assert cli.main(["ui", "--config", "not-there.yaml"]) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert err == (
        "error: `evalpin ui` needs the extra `ui`. It is not installed. "
        'Run: pip install "evalpin[ui]" or: uv tool install "evalpin[ui]"\n'
    )


@pytest.mark.usefixtures("ready")
@pytest.mark.parametrize("found", ["8.2.8", "8.3", "8.10.0", "8.2.10"])
def test_a_version_in_the_range_is_accepted(monkeypatch: pytest.MonkeyPatch, found: str) -> None:
    monkeypatch.setattr(start, "version", lambda _name: found)
    start.refuse_start({})


@pytest.mark.usefixtures("ready")
@pytest.mark.parametrize("found", ["8.2.7", "7.9.9", "0.80", "9.0.0", "9", "10.1.0"])
def test_a_different_version_of_textual_is_refused(
    monkeypatch: pytest.MonkeyPatch, found: str
) -> None:
    monkeypatch.setattr(start, "version", lambda _name: found)
    text = refusal()
    assert f"needs Textual 8.2.8 or newer, and below 9, but {found} is there." in text
    assert 'pip install "evalpin[ui]"' in text


def test_the_extra_has_the_range_of_the_code_and_a_normal_installation_does_not_get_it() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    first = ".".join(map(str, start.FIRST_VERSION))
    assert project["optional-dependencies"] == {"ui": [f"textual>={first},<{start.NEXT_MAJOR}"]}
    normal = [item for item in requires("evalpin") or [] if "extra ==" not in item]
    names = sorted(re.split(r"[^a-z0-9]", item, maxsplit=1)[0] for item in normal)
    assert names == ["httpx", "jinja2", "pydantic", "pyyaml", "rich", "typer"]


@pytest.mark.usefixtures("ready")
@pytest.mark.parametrize("value", ["true", "1", "false"])
def test_the_app_does_not_start_in_ci(value: str) -> None:
    assert refusal({"CI": value}) == (
        "error: `evalpin ui` does not run in CI. The variable `CI` is set. Use `evalpin check`."
    )


@pytest.mark.usefixtures("ready")
@pytest.mark.parametrize(
    ("name", "word"), [("stdin", "input"), ("stdout", "output"), ("stderr", "error")]
)
@pytest.mark.parametrize("kind", ["file", "closed", "none"])
def test_each_stream_must_be_a_terminal(
    monkeypatch: pytest.MonkeyPatch, name: str, word: str, kind: str
) -> None:
    stream = None if kind == "none" else io.StringIO()
    if stream is not None and kind == "closed":
        stream.close()
    monkeypatch.setattr(f"evalpin.ui.start.sys.{name}", stream)
    text = refusal()
    assert text.startswith("error: `evalpin ui` needs a terminal. ")
    assert f"The standard {word} is not a terminal." in text


def test_the_variables_of_textual_go_and_only_the_animations_stay() -> None:
    kept = {"TEXTUAL_ANIMATIONS": "none", "PATH": "/bin", "MY_TEXTUAL": "1", "NO_COLOR": "1"}
    gone = ("TEXTUAL", "TEXTUAL_PRESS", "TEXTUAL_LOG", "TEXTUAL_DRIVER", "TEXTUAL_ALLOW_SIGNALS")
    environ = kept | dict.fromkeys(gone, "r,y")
    start.remove_variables(environ)
    assert environ == kept


# ------------------------------------------------------------------ the runs of the app
#
# The runs are made up, or they do not start. So these tests do not prove what a run does.


class MadeUpRun:
    """A run that ends after ``waits`` looks. ``None`` is Ctrl-C in the terminal."""

    def __init__(self, *waits: bool | None) -> None:
        self.waits, self.did = list(waits), []  # type: tuple[list[bool | None], list[str]]
        self.status = SimpleNamespace(last_lines=lambda: ["record: 1 of 3", "second line"])

    def close(self) -> None:
        self.did.append("close")

    def wait(self, timeout: float | None = None) -> bool:
        assert timeout is not None  # a wait with no end could stop Ctrl-C on Windows
        self.did.append("wait")
        over = self.waits.pop(0) if self.waits else True
        if over is None:
            raise KeyboardInterrupt
        return over


def new_runs(run: Any = None, **caps: Any) -> start.Runs:
    runs = start.Runs(config=Path("evalpin.yaml"), suites=(), base_ref=None, environ={}, **caps)
    runs._last = run
    return runs


MONEY = ["record: 1 of 3", "second line"]


def test_after_the_app_a_quick_end_shows_only_the_money() -> None:
    written: list[str] = []
    run = MadeUpRun(True)
    new_runs(run).end(written.append)
    assert run.did[0] == "close"
    assert written == MONEY


def test_after_the_app_a_line_says_that_it_waits_for_the_call() -> None:
    written: list[str] = []
    run = MadeUpRun(False, False, False, True)
    new_runs(run).end(written.append)
    assert run.did == ["close", "wait", "wait", "wait", "wait", "wait"]
    assert written[1:] == MONEY
    assert "waits for the end of the current call" in written[0]
    assert "you can pay for it" in written[0]


def test_ctrl_c_ends_the_wait_and_the_money_is_still_there() -> None:
    written: list[str] = []
    with pytest.raises(KeyboardInterrupt):
        new_runs(MadeUpRun(False, False, None, False)).end(written.append)
    assert written[1:] == MONEY
    written.clear()
    run = MadeUpRun(False)  # the signal came in the open app
    new_runs(run).end(written.append, wait=False)
    assert run.did == ["close", "wait"]
    assert written == MONEY


def test_with_no_run_the_end_says_nothing() -> None:
    written: list[str] = []
    new_runs().end(written.append)
    assert written == []


def test_each_run_has_the_same_caps_and_the_money_of_the_session() -> None:
    runs = new_runs(max_cost=Decimal("0.01"), max_calls=1)
    first, second = runs.new(lambda: None), runs.new(lambda: None)
    assert first is not second
    for run in (first, second):
        assert (run.max_cost, run.max_calls) == (Decimal("0.01"), 1)
    assert first.session is second.session


@pytest.mark.parametrize(
    "flag",
    [f"--max-cost={x}" for x in ("0", "NaN", "1_5", "-1", "")] + ["--max-calls=0", "--max-calls=x"],
)
def test_a_wrong_cap_is_exit_2_with_the_text_of_record(
    flag: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(start, "run_ui", lambda **_more: pytest.fail("the app starts"))
    texts = []
    for command in ("record", "ui"):
        assert cli.main([command, flag]) == 2
        texts.append(capsys.readouterr().err.replace(f"evalpin {command}", "evalpin X"))
    assert texts[0] == texts[1]
    assert texts[0]


COMMANDS = """
import json
import sys

if sys.argv[1] == "blocked":
    sys.modules["textual"] = None  # an import of it raises an error

from evalpin import cli

codes = {}
for args in (["init", "."], ["record", "--all"], ["check"], ["ui"]):
    codes[args[0]] = cli.main(args)
    if args[0] == "check":
        loaded = [name for name in sys.modules if name.startswith(("textual.", "evalpin.ui"))]
print("REPORT" + json.dumps({"codes": codes, "loaded": loaded}))
"""


@pytest.mark.parametrize("kind", ["blocked", "normal"])
def test_the_other_commands_work_without_textual_and_never_load_it(
    tmp_path: Path, kind: str
) -> None:
    done = subprocess.run(  # noqa: S603 - a fixed command
        [sys.executable, "-c", COMMANDS, kind],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout.split("REPORT")[1])
    assert report == {"codes": {"init": 0, "record": 0, "check": 0, "ui": 2}, "loaded": []}
