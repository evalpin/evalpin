"""Provider protocol and provider errors.

Only ``run_record.py`` imports this package, inside a function body (03 section 5.4).
"""

from typing import ClassVar, Protocol

from evalpin.config import FakeProviderConfig, OpenAICompatibleProviderConfig
from evalpin.messages import ProviderRequest, ProviderResponse, Usage
from evalpin.providers.fake import FakeProvider


class Provider(Protocol):
    """A model provider. ``evalpin record`` calls it once for each request."""

    type_name: ClassVar[str]

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        """Make exactly one attempt. Never retry. Raise a ProviderError subclass on failure."""
        ...

    def close(self) -> None:
        """Release the resources of the provider."""
        ...


class ProviderError(Exception):
    """The base of all provider errors.

    These are not evalpin errors, so no code maps a raw provider error to an exit code
    by accident. A message never contains the request body, the headers, or an API key.
    Raise with `from None`, or from a cause that holds no request data: an HTTP library
    exception can hold the URL or the headers.
    """


class RetryableProviderError(ProviderError):
    """An error where a new attempt can succeed."""


class FatalProviderError(ProviderError):
    """An error where a new attempt cannot succeed."""


class RateLimited(RetryableProviderError):  # noqa: N818  (03 section 5.3 fixes the name)
    """The provider answered HTTP 429. ``retry_after_s`` holds the Retry-After header, if any."""

    def __init__(self, message: str, *, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class ServerError(RetryableProviderError):
    """The provider answered HTTP 500, 502, 503, 504, or another 5xx code except 501."""


class RequestTimeout(RetryableProviderError):  # noqa: N818  (03 section 5.3 fixes the name)
    """The attempt took longer than its timeout, or the provider answered HTTP 408."""


class ConnectionFailed(RetryableProviderError):  # noqa: N818  (03 section 5.3 fixes the name)
    """The connection failed: DNS, connect, or reset."""


class AuthError(FatalProviderError):
    """The provider answered HTTP 401 or 403."""


class BadRequest(FatalProviderError):  # noqa: N818  (03 section 5.3 fixes the name)
    """The provider answered HTTP 400, 404, 422, or another 4xx code."""


class UnexpectedRedirect(FatalProviderError):  # noqa: N818  (03 section 5.3 fixes the name)
    """The provider answered HTTP 3xx. The client does not follow redirects."""


class MalformedResponse(FatalProviderError):  # noqa: N818  (03 section 5.3 fixes the name)
    """The provider answered HTTP 200 with a body that evalpin cannot read.

    ``usage`` holds the token counts if the body has them. The ledger then adds their cost.
    """

    def __init__(self, message: str, *, usage: Usage | None = None) -> None:
        super().__init__(message)
        self.usage = usage


def build_provider(config: FakeProviderConfig | OpenAICompatibleProviderConfig) -> Provider:
    """Build one provider from its config.

    The API key is read at construction (later, for ``openai-compatible``).
    ``run_record`` calls this inside a function body.
    """
    if isinstance(config, FakeProviderConfig):
        return FakeProvider(
            rules=[(rule.match, rule.reply) for rule in config.rules],
            default_reply=config.default_reply,
        )
    raise NotImplementedError("the openai-compatible provider is not built yet (#22)")
