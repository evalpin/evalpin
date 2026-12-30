"""The money of ``evalpin ui``: the real app, the real run of ``record``, and a server that counts.

The server is on this computer, and the key is made up. A test for "no call" waits for longer than the
quiet second before it counts. At its end, a real yes makes calls. Without this control, 0 calls can
also mean that the server or the keys of the test do not work.

Each call can cost $0.625 (50 tokens, and $12500 for a million) and has a cost of $0.125 (10 tokens).
"""

from __future__ import annotations

import asyncio
import json
import signal
import sys
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any, Final

import pytest

pytest.importorskip("textual", reason="needs the extra `ui`")

from textual.events import Key
from textual.message import Message

from evalpin import cli, run_record
from evalpin.ui import screen, start
from evalpin.ui.live import QUIET_S, LiveRun, RunState
from evalpin.ui.screen import Details, ResultApp

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from conftest import Terminal

    Start = Callable[..., Terminal]

KEY: Final = "money-key-0123456789"  # gitleaks:allow
LIMIT_S: Final = 20  # a wait that takes so long is a fault
# The time from the question to a real yes. With exactly one second, a rounding error of the clock can
# make it a tiny bit too early.
QUIET: Final = QUIET_S + 0.01
CASES: Final = ["Case 1", "Case 2", "Case 3", "Case 4"]
TITLE: Final = "Record now? This makes 4 calls."
COST: Final = "highest possible cost $2.50 with no retry"
CONFIG: Final = """\
version: 1
providers:
  llm:
    type: openai-compatible
    base_url: http://127.0.0.1:PORT/v1
    api_key_env: LLM_KEY
    prices:
      m-1: {input_per_mtok: 0, output_per_mtok: 12500}
live: {max_cost_usd: 5, retries: 3}
suites:
  - name: qa
    provider: llm
    model: m-1
    params: {max_tokens: 50}
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - {id: exact, type: exact}
"""
SECOND: Final = "a-second-provider-with-the-longest-name4"  # 40 characters
JUDGE: Final = """\
      - id: tone
        type: llm-rubric
        provider: SECOND
        model: m-1
        params: {max_tokens: 20}
        options: {rubric: Be polite.}
"""


class Server(ThreadingHTTPServer):
    """``calls`` has the text of each call. While ``free`` is not set, no call gets a reply."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.calls: list[str] = []
        self.free = threading.Event()
        self.free.set()
        self.status: Callable[[int], int] = lambda _number: 200


class Handler(BaseHTTPRequestHandler):
    server: Server

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = request["messages"][-1]["content"]
        self.server.calls.append(text)
        number = len(self.server.calls)
        self.server.free.wait(LIMIT_S)
        status = self.server.status(number)
        content = '{"score": 5}' if text.startswith("{") else "Hello."
        answer = {
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10},
        }
        body = json.dumps(answer if status == 200 else {"error": {"message": "busy"}}).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass  # evalpin is gone

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base name
        """Print nothing."""


@pytest.fixture
def allow_loopback() -> bool:
    """Let the tests of this file connect to the local server. The rest stays blocked."""
    return True


@pytest.fixture
def server() -> Iterator[Server]:
    with Server() as httpd:
        thread = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        yield httpd
        httpd.free.set()
        httpd.shutdown()
        thread.join()


def write_project(root: Path, server: Server, *, judge: bool = False) -> Path:
    """Write a project with four cases and no recording."""
    root.mkdir()
    text = CONFIG.replace("PORT", str(server.server_port))
    if judge:
        first = text[text.index("  llm:") : text.index("live:")]
        second = first.replace("llm:", f"{SECOND}:")
        text = text.replace("live:", f"{second}live:") + JUDGE.replace("SECOND", SECOND)
    (root / "evalpin.yaml").write_text(text, encoding="utf-8")
    write_prompt(root, "Case")
    rows = [{"id": f"q-{n}", "vars": {"n": n}, "expected": "Hello."} for n in range(1, 5)]
    lines = "".join(f"{json.dumps(row)}\n" for row in rows)
    (root / "cases.jsonl").write_text(lines, encoding="utf-8")
    return root


def write_prompt(root: Path, word: str) -> None:
    text = f"messages: [{{role: user, content: '{word} {{{{ n }}}}'}}]\n"
    (root / "prompt.yaml").write_text(text, encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path, server: Server) -> Path:
    return write_project(tmp_path / "project", server)


def files(root: Path) -> dict[str, bytes]:
    """Return each file of the project. An empty folder does not count."""
    return {str(x.relative_to(root)): x.read_bytes() for x in root.rglob("*") if x.is_file()}


def recorded(root: Path) -> int:
    return len([name for name in files(root) if "recordings" in name])


class Player:
    """The app with the real run. A key has the time that the test says."""

    def __init__(self, pilot: Any, app: ResultApp, runs: start.Runs, server: Server) -> None:
        self.pilot, self.app, self.runs, self.server = pilot, app, runs, server

    @property
    def shown(self) -> str:
        """Return the words on the screen, with one space between them."""
        rows = self.app.screen._compositor.render_strips()
        return " ".join(" ".join(row.text for row in rows).split())

    @property
    def run(self) -> LiveRun:
        return self.runs._made[-1]

    async def until(self, found: Callable[[], bool]) -> None:
        end = time.monotonic() + LIMIT_S
        while not found():
            assert time.monotonic() < end, (self.shown, self.server.calls)
            await self.pilot.pause(0.01)

    async def shows(self, text: str) -> None:
        await self.until(lambda: text in self.shown)

    async def ask(self) -> float:
        """Press ``r``, and return the time when the complete question was on the screen."""
        await self.pilot.press("r")
        return await self.since()

    async def since(self) -> float:
        await self.until(lambda: self.app.confirm is not None)
        assert self.app.confirm is not None
        return self.app.confirm._last

    def send(self, key: str, moment: float) -> None:
        """Put the key into the queue of the app, and do not wait."""
        event = Key(key, key if len(key) == 1 else None)
        event.time = moment
        self.app.post_message(event)

    async def key(self, key: str, moment: float) -> None:
        self.send(key, moment)
        await self.pilot.pause()

    async def agree(self) -> None:
        """Give a real yes: the question, one quiet second, and ``y``."""
        await self.key("y", await self.ask() + QUIET)

    async def over(self) -> None:
        await self.until(lambda: self.app.live is None)

    async def no_call(self) -> None:
        """Prove that no call goes out, also not after the quiet second."""
        await self.pilot.pause(QUIET_S + 0.5)
        assert self.server.calls == []


def play(
    root: Path,
    server: Server,
    use: Callable[[Player], Any],
    size: tuple[int, int] = (100, 30),
    **caps: Any,
) -> list[str]:
    """Use the app, and return the lines after it."""
    config = root / "evalpin.yaml"
    runs = start.Runs(config=config, suites=(), base_ref=None, environ={"LLM_KEY": KEY}, **caps)
    app = ResultApp(runs.check(), runs)

    async def main() -> None:
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await use(Player(pilot, app, runs, server))

    lines: list[str] = []
    try:
        asyncio.run(main())
    finally:
        app.permit_nothing()
        server.free.set()
        assert runs.end(lines.append) is None
    return lines


# ------------------------------------------------------------------ no call without a real yes


def test_only_a_real_yes_makes_a_call(project: Path, server: Server) -> None:
    async def use(player: Player) -> None:
        before = files(project)
        for key in ("n", "enter", "escape", "s", "r", "down", "Y", "space"):
            await player.ask()
            await player.pilot.press(key)
            assert TITLE not in player.shown, key
            await player.over()
        await player.ask()
        for place in ((1, 1), (10, 8), (50, 12), (3, 25), (90, 25)):
            await player.pilot.click(offset=place)
        await player.no_call()
        assert TITLE in player.shown
        assert files(project) == before
        await player.pilot.press("escape")
        await player.over()
        await player.agree()
        await player.over()
        assert server.calls == CASES

    play(project, server, use)


@pytest.mark.parametrize("key", ["q", "ctrl+q"])
def test_the_end_of_the_app_is_a_no(project: Path, server: Server, key: str) -> None:
    async def use(player: Player) -> None:
        await player.ask()
        await player.pilot.press(key)

    before = files(project)
    assert play(project, server, use) == []
    time.sleep(QUIET_S + 0.5)
    assert server.calls == []
    assert files(project) == before


def test_a_y_that_is_too_early_or_held_makes_no_call(project: Path, server: Server) -> None:
    async def use(player: Player) -> None:
        since = await player.ask()
        moments = [0.5, 1.0, *(1.05 + 0.05 * n for n in range(60))]
        for moment in moments:
            await player.key("y", since + moment)
        await player.no_call()
        assert TITLE in player.shown
        assert "Too early. Wait one second, then press y." in player.shown
        await player.key("y", since + moments[-1] + QUIET)
        await player.over()
        assert server.calls == CASES

    play(project, server, use)


def test_a_y_that_waited_for_the_app_makes_no_call(project: Path, server: Server) -> None:
    async def use(player: Player) -> None:
        await player.ask()
        key = threading.Timer(0.2, lambda: player.app.post_message(Key("y", "y")))
        key.start()
        time.sleep(2)  # the app does nothing for so long
        await player.pilot.pause()
        assert "Too early." in player.shown
        await player.no_call()
        await player.key("y", await player.since() + QUIET)
        await player.over()
        assert server.calls == CASES

    play(project, server, use)


def test_a_y_from_the_time_of_a_slow_drawing_makes_no_call(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys: list[threading.Timer] = []
    render = Details.render

    def slow(self: Details) -> Any:
        found = render(self)
        if TITLE in found.plain and not keys:
            app = self.app
            keys.append(threading.Timer(1.5, lambda: app.post_message(Key("y", "y"))))
            keys[0].start()
            time.sleep(2)
        return found

    async def use(player: Player) -> None:
        await player.pilot.press("r")
        await player.until(lambda: bool(keys))
        await player.no_call()
        await player.key("y", await player.since() + QUIET)
        await player.over()
        assert server.calls == CASES

    monkeypatch.setattr(Details, "render", slow)
    play(project, server, use)


def test_a_y_for_a_question_that_is_not_complete_makes_no_call(
    project: Path, server: Server
) -> None:
    async def use(player: Player) -> None:
        await player.pilot.press("r")
        await player.until(lambda: player.app.status is not None and player.app._asks)
        await player.shows("too small")
        await player.key("y", Message().time + 9)
        await player.no_call()
        await player.pilot.resize_terminal(100, 30)
        since = await player.since()
        await player.pilot.resize_terminal(50, 8)
        await player.key("y", since + 5)
        await player.no_call()
        await player.pilot.resize_terminal(100, 30)
        again = await player.since()
        assert again > since + QUIET_S  # the quiet second starts again
        await player.key("y", again + 0.9)
        await player.no_call()
        await player.key("y", again + 0.9 + QUIET)
        await player.over()
        assert server.calls == CASES

    play(project, server, use, size=(50, 8))


def test_there_is_only_one_run_at_a_time(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    last, go_on = threading.Event(), threading.Event()
    finish = run_record._finish

    def slow(*args: Any) -> None:
        last.set()
        go_on.wait(LIMIT_S)
        finish(*args)

    async def use(player: Player) -> None:
        server.free.clear()
        await player.agree()
        await player.until(lambda: len(server.calls) == 1)
        await player.pilot.press("r")
        server.free.set()
        await player.until(last.is_set)  # after the last call, and before the end
        await player.pilot.press("r")
        await player.pilot.pause(0.2)
        assert len(player.runs._made) == 1
        assert "Record now?" not in player.shown
        go_on.set()
        await player.over()
        assert server.calls == CASES

    monkeypatch.setattr(run_record, "_finish", slow)
    play(project, server, use)


# ------------------------------------------------------------------ the price before the yes


@pytest.mark.parametrize("size", [(60, 16), (80, 24), (120, 30)])
def test_the_question_shows_the_complete_price(
    tmp_path: Path, server: Server, size: tuple[int, int]
) -> None:
    """4 replies cost up to $2.50, and 4 grades with 20 tokens up to $1.00."""
    host = "host 127.0.0.1, key from providers."
    wanted = [
        "Record now? This makes up to 8 calls.",
        "estimated cost $3.50 with no retry, spend cap $5.00",
        "4 grades need a reply that is not known yet",
        f"provider llm: {host}llm.api_key_env",
        f"provider {SECOND}: {host}{SECOND}.api_key_env",
    ]

    async def use(player: Player) -> None:
        since = await player.ask()
        assert [
            text for text in wanted if text.replace(" ", "") not in without_spaces(player)
        ] == []
        await player.key("y", since + QUIET)
        await player.over()
        assert len(server.calls) == 8

    def without_spaces(player: Player) -> str:
        return player.shown.replace(" ", "")

    play(write_project(tmp_path / "judge", server, judge=True), server, use, size=size)


def test_a_file_that_changes_in_the_question_does_not_change_the_calls(
    project: Path, server: Server
) -> None:
    async def use(player: Player) -> None:
        since = await player.ask()
        write_prompt(project, "Different")
        await player.key("y", since + QUIET)
        await player.over()
        assert server.calls == CASES
        await player.pilot.press("escape")
        await player.shows("r record")  # the recordings are stale for the new prompt
        await player.ask()
        assert TITLE in player.shown

    play(project, server, use)


def test_each_run_shows_the_money_and_gets_the_same_caps(project: Path, server: Server) -> None:
    async def use(player: Player) -> None:
        since = await player.ask()
        assert "This makes 1 of 4 calls." in player.shown
        assert f"{COST}, spend cap $3.00" in player.shown
        assert "call cap 1, so the run makes at most 1 call" in player.shown
        assert "since the app started" not in player.shown
        await player.key("y", since + QUIET)
        await player.over()
        assert server.calls == CASES[:1]
        assert "the call cap is reached" in player.shown
        since = await player.ask()
        assert "This makes 1 of 3 calls. 1 recording is fresh." in player.shown
        assert "highest possible cost $1.875 with no retry, spend cap $3.00" in player.shown
        assert "spent since the app started: $0.125. This run has its own spend cap" in player.shown
        assert server.calls == CASES[:1]
        await player.key("y", since + QUIET)
        await player.over()
        assert server.calls == CASES[:2]

    lines = play(project, server, use, max_cost=Decimal(3), max_calls=1)
    assert lines[-1] == "record: spent since the app started: $0.25"


@pytest.mark.parametrize("fault", ["cap", "key"])
def test_an_error_of_the_plan_has_no_question(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    async def use(player: Player) -> None:
        if fault == "key":
            monkeypatch.setattr(player.runs, "_environ", {})
        await player.pilot.press("r")
        await player.over()
        assert "Record now?" not in player.shown
        if fault == "cap":
            assert "The planned calls can cost up to $2.50; the cap is $1.00" in player.shown
        else:
            assert "the API key of the provider" in player.shown
        await player.key("y", Message().time + 9)
        await player.no_call()

    play(project, server, use, max_cost=Decimal(1) if fault == "cap" else None)


def test_with_no_calls_the_scores_need_a_yes_too(project: Path, server: Server) -> None:
    async def use(player: Player) -> None:
        await player.agree()
        await player.over()
        text = (project / "evalpin.yaml").read_text("utf-8")
        (project / "evalpin.yaml").write_text(text.replace("id: exact,", "id: same,"), "utf-8")
        before = files(project)
        await player.pilot.press("escape")
        since = await player.ask()
        assert "0 calls. Write the scores?" in player.shown
        await player.pilot.pause(QUIET_S + 0.5)
        assert files(project) == before
        await player.key("y", since + QUIET)
        await player.over()
        assert files(project) != before
        assert server.calls == CASES

    play(project, server, use)


# ------------------------------------------------------------------ after a yes


def test_a_run_makes_the_files_of_the_command(
    project: Path, server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def use(player: Player) -> None:
        await player.agree()
        await player.over()
        assert server.calls == CASES
        assert "The result above is new." in player.shown

    assert play(project, server, use) == ["record: 4 of 4 recordings written, 4 calls, $0.50"]
    command = write_project(tmp_path / "command", server)
    monkeypatch.setenv("LLM_KEY", KEY)
    assert cli.main(["record", "--config", str(command / "evalpin.yaml")]) == 0
    assert files(project) == files(command)


@pytest.mark.parametrize("key", ["s", "escape"])
def test_a_stop_ends_after_the_current_call_and_a_new_run_asks(
    project: Path, server: Server, key: str
) -> None:
    async def use(player: Player) -> None:
        server.free.clear()
        await player.agree()
        await player.until(lambda: len(server.calls) == 1)
        await player.shows("Waiting for the reply to qa/q-1.")
        await player.pilot.press(key)
        assert "Stops after this call." in player.shown
        server.free.set()
        await player.over()
        await player.pilot.pause(0.5)
        assert server.calls == CASES[:1]
        assert recorded(project) == 1
        since = await player.ask()
        assert "This makes 3 calls. 1 recording is fresh." in player.shown
        await player.pilot.pause(QUIET_S + 0.5)
        assert server.calls == CASES[:1]
        await player.key("y", since + QUIET)
        await player.over()
        assert server.calls == CASES

    play(project, server, use)


@pytest.mark.parametrize(("key", "calls"), [("escape", 1), ("s", 1), ("enter", 4), ("y", 4)])
def test_a_key_directly_after_the_yes_does_not_hide_the_run(
    project: Path, server: Server, key: str, calls: int
) -> None:
    """``esc`` and ``s`` stop the run. At most the call that is open then goes out."""

    async def use(player: Player) -> None:
        server.free.clear()
        since = await player.ask()
        player.send("y", since + QUIET)
        player.send(key, since + QUIET + 0.01)
        await player.pilot.pause()
        # `esc` can be so quick that the run is over before its first call.
        assert "Recording." in player.shown or (player.app.live is None and calls == 1)
        server.free.set()
        await player.over()
        await player.pilot.pause(0.5)
        made = len(server.calls)
        assert made == 4 if calls == 4 else made <= 1
        if made:
            assert f"recordings written, {made} call" in player.shown

    play(project, server, use)


def test_retries_stop_at_the_cap_and_the_screen_has_their_money(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """$0.125, and then three attempts with $0.625 are $2.00. One more can be above $2.50."""
    monkeypatch.setattr("evalpin.run_record._sleep", lambda _seconds: None)
    server.status = lambda number: 200 if number == 1 else 503

    async def use(player: Player) -> None:
        await player.agree()
        await player.over()
        assert server.calls == ["Case 1", "Case 2", "Case 2", "Case 2"]
        assert "4 calls, $2.00" in player.shown
        assert "the spend cap is reached" in player.shown

    play(project, server, use, max_cost=Decimal("2.50"))


def test_a_stop_in_the_wait_before_a_retry_makes_no_new_attempt(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits, go_on = threading.Event(), threading.Event()

    def sleep(_seconds: float) -> None:
        waits.set()
        go_on.wait(LIMIT_S)

    async def use(player: Player) -> None:
        await player.agree()
        await player.until(waits.is_set)
        await player.pilot.pause()
        await player.pilot.press("s")
        assert "Stops now. No new call starts." in player.shown
        assert "Stops after this call." not in player.shown
        go_on.set()
        await player.over()
        await player.pilot.pause(0.5)
        assert server.calls == CASES[:1]
        assert player.run.status.state is RunState.STOPPED

    server.status = lambda _number: 503
    monkeypatch.setattr("evalpin.run_record._sleep", sleep)
    play(project, server, use)


def test_a_run_looks_for_the_terminal_before_each_call(
    project: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a quick model, many calls can go out before the app looks again."""
    gone = threading.Event()
    monkeypatch.setattr(screen, "_TERMINAL_S", 3600)
    monkeypatch.setattr(ResultApp, "_terminal_is_gone", property(lambda _app: gone.is_set()))

    async def use(player: Player) -> None:
        server.free.clear()
        await player.agree()
        await player.until(lambda: len(server.calls) == 1)
        gone.set()
        server.free.set()
        await player.until(lambda: player.run.status.over)
        assert server.calls == CASES[:1]
        assert recorded(project) == 1

    play(project, server, use)


# ------------------------------------------------------------------ the real command in a terminal

posix = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no pty")

# Change one part, and then start the real command.
CHANGED: Final = """
import os, sys, time
from evalpin import cli, run_record
from evalpin.ui.screen import Details

def bug_in_the_drawing():
    render = Details.render
    def broken(self):
        if self.app.status is not None and self.app.status.calling:
            raise RuntimeError("broken part")
        return render(self)
    Details.render = broken

def bug_in_the_run():
    def broken(*args):
        raise RuntimeError("broken part")
    run_record.write_recording = broken

def slow_write():
    replace, write = os.replace, run_record.write_recording
    def slow(*args):
        print("writes now", file=sys.__stderr__, flush=True)
        time.sleep(0.5)
        replace(*args)
    def write_slowly(*args):
        os.replace = slow
        write(*args)
    run_record.write_recording = write_slowly

globals()[sys.argv[1]]()
sys.exit(cli.main(["ui"]))
"""


def open_app(terminal: Start, *command: str, **more: str) -> Terminal:
    app = terminal(*(command or ("-m", "evalpin", "ui")), LLM_KEY=KEY, **more)
    app.shows("r record")
    time.sleep(0.3)
    return app


def agree(app: Terminal, keys: str = "y") -> None:
    """Wait for the question and for the quiet second, and then write ``keys``."""
    app.text = ""
    app.press("r")
    app.shows(TITLE)
    time.sleep(QUIET_S + 0.3)
    app.press(keys)


def wait_for(app: Terminal, server: Server, calls: int) -> None:
    app.until(lambda: len(server.calls) >= calls)


@posix
@pytest.mark.parametrize(
    ("keys", "in_the_question"),
    [
        ("ry", ""),
        ("/ry\x1b", ""),
        ("/try\ry\x1b", ""),
        ("\x1b[200~r\ry\r\x1b[201~", ""),
        ("/\x1b[200~r\ry\r\x1b[201~\x1b", ""),
        ("r\ry", ""),
        ("", "\x1b[200~y\ry\x1b[201~"),
        ("", "try\ry"),
    ],
)
def test_no_text_in_one_write_makes_a_call(
    terminal: Start, project: Path, server: Server, keys: str, in_the_question: str
) -> None:
    before = files(project)
    app = open_app(terminal)
    if in_the_question:
        agree(app, in_the_question)
    else:
        app.press(keys)
    time.sleep(QUIET_S + 0.5)
    assert server.calls == []
    assert files(project) == before
    app.press("\x11")
    assert app.end() == 0
    assert server.calls == []


@posix
def test_a_real_yes_in_a_terminal_makes_the_calls(terminal: Start, server: Server) -> None:
    """The control of the test above. A variable of Textual that presses keys has no effect."""
    app = open_app(terminal, TEXTUAL_PRESS="r,y")
    time.sleep(QUIET_S + 0.5)
    assert server.calls == []
    assert TITLE not in app.read()
    agree(app, "y\r")  # `enter` after the `y` is a habit
    app.shows("4 of 4 recordings written, 4 calls, $0.50")
    app.shows("The result above is new.")  # the run is over, and not only its last call
    assert server.calls == CASES
    app.press("q")
    assert app.end() == 0
    assert app.after == "record: 4 of 4 recordings written, 4 calls, $0.50"


@posix
def test_esc_directly_after_the_yes_stops_the_run(terminal: Start, server: Server) -> None:
    server.free.clear()
    app = open_app(terminal)
    agree(app, "y\x1b")
    app.shows("Recording.")
    app.shows("Stops")
    server.free.set()
    time.sleep(0.5)
    assert len(server.calls) <= 1
    app.press("q")
    assert app.end() == 0


WAITS: Final = "This waits for the end of the current call."


@posix
@pytest.mark.parametrize("key", ["q", "\x11"])
def test_after_q_the_current_call_ends_and_is_on_the_disk(
    terminal: Start, project: Path, server: Server, key: str
) -> None:
    server.free.clear()
    app = open_app(terminal)
    agree(app)
    wait_for(app, server, 1)
    app.press(key)
    app.until(lambda: WAITS in app.after)
    server.free.set()
    assert app.end() == 0
    assert app.after.endswith("record: 1 of 4 recordings written, 1 call, $0.125")
    assert server.calls == CASES[:1]
    assert recorded(project) == 1


@posix
@pytest.mark.parametrize(
    ("first", "number", "code"),
    [("q", signal.SIGINT, 130), ("", signal.SIGINT, 130), ("", signal.SIGTERM, -signal.SIGTERM)],
)
def test_a_signal_does_not_wait_for_the_call(
    terminal: Start, server: Server, first: str, number: signal.Signals, code: int
) -> None:
    server.free.clear()
    app = open_app(terminal)
    agree(app)
    wait_for(app, server, 1)
    if first:
        app.press(first)
        app.until(lambda: WAITS in app.after)
    began = time.monotonic()
    app.process.send_signal(number)
    app.until(lambda: app.process.poll() is not None)
    assert time.monotonic() - began < LIMIT_S / 2  # the server holds the reply for longer
    assert app.process.wait() == code
    app.read()
    if number == signal.SIGINT:
        assert "record: the call for qa/q-1 did not end. You can pay for it" in app.after
    server.free.set()
    time.sleep(0.5)
    assert server.calls == CASES[:1]


@posix
@pytest.mark.parametrize("with_signal", [True, False])
def test_no_call_starts_after_the_terminal_is_gone(
    terminal: Start, project: Path, server: Server, with_signal: bool
) -> None:
    """With ``nohup``, there is no signal. The app must see it, and keep the reply that comes."""
    server.free.clear()
    app = open_app(terminal)
    agree(app)
    wait_for(app, server, 1)
    app.hang_up()
    if with_signal:
        app.process.send_signal(signal.SIGHUP)
    time.sleep(0.5)
    server.free.set()
    time.sleep(1.5)
    assert server.calls == CASES[:1]
    app.process.wait(LIMIT_S)
    assert server.calls == CASES[:1]
    assert recorded(project) == (0 if with_signal else 1)


@posix
def test_ctrl_c_while_a_recording_is_written_leaves_no_temporary_file(
    terminal: Start, project: Path, server: Server
) -> None:
    server.free.clear()
    app = open_app(terminal, "-c", CHANGED, "slow_write")
    agree(app)
    wait_for(app, server, 1)
    app.press("q")
    app.until(lambda: WAITS in app.after)
    server.free.set()
    app.until(lambda: "writes now" in app.after)
    app.process.send_signal(signal.SIGINT)
    assert app.end() == 130
    assert [name for name in files(project) if name.endswith(".tmp")] == []
    assert recorded(project) == 1
    assert cli.main(["check", "--config", str(project / "evalpin.yaml")]) == 3  # not damaged


@posix
@pytest.mark.parametrize(("bug", "written"), [("bug_in_the_drawing", 1), ("bug_in_the_run", 0)])
def test_a_bug_makes_no_new_call_and_shows_the_money(
    terminal: Start, server: Server, bug: str, written: int
) -> None:
    """A bug of the run comes after ``q`` here, so the app cannot show it."""
    server.free.clear()
    app = open_app(terminal, "-c", CHANGED, bug)
    agree(app)
    wait_for(app, server, 1)
    if bug == "bug_in_the_run":
        app.press("q")
    app.until(lambda: WAITS in app.after)
    server.free.set()
    assert app.end() == 70
    assert f"record: {written} of 4 recordings written, 1 call, $0.125" in app.after
    assert "internal error" in app.after
    assert KEY not in app.text
    time.sleep(0.5)
    assert server.calls == CASES[:1]
