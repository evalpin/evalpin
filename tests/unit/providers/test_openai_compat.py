"""Tests for the ``openai-compatible`` provider (#22).

Most tests use ``httpx.MockTransport``. The local servers on 127.0.0.1 are only for
the tests that need a real transport: proxy variables, timeout, reset, refused, redirect.
"""

import ast
import base64
import gzip
import json
import logging
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from evalpin.messages import JsonValue, Message, ProviderRequest, Usage
from evalpin.providers import (
    AuthError,
    BadRequest,
    ConnectionFailed,
    MalformedResponse,
    ProviderError,
    RateLimited,
    RequestTimeout,
    ServerError,
    UnexpectedRedirect,
)
from evalpin.providers.openai_compat import (
    ALLOWED_HOSTS_ENV,
    DEFAULT_ALLOWED_HOSTS,
    LOOPBACK_HOSTS,
    OpenAICompatibleProvider,
    allowed_hosts,
    key_host_problem,
)

from .conftest import FakeOpenAIServer, ScriptedReply, chat_completion

KEY = "sk-canary-0123456789"  # gitleaks:allow  (a fake key for tests)
BASE = "https://api.openai.com/v1"

_dumps = json.dumps
Handler = Callable[[httpx.Request], httpx.Response]


class _Bytes(httpx.SyncByteStream):
    def __init__(self, data: bytes) -> None:
        self._data = data

    def __iter__(self) -> Iterator[bytes]:
        yield self._data


def _resp(
    status: int,
    *,
    json: object = None,
    content: bytes | None = None,
    headers: dict[str, str] | None = None,
    stream: httpx.SyncByteStream | None = None,
) -> httpx.Response:
    """Build a response whose body is still a stream, as a real transport gives it."""
    if stream is None:
        data = content if content is not None else b""
        if json is not None:
            data = _dumps(json).encode()
        stream = _Bytes(data)
    return httpx.Response(status, headers=headers, stream=stream)


def _request(params: dict[str, JsonValue] | None = None, timeout_s: float = 5.0) -> ProviderRequest:
    return ProviderRequest(
        model="gpt-test",
        messages=(Message("system", "Be brief."), Message("user", "Hi é")),
        params=params or {},
        timeout_s=timeout_s,
    )


@contextmanager
def _provider(
    handler: Handler | None = None,
    *,
    base_url: str = BASE,
    environ: dict[str, str] | None = None,
) -> Iterator[OpenAICompatibleProvider]:
    transport = httpx.MockTransport(handler) if handler is not None else None
    provider = OpenAICompatibleProvider(
        base_url=base_url,
        api_key=SecretStr(KEY),
        environ=environ or {},
        transport=transport,
    )
    try:
        yield provider
    finally:
        provider.close()


@contextmanager
def _local_provider(server: FakeOpenAIServer) -> Iterator[OpenAICompatibleProvider]:
    with _provider(base_url=server.base_url) as provider:
        yield provider


def _json_reply(body: object, status: int = 200, **kw: Any) -> Handler:
    return lambda _request: _resp(status, json=body, **kw)


def _status_reply(status: int, **kw: Any) -> Handler:
    return lambda _request: _resp(status, **kw)


def _ok_body(**kw: Any) -> dict[str, Any]:
    return chat_completion("Hello", prompt_tokens=11, completion_tokens=7, **kw)


# ---------------------------------------------------------------- request


def test_exact_body_and_headers() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _resp(200, json=_ok_body())

    params: dict[str, JsonValue] = {"temperature": 0, "max_tokens": 5, "stop": ["x"]}
    with _provider(handler) as provider:
        provider.complete(_request(params))
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content) == {
        "model": "gpt-test",
        "messages": [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Hi é"},
        ],
        "temperature": 0,
        "max_tokens": 5,
        "stop": ["x"],
    }
    assert KEY not in str(request.url)


@pytest.mark.parametrize("name", ["model", "messages"])
def test_params_must_not_set_model_or_messages(name: str) -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _resp(200, json=_ok_body())

    with _provider(handler) as provider, pytest.raises(ValueError, match="model or messages"):
        provider.complete(_request({name: "evil", "top_p": 1}))
    assert calls == []


@pytest.mark.parametrize("place", ["message", "param"])
def test_a_lone_surrogate_gives_a_safe_error_and_no_request_goes_out(place: str) -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _resp(200, json=_ok_body())

    request = _request({"stop": "\ud800"} if place == "param" else {})
    if place == "message":
        request = replace(request, messages=(Message("user", "private \ud800"),))
    with _provider(handler) as provider, pytest.raises(ValueError, match="surrogate") as info:
        provider.complete(request)
    assert type(info.value) is ValueError  # not UnicodeEncodeError, which holds the request
    assert str(info.value) == "the request must not have a lone surrogate"
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__
    assert calls == []


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_params_with_non_finite_number(value: float) -> None:
    with (
        _provider(_json_reply(_ok_body())) as provider,
        pytest.raises(ValueError, match="params must hold only finite JSON numbers") as info,
    ):
        provider.complete(_request({"temperature": value}))
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True


def test_request_headers_and_compact_utf8_body() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _resp(200, json=_ok_body())

    with _provider(handler) as provider:
        provider.complete(_request({"top_p": 1}))
    request = seen[0]
    assert request.headers["accept-encoding"] == "identity"
    assert request.headers["content-type"] == "application/json"
    assert request.content == (
        b'{"model":"gpt-test","messages":[{"role":"system","content":"Be brief."},'
        b'{"role":"user","content":"Hi \xc3\xa9"}],"top_p":1}'
    )


def test_empty_params_body_has_two_keys() -> None:
    seen: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.content)
        return _resp(200, json=_ok_body())

    with _provider(handler) as provider:
        provider.complete(_request())
    assert set(json.loads(seen[0])) == {"model", "messages"}


@pytest.mark.parametrize("base_url", [BASE, BASE + "/"])
def test_url_with_and_without_trailing_slash(base_url: str) -> None:
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return _resp(200, json=_ok_body())

    with _provider(handler, base_url=base_url) as provider:
        provider.complete(_request())
    assert urls == ["https://api.openai.com/v1/chat/completions"]


def test_one_request_for_each_call_and_no_retry_on_error() -> None:
    count = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        return _resp(503 if count == 2 else 200, json=_ok_body())

    with _provider(handler) as provider:
        provider.complete(_request())
        assert count == 1
        with pytest.raises(ServerError):
            provider.complete(_request())
        assert count == 2


def test_timeout_is_passed_to_the_request() -> None:
    timeouts: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"])
        return _resp(200, json=_ok_body())

    with _provider(handler) as provider:
        provider.complete(_request(timeout_s=12.5))
    assert timeouts == [{"connect": 12.5, "read": 12.5, "write": 12.5, "pool": 12.5}]


# ---------------------------------------------------------------- success mapping


def test_success_mapping() -> None:
    body = _ok_body(finish_reason="length", model="gpt-test-2025")
    body["system_fingerprint"] = "fp_1"
    body["extra"] = {"x": 1}
    with _provider(_json_reply(body)) as provider:
        response = provider.complete(_request())
    assert response.text == "Hello"
    assert response.usage == Usage(input_tokens=11, output_tokens=7)
    assert response.finish_reason == "length"
    assert response.model == "gpt-test-2025"
    assert response.raw == {"id": "chatcmpl-test", "system_fingerprint": "fp_1"}


def test_success_optional_fields_missing_or_wrong_type() -> None:
    body: dict[str, Any] = {
        "id": 5,
        "model": 7,
        "choices": [{"message": {"content": ""}, "finish_reason": None}],
    }
    with _provider(_json_reply(body)) as provider:
        response = provider.complete(_request())
    assert response.text == ""
    assert response.usage is None
    assert response.finish_reason is None
    assert response.model is None
    assert response.raw == {}


def test_other_2xx_status_is_success() -> None:
    with _provider(_json_reply(_ok_body(), status=203)) as provider:
        assert provider.complete(_request()).text == "Hello"


_BAD_USAGE: list[Any] = [
    None,
    "text",
    [],
    {},
    {"prompt_tokens": 1},
    {"completion_tokens": 1},
    {"prompt_tokens": "1", "completion_tokens": 2},
    {"prompt_tokens": 1.0, "completion_tokens": 2},
    {"prompt_tokens": True, "completion_tokens": 2},
    {"prompt_tokens": 1, "completion_tokens": False},
    {"prompt_tokens": -1, "completion_tokens": 2},
    {"prompt_tokens": 1, "completion_tokens": -2},
]


@pytest.mark.parametrize("usage", _BAD_USAGE)
def test_usage_malformed_gives_none(usage: Any) -> None:
    body = _ok_body()
    body["usage"] = usage
    with _provider(_json_reply(body)) as provider:
        assert provider.complete(_request()).usage is None


def test_usage_missing_gives_none() -> None:
    body = chat_completion("Hello", prompt_tokens=None, completion_tokens=None)
    assert "usage" not in body
    with _provider(_json_reply(body)) as provider:
        assert provider.complete(_request()).usage is None


def test_usage_zero_is_valid() -> None:
    body = chat_completion("", prompt_tokens=0, completion_tokens=0)
    with _provider(_json_reply(body)) as provider:
        assert provider.complete(_request()).usage == Usage(0, 0)


# ---------------------------------------------------------------- malformed 2xx

_USAGE = {"prompt_tokens": 3, "completion_tokens": 4}
_MALFORMED_BODIES: list[Any] = [
    [1, 2],
    "text",
    {},
    {"choices": None},
    {"choices": []},
    {"choices": "x"},
    {"choices": [None]},
    {"choices": [{}]},
    {"choices": [{"message": None}]},
    {"choices": [{"message": {}}]},
    {"choices": [{"message": {"content": None}}]},
    {"choices": [{"message": {"content": 5}}]},
]


@pytest.mark.parametrize("with_usage", [False, True])
@pytest.mark.parametrize("body", _MALFORMED_BODIES)
def test_malformed_2xx_json(body: Any, with_usage: bool) -> None:
    if with_usage and isinstance(body, dict):
        body = {**body, "usage": _USAGE}
        expected: Usage | None = Usage(3, 4)
    else:
        expected = None
    with _provider(_json_reply(body)) as provider, pytest.raises(MalformedResponse) as info:
        provider.complete(_request())
    assert info.value.usage == expected
    assert info.value.status_code == 200
    assert str(info.value).startswith("HTTP 200 from api.openai.com: ")


@pytest.mark.parametrize(
    ("error", "text"),
    [
        ({"message": "model overloaded"}, ": model overloaded"),
        ({"message": f"no access for {KEY}"}, ""),
        ({"code": 1}, ""),
        ("model overloaded", ""),
    ],
)
def test_an_error_with_http_200_is_not_a_wrong_url(error: object, text: str) -> None:
    with (
        _provider(_json_reply({"error": error, "usage": _USAGE})) as provider,
        pytest.raises(MalformedResponse) as info,
    ):
        provider.complete(_request())
    found = "the body has an error and no choices"
    assert str(info.value) == f"HTTP 200 from api.openai.com: {found}{text}"
    assert info.value.is_error
    assert info.value.usage == Usage(3, 4)


@pytest.mark.parametrize("content", [b"", b"not json", b"\xff\xfe", b"{"])
def test_malformed_2xx_not_json(content: bytes) -> None:
    with (
        _provider(_status_reply(200, content=content)) as provider,
        pytest.raises(MalformedResponse) as info,
    ):
        provider.complete(_request())
    assert info.value.usage is None
    assert info.value.status_code == 200


def test_compressed_2xx_is_malformed() -> None:
    body = gzip.compress(json.dumps(_ok_body()).encode())
    handler = _status_reply(200, content=body, headers={"content-encoding": "gzip"})
    with _provider(handler) as provider, pytest.raises(MalformedResponse) as info:
        provider.complete(_request())
    assert info.value.status_code == 200
    assert str(info.value) == "HTTP 200 from api.openai.com: the body is compressed"
    assert info.value.__cause__ is None


def test_identity_content_encoding_is_accepted() -> None:
    handler = _json_reply(_ok_body(), headers={"content-encoding": " Identity "})
    with _provider(handler) as provider:
        assert provider.complete(_request()).text == "Hello"


def test_body_over_the_cap_on_2xx(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("evalpin.providers.openai_compat._MAX_BODY_BYTES", 100)
    with (
        _provider(_status_reply(200, content=b"x" * 101)) as provider,
        pytest.raises(MalformedResponse) as info,
    ):
        provider.complete(_request())
    assert info.value.status_code == 200
    assert str(info.value) == "HTTP 200 from api.openai.com: the body is larger than 8 MiB"


def test_body_exactly_at_the_cap_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = json.dumps(_ok_body()).encode()
    monkeypatch.setattr("evalpin.providers.openai_compat._MAX_BODY_BYTES", len(raw))
    with _provider(_status_reply(200, content=raw)) as provider:
        assert provider.complete(_request()).text == "Hello"


def test_body_over_the_cap_on_500_gives_no_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("evalpin.providers.openai_compat._MAX_BODY_BYTES", 100)
    raw = json.dumps({"error": {"message": "visible"}, "pad": "x" * 200}).encode()
    with _provider(_status_reply(500, content=raw)) as provider, pytest.raises(ServerError) as info:
        provider.complete(_request())
    assert str(info.value) == "HTTP 500 from api.openai.com"


def test_compressed_error_body_gives_no_text() -> None:
    raw = gzip.compress(json.dumps({"error": {"message": "visible"}}).encode())
    handler = _status_reply(500, content=raw, headers={"content-encoding": "gzip"})
    with _provider(handler) as provider, pytest.raises(ServerError) as info:
        provider.complete(_request())
    assert str(info.value) == "HTTP 500 from api.openai.com"


def test_big_body_in_chunks_is_cut_at_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("evalpin.providers.openai_compat._MAX_BODY_BYTES", 10)
    pulled: list[int] = []

    class Stream(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            for index in range(100):
                pulled.append(index)
                yield b"abcd"

    with (
        _provider(lambda _r: _resp(200, stream=Stream())) as provider,
        pytest.raises(MalformedResponse),
    ):
        provider.complete(_request())
    assert len(pulled) == 3


def test_cookies_are_not_kept_between_calls() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _resp(200, json=_ok_body(), headers={"set-cookie": "sid=abc; Path=/"})

    with _provider(handler) as provider:
        provider.complete(_request())
        provider.complete(_request())
    assert len(seen) == 2
    assert "cookie" not in seen[1].headers


class _ClockStream(httpx.SyncByteStream):
    def __init__(self, clock: list[float]) -> None:
        self._clock = clock

    def __iter__(self) -> Iterator[bytes]:
        for _ in range(10):
            self._clock[0] += 1.0
            yield b"x"


def test_deadline_between_chunks_gives_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [100.0]
    monkeypatch.setattr("evalpin.providers.openai_compat._monotonic", lambda: clock[0])
    handler: Handler = lambda _r: _resp(200, stream=_ClockStream(clock))  # noqa: E731
    with _provider(handler) as provider, pytest.raises(RequestTimeout) as info:
        provider.complete(_request(timeout_s=2.5))
    assert info.value.status_code is None
    assert str(info.value) == "timeout after 2.5 s from api.openai.com"
    assert info.value.__cause__ is None
    assert clock[0] == 103.0


def test_deadline_not_passed_gives_success(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [100.0]
    monkeypatch.setattr("evalpin.providers.openai_compat._monotonic", lambda: clock[0])
    with _provider(_json_reply(_ok_body())) as provider:
        assert provider.complete(_request(timeout_s=2.5)).text == "Hello"


# The two replies take 20 s, and the limit is 10 s. So a call that waits for the end of the reply
# fails, and a slow computer does not. Each read gets a byte in 0.05 s, so no read timeout fires.
_LIMIT_S = 10.0


def test_real_drip_hits_the_deadline(fake_openai_server: FakeOpenAIServer) -> None:
    fake_openai_server.enqueue(ScriptedReply(drip_interval_s=0.05, drip_chunks=400))
    started = time.monotonic()
    with _local_provider(fake_openai_server) as provider, pytest.raises(RequestTimeout) as info:
        provider.complete(_request(timeout_s=0.5))
    assert time.monotonic() - started < _LIMIT_S
    assert info.value.status_code is None
    assert str(info.value) == "timeout after 0.5 s from 127.0.0.1"


def test_real_header_drip_hits_the_deadline(fake_openai_server: FakeOpenAIServer) -> None:
    fake_openai_server.enqueue(
        ScriptedReply(header_drip_interval_s=0.05),
        ScriptedReply(json_body=chat_completion("two", prompt_tokens=1, completion_tokens=1)),
    )
    started = time.monotonic()
    with _local_provider(fake_openai_server) as provider:
        with pytest.raises(RequestTimeout) as info:
            provider.complete(_request(timeout_s=0.4))
        assert time.monotonic() - started < _LIMIT_S
        assert info.value.status_code is None
        assert str(info.value) == "timeout after 0.4 s from 127.0.0.1"
        assert len(fake_openai_server.requests) == 1
        # The abandoned exchange ends, and the provider can still make a call.
        limit = time.monotonic() + _LIMIT_S
        while any(t.name == "evalpin-http" for t in threading.enumerate()):
            assert time.monotonic() < limit
            time.sleep(0.01)
        assert provider.complete(_request()).text == "two"


def test_an_unexpected_exception_reaches_the_caller() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise RuntimeError("a bug")

    with _provider(handler) as provider, pytest.raises(RuntimeError, match="a bug"):
        provider.complete(_request())


# ---------------------------------------------------------------- status mapping

_STATUS_CASES: list[tuple[int, type[ProviderError]]] = [
    (301, UnexpectedRedirect),
    (302, UnexpectedRedirect),
    (307, UnexpectedRedirect),
    (400, BadRequest),
    (401, AuthError),
    (403, AuthError),
    (404, BadRequest),
    (408, RequestTimeout),
    (409, BadRequest),
    (422, BadRequest),
    (429, RateLimited),
    (500, ServerError),
    (501, BadRequest),
    (502, ServerError),
    (503, ServerError),
    (504, ServerError),
    (599, ServerError),
]


@pytest.mark.parametrize(("status", "cls"), _STATUS_CASES)
def test_status_mapping(status: int, cls: type[ProviderError]) -> None:
    with _provider(_status_reply(status)) as provider, pytest.raises(ProviderError) as info:
        provider.complete(_request())
    assert type(info.value) is cls
    assert info.value.status_code == status
    assert str(info.value) == f"HTTP {status} from api.openai.com"
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True


@pytest.mark.parametrize("status", [100, 600, 999])
def test_unknown_status_is_bad_request(status: int) -> None:
    with _provider(_status_reply(status)) as provider, pytest.raises(BadRequest) as info:
        provider.complete(_request())
    assert info.value.status_code == status


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("7", 7.0),
        ("1.5", 1.5),
        ("0", 0.0),
        (" 3 ", 3.0),
        ("Wed, 21 Oct 2099 07:28:00 GMT", None),
        ("-1", None),
        ("nan", None),
        ("inf", None),
        ("soon", None),
        (None, None),
    ],
)
def test_retry_after(header: str | None, expected: float | None) -> None:
    headers = {} if header is None else {"retry-after": header}
    with (
        _provider(_status_reply(429, headers=headers)) as provider,
        pytest.raises(RateLimited) as info,
    ):
        provider.complete(_request())
    assert info.value.retry_after_s == expected
    assert info.value.status_code == 429


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_a_body_in_utf_8_works(encoding: str) -> None:
    content = json.dumps(
        chat_completion("caf\u00e9", prompt_tokens=1, completion_tokens=1), ensure_ascii=False
    ).encode(encoding)
    with _provider(_status_reply(200, content=content)) as provider:
        assert provider.complete(_request()).text == "caf\u00e9"


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-32"])
def test_a_body_that_is_not_utf_8_is_malformed(encoding: str) -> None:
    """RFC 8259 permits only UTF-8. A UTF-16 text can be longer in UTF-8, so in the recording."""
    content = json.dumps(chat_completion("ok", prompt_tokens=1, completion_tokens=1)).encode(
        encoding
    )
    with (
        _provider(_status_reply(200, content=content)) as provider,
        pytest.raises(MalformedResponse, match="the body is not JSON"),
    ):
        provider.complete(_request())


def test_error_text_from_json_body() -> None:
    body = {"error": {"message": "Rate limit reached for gpt-test"}}
    with _provider(_json_reply(body, status=400)) as provider, pytest.raises(BadRequest) as info:
        provider.complete(_request())
    assert str(info.value) == "HTTP 400 from api.openai.com: Rate limit reached for gpt-test"


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"<html>",
        b"[1]",
        b'{"error": "text"}',
        b'{"error": {"message": 5}}',
        b'{"error": {}}',
        b'{"message": "top level"}',
        pytest.param('{"error": {"message": "text"}}'.encode("utf-16"), id="utf-16"),
    ],
)
def test_error_text_absent_or_unusable(content: bytes) -> None:
    with (
        _provider(_status_reply(400, content=content)) as provider,
        pytest.raises(BadRequest) as info,
    ):
        provider.complete(_request())
    assert str(info.value) == "HTTP 400 from api.openai.com"


def test_error_text_is_cut_to_200_characters() -> None:
    body = {"error": {"message": "x" * 500}}
    with _provider(_json_reply(body, status=500)) as provider, pytest.raises(ServerError) as info:
        provider.complete(_request())
    assert str(info.value) == "HTTP 500 from api.openai.com: " + "x" * 200


# ---------------------------------------------------------------- transport errors


@pytest.mark.parametrize(
    ("exc", "cls"),
    [
        (httpx.ConnectTimeout("t"), RequestTimeout),
        (httpx.ReadTimeout("t"), RequestTimeout),
        (httpx.PoolTimeout("t"), RequestTimeout),
        (httpx.ConnectError("c"), ConnectionFailed),
        (httpx.ReadError("r"), ConnectionFailed),
        (httpx.RemoteProtocolError("p"), ConnectionFailed),
        (httpx.TooManyRedirects("m"), ConnectionFailed),
        (httpx.DecodingError("d"), MalformedResponse),
    ],
)
def test_httpx_exception_mapping(exc: Exception, cls: type[ProviderError]) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise exc

    with _provider(handler) as provider, pytest.raises(ProviderError) as info:
        provider.complete(_request(timeout_s=2.5))
    assert type(info.value) is cls
    assert info.value.status_code is None
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True
    text = str(info.value)
    assert "api.openai.com" in text
    assert "https://" not in text


def test_timeout_message() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("t")

    with _provider(handler) as provider, pytest.raises(RequestTimeout) as info:
        provider.complete(_request(timeout_s=2.5))
    assert str(info.value) == "timeout after 2.5 s from api.openai.com"


def test_connection_message() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("c")

    with _provider(handler) as provider, pytest.raises(ConnectionFailed) as info:
        provider.complete(_request())
    assert str(info.value) == "connection failed to api.openai.com"


@pytest.mark.parametrize(
    "reason", ["self-signed certificate", "certificate has expired", "Hostname mismatch"]
)
def test_wrong_certificate_message(reason: str) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        cause = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] text of OpenSSL")
        cause.verify_message = reason
        between = OSError("c")
        between.__cause__ = cause
        raise httpx.ConnectError("c") from between

    with _provider(handler) as provider, pytest.raises(ConnectionFailed) as info:
        provider.complete(_request())
    assert str(info.value) == (
        f"connection failed to api.openai.com: the TLS certificate is not valid: {reason}"
    )
    assert info.value.bad_certificate
    _assert_clean(info.value)


def test_other_tls_problem_is_not_a_certificate_problem() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("c") from ssl.SSLError(1, "wrong version number")

    with _provider(handler) as provider, pytest.raises(ConnectionFailed) as info:
        provider.complete(_request())
    assert str(info.value) == "connection failed to api.openai.com"
    assert not info.value.bad_certificate


def _assert_clean(error: BaseException) -> None:
    assert error.__cause__ is None
    assert error.__suppress_context__ is True


def test_real_timeout(fake_openai_server: FakeOpenAIServer) -> None:
    fake_openai_server.enqueue(ScriptedReply(json_body=_ok_body(), delay_s=3.0))
    with _local_provider(fake_openai_server) as provider, pytest.raises(RequestTimeout) as info:
        provider.complete(_request(timeout_s=0.3))
    _assert_clean(info.value)
    assert str(info.value) == "timeout after 0.3 s from 127.0.0.1"


def test_real_connection_reset(fake_openai_server: FakeOpenAIServer) -> None:
    fake_openai_server.enqueue(ScriptedReply(drop_connection=True))
    with _local_provider(fake_openai_server) as provider, pytest.raises(ConnectionFailed) as info:
        provider.complete(_request())
    _assert_clean(info.value)
    assert len(fake_openai_server.requests) == 1


def test_real_connect_refused() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    with (
        _provider(base_url=f"http://127.0.0.1:{port}/v1") as provider,
        pytest.raises(ConnectionFailed) as info,
    ):
        provider.complete(_request())
    _assert_clean(info.value)


def test_real_success_and_request_shape(fake_openai_server: FakeOpenAIServer) -> None:
    fake_openai_server.enqueue(ScriptedReply(json_body=_ok_body()))
    with _local_provider(fake_openai_server) as provider:
        assert provider.complete(_request({"temperature": 0})).text == "Hello"
    (recorded,) = fake_openai_server.requests
    assert recorded.path == "/v1/chat/completions"
    assert recorded.headers["authorization"] == f"Bearer {KEY}"
    assert recorded.json()["temperature"] == 0


# ---------------------------------------------------------------- proxy and redirect

_PROXY_VARIABLES = [
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
]


def _set_proxy_environment(monkeypatch: pytest.MonkeyPatch, sentinel: FakeOpenAIServer) -> None:
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    for name in _PROXY_VARIABLES:
        monkeypatch.setenv(name, f"http://127.0.0.1:{sentinel.port}")


def test_proxy_variables_are_ignored(
    monkeypatch: pytest.MonkeyPatch,
    fake_openai_server: FakeOpenAIServer,
    proxy_sentinel_server: FakeOpenAIServer,
) -> None:
    _set_proxy_environment(monkeypatch, proxy_sentinel_server)
    fake_openai_server.enqueue(ScriptedReply(json_body=_ok_body()))
    with _local_provider(fake_openai_server) as provider:
        assert provider.complete(_request()).text == "Hello"
    assert len(fake_openai_server.requests) == 1
    assert proxy_sentinel_server.requests == []


def test_proxy_control_trust_env_reaches_the_sentinel(
    monkeypatch: pytest.MonkeyPatch,
    fake_openai_server: FakeOpenAIServer,
    proxy_sentinel_server: FakeOpenAIServer,
) -> None:
    """Control: a plain client with the same variables DOES use the proxy."""
    _set_proxy_environment(monkeypatch, proxy_sentinel_server)
    with httpx.Client(trust_env=True) as client:
        client.post(fake_openai_server.base_url + "/chat/completions", json={})
    assert len(proxy_sentinel_server.requests) == 1
    assert fake_openai_server.requests == []


def test_redirect_is_not_followed(
    fake_openai_server: FakeOpenAIServer, proxy_sentinel_server: FakeOpenAIServer
) -> None:
    location = proxy_sentinel_server.base_url + "/chat/completions"
    fake_openai_server.enqueue(
        ScriptedReply(status=302, raw_body=b"", headers={"Location": location})
    )
    with _local_provider(fake_openai_server) as provider, pytest.raises(UnexpectedRedirect) as info:
        provider.complete(_request())
    assert info.value.status_code == 302
    assert len(fake_openai_server.requests) == 1
    assert proxy_sentinel_server.requests == []


def test_client_settings() -> None:
    with _provider(_status_reply(200)) as provider:
        client = provider._client
        assert client.follow_redirects is False
        assert client.trust_env is False


# ---------------------------------------------------------------- deep JSON


@pytest.mark.parametrize("body", [b"[" * 100_000, b'{"a":' * 100_000])
def test_a_deeply_nested_body_is_a_provider_error(body: bytes) -> None:
    # Some Python versions raise RecursionError here, and others raise ValueError.
    with _provider(lambda _r: _resp(200, content=body)) as provider:
        with pytest.raises(MalformedResponse) as malformed:
            provider.complete(_request())
        assert malformed.value.status_code == 200
        assert malformed.value.usage is None
    with _provider(lambda _r: _resp(400, content=body)) as provider:
        with pytest.raises(BadRequest) as bad:
            provider.complete(_request())
        assert str(bad.value) == "HTTP 400 from api.openai.com"


# ---------------------------------------------------------------- canary


def test_canary_key_never_leaks() -> None:
    echo = {"error": {"message": f"Incorrect API key provided: {KEY}. See docs."}}
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _resp(401, json=echo)

    with _provider(handler) as provider:
        with pytest.raises(AuthError) as info:
            provider.complete(_request())
        assert KEY in seen[0].headers["authorization"]
        assert KEY not in str(info.value)
        assert KEY not in repr(info.value)
        assert KEY not in repr(info.value.args)
        assert str(info.value) == "HTTP 401 from api.openai.com"
        assert KEY not in repr(provider)
        assert KEY not in str(provider)
        assert KEY not in repr(vars(provider).get("_api_key"))


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize(
    "echo",
    [
        f"Incorrect API key provided: {KEY}.",
        "Incorrect API key provided: sk-canary-01***",
        "key ending 23456789",
        "plain message",
    ],
)
def test_no_provider_text_for_401_and_403(status: int, echo: str) -> None:
    body = {"error": {"message": echo}}
    with _provider(_json_reply(body, status=status)) as provider, pytest.raises(AuthError) as info:
        provider.complete(_request())
    assert str(info.value) == f"HTTP {status} from api.openai.com"
    assert info.value.args == (f"HTTP {status} from api.openai.com",)


@pytest.mark.parametrize(
    "echo",
    [
        f"bad key {KEY}",
        "bad key sk-canary-01***",
        "bad key ending 23456789",
        "bad key middle -canary-",
    ],
)
def test_key_piece_drops_the_text(echo: str) -> None:
    body = {"error": {"message": echo}}
    with _provider(_json_reply(body, status=400)) as provider, pytest.raises(BadRequest) as info:
        provider.complete(_request())
    assert str(info.value) == "HTTP 400 from api.openai.com"


@pytest.mark.parametrize("before", ["", "x", "xy", "Bearer ", "Basic user:"])
@pytest.mark.parametrize("encode", [base64.b64encode, base64.urlsafe_b64encode])
@pytest.mark.parametrize("key", [KEY, "sk-~~~???>>>~~~???>>>", "abcde"])
def test_the_key_in_base64_drops_the_text(
    before: str, encode: Callable[[bytes], bytes], key: str
) -> None:
    echo = "hdr " + encode(f"{before}{key} tail".encode()).decode()
    body = {"error": {"message": echo}}
    provider = OpenAICompatibleProvider(
        base_url=BASE,
        api_key=SecretStr(key),
        environ={},
        transport=httpx.MockTransport(_json_reply(body, status=500)),
    )
    try:
        with pytest.raises(ServerError) as info:
            provider.complete(_request())
    finally:
        provider.close()
    assert str(info.value) == "HTTP 500 from api.openai.com"


def test_a_base64_piece_of_the_key_drops_the_text() -> None:
    piece = base64.b64encode(f"Bearer {KEY}".encode()).decode()[12:24]
    body = {"error": {"message": f"hdr {piece}..."}}
    with _provider(_json_reply(body, status=500)) as provider, pytest.raises(ServerError) as info:
        provider.complete(_request())
    assert str(info.value) == "HTTP 500 from api.openai.com"


def test_other_base64_text_is_kept_with_a_key() -> None:
    echo = "id " + base64.b64encode(b"Bearer of another value").decode()
    body = {"error": {"message": echo}}
    with _provider(_json_reply(body, status=500)) as provider, pytest.raises(ServerError) as info:
        provider.complete(_request())
    assert str(info.value) == f"HTTP 500 from api.openai.com: {echo}"


def test_normal_message_is_kept_with_a_key() -> None:
    body = {"error": {"message": "Unknown parameter: foo"}}
    with _provider(_json_reply(body, status=400)) as provider, pytest.raises(BadRequest) as info:
        provider.complete(_request())
    assert str(info.value) == "HTTP 400 from api.openai.com: Unknown parameter: foo"


def test_short_key_is_replaced_in_the_text() -> None:
    body = {"error": {"message": "bad abc here"}}
    provider = OpenAICompatibleProvider(
        base_url=BASE,
        api_key=SecretStr("abc"),
        environ={},
        transport=httpx.MockTransport(_json_reply(body, status=400)),
    )
    try:
        with pytest.raises(BadRequest) as info:
            provider.complete(_request())
    finally:
        provider.close()
    assert str(info.value) == "HTTP 400 from api.openai.com: bad [redacted] here"


def test_canary_key_in_every_error_text_position() -> None:
    body = {"error": {"message": "a" * 195 + KEY}}
    with _provider(_json_reply(body, status=500)) as provider, pytest.raises(ServerError) as info:
        provider.complete(_request())
    assert KEY[:10] not in str(info.value)


def test_error_message_has_no_request_body() -> None:
    echo = {"error": {"message": "bad"}}
    with _provider(_json_reply(echo, status=400)) as provider, pytest.raises(BadRequest) as info:
        provider.complete(_request())
    text = str(info.value)
    assert "Be brief." not in text
    assert "gpt-test" not in text
    assert "authorization" not in text.lower()


# ---------------------------------------------------------------- allowlist


def test_constants() -> None:
    assert set(DEFAULT_ALLOWED_HOSTS) == {"api.openai.com", "localhost", "127.0.0.1"}
    assert set(LOOPBACK_HOSTS) == {"localhost", "127.0.0.1"}
    assert ALLOWED_HOSTS_ENV == "EVALPIN_ALLOWED_HOSTS"


def test_allowed_hosts_defaults() -> None:
    assert allowed_hosts({}) == DEFAULT_ALLOWED_HOSTS
    assert allowed_hosts({ALLOWED_HOSTS_ENV: ""}) == DEFAULT_ALLOWED_HOSTS
    assert allowed_hosts({ALLOWED_HOSTS_ENV: " , ,"}) == DEFAULT_ALLOWED_HOSTS


def test_allowed_hosts_parsing() -> None:
    environ = {ALLOWED_HOSTS_ENV: " LLM.Example.com ,, api.other.example.com,  "}
    assert allowed_hosts(environ) == DEFAULT_ALLOWED_HOSTS | {
        "llm.example.com",
        "api.other.example.com",
    }


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.openai.com/v1",
        "https://API.OpenAI.com/v1",
        "https://api.openai.com:8443/v1",
        "http://localhost:8000/v1",
        "http://127.0.0.1:1234/v1",
        "http://LOCALHOST/v1",
        "https://localhost/v1",
    ],
)
def test_key_host_ok(base_url: str) -> None:
    assert key_host_problem(base_url, {}) is None


def test_key_host_not_in_allowlist() -> None:
    problem = key_host_problem("https://LLM.Example.com:443/v1", {})
    assert problem is not None
    assert "llm.example.com" in problem
    assert ALLOWED_HOSTS_ENV in problem
    assert "\n" not in problem


def test_key_host_allowed_by_environment() -> None:
    environ = {ALLOWED_HOSTS_ENV: "llm.example.com"}
    assert key_host_problem("https://LLM.example.com:8443/v1", environ) is None
    assert key_host_problem("https://other.example.com/v1", environ) is not None


def test_key_host_http_not_loopback() -> None:
    environ = {ALLOWED_HOSTS_ENV: "llm.example.com"}
    problem = key_host_problem("http://llm.example.com/v1", environ)
    assert problem is not None
    assert "http" in problem
    assert "https" in problem
    assert key_host_problem("https://llm.example.com/v1", environ) is None


def test_key_host_http_api_openai_is_a_problem() -> None:
    assert key_host_problem("http://api.openai.com/v1", {}) is not None


@pytest.mark.parametrize(
    "base_url",
    ["", "api.openai.com/v1", "ftp://api.openai.com/v1", "https:///v1", "http://[::1/v1"],
)
def test_key_host_bad_url(base_url: str) -> None:
    problem = key_host_problem(base_url, {})
    assert problem is not None
    assert "host" in problem


def test_host_userinfo_trick_uses_the_real_host() -> None:
    assert key_host_problem("https://api.openai.com@evil.example.com/v1", {}) is not None


@pytest.mark.parametrize(
    "base_url",
    [
        "https://user@api.openai.com/v1",
        "https://user:pw@api.openai.com/v1",
        "https://:pw@api.openai.com/v1",
        "https://api.openai.com/v1?x=1",
        "https://api.openai.com/v1#part",
        "http://user:pw@localhost:8000/v1",
    ],
)
def test_key_host_userinfo_query_fragment(base_url: str) -> None:
    problem = key_host_problem(base_url, {})
    assert problem == "base_url must not have a user name, a password, a query, or a fragment."


def _evalpin_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return {name for name in names if name == "evalpin" or name.startswith("evalpin.")}


def test_provider_types_come_from_messages_only() -> None:
    """Acceptance criterion of #22: the provider takes its types from evalpin.messages."""
    import evalpin.providers.openai_compat as module

    assert module.__file__ is not None
    # evalpin.providers gives only the error classes.
    assert _evalpin_imports(Path(module.__file__)) == {"evalpin.messages", "evalpin.providers"}
    imported = {
        name
        for name in ("ProviderRequest", "ProviderResponse", "Usage", "JsonValue")
        if getattr(module, name, None) is not None
    }
    assert {getattr(module, name).__module__ for name in imported} == {"evalpin.messages"}


def test_constructor_raises_value_error() -> None:
    with pytest.raises(ValueError, match="EVALPIN_ALLOWED_HOSTS") as info:
        OpenAICompatibleProvider(
            base_url="https://evil.example.com/v1", api_key=SecretStr(KEY), environ={}
        )
    assert KEY not in str(info.value)


# ---------------------------------------------------------------- misc


def test_type_name() -> None:
    assert OpenAICompatibleProvider.type_name == "openai-compatible"


def test_logger_levels() -> None:
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


def test_close_twice() -> None:
    provider = OpenAICompatibleProvider(
        base_url=BASE,
        api_key=SecretStr(KEY),
        environ={},
        transport=httpx.MockTransport(_status_reply(200)),
    )
    provider.close()
    provider.close()


@pytest.mark.parametrize(
    "key",
    ["", "sk-\u00e9-secret", "sk-with space", "sk-line\nbreak", "sk-tab\there", "sk-\x7fdel"],
)
def test_bad_api_key_is_refused_without_the_key(key: str) -> None:
    with pytest.raises(ValueError, match="printable ASCII") as info:
        OpenAICompatibleProvider(base_url=BASE, api_key=SecretStr(key), environ={})
    assert str(info.value) == "the API key must be printable ASCII with no spaces"
    assert info.value.args == ("the API key must be printable ASCII with no spaces",)
    for piece in (key, key[:3], key[3:]):
        if piece:
            assert piece not in str(info.value)
            assert piece not in info.value.args


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.openai.com:80:80/",
        "http://127.0.0.1:99999/",
        "http://localhost:-1/",
    ],
)
def test_key_host_bad_port(base_url: str) -> None:
    assert key_host_problem(base_url, {}) == (
        "base_url must be an http or https URL with a host name."
    )
