"""The ``openai-compatible`` provider: one HTTP call to a chat-completions endpoint.

This is the only module that imports httpx. The safety rules:

- The API key goes only in the ``Authorization`` header, and only to an allowed host.
- The client never follows a redirect and ignores proxy and certificate variables.
- One attempt for each call. ``run_record`` makes the retries, so each one passes the caps.
- No error message holds the API key, the request body, or a header.
"""

import base64
import json
import logging
import math
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

from evalpin.messages import JsonValue, ProviderRequest, ProviderResponse, Usage, json_text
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

# httpx and httpcore log request lines at INFO and DEBUG. Keep them quiet.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1"})
DEFAULT_ALLOWED_HOSTS = frozenset({"api.openai.com", "localhost", "127.0.0.1"})
ALLOWED_HOSTS_ENV = "EVALPIN_ALLOWED_HOSTS"

_MAX_ERROR_TEXT = 200
_REDACTED = "[redacted]"
_MAX_BODY_BYTES = 8 * 1024 * 1024
_KEY_PIECE_LENGTH = 8
_NO_TEXT_STATUSES = frozenset({401, 403})
_BAD_URL = "base_url must be an http or https URL with a host name."
# A module-level clock, so that a test can replace it.
_monotonic = time.monotonic


def allowed_hosts(environ: Mapping[str, str]) -> frozenset[str]:
    """Return the hosts that can get the API key: the defaults plus ``EVALPIN_ALLOWED_HOSTS``.

    The config file can never add a host.
    """
    extra = {item.strip().lower() for item in environ.get(ALLOWED_HOSTS_ENV, "").split(",")}
    extra.discard("")
    return DEFAULT_ALLOWED_HOSTS | extra


def _host_of(base_url: str) -> str | None:
    """Return the lower-case host. Call it only on a URL that ``key_host_problem`` accepted."""
    host = urlsplit(base_url).hostname
    return host.lower() if host else None


def key_host_problem(base_url: str, environ: Mapping[str, str]) -> str | None:
    """Return None if the API key can go to this URL, else a one-sentence problem with a fix.

    The config check rejects userinfo, a query, and a fragment first.
    This function checks them again, because httpx sends userinfo as Basic auth.
    """
    try:
        parts = urlsplit(base_url)
        has_userinfo = parts.username is not None or parts.password is not None
        host = _host_of(base_url)
        _ = parts.port  # raises ValueError for a bad port
        httpx.URL(base_url)  # raises InvalidURL for a URL that httpx rejects
    except (ValueError, httpx.InvalidURL):
        return _BAD_URL
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or host is None:
        return _BAD_URL
    if has_userinfo or parts.query or parts.fragment:
        return "base_url must not have a user name, a password, a query, or a fragment."
    if host not in allowed_hosts(environ):
        return (
            f"The host {host!r} is not allowed to get the API key; "
            f"add it to the {ALLOWED_HOSTS_ENV} environment variable."
        )
    if scheme == "http" and host not in LOOPBACK_HOSTS:
        return f"The host {host!r} uses http, which can send the API key in clear text; use https."
    return None


def _non_negative_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _usage_of(body: Mapping[str, Any]) -> Usage | None:
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return None
    prompt = _non_negative_int(usage.get("prompt_tokens"))
    completion = _non_negative_int(usage.get("completion_tokens"))
    if prompt is None or completion is None:
        return None
    return Usage(input_tokens=prompt, output_tokens=completion)


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None  # an HTTP date or text: not used
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


@dataclass(frozen=True, slots=True)
class _RawReply:
    """The result of one HTTP exchange, before any parsing."""

    status: int
    body: bytes
    cut: bool
    encoding: str | None
    retry_after: str | None


def _certificate_problem(exc: BaseException) -> str:
    """Return the cause if the TLS certificate of the host is not valid, or an empty string.

    Only ``ssl.SSLCertVerificationError`` has a ``verify_message``. It is a fixed text of OpenSSL
    that can hold the name of the host, and no other data.
    """
    cause: BaseException | None = exc
    while cause is not None:
        reason = getattr(cause, "verify_message", None)
        if isinstance(reason, str):
            return f": the TLS certificate is not valid: {reason}"
        cause = cause.__cause__ or cause.__context__
    return ""


def _holds_base64_of(key: str, text: str) -> bool:
    """Return True if the text holds a piece of the key in base64, at any position of the key.

    A key after other bytes ("Bearer " and the key) has one of 3 alignments. Only the groups
    of 4 characters that depend on nothing but the key count.
    """
    plain = text.replace("-", "+").replace("_", "/")  # the URL-safe alphabet
    for shift in range(3):
        data = b"\0" * shift + key.encode()
        encoded = base64.b64encode(data).decode("ascii")
        groups = encoded[4 if shift else 0 : len(data) // 3 * 4]
        size = min(_KEY_PIECE_LENGTH, len(groups))
        if size and any(groups[i : i + size] in plain for i in range(len(groups) - size + 1)):
            return True
    return False


def _parse_json(body: bytes) -> object:
    """Parse a body in UTF-8, the only encoding of RFC 8259. ``json.loads`` accepts UTF-16 too.

    A UTF-16 text can be longer in UTF-8, so the limit of the body would not limit the recording.
    """
    data: object = json.loads(body.decode("utf-8-sig"))
    return data


class OpenAICompatibleProvider:
    """Call ``POST <base_url>/chat/completions`` once for each request.

    One attempt takes at most ``timeout_s`` in total, from the name lookup to the last
    body byte. The body is read raw, with no decompression, and it is capped at 8 MiB.
    """

    type_name: ClassVar[str] = "openai-compatible"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr,
        environ: Mapping[str, str],
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        key = api_key.get_secret_value()
        if not key or not all(0x21 <= ord(char) <= 0x7E for char in key):
            raise ValueError("the API key must be printable ASCII with no spaces")
        problem = key_host_problem(base_url, environ)
        if problem is not None:
            raise ValueError(problem)
        self._host = _host_of(base_url) or ""
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key
        self._transport = transport
        self._client = self._new_client()

    def _new_client(self) -> httpx.Client:
        return httpx.Client(trust_env=False, follow_redirects=False, transport=self._transport)

    def __repr__(self) -> str:
        return f"OpenAICompatibleProvider(host={self._host!r})"

    __str__ = __repr__

    def close(self) -> None:
        """Close the HTTP client. A second call does nothing."""
        self._client.close()

    def _encode_body(self, request: ProviderRequest) -> bytes:
        if "model" in request.params or "messages" in request.params:
            raise ValueError("params must not set model or messages")
        body: dict[str, JsonValue] = {
            "model": request.model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            **request.params,
        }
        try:
            return json_text(body).encode("utf-8")  # the request key uses the same function
        except UnicodeEncodeError:  # its `object` holds the full request
            raise ValueError("the request must not have a lone surrogate") from None
        except ValueError:
            raise ValueError("params must hold only finite JSON numbers") from None

    def _read_body(
        self, response: httpx.Response, deadline: float, timeout_s: float
    ) -> tuple[bytes, bool]:
        """Read the raw body. Return the bytes and whether the cap cut it."""
        chunks: list[bytes] = []
        size = 0
        cut = False
        for chunk in response.iter_raw():
            if _monotonic() > deadline:
                raise self._timeout(timeout_s) from None
            size += len(chunk)
            if size > _MAX_BODY_BYTES:
                cut = True
                chunks.append(chunk[: len(chunk) - (size - _MAX_BODY_BYTES)])
                break
            chunks.append(chunk)
        return b"".join(chunks), cut

    def _timeout(self, timeout_s: float) -> RequestTimeout:
        return RequestTimeout(f"timeout after {timeout_s:g} s from {self._host}")

    def _exchange(self, client: httpx.Client, content: bytes, timeout_s: float) -> _RawReply:
        """Send the request once and read the raw reply."""
        headers = {
            "Authorization": f"Bearer {self._api_key.get_secret_value()}",
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
        }
        client.cookies.clear()
        deadline = _monotonic() + timeout_s
        try:
            with client.stream(
                "POST", self._url, content=content, headers=headers, timeout=timeout_s
            ) as response:
                body, cut = self._read_body(response, deadline, timeout_s)
                return _RawReply(
                    status=response.status_code,
                    body=body,
                    cut=cut,
                    encoding=response.headers.get("content-encoding"),
                    retry_after=response.headers.get("retry-after"),
                )
        except httpx.TimeoutException:
            raise self._timeout(timeout_s) from None
        except httpx.DecodingError:
            raise MalformedResponse(f"response could not be decoded from {self._host}") from None
        except httpx.RequestError as exc:
            problem = _certificate_problem(exc)
            raise ConnectionFailed(
                f"connection failed to {self._host}{problem}", bad_certificate=bool(problem)
            ) from None

    def _exchange_in_time(self, content: bytes, timeout_s: float) -> _RawReply:
        """Run the exchange in a thread and wait at most ``timeout_s`` for all its phases.

        An httpx timeout applies to each read, and httpx gives no control back before the
        headers are complete. So a server that sends its headers one byte at a time could
        hold a call in this thread for any time.
        """
        client = self._client
        replies: list[_RawReply] = []
        errors: list[BaseException] = []

        def work() -> None:
            try:
                replies.append(self._exchange(client, content, timeout_s))
            except BaseException as exc:  # noqa: BLE001 - the waiting thread raises it
                errors.append(exc)

        worker = threading.Thread(target=work, name="evalpin-http", daemon=True)
        worker.start()
        worker.join(timeout_s)
        if errors:
            raise errors[0]
        if not replies:
            # Close the client, so that the abandoned exchange ends at its next read.
            self._client = self._new_client()
            client.close()
            raise self._timeout(timeout_s) from None
        return replies[0]

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        """Make one attempt. Raise a ProviderError subclass on failure."""
        content = self._encode_body(request)
        reply = self._exchange_in_time(content, request.timeout_s)
        status, body, cut = reply.status, reply.body, reply.cut
        compressed = reply.encoding is not None and reply.encoding.strip().lower() != "identity"
        if 200 <= status < 300:
            if compressed:
                raise MalformedResponse(
                    f"{self._prefix(status)}: the body is compressed", status_code=status
                )
            if cut:
                raise MalformedResponse(
                    f"{self._prefix(status)}: the body is larger than 8 MiB", status_code=status
                )
            return self._parse_success(status, body)
        usable = None if compressed or cut else body
        raise self._error_for_status(status, reply.retry_after, usable) from None

    def _prefix(self, status: int) -> str:
        return f"HTTP {status} from {self._host}"

    def _parse_success(self, status: int, raw_body: bytes) -> ProviderResponse:
        usage: Usage | None = None

        def malformed(
            reason: str, *, no_text: bool = False, cut: bool = False, is_error: bool = False
        ) -> MalformedResponse:
            return MalformedResponse(
                f"{self._prefix(status)}: {reason}",
                usage=usage,
                status_code=status,
                no_text=no_text,
                cut=cut,
                is_error=is_error,
            )

        try:
            data = _parse_json(raw_body)
        except (ValueError, RecursionError):  # RecursionError: deep nesting
            raise malformed("the body is not JSON") from None
        if not isinstance(data, dict):
            raise malformed("the body is not a JSON object")
        usage = _usage_of(data)
        choices = data.get("choices")
        if not choices and data.get("error"):
            text = self._error_text(status, raw_body)
            raise malformed(f"the body has an error and no choices{text}", is_error=True)
        if not isinstance(choices, list) or not choices:
            raise malformed("the body has no choices")
        choice = choices[0]
        message = choice.get("message") if isinstance(choice, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise malformed(
                "the first choice has no text content",
                no_text=isinstance(message, dict) and content is None,
                cut=isinstance(choice, dict) and choice.get("finish_reason") == "length",
            )
        finish_reason = choice.get("finish_reason")
        model = data.get("model")
        raw: dict[str, JsonValue] = {
            key: data[key] for key in ("id", "system_fingerprint") if isinstance(data.get(key), str)
        }
        return ProviderResponse(
            text=content,
            usage=usage,
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
            model=model if isinstance(model, str) else None,
            raw=raw,
        )

    def _error_text(self, status: int, raw_body: bytes | None) -> str:
        """Return ``": <error.message>"`` from a JSON error body, or an empty string."""
        if raw_body is None or status in _NO_TEXT_STATUSES:
            return ""
        try:
            data = _parse_json(raw_body)
        except (ValueError, RecursionError):  # RecursionError: deep nesting
            return ""
        error = data.get("error") if isinstance(data, dict) else None
        text = error.get("message") if isinstance(error, dict) else None
        if not isinstance(text, str):
            return ""
        key = self._api_key.get_secret_value()
        size = _KEY_PIECE_LENGTH
        if any(key[i : i + size] in text for i in range(len(key) - size + 1)):
            return ""
        if _holds_base64_of(key, text):
            return ""
        text = text.replace(key, _REDACTED)
        return ": " + text[:_MAX_ERROR_TEXT]

    def _error_for_status(
        self, status: int, retry_after: str | None, raw_body: bytes | None
    ) -> ProviderError:
        message = self._prefix(status) + self._error_text(status, raw_body)
        error: ProviderError
        if 300 <= status < 400:
            error = UnexpectedRedirect(message, status_code=status)
        elif status in (401, 403):
            error = AuthError(message, status_code=status)
        elif status == 408:
            error = RequestTimeout(message, status_code=status)
        elif status == 429:
            error = RateLimited(
                message, retry_after_s=_retry_after(retry_after), status_code=status
            )
        elif 500 <= status < 600 and status != 501:
            error = ServerError(message, status_code=status)
        else:
            error = BadRequest(message, status_code=status)
        return error
