"""``record`` with a judge, through the real provider class and a local HTTP server (#60)."""

from __future__ import annotations

import json
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING

import pytest

from evalpin import cli
from evalpin.recordings import read_recording

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

GOOD = '{"score": 5}'
KEY = "judge-key-0123456789"  # gitleaks:allow
CONFIG = """\
version: 1
providers:
  llm:
    type: openai-compatible
    base_url: http://127.0.0.1:PORT/v1
    api_key_env: LLM_KEY
    prices:
      m-1: {input_per_mtok: 1, output_per_mtok: 1}
      j-1: {input_per_mtok: 10, output_per_mtok: 10}
live: {max_cost_usd: 1, retries: 3}
suites:
  - name: qa
    provider: llm
    model: m-1
    params: {max_tokens: 50}
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - id: tone
        type: llm-rubric
        provider: llm
        model: j-1
        params: {max_tokens: 20}
        options: {rubric: The answer is polite.}
"""


class Server(ThreadingHTTPServer):
    """Play the model and the judge. ``judge`` gives the status and the content for a case."""

    calls: list[str]
    judge: Callable[[int], tuple[int, str | None]]


class Handler(BaseHTTPRequestHandler):
    server: Server

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        last = request["messages"][-1]["content"]
        status: int = 200
        content: str | None = "Hello."
        if request["model"] == "m-1":
            self.server.calls.append(f"reply {last.split()[-1]}")
        else:
            number = json.loads(last)["input"].split()[-1]
            self.server.calls.append(f"grade {number}")
            status, content = self.server.judge(int(number))
        message = {"role": "assistant", "content": content, "refusal": None if content else "No."}
        answer = {
            "choices": [{"message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10},
        }
        body = json.dumps(answer if status == 200 else {"error": {"message": "filtered"}}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base name
        """Print nothing."""


@pytest.fixture
def allow_loopback() -> bool:
    """Let the tests of this file connect to the local server. The rest stays blocked."""
    return True


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[Server]:
    monkeypatch.setenv("LLM_KEY", KEY)
    with Server(("127.0.0.1", 0), Handler) as httpd:
        httpd.calls, httpd.judge = [], lambda _n: (200, GOOD)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        yield httpd
        httpd.shutdown()
        thread.join()


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Return the waits before the retries. The test does not wait."""
    found: list[float] = []
    monkeypatch.setattr("evalpin.run_record._sleep", found.append)
    return found


def write_project(root: Path, server: Server, cases: int) -> str:
    config = root / "evalpin.yaml"
    config.write_text(CONFIG.replace("PORT", str(server.server_port)), encoding="utf-8")
    (root / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: 'Question {{ n }}'}\n", encoding="utf-8"
    )
    lines = [json.dumps({"id": f"q-{n}", "vars": {"n": n}}) for n in range(1, cases + 1)]
    (root / "cases.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(config)


def record(config: str, capsys: pytest.CaptureFixture[str], *flags: str) -> tuple[int, str]:
    code = cli.main(["record", "--config", config, *flags])
    out, err = capsys.readouterr()
    assert KEY not in out + err
    return code, out + err


def grade_texts(root: Path) -> dict[int, str]:
    """Return the recorded answer of the judge for each case that has one."""
    folder = root / ".evalpin/recordings/qa"
    return {
        int(path.name[2]): read_recording(path).response.text
        for path in sorted(folder.glob("*.tone.json"))
    }


def test_a_refusal_with_content_null_does_not_block_the_other_grades(
    tmp_path: Path, server: Server, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_project(tmp_path, server, 6)
    server.judge = lambda n: (200, None if n in (2, 3, 4) else GOOD)
    code, text = record(config, capsys)
    assert code == 5, text
    assert "warning: qa/q-2.tone: no valid grade: HTTP 200 from 127.0.0.1: " in text
    assert "the first choice has no text content" in text
    server.calls.clear()
    code, text = record(config, capsys)
    assert code == 5, text
    assert server.calls == [f"grade {n}" for n in (5, 6, 2, 3, 4)]
    assert grade_texts(tmp_path) == {1: GOOD, 2: "", 3: "", 4: "", 5: GOOD, 6: GOOD}
    refusal = read_recording(tmp_path / ".evalpin/recordings/qa/q-2.tone.json")
    assert refusal.cost_usd == Decimal("0.0011")  # 110 tokens for 10 USD


def test_http_400_for_a_grade_does_not_block_the_other_grades(
    tmp_path: Path, server: Server, waits: list[float], capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_project(tmp_path, server, 6)
    server.judge = lambda n: (400, None) if n in (2, 3, 4) else (200, GOOD)
    code, text = record(config, capsys)
    assert code == 5, text
    assert server.calls[6:] == [f"grade {n}" for n in range(1, 7)]
    assert "SKIP   qa/q-2.tone  no recording  $0.00" in text
    assert "warning: qa/q-2.tone: no grade: HTTP 400 from 127.0.0.1: filtered" in text
    assert grade_texts(tmp_path) == {1: GOOD, 5: GOOD, 6: GOOD}
    server.calls.clear()
    assert record(config, capsys)[0] == 5
    assert server.calls == ["grade 2", "grade 3", "grade 4"]
    assert waits == []


def test_a_grade_is_made_again_after_http_429(
    tmp_path: Path, server: Server, waits: list[float], capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_project(tmp_path, server, 3)
    server.judge = lambda _n: (429, None) if server.calls.count("grade 2") == 1 else (200, GOOD)
    code, text = record(config, capsys)
    assert code == 0, text
    assert server.calls[3:] == ["grade 1", "grade 2", "grade 2", "grade 3"]
    assert waits == [2]
    assert "RETRY  qa/q-2.tone  HTTP 429, retry 1 of 3 in 2 s  $0.00" in text
    assert "result: exit 0 OK (6 of 6 recordings written, 7 calls, " in text


def test_a_retry_of_a_grade_can_use_the_last_call(
    tmp_path: Path, server: Server, waits: list[float], capsys: pytest.CaptureFixture[str]
) -> None:
    """3 replies, 1 grade, 1 failed attempt, and its retry are 6 calls. No call is left."""
    config = write_project(tmp_path, server, 3)
    server.judge = lambda _n: (429, None) if server.calls.count("grade 2") == 1 else (200, GOOD)
    code, text = record(config, capsys, "--max-calls", "6")
    assert code == 4, text
    assert server.calls[3:] == ["grade 1", "grade 2", "grade 2"]
    assert waits == [2]
    assert "The run made 6 of 6 calls" in text
    assert grade_texts(tmp_path) == {1: GOOD, 2: GOOD}


def test_the_call_cap_stops_before_the_retry_of_a_grade(
    tmp_path: Path, server: Server, waits: list[float], capsys: pytest.CaptureFixture[str]
) -> None:
    """3 replies, 1 grade, and 1 failed attempt are 5 calls. The run stops before the wait."""
    config = write_project(tmp_path, server, 3)
    server.judge = lambda n: (429, None) if n == 2 else (200, GOOD)
    code, text = record(config, capsys, "--max-calls", "5")
    assert code == 4, text
    assert server.calls[3:] == ["grade 1", "grade 2"]
    assert waits == []
    assert "the run made 5 of 5 calls" in text
    assert grade_texts(tmp_path) == {1: GOOD}
    server.calls.clear()
    server.judge = lambda _n: (200, GOOD)
    code, text = record(config, capsys, "--max-calls", "5")
    assert (code, server.calls) == (0, ["grade 2", "grade 3"]), text
