"""Local fake OpenAI-compatible HTTP server for provider tests (draft for EG-035).

The server binds to 127.0.0.1 on a free port only. It returns scripted replies and
records every request, so provider tests never call a real endpoint.

The fixture ``allow_loopback`` lets the tests of this folder connect to this server. All other
addresses stay blocked (``_no_network`` in ``tests/conftest.py``).
"""

from __future__ import annotations

import json
import threading
from collections import deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any, Self

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import TracebackType


@pytest.fixture
def allow_loopback() -> bool:
    return True


@dataclass(frozen=True)
class ScriptedReply:
    """One scripted HTTP reply. `raw_body` wins over `json_body`."""

    status: int = 200
    json_body: object = None
    raw_body: bytes | None = None
    headers: dict[str, str] = field(default_factory=dict)
    delay_s: float = 0.0
    drop_connection: bool = False
    drip_interval_s: float = 0.0
    drip_chunks: int = 0
    header_drip_interval_s: float = 0.0  # send the status line and headers byte by byte


def chat_completion(
    text: str,
    *,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    finish_reason: str = "stop",
    model: str = "test-model",
) -> dict[str, Any]:
    """Build an OpenAI chat-completions body. With both token values None, omit `usage`."""
    body: dict[str, Any] = {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": finish_reason,
            }
        ],
    }
    if prompt_tokens is not None or completion_tokens is not None:
        usage: dict[str, int] = {}
        if prompt_tokens is not None:
            usage["prompt_tokens"] = prompt_tokens
        if completion_tokens is not None:
            usage["completion_tokens"] = completion_tokens
        if prompt_tokens is not None and completion_tokens is not None:
            usage["total_tokens"] = prompt_tokens + completion_tokens
        body["usage"] = usage
    return body


@dataclass(frozen=True)
class RecordedRequest:
    """One request that the server received. Header names are lower case."""

    method: str
    path: str
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        # A client that left early (timeout test) is not an error of the test.
        pass


class FakeOpenAIServer:
    """Scripted HTTP server on 127.0.0.1. Use it as a context manager."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: deque[ScriptedReply] = deque()
        self._requests: list[RecordedRequest] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                outer._record(
                    RecordedRequest(
                        method=self.command,
                        path=self.path,
                        headers={k.lower(): v for k, v in self.headers.items()},
                        body=body,
                    )
                )
                reply = outer._next_reply()
                if reply.delay_s > 0 and outer._stop.wait(reply.delay_s):
                    self.close_connection = True
                    return
                if reply.drop_connection:
                    self.close_connection = True
                    return
                if reply.raw_body is not None:
                    payload = reply.raw_body
                    ctype = "application/octet-stream"
                else:
                    payload = json.dumps(reply.json_body).encode()
                    ctype = "application/json"
                if reply.drip_chunks > 0:
                    payload = b"x" * reply.drip_chunks
                try:
                    if reply.header_drip_interval_s > 0:
                        head = f"HTTP/1.1 {reply.status} OK\r\nX-Pad: {'x' * 380}\r\n"
                        for char in head:
                            self.wfile.write(char.encode())
                            self.wfile.flush()
                            if outer._stop.wait(reply.header_drip_interval_s):
                                break
                        self.close_connection = True
                        return
                    self.send_response(reply.status)
                    headers = {"Content-Type": ctype, **reply.headers}
                    for name, value in headers.items():
                        self.send_header(name, value)
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if reply.drip_chunks > 0:
                        for _ in range(reply.drip_chunks):
                            self.wfile.write(b"x")
                            self.wfile.flush()
                            if outer._stop.wait(reply.drip_interval_s):
                                break
                    else:
                        self.wfile.write(payload)
                except OSError:
                    pass  # the client is gone
                self.close_connection = True

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _serve  # noqa: N815

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        self._httpd = _Server(("127.0.0.1", 0), Handler)

    def _record(self, request: RecordedRequest) -> None:
        with self._lock:
            self._requests.append(request)

    def _next_reply(self) -> ScriptedReply:
        with self._lock:
            if self._queue:
                return self._queue.popleft()
        return ScriptedReply(status=500, json_body={"error": {"message": "no scripted reply"}})

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def enqueue(self, *replies: ScriptedReply) -> None:
        with self._lock:
            self._queue.extend(replies)

    @property
    def requests(self) -> list[RecordedRequest]:
        with self._lock:
            return list(self._requests)

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._httpd.shutdown()
            self._thread.join(timeout=5)
            self._thread = None
        self._httpd.server_close()

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.stop()


@pytest.fixture
def fake_openai_server() -> Iterator[FakeOpenAIServer]:
    with FakeOpenAIServer() as server:
        yield server


@pytest.fixture
def proxy_sentinel_server() -> Iterator[FakeOpenAIServer]:
    """A second, independent server. In a proxy test it must see zero requests."""
    with FakeOpenAIServer() as server:
        yield server
