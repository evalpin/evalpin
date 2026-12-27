"""Self-tests for the fake OpenAI-compatible server in conftest.py.

A future autouse socket-block fixture (03 section 5.4, layer 4) will need these tests
to carry an `allow_loopback` marker. The marker is not registered yet, so it is not used.
"""

from __future__ import annotations

import http.client
import json
import socket

import pytest

from .conftest import FakeOpenAIServer, ScriptedReply, chat_completion


def _call(
    server: FakeOpenAIServer,
    *,
    method: str = "POST",
    path: str = "/v1/chat/completions",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 2.0,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
    finally:
        conn.close()


def test_chat_completion_usage() -> None:
    body = chat_completion("hi", prompt_tokens=3, completion_tokens=5)
    assert body["usage"] == {"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8}
    assert body["choices"][0]["message"]["content"] == "hi"
    assert "usage" not in chat_completion("hi", prompt_tokens=None, completion_tokens=None)


def test_base_url_shape(fake_openai_server: FakeOpenAIServer) -> None:
    assert fake_openai_server.base_url == f"http://127.0.0.1:{fake_openai_server.port}/v1"


def test_200_with_chat_completion(fake_openai_server: FakeOpenAIServer) -> None:
    expected = chat_completion("hello", prompt_tokens=1, completion_tokens=2, model="m1")
    fake_openai_server.enqueue(ScriptedReply(json_body=expected))
    status, headers, data = _call(fake_openai_server, body=b"{}")
    assert status == 200
    assert headers["content-type"] == "application/json"
    assert json.loads(data) == expected


def test_request_is_recorded(fake_openai_server: FakeOpenAIServer) -> None:
    fake_openai_server.enqueue(ScriptedReply(json_body={}))
    payload = {"model": "m", "messages": [{"role": "user", "content": "x"}]}
    _call(
        fake_openai_server,
        body=json.dumps(payload).encode(),
        headers={"Authorization": "Bearer k123", "Content-Type": "application/json"},
    )
    (req,) = fake_openai_server.requests
    assert req.method == "POST"
    assert req.path == "/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer k123"
    assert req.json() == payload
    assert req.body == json.dumps(payload).encode()


def test_requests_returns_a_copy(fake_openai_server: FakeOpenAIServer) -> None:
    _call(fake_openai_server, method="GET", path="/anything")
    snapshot = fake_openai_server.requests
    snapshot.clear()
    assert len(fake_openai_server.requests) == 1
    assert fake_openai_server.requests[0].method == "GET"


def test_fifo_order(fake_openai_server: FakeOpenAIServer) -> None:
    fake_openai_server.enqueue(ScriptedReply(json_body={"n": 1}))
    fake_openai_server.enqueue(ScriptedReply(status=429, json_body={"n": 2}))
    assert _call(fake_openai_server)[0::2] == (200, b'{"n": 1}')
    assert _call(fake_openai_server)[0::2] == (429, b'{"n": 2}')


def test_empty_queue_gives_500(fake_openai_server: FakeOpenAIServer) -> None:
    status, _, data = _call(fake_openai_server)
    assert status == 500
    assert "no scripted reply" in json.loads(data)["error"]["message"]
    assert len(fake_openai_server.requests) == 1


def test_raw_body_wins(fake_openai_server: FakeOpenAIServer) -> None:
    fake_openai_server.enqueue(ScriptedReply(json_body={"a": 1}, raw_body=b"not json{"))
    status, _, data = _call(fake_openai_server)
    assert (status, data) == (200, b"not json{")


def test_custom_headers(fake_openai_server: FakeOpenAIServer) -> None:
    fake_openai_server.enqueue(
        ScriptedReply(status=429, json_body={}, headers={"Retry-After": "7"}),
        ScriptedReply(status=302, raw_body=b"", headers={"Location": "http://other.invalid/x"}),
    )
    status, headers, _ = _call(fake_openai_server)
    assert (status, headers["retry-after"]) == (429, "7")
    status, headers, _ = _call(fake_openai_server)
    assert (status, headers["location"]) == (302, "http://other.invalid/x")


def test_any_method_and_path(fake_openai_server: FakeOpenAIServer) -> None:
    fake_openai_server.enqueue(ScriptedReply(json_body={}))
    _call(fake_openai_server, method="PUT", path="/odd/path?q=1", body=b"abc")
    (req,) = fake_openai_server.requests
    assert (req.method, req.path, req.body) == ("PUT", "/odd/path?q=1", b"abc")


def test_delay_causes_client_timeout(fake_openai_server: FakeOpenAIServer) -> None:
    fake_openai_server.enqueue(ScriptedReply(json_body={}, delay_s=0.6))
    with pytest.raises(TimeoutError):
        _call(fake_openai_server, timeout=0.15)
    assert len(fake_openai_server.requests) == 1


def test_drop_connection(fake_openai_server: FakeOpenAIServer) -> None:
    fake_openai_server.enqueue(ScriptedReply(drop_connection=True))
    with pytest.raises((http.client.RemoteDisconnected, ConnectionError)):
        _call(fake_openai_server, body=b"{}")
    assert len(fake_openai_server.requests) == 1


def test_two_servers_are_independent(
    fake_openai_server: FakeOpenAIServer, proxy_sentinel_server: FakeOpenAIServer
) -> None:
    assert fake_openai_server.port != proxy_sentinel_server.port
    _call(fake_openai_server)
    assert len(fake_openai_server.requests) == 1
    assert proxy_sentinel_server.requests == []


def test_connect_fails_after_exit() -> None:
    with FakeOpenAIServer() as server:
        port = server.port
        _call(server)
    with pytest.raises(ConnectionError), socket.create_connection(("127.0.0.1", port), timeout=10):
        pass
