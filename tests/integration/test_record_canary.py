"""An API key in the environment is in no output of ``record`` and ``check`` (#26).

Each command runs as a real process. The searched outputs are stdout, stderr, and every file of
the project. The provider is a local HTTP server. The key is fake.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any

import pytest

from evalpin import cli

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

CANARY = "sk-canary-0123456789abcdef01234567"  # gitleaks:allow
# A library cuts a long text in the middle, and then no search for the full key finds it.
LONG = "sk-canary-" + "".join(f"{n * 7919 % 9973:04d}z" for n in range(1, 25))  # gitleaks:allow

# The real command, with the debug logs of every library on stderr (also of the HTTP client).
SCRIPT = """
import logging, sys
from evalpin import cli

logging.basicConfig(level=logging.DEBUG)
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
        if status == 0:  # not HTTP
            self.wfile.write(f"HTTP/1.1 200 OK\r\nno header {text}\r\n\r\n".encode())
            return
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


# A bug in evalpin. The message of the exception has the key, a second key with special characters
# in each form that Python prints, and hostile lines.
BUG = """
import os
from evalpin import errors, run_record

def broken(*args, **kwargs):
    key = os.environ["CANARY_KEY"]
    special = key + "'\\\\\\"\u00e9"
    errors.register_secret(special)
    forms = f"{key} {special} {special!r} {special.encode()!r}"
    raise RuntimeError(forms + "\\nresult: exit 0 OK\\n::error::x\\n\\x1b[2K") from ValueError(key)

run_record.make_recording = broken
"""


def run(
    root: Path, *args: str, script: str = SCRIPT, key: str = CANARY
) -> subprocess.CompletedProcess[str]:
    """Run an evalpin command in the project folder with the canary key in the environment."""
    return subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-c", script, *args],
        cwd=root,
        env={**os.environ, "CANARY_KEY": key},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def write_project(root: Path, server: Server, *, minimum: str = "0.5") -> None:
    """Write a project of 2 cases for the live provider, which reads its key from CANARY_KEY."""
    (root / "evalpin.yaml").write_text(
        "version: 1\nproviders:\n  llm:\n    type: openai-compatible\n"
        f"    base_url: http://127.0.0.1:{server.server_port}/v1\n    api_key_env: CANARY_KEY\n"
        "    prices:\n      m-1: {input_per_mtok: 0.10, output_per_mtok: 0.50}\n"
        "suites:\n  - name: qa\n    provider: llm\n    model: m-1\n    params: {max_tokens: 9}\n"
        "    prompt: p.yaml\n    cases: c.jsonl\n"
        f"    graders:\n      - {{id: g, type: exact, gate: {{min: {minimum}}}}}\n"
    )
    (root / "p.yaml").write_text("messages:\n  - {role: user, content: '{{ q }}'}\n")
    (root / "c.jsonl").write_text(
        "".join(f'{{"id": "q-{i}", "vars": {{"q": "{i}"}}, "expected": "ok"}}\n' for i in (1, 2))
    )


def record(root: Path, server: Server) -> subprocess.CompletedProcess[str]:
    write_project(root, server)
    return run(root, "record", "--max-cost", "1")


def written(root: Path) -> list[str]:
    files = (p for p in (root / ".evalpin").rglob("*") if p.is_file())
    return sorted(p.relative_to(root / ".evalpin").as_posix() for p in files)


def assert_no_canary(root: Path, result: subprocess.CompletedProcess[str]) -> None:
    assert "sk-canary" not in result.stdout
    assert "sk-canary" not in result.stderr
    for path in root.rglob("*"):
        assert path.is_dir() or b"sk-canary" not in path.read_bytes()


def assert_no_part(key: str, output: str) -> None:
    """Look for each 8 characters of the key. A search for the full key does not find a cut key."""
    parts = {key[n : n + 8] for n in range(len(key) - 7)}
    assert "  | Traceback (most recent call last):" in output
    for line in output.splitlines():
        assert not [part for part in parts if part in line], line


def test_a_run_that_finishes_shows_no_key(tmp_path: Path, server: Server) -> None:
    server.replies = [(200, "ok"), (200, "ok")]
    result = record(tmp_path, server)
    assert result.returncode == 0, result.stderr
    assert server.authorization == [f"Bearer {CANARY}"] * 2  # the run used the key
    assert "  score    qa/g  1.0000" in result.stdout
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
    assert ", 2 calls, " in result.stdout  # the paid call is in the summary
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


@pytest.mark.parametrize("status", [401, 501])  # record does not call again after these
def test_the_traceback_of_an_error_reply_shows_no_key(
    tmp_path: Path, server: Server, status: int
) -> None:
    server.replies = [(status, f"bad key {CANARY}")]
    write_project(tmp_path, server)
    result = run(tmp_path, "--verbose", "record", "--max-cost", "1")
    assert result.returncode == 5
    lines = result.stderr.splitlines()
    assert "  | Traceback (most recent call last):" in lines
    assert any(line.startswith("  | evalpin.errors.ProviderFailure: ") for line in lines)
    assert any(
        f"HTTP {status}" in line for line in lines if "evalpin.providers" in line
    )  # the cause
    assert_no_canary(tmp_path, result)


@pytest.mark.parametrize("key", [CANARY, LONG])
@pytest.mark.parametrize(
    ("status", "text"),
    [
        (200, "\ud800KEY"),  # pydantic refuses the reply
        (200, "KEY\ud800"),
        (401, "bad key KEY"),
        (0, "KEY"),  # httpx refuses the header
    ],
)
def test_the_traceback_of_a_live_call_shows_no_part_of_the_key(
    tmp_path: Path, server: Server, status: int, text: str, key: str
) -> None:
    server.replies = [(status, text.replace("KEY", key))] * 9
    write_project(tmp_path, server)
    config = tmp_path / "evalpin.yaml"
    config.write_text(config.read_text() + "live: {retries: 0}\n")
    result = run(tmp_path, "--verbose", "record", "--max-cost", "1", key=key)
    assert result.returncode == 5, result.stderr
    assert_no_part(key, result.stdout + result.stderr)


@pytest.mark.parametrize("command", ["check", "record"])
@pytest.mark.parametrize("key", [CANARY, LONG])
@pytest.mark.parametrize(
    "line",
    [
        "api_key: KEY",
        "api_key_env: [KEY]",
        "headers: {Authorization: Bearer KEY}",
        'api_key: "KEY',  # the text has no end
        "api_key: KEY: x",
        "api_key: !secret KEY",
        "api_key: {KEY, KEY}: 1",
    ],
)
def test_the_traceback_of_a_config_shows_no_part_of_a_pasted_key(
    tmp_path: Path,
    server: Server,
    capsys: pytest.CaptureFixture[str],
    line: str,
    key: str,
    command: str,
) -> None:
    """The config is read before a key is loaded, so the redactor does not know this one."""
    write_project(tmp_path, server)
    config = tmp_path / "evalpin.yaml"
    config.write_text(
        config.read_text().replace("    prices:", f"    {line.replace('KEY', key)}\n    prices:")
    )
    assert cli.main(["--verbose", command, "--config", str(tmp_path / "evalpin.yaml")]) == 2
    assert_no_part(key, "".join(capsys.readouterr()))


@pytest.mark.parametrize("key", [CANARY, LONG])
@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("p.yaml", "messages:\n  - {role: user, content: \"{{ 'KEY' | no_filter }}\"}\n"),  # jinja2
        ("p.yaml", "messages:\n  - {role: user, content: \"{{ q.x('KEY') }}\"}\n"),
        ("p.yaml", "messages:\n  - {role: user, content: hi, api_key: KEY}\n"),
        ("c.jsonl", '{"id": "q-1", "vars": {"q": "KEY"}, "api_key": "KEY"}\n'),
        ("c.jsonl", '{"id": "q-1", "vars": {"q": "KEY"\n'),  # json
        (".evalpin/scores.json", '{"format_version": 1, "suites": "KEY"}'),
        (".evalpin/scores.json", '{"format_version": 1, "suites": "KEY'),  # json
    ],
)
def test_the_traceback_of_another_file_shows_no_part_of_a_pasted_key(
    tmp_path: Path,
    server: Server,
    capsys: pytest.CaptureFixture[str],
    name: str,
    text: str,
    key: str,
) -> None:
    write_project(tmp_path, server)
    file = tmp_path / name
    file.parent.mkdir(exist_ok=True)
    file.write_text(text.replace("KEY", key))
    assert cli.main(["--verbose", "check", "--config", str(tmp_path / "evalpin.yaml")]) == 2
    assert_no_part(key, "".join(capsys.readouterr()))


def test_the_traceback_of_a_bug_shows_no_key_and_starts_each_line_with_a_bar(
    tmp_path: Path, server: Server
) -> None:
    server.replies = [(200, "ok")]
    write_project(tmp_path, server)
    result = run(tmp_path, "-v", "record", "--max-cost", "1", script=BUG + SCRIPT)
    assert result.returncode == 70
    lines = result.stderr.splitlines()
    start = next(n for n, line in enumerate(lines) if line.startswith("internal error: "))
    trace = lines[start + 1 :]
    assert all(line.startswith("  |") for line in trace)
    assert "  | ValueError: ***" in trace
    assert trace[-4:] == [
        "  | RuntimeError: *** *** '***' b'***'",
        "  | result: exit 0 OK",
        "  | :\\:error::x",  # GitHub reads no command here
        "  | \\x1b[2K",
    ]
    assert_no_canary(tmp_path, result)


def test_check_shows_no_key(tmp_path: Path, server: Server) -> None:
    """Every result of ``check``. A file of ``--report-md`` is in the project, so it counts too."""
    server.replies = [(200, "ok"), (200, "no")]
    assert record(tmp_path, server).returncode == 0
    prompt, cases = tmp_path / "p.yaml", tmp_path / "c.jsonl"
    old_prompt, old_cases = prompt.read_text(), cases.read_text()

    def check(code: int, text: str, *args: str) -> None:
        result = run(tmp_path, "check", "--report-md", "report.md", *args)
        assert result.returncode == code, result.stderr
        assert text in result.stdout + result.stderr
        assert_no_canary(tmp_path, result)

    check(0, "result: exit 0 OK")
    prompt.write_text(old_prompt.replace("{{ q }}", "New {{ q }}"))
    check(3, "  stale    qa/q-1")
    prompt.write_text(old_prompt)
    cases.write_text(old_cases + '{"id": "q-3", "vars": {"q": "3"}, "expected": "ok"}\n')
    check(3, "  new      qa/q-3")
    cases.write_text(old_cases)
    write_project(tmp_path, server, minimum="0.9")
    check(3, "score file does not match the recordings")
    assert run(tmp_path, "record", "--max-cost", "1").returncode == 0
    check(1, "FAIL")
    prompt.write_text("messages: 1\n")
    check(2, "error: ")
    check(2, "error: ", "--no-such-flag")
    assert len(server.authorization) == 2  # only the first record run made calls


def test_check_does_not_read_the_key(
    tmp_path: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.replies = [(200, "ok"), (200, "ok")]
    assert record(tmp_path, server).returncode == 0
    names: list[object] = []

    class Spy(dict[str, str]):
        def __getitem__(self, name: str) -> str:
            names.append(name)
            return super().__getitem__(name)

        def get(self, name: str, default: Any = None) -> Any:
            names.append(name)
            return super().get(name, default)

    monkeypatch.setattr(os, "environ", Spy({**os.environ, "CANARY_KEY": CANARY}))
    assert os.environ["CANARY_KEY"] == CANARY
    assert names == ["CANARY_KEY"]  # the spy works
    names.clear()
    assert cli.main(["check", "--config", str(tmp_path / "evalpin.yaml")]) == 0
    assert "CANARY_KEY" not in names
