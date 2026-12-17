"""The API key of a live run is in no output: stdout, stderr, recordings, score file (#26).

A child process runs the real record pipeline behind the real output streams and the real error
handler of the CLI. The provider is a local HTTP server. The key is fake.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

CANARY = "sk-canary-0123456789abcdef01234567"  # gitleaks:allow

# Debug logs of every library go to stderr, so the test also covers the logs of the HTTP client.
SCRIPT = """
import logging, os, sys
from decimal import Decimal
from pathlib import Path
from evalpin import cli
from evalpin.run_record import run_record

logging.basicConfig(level=logging.DEBUG)

def app(**kwargs):
    run_record(
        config=Path(sys.argv[1]), suites=[], max_cost=Decimal(1), max_calls=None,
        environ=os.environ, emit=cli._write_stdout,
    )
    return 0

cli.app = app
sys.exit(cli.run())
"""


class Server(ThreadingHTTPServer):
    """A provider that gives the scripted replies in order and keeps each Authorization header."""

    replies: list[tuple[int, str]]
    authorization: list[str | None]


class Handler(BaseHTTPRequestHandler):
    server: Server

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.authorization.append(self.headers["Authorization"])
        status, text = self.server.replies.pop(0)
        usage = {"prompt_tokens": 5, "completion_tokens": 1}
        ok = {"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": usage}
        body = json.dumps(ok if status == 200 else {"error": {"message": text}}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base name
        """Print nothing."""


@pytest.fixture
def server() -> Iterator[Server]:
    with Server(("127.0.0.1", 0), Handler) as httpd:
        httpd.replies, httpd.authorization = [], []
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        yield httpd
        httpd.shutdown()
        thread.join()


def record(root: Path, server: Server) -> subprocess.CompletedProcess[str]:
    """Record a project of 2 cases in a child process that has the canary key."""
    (root / "evalpin.yaml").write_text(
        "version: 1\nproviders:\n  llm:\n    type: openai-compatible\n"
        f"    base_url: http://127.0.0.1:{server.server_port}/v1\n    api_key_env: CANARY_KEY\n"
        "    prices:\n      m-1: {input_per_mtok: 0.10, output_per_mtok: 0.50}\n"
        "suites:\n  - name: qa\n    provider: llm\n    model: m-1\n    params: {max_tokens: 9}\n"
        "    prompt: p.yaml\n    cases: c.jsonl\n    graders:\n      - {id: g, type: exact}\n"
    )
    (root / "p.yaml").write_text("messages:\n  - {role: user, content: '{{ q }}'}\n")
    (root / "c.jsonl").write_text(
        "".join(f'{{"id": "q-{i}", "vars": {{"q": "{i}"}}, "expected": "ok"}}\n' for i in (1, 2))
    )
    return subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-c", SCRIPT, str(root / "evalpin.yaml")],
        env={**os.environ, "CANARY_KEY": CANARY},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def written(root: Path) -> list[str]:
    files = (p for p in (root / ".evalpin").rglob("*") if p.is_file())
    return sorted(p.relative_to(root / ".evalpin").as_posix() for p in files)


def assert_no_canary(root: Path, result: subprocess.CompletedProcess[str]) -> None:
    assert "sk-canary" not in result.stdout
    assert "sk-canary" not in result.stderr
    for path in root.rglob("*"):
        assert path.is_dir() or b"sk-canary" not in path.read_bytes()


def test_a_run_that_finishes_shows_no_key(tmp_path: Path, server: Server) -> None:
    server.replies = [(200, "ok"), (200, "ok")]
    result = record(tmp_path, server)
    assert result.returncode == 0, result.stderr
    assert server.authorization == [f"Bearer {CANARY}"] * 2  # the run used the key
    assert "qa/g 1.0000" in result.stdout
    assert written(tmp_path) == ["recordings/qa/q-1.json", "recordings/qa/q-2.json", "scores.json"]
    assert_no_canary(tmp_path, result)


def test_a_reply_that_holds_the_key_is_not_written(tmp_path: Path, server: Server) -> None:
    server.replies = [(200, "ok"), (200, f"your key is {CANARY}")]
    result = record(tmp_path, server)
    assert result.returncode == 2
    assert (
        "error: .evalpin/recordings/qa/q-2.json: the recording contains the value of a secret"
        in (result.stderr)
    )
    assert "calls: 2, " in result.stdout  # the paid call is in the summary
    assert written(tmp_path) == ["recordings/qa/q-1.json"]
    assert_no_canary(tmp_path, result)


@pytest.mark.parametrize("status", [400, 401, 500])
def test_an_error_reply_that_holds_the_key_shows_no_key(
    tmp_path: Path, server: Server, status: int
) -> None:
    server.replies = [(status, f"bad key {CANARY}")]
    result = record(tmp_path, server)
    assert result.returncode == 5
    assert "error: qa/q-1: the provider call failed" in result.stderr
    assert written(tmp_path) == []
    assert_no_canary(tmp_path, result)
