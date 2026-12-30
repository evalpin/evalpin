"""The start of ``evalpin ui``. These tests also run with no Textual, as in a normal installation."""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import tomllib
from importlib.metadata import PackageNotFoundError, requires
from pathlib import Path
from types import SimpleNamespace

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
