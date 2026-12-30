"""The money rules of a run in the app, with the real ``run_record`` and a local HTTP server.

The server counts the calls. No test has a screen: ``Screen`` below does what a screen must do.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import pairwise
from typing import TYPE_CHECKING, Final

import pytest

from evalpin import cli
from evalpin.config import load_project
from evalpin.errors import EvalpinError, redact, register_secret
from evalpin.ledger import usd
from evalpin.record_events import LiveProvider, Planned
from evalpin.ui.live import Confirm, LiveRun, RunState, Session, Status, _question
from evalpin.ui.start import register_keys

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from pathlib import Path

KEY: Final = "live-key-0123456789"  # gitleaks:allow
TIME_S: Final = 20  # a wait that takes so long is a fault
CONFIG: Final = """\
version: 1
providers:
  llm:
    type: openai-compatible
    base_url: http://127.0.0.1:PORT/v1
    api_key_env: LLM_KEY
    prices:
      m-1: {input_per_mtok: 1, output_per_mtok: 1}
live: {max_cost_usd: CAP, retries: RETRIES}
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
JUDGE: Final = """\
      - id: tone
        type: llm-rubric
        provider: llm
        model: m-1
        params: {max_tokens: 20}
        options: {rubric: Be polite.}
"""


class Server(ThreadingHTTPServer):
    """``status`` gives the HTTP status of each call. A call waits for ``free`` if it is ``held``."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.calls: list[str] = []
        self.held: set[int] = set()
        self.free = threading.Event()
        self.arrived = threading.Condition()
        self.status: Callable[[int], int] = lambda _number: 200

    def wait_for(self, number: int) -> None:
        with self.arrived:
            assert self.arrived.wait_for(lambda: len(self.calls) >= number, TIME_S)


class Handler(BaseHTTPRequestHandler):
    server: Server

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = request["messages"][-1]["content"]
        with self.server.arrived:
            self.server.calls.append(text)
            number = len(self.server.calls)
            self.server.arrived.notify_all()
        if number in self.server.held:
            self.server.free.wait(TIME_S)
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
            pass  # the client is gone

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


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Return the waits before the retries. The test does not wait."""
    found: list[float] = []
    monkeypatch.setattr("evalpin.run_record._sleep", found.append)
    return found


@pytest.fixture
def quick_look(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let a question look 6 times in 0.3 seconds if the app is still there."""
    monkeypatch.setattr("evalpin.ui.live._LOOK_S", 0.05)


def project(
    root: Path, server: Server, *, cap: str = "1", retries: int = 0, judge: bool = False
) -> Path:
    """Write a project with four cases and no recording."""
    root.mkdir(exist_ok=True)
    text = CONFIG.replace("PORT", str(server.server_port)).replace("CAP", cap)
    text = text.replace("RETRIES", str(retries)) + (JUDGE if judge else "")
    config = root / "evalpin.yaml"
    config.write_text(text, encoding="utf-8")
    (root / "prompt.yaml").write_text(
        "messages: [{role: user, content: 'Case {{ n }}'}]\n", encoding="utf-8"
    )
    rows = [
        json.dumps({"id": f"q-{n}", "vars": {"n": n}, "expected": "Hello."}) for n in range(1, 5)
    ]
    (root / "cases.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return config


def files(root: Path) -> dict[str, bytes]:
    """Return each file of the project. An empty folder does not count."""
    return {str(x.relative_to(root)): x.read_bytes() for x in root.rglob("*") if x.is_file()}


class Screen:
    """Do what a screen must do: get a message for each change, and read the status."""

    def __init__(
        self,
        config: Path,
        session: Session | None = None,
        *,
        environ: Mapping[str, str] | None = None,
        max_cost: Decimal | None = None,
        max_calls: int | None = None,
    ) -> None:
        self.news = threading.Condition()
        self.seen: list[RunState] = []
        self.history: list[Status] = []
        self.broken_in: RunState | None = None
        self.at_state: dict[RunState, Callable[[], None]] = {}
        self.at_call: dict[str, Callable[[], None]] = {}  # what happens when this call starts
        self.run = LiveRun(
            config=config,
            suites=(),
            environ={"LLM_KEY": KEY} if environ is None else environ,
            session=session or Session(),
            changed=self.changed,
            max_cost=max_cost,
            max_calls=max_calls,
        )
        self.run.start()

    def changed(self) -> None:
        with self.news:
            self.history.append(self.run.status)
            state = self.history[-1].state
            if not self.seen or self.seen[-1] is not state:
                self.seen.append(state)
            self.news.notify_all()
            if action := self.at_state.pop(state, None):
                action()
            if state is self.broken_in:
                raise RuntimeError("no app")
            if self.history[-1].calling and (
                action := self.at_call.pop(self.history[-1].current, None)
            ):
                action()

    def until(self, state: RunState) -> Status:
        with self.news:
            assert self.news.wait_for(lambda: state in self.seen or self.run.status.over, TIME_S)
            assert state in self.seen, self.run.status
        return self.run.status

    def end(self) -> Status:
        assert self.run.wait(TIME_S)
        return self.run.status


# ---------------------------------------------------------------- the answer


def test_the_question_has_the_calls_the_cost_and_the_host(tmp_path: Path, server: Server) -> None:
    screen = Screen(project(tmp_path, server))
    question = screen.until(RunState.ASKS).question
    assert question is not None
    assert question.title == "Record now? This makes 4 calls."
    cost, provider = question.facts
    assert cost.startswith("highest possible cost $0.00")
    assert cost.endswith(" with no retry, spend cap $1.00")
    assert provider == "provider llm: host 127.0.0.1, key from providers.llm.api_key_env"
    screen.run.answer(yes=False)
    screen.end()


@pytest.mark.usefixtures("quick_look")
def test_with_no_answer_or_a_no_there_is_no_call_and_no_file(
    tmp_path: Path, server: Server
) -> None:
    config = project(tmp_path, server)
    before = files(tmp_path)
    screen = Screen(config)
    screen.until(RunState.ASKS)
    assert not screen.run.wait(0.3)  # it waits, and it does not go on
    assert server.calls == []
    screen.run.answer(yes=False)
    screen.run.answer(yes=True)  # only the first answer counts
    status = screen.end()
    assert status.state is RunState.DECLINED
    assert status.question is None
    assert status.last_lines() == []
    assert (server.calls, files(tmp_path)) == ([], before)
    # The test of the folders comes before the question, so they can stay with nothing in them.
    folders = sorted(x.relative_to(tmp_path).as_posix() for x in tmp_path.rglob("*") if x.is_dir())
    assert folders == [".evalpin", ".evalpin/recordings", ".evalpin/recordings/qa"]


def test_a_yes_makes_the_calls_and_the_files_of_the_command(tmp_path: Path, server: Server) -> None:
    session = Session()
    screen = Screen(project(tmp_path / "app", server), session)
    screen.until(RunState.ASKS)
    screen.run.answer(yes=True)
    status = screen.end()
    assert status.state is RunState.DONE
    assert screen.seen == [RunState.PLANS, RunState.ASKS, RunState.RUNS, RunState.DONE]
    assert server.calls == ["Case 1", "Case 2", "Case 3", "Case 4"]
    # 4 calls with 10 + 10 tokens, and $1 for a million tokens.
    assert session.spent_usd == Decimal("0.00008")
    assert status.last_lines() == ["record: 4 of 4 recordings written, 4 calls, $0.00008"]
    assert status.progress.scored is not None
    config = project(tmp_path / "command", server)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("LLM_KEY", KEY)
        assert cli.main(["record", "--config", str(config)]) == 0
    assert files(tmp_path / "app") == files(tmp_path / "command")


@pytest.mark.usefixtures("quick_look")
def test_an_answer_before_the_question_does_not_count(tmp_path: Path, server: Server) -> None:
    config = project(tmp_path, server)
    run = LiveRun(
        config=config,
        suites=(),
        environ={"LLM_KEY": KEY},
        session=Session(),
        changed=lambda: None,
    )
    run.answer(yes=True)
    run.start()
    assert not run.wait(0.3)
    assert run.status.state is RunState.ASKS
    run.close()
    assert run.wait(TIME_S)
    assert server.calls == []


def test_with_no_calls_the_scores_need_a_yes_too(tmp_path: Path, server: Server) -> None:
    config = project(tmp_path, server)
    first = Screen(config)
    first.until(RunState.ASKS)
    first.run.answer(yes=True)
    first.end()
    scores = tmp_path / ".evalpin" / "scores.json"
    good = scores.read_bytes()
    scores.unlink()
    for yes in (False, True):
        before = files(tmp_path)
        screen = Screen(config)
        question = screen.until(RunState.ASKS).question
        assert question is not None
        assert (question.title, question.facts) == ("0 calls. Write the scores?", ())
        assert files(tmp_path) == before
        screen.run.answer(yes=yes)
        screen.end()
        assert scores.exists() is yes
    assert scores.read_bytes() == good
    assert len(server.calls) == 4


@pytest.mark.parametrize("way", ["broken", "close"])
def test_if_the_app_ends_after_the_yes_there_are_no_new_scores(
    tmp_path: Path, server: Server, way: str
) -> None:
    """With no call, nothing comes between the yes and the score file."""
    config = project(tmp_path, server)
    first = Screen(config)
    first.until(RunState.ASKS)
    first.run.answer(yes=True)
    first.end()
    (tmp_path / ".evalpin" / "scores.json").unlink()
    before = files(tmp_path)
    screen = Screen(config)
    screen.until(RunState.ASKS)
    if way == "broken":
        screen.broken_in = RunState.RUNS
    else:
        screen.at_state[RunState.RUNS] = screen.run.close
    screen.run.answer(yes=True)
    assert screen.end().state is RunState.STOPPED
    assert files(tmp_path) == before


# ---------------------------------------------------------------- the stop


def test_a_stop_keeps_the_current_call_and_a_new_run_asks_again(
    tmp_path: Path, server: Server
) -> None:
    config, session = project(tmp_path, server), Session()
    server.held = {2}
    screen = Screen(config, session)
    screen.until(RunState.ASKS)
    screen.run.answer(yes=True)
    server.wait_for(2)
    assert screen.run.status.current == "qa/q-2"
    screen.run.stop()
    assert screen.run.status.stopping
    assert not screen.run.status.over
    # What the user sees after Ctrl-C at this time.
    assert screen.run.status.last_lines() == [
        "record: 1 of 4 recordings written, 1 call, $0.00002",
        "record: the call for qa/q-2 did not end. You can pay for it",
    ]
    server.free.set()
    status = screen.end()
    assert status.state is RunState.STOPPED
    assert status.last_lines() == ["record: 2 of 4 recordings written, 2 calls, $0.00004"]
    # The screen gets no message about a call that does not go out.
    assert {x.current for x in screen.history} == {"", "qa/q-1", "qa/q-2"}
    names = sorted(x.name for x in (tmp_path / ".evalpin/recordings/qa").iterdir())
    assert names == ["q-1.json", "q-2.json"]
    assert not (tmp_path / ".evalpin/scores.json").exists()

    again = Screen(config, session)
    question = again.until(RunState.ASKS).question
    assert question is not None
    assert question.title == "Record now? This makes 2 calls. 2 recordings are fresh."
    assert question.facts[-1] == (
        "spent since the app started: $0.00004. This run has its own spend cap"
    )
    assert len(server.calls) == 2
    again.run.answer(yes=True)
    assert again.end().state is RunState.DONE
    assert server.calls == ["Case 1", "Case 2", "Case 3", "Case 4"]
    assert session.spent_usd == Decimal("0.00008")


def test_a_stop_before_the_question_is_a_no(tmp_path: Path, server: Server) -> None:
    run = LiveRun(
        config=project(tmp_path, server),
        suites=(),
        environ={"LLM_KEY": KEY},
        session=Session(),
        changed=lambda: None,
    )
    run.stop()
    run.start()
    assert run.wait(TIME_S)
    assert run.status.state is RunState.DECLINED
    assert server.calls == []


def test_a_stop_in_the_question_is_a_no(tmp_path: Path, server: Server) -> None:
    screen = Screen(project(tmp_path, server))
    screen.until(RunState.ASKS)
    screen.run.stop()
    screen.run.answer(yes=True)
    assert screen.end().state is RunState.DECLINED
    assert server.calls == []


def test_a_stop_during_the_wait_before_a_retry_makes_no_new_attempt(
    tmp_path: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.status = lambda _number: 503
    screen = Screen(project(tmp_path, server, retries=3))
    in_the_wait: list[Status] = []

    def sleep(_seconds: float) -> None:
        in_the_wait.append(screen.run.status)
        screen.run.stop()

    monkeypatch.setattr("evalpin.run_record._sleep", sleep)
    screen.until(RunState.ASKS)
    screen.run.answer(yes=True)
    assert screen.end().state is RunState.STOPPED
    assert server.calls == ["Case 1"]
    (status,) = in_the_wait
    assert (status.current, status.calling) == ("qa/q-1", False)
    (line,) = status.last_lines()  # no call is open, so there is no line about it
    assert line.startswith("record: 0 of 4 recordings written, 1 call, $0.0000")


# ---------------------------------------------------------------- the end of the app


@pytest.mark.parametrize("way", ["close", "broken"])
def test_if_the_app_ends_in_the_question_there_is_no_call(
    tmp_path: Path, server: Server, way: str
) -> None:
    config = project(tmp_path, server)
    before = files(tmp_path)
    screen = Screen(config)
    if way == "broken":
        screen.broken_in = RunState.ASKS
    else:
        screen.until(RunState.ASKS)
        screen.run.close()
    status = screen.end()
    screen.run.answer(yes=True)
    assert status.state is RunState.DECLINED
    assert (server.calls, files(tmp_path)) == ([], before)


@pytest.mark.parametrize("way", ["close", "broken"])
def test_if_the_app_ends_in_a_run_no_new_call_starts(
    tmp_path: Path, server: Server, way: str
) -> None:
    server.held = {1}
    screen = Screen(project(tmp_path, server))
    screen.until(RunState.ASKS)
    screen.run.answer(yes=True)
    server.wait_for(1)
    if way == "broken":
        screen.broken_in = RunState.RUNS  # the message after the current call fails
    else:
        screen.run.close()
        assert screen.run.status.stopping
    server.free.set()
    status = screen.end()
    assert status.state is RunState.STOPPED
    assert status.progress.total.written == 1
    assert server.calls == ["Case 1"]


@pytest.mark.parametrize("way", ["error", "cancelled", "close", "stop"])
@pytest.mark.parametrize("number", [1, 2])
def test_if_the_app_ends_at_the_start_of_a_call_this_call_does_not_go_out(
    tmp_path: Path, server: Server, way: str, number: int
) -> None:
    """The message about the call comes before the call, so the app can be gone after it."""
    session = Session()
    screen = Screen(project(tmp_path, server), session)
    screen.until(RunState.ASKS)

    def end() -> None:
        if way == "close":
            screen.run.close()
        elif way == "stop":
            screen.run.stop()
        else:
            raise RuntimeError("no app") if way == "error" else asyncio.CancelledError

    screen.at_call = {f"qa/q-{number}": end}
    screen.run.answer(yes=True)
    status = screen.end()
    assert server.calls == ["Case 1"][: number - 1]
    assert (status.state, status.bug) == (RunState.STOPPED, None)
    assert status.progress.total.calls == number - 1
    assert session.spent_usd == Decimal("0.00002") * (number - 1)
    assert not status.calling


def test_an_error_at_the_last_message_is_not_a_bug(tmp_path: Path, server: Server) -> None:
    def gone() -> None:
        raise asyncio.CancelledError

    run = LiveRun(
        config=project(tmp_path, server), suites=(), environ={}, session=Session(), changed=gone
    )
    run.start()  # there is no key, so the first message is also the last one
    assert run.wait(TIME_S)
    assert run.status.state is RunState.FAILED


def test_if_the_main_thread_is_gone_a_yes_starts_nothing(
    tmp_path: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    screen = Screen(project(tmp_path, server))
    screen.until(RunState.ASKS)
    gone = threading.Thread(target=lambda: None)
    gone.start()
    gone.join()
    monkeypatch.setattr("evalpin.ui.live.threading.main_thread", lambda: gone)
    screen.run.answer(yes=True)
    assert screen.end().state is RunState.DECLINED
    assert server.calls == []


SCRIPT: Final = """
import os, sys, time
from pathlib import Path
from evalpin.ui.live import LiveRun, RunState, Session
run = LiveRun(config=Path("evalpin.yaml"), suites=(), environ=os.environ, session=Session(),
              changed=lambda: None)
run.start()
while run.status.state is RunState.PLANS:
    time.sleep(0.01)
assert run.status.state is RunState.ASKS, run.status
if "yes" in sys.argv:
    run.answer(yes=True)
    sys.stdin.readline()  # it comes when the first call is at the server
print("end", flush=True)
"""


@pytest.mark.parametrize("answer", ["none", "yes"])
def test_the_end_of_the_process_does_not_wait_and_starts_no_call(
    tmp_path: Path, server: Server, answer: str
) -> None:
    """The thread is a daemon, so a question or a slow provider cannot hold the process."""
    project(tmp_path, server)
    server.held = {1}
    with subprocess.Popen(  # noqa: S603 - our own script
        [sys.executable, "-c", textwrap.dedent(SCRIPT), answer],
        cwd=tmp_path,
        env={**os.environ, "LLM_KEY": KEY},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as process:
        try:
            if answer == "yes":
                server.wait_for(1)
            out, _ = process.communicate(b"\n", timeout=TIME_S)
        finally:
            process.kill()
    assert out.strip() == b"end"
    server.free.set()
    assert len(server.calls) == (1 if answer == "yes" else 0)
    assert not (tmp_path / ".evalpin/recordings/qa/q-1.json").exists()


# ---------------------------------------------------------------- the caps and the errors


def test_the_run_stops_at_the_cap_also_with_retries(
    tmp_path: Path, server: Server, waits: list[float]
) -> None:
    """Each attempt with HTTP 503 can cost the worst case, so the question must show the cap."""
    server.status = lambda number: 503 if number > 1 else 200
    probe = Screen(project(tmp_path, server, retries=3))
    plan = probe.until(RunState.ASKS).progress.plan
    probe.run.answer(yes=False)
    probe.end()
    assert plan is not None
    cap = plan.worst_case_usd  # enough for the plan, and not for each retry
    screen = Screen(project(tmp_path, server, cap=str(cap), retries=3))
    question = screen.until(RunState.ASKS).question
    assert question is not None
    assert question.facts[0].endswith(f" with no retry, spend cap {usd(cap)}")
    screen.run.answer(yes=True)
    status = screen.end()
    assert status.state is RunState.FAILED
    assert status.error is not None
    assert status.error.exit_code == 4
    assert status.progress.spent_usd <= cap
    assert len(server.calls) < 1 + 3 * 4
    assert waits
    assert any("the spend cap is reached" in line for line in status.last_lines())


def test_with_no_question_there_is_no_call(
    tmp_path: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If a plan has no question by mistake, nobody said yes, so the first call must not go out."""
    monkeypatch.setattr("evalpin.ui.live._cannot_start", lambda _plan: True)
    screen = Screen(project(tmp_path, server))
    assert screen.end().state is RunState.DECLINED
    assert RunState.ASKS not in screen.seen
    assert server.calls == []


def test_a_plan_above_the_cap_has_no_question(tmp_path: Path, server: Server) -> None:
    screen = Screen(project(tmp_path, server), max_cost=Decimal("0.000001"))
    status = screen.end()
    assert screen.seen == [RunState.PLANS, RunState.FAILED]
    assert status.error is not None
    assert "the worst-case estimate is above the spend cap" in str(status.error)
    assert server.calls == []


def test_the_call_cap_stops_the_run(tmp_path: Path, server: Server) -> None:
    screen = Screen(project(tmp_path, server), max_calls=3)
    screen.until(RunState.ASKS)
    screen.run.answer(yes=True)
    status = screen.end()
    assert status.error is not None
    assert "the run made 3 of 3 calls" in str(status.error).lower()
    assert len(server.calls) == 3


def test_with_a_judge_the_cost_is_an_estimate(tmp_path: Path, server: Server) -> None:
    screen = Screen(project(tmp_path, server, judge=True))
    question = screen.until(RunState.ASKS).question
    assert question is not None
    assert question.title == "Record now? This makes up to 8 calls."
    assert question.facts[0].startswith("estimated cost $")
    assert question.facts[1] == "4 grades need a reply that is not known yet"
    server.held = {6}
    screen.run.answer(yes=True)
    server.wait_for(6)
    assert screen.run.status.current == "qa/q-2.tone"
    screen.run.stop()
    server.free.set()
    assert screen.end().state is RunState.STOPPED
    assert len(server.calls) == 6


def test_a_missing_key_is_an_error_before_the_question(tmp_path: Path, server: Server) -> None:
    screen = Screen(project(tmp_path, server), environ={})
    status = screen.end()
    assert screen.seen == [RunState.FAILED]
    assert status.error is not None
    assert status.error.exit_code == 2
    assert status.last_lines() == [
        'error: suite "qa": the API key of the provider "llm" cannot be used. The environment '
        "variable that providers.llm.api_key_env names is not set or is empty. Fix the provider "
        "settings or the environment."
    ]
    assert server.calls == []


def test_a_provider_with_no_price_shows_that_there_is_no_cap(tmp_path: Path) -> None:
    (tmp_path / "evalpin.yaml").write_text(
        "version: 1\nproviders:\n  demo: {type: fake, default_reply: Hello.}\n"
        "suites:\n  - {name: qa, provider: demo, model: m, prompt: p.yaml, cases: c.jsonl,\n"
        "     graders: [{id: exact, type: exact}]}\n",
        encoding="utf-8",
    )
    (tmp_path / "p.yaml").write_text("messages: [{role: user, content: Hi}]\n", encoding="utf-8")
    (tmp_path / "c.jsonl").write_text('{"id": "q", "vars": {}, "expected": "x"}\n', "utf-8")
    screen = Screen(tmp_path / "evalpin.yaml")
    question = screen.until(RunState.ASKS).question
    assert question is not None
    assert question.facts == ("highest possible cost $0.00 with no retry, no spend cap",)
    screen.run.answer(yes=True)
    assert screen.end().state is RunState.DONE


def test_an_error_of_the_provider_stops_the_run_and_keeps_the_recordings(
    tmp_path: Path, server: Server
) -> None:
    server.status = lambda number: 401 if number == 3 else 200
    session = Session()
    screen = Screen(project(tmp_path, server), session)
    screen.until(RunState.ASKS)
    screen.run.answer(yes=True)
    status = screen.end()
    assert status.state is RunState.FAILED
    assert status.error is not None
    assert status.error.exit_code == 5
    assert (status.current, len(server.calls)) == ("", 3)
    first, *error = status.last_lines()
    assert first == "record: 2 of 4 recordings written, 3 calls, $0.00004"
    assert "error: qa/q-3: the provider call failed" in error[0]
    assert session.spent_usd == Decimal("0.00004")


def test_a_key_in_the_config_stops_the_run_before_the_question(
    tmp_path: Path, server: Server
) -> None:
    config = project(tmp_path, server)
    text = config.read_text(encoding="utf-8").replace("model: m-1", f"model: {KEY}")
    config.write_text(text.replace("      m-1:", f"      {KEY}:"), encoding="utf-8")
    screen = Screen(config)
    status = screen.end()
    assert screen.seen == [RunState.FAILED]
    assert "the value of a secret" in status.last_lines()[0]
    assert KEY not in "".join(status.last_lines())
    assert server.calls == []


def test_a_word_that_is_a_part_of_a_key_does_not_stop_the_run(
    tmp_path: Path, server: Server
) -> None:
    """The app hides each part of a key with a space, and ``record`` looks only for complete keys."""
    config = project(tmp_path, server)
    spare = """\
  spare:
    type: openai-compatible
    base_url: http://127.0.0.1:9/v1
    api_key_env: SPARE_KEY
"""
    text = config.read_text(encoding="utf-8").replace("live:", f"{spare}live:")
    config.write_text(text, encoding="utf-8")
    environ = {"LLM_KEY": KEY, "SPARE_KEY": "Case Hello. llm"}  # also the name of a provider
    register_keys(load_project(config).loaded.config.providers.values(), environ)
    assert redact("Case 1") == "*** 1"
    screen = Screen(config, environ=environ)
    question = screen.until(RunState.ASKS).question
    assert question is not None
    assert question.facts[1].startswith("provider ***: host 127.0.0.1, ")
    screen.run.answer(yes=True)
    assert screen.end().state is RunState.DONE
    recording = (tmp_path / ".evalpin/recordings/qa/q-1.json").read_text(encoding="utf-8")
    assert '"Case 1"' in recording
    assert '"Hello."' in recording


def test_each_warning_goes_to_the_app(tmp_path: Path, server: Server) -> None:
    server.status = lambda number: 400 if number in (5, 7) else 200  # two of the grades
    screen = Screen(project(tmp_path, server, judge=True))
    screen.until(RunState.ASKS)
    screen.run.answer(yes=True)
    status = screen.end()
    assert len(server.calls) == 8
    assert [text.partition(":")[0] for text in status.warnings] == [
        "qa/q-1.tone",
        "qa/q-3.tone",
    ]
    assert status.state is RunState.FAILED
    assert all(x.calling is bool(x.current) for x in screen.history)
    # After a call, there is no current call, also if the call failed and the run goes on.
    calls = [x.current for x in screen.history if x.state is RunState.RUNS]
    grades = [f"qa/q-{n}.tone" for n in range(1, 5)]
    names = [x for n, x in enumerate(calls) if x and calls[n - 1] != x]
    assert names == [f"qa/q-{n}" for n in range(1, 5)] + grades
    assert all("" in calls[calls.index(a) : calls.index(b)] for a, b in pairwise(names))


def test_an_old_status_does_not_change(tmp_path: Path, server: Server) -> None:
    """The screen can read a status while the run goes on."""
    screen = Screen(project(tmp_path, server))
    old = screen.until(RunState.ASKS)
    screen.run.answer(yes=True)
    assert screen.end().progress.suites["qa"].written == 4
    assert old.progress.suites["qa"].written == 0
    written = {x.progress.suites["qa"].written for x in screen.history if x.progress.suites}
    assert written == {0, 1, 2, 3, 4}


def test_after_the_end_a_stop_changes_nothing(tmp_path: Path, server: Server) -> None:
    screen = Screen(project(tmp_path, server))
    screen.until(RunState.ASKS)
    screen.run.answer(yes=True)
    status = screen.end()
    screen.run.stop()
    screen.run.close()
    assert screen.run.status == status


def test_a_run_that_did_not_start_needs_no_wait(tmp_path: Path) -> None:
    run = LiveRun(
        config=tmp_path / "x", suites=(), environ={}, session=Session(), changed=lambda: None
    )
    run.close()
    assert run.wait()


@pytest.mark.parametrize("bug", [LookupError("a bug"), EvalpinError("a bug")])
def test_a_bug_in_the_run_goes_to_the_app(
    tmp_path: Path, server: Server, monkeypatch: pytest.MonkeyPatch, bug: Exception
) -> None:
    def broken(*_args: object) -> None:
        raise bug

    monkeypatch.setattr("evalpin.run_record._finish", broken)
    screen = Screen(project(tmp_path, server))
    screen.until(RunState.ASKS)
    screen.run.answer(yes=True)
    status = screen.end()
    assert status.state is RunState.BUG
    assert status.bug is bug
    assert status.progress.total.written == 4


def test_after_a_yes_the_question_is_over_before_the_thread_of_the_run_wakes_up(
    tmp_path: Path, server: Server
) -> None:
    screen = Screen(project(tmp_path, server))
    screen.until(RunState.ASKS)
    with screen.run._news:  # the thread of the run cannot go on
        screen.run.answer(yes=True)
        status = screen.run.status
        assert (status.state, status.question) == (RunState.RUNS, None)
        screen.run.answer(yes=False)  # only the first answer counts
        screen.run.stop()
    assert screen.end().state is RunState.DECLINED
    assert server.calls == []


@pytest.mark.parametrize("key", ["0", "1", "$", "."])
def test_a_short_key_does_not_hide_the_cost(key: str) -> None:
    register_secret(key)
    provider = LiveProvider("llm", f"host{key}", "api_key_env")
    plan = Planned([("qa", "q-1")] * 10, 1, [provider], Decimal("12.50"), Decimal(20))
    question = _question(plan, Session(Decimal("0.10")))
    assert question.title == "Record now? This makes 10 calls. 1 recording is fresh."
    cost, host, spent = question.facts
    assert cost == "highest possible cost $12.50 with no retry, spend cap $20.00"
    assert spent.startswith("spent since the app started: $0.10")
    assert "host***" in host


@pytest.mark.parametrize(
    ("cap", "waiting", "calls", "fact"),
    [
        (2, 0, "2 of 10 calls", "call cap 2, so the run makes at most 2 calls"),
        (1, 0, "1 of 10 calls", "call cap 1, so the run makes at most 1 call"),
        (9, 5, "up to 9 of 10 calls", "call cap 9, so the run makes at most 9 calls"),
        (10, 0, "10 calls", None),
        (1000, 5, "up to 10 calls", None),
    ],
)
def test_the_question_has_a_call_cap_that_stops_the_run(
    cap: int, waiting: int, calls: str, fact: str | None
) -> None:
    cases = [("qa", "q-1")] * 10
    plan = Planned(cases, 0, (), Decimal(1), Decimal(2), waiting=waiting, max_calls=cap)
    question = _question(plan, Session())
    assert question.title == f"Record now? This makes {calls}."
    assert [x for x in question.facts if "call cap" in x] == ([] if fact is None else [fact])


def test_the_call_cap_of_the_question_is_the_one_of_the_run(tmp_path: Path, server: Server) -> None:
    screen = Screen(project(tmp_path, server), max_calls=2)
    question = screen.until(RunState.ASKS).question
    assert question is not None
    assert question.title == "Record now? This makes 2 of 4 calls."
    assert question.facts[1] == "call cap 2, so the run makes at most 2 calls"
    screen.run.answer(yes=True)
    assert screen.end().state is RunState.FAILED
    assert server.calls == ["Case 1", "Case 2"]


# ---------------------------------------------------------------- the keys of the question


@pytest.mark.parametrize(
    ("keys", "answer"),
    [
        ([("y", 1.0)], True),
        ([("y", 0.9)], None),
        ([("y", 0.9), ("y", 1.8)], None),  # the first one starts the second again
        ([("y", 0.9), ("y", 1.9)], True),
        ([(key, 0.1 * n) for n, key in enumerate("yyyyyyyyyyyyyyyyyyyyyyyyyyyyyy", 1)], None),
        ([("t", 5.0)], False),
        ([("enter", 5.0)], False),
        ([("escape", 0.1)], False),
        ([("Y", 5.0)], False),
        ([("r", 0.3), ("y", 0.5)], None),
        ([("y", -0.5)], None),  # somebody pressed it while the question was drawn
        ([("y", -0.5), ("y", 0.5)], None),  # the question is visible for only half a second
        ([("y", -0.5), ("y", 0.5), ("y", 1.5)], True),
        ([("n", -0.5)], False),
    ],
)
def test_only_a_y_after_one_quiet_second_is_a_yes(
    keys: list[tuple[str, float]], answer: bool | None
) -> None:
    confirm = Confirm(shown=100.0)
    answers = [confirm.key(name, 100.0 + at) for name, at in keys]
    assert answers[-1] is answer
