"""Provider protocol and provider errors.

Only ``run_record.py`` imports this package, inside a function body.
"""

from collections.abc import Mapping
from typing import ClassVar, Protocol

from pydantic import SecretStr

from evalpin.config import FakeProviderConfig, OpenAICompatibleProviderConfig
from evalpin.messages import ProviderRequest, ProviderResponse, Usage
from evalpin.providers.fake import FakeProvider


class Provider(Protocol):
    """A model provider. ``evalpin record`` calls it one time for each attempt."""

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
    exception can hold the URL or the headers. ``status_code`` is the HTTP status, if any.
    """

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class RetryableProviderError(ProviderError):
    """An error where a new attempt can succeed."""


class FatalProviderError(ProviderError):
    """An error where a new attempt cannot succeed."""


class RateLimited(RetryableProviderError):  # noqa: N818  (the name is part of the design)
    """The provider answered HTTP 429. ``retry_after_s`` holds the Retry-After header, if any."""

    def __init__(
        self,
        message: str,
        *,
        retry_after_s: float | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message, status_code=status_code)
        self.retry_after_s = retry_after_s


class ServerError(RetryableProviderError):
    """The provider answered HTTP 500, 502, 503, 504, or another 5xx code except 501."""


class RequestTimeout(RetryableProviderError):  # noqa: N818  (the name is part of the design)
    """The attempt took longer than its timeout, or the provider answered HTTP 408."""


class ConnectionFailed(RetryableProviderError):  # noqa: N818  (the name is part of the design)
    """The connection failed: DNS, connect, or reset.

    With ``bad_certificate``, the TLS certificate of the host is not valid.
    """

    def __init__(
        self, message: str, *, bad_certificate: bool = False, status_code: int | None = None
    ) -> None:
        super().__init__(message, status_code=status_code)
        self.bad_certificate = bad_certificate


class AuthError(FatalProviderError):
    """The provider answered HTTP 401 or 403."""


class BadRequest(FatalProviderError):  # noqa: N818  (the name is part of the design)
    """The provider answered HTTP 400, 404, 422, or another 4xx code."""


class UnexpectedRedirect(FatalProviderError):  # noqa: N818  (the name is part of the design)
    """The provider answered HTTP 3xx. The client does not follow redirects."""


class MalformedResponse(FatalProviderError):  # noqa: N818  (the name is part of the design)
    """The provider answered HTTP 200 with a body that evalpin cannot read.

    ``usage`` holds the token counts if the body has them. The ledger then adds their cost.
    ``no_text``: the body is correct, but the model gave no text, for example a refusal. ``cut``: the
    output limit ended the answer. ``is_error``: the body is an error of the provider.
    """

    def __init__(
        self,
        message: str,
        *,
        usage: Usage | None = None,
        status_code: int | None = None,
        no_text: bool = False,
        cut: bool = False,
        is_error: bool = False,
    ) -> None:
        super().__init__(message, status_code=status_code)
        self.usage = usage
        self.no_text = no_text
        self.cut = cut
        self.is_error = is_error


def build_provider(
    config: FakeProviderConfig | OpenAICompatibleProviderConfig,
    *,
    environ: Mapping[str, str],
) -> Provider:
    """Build one provider from its config.

    ``openai-compatible`` reads its API key from ``environ`` here. A missing or empty key
    raises ValueError that shows neither the key nor the value of ``api_key_env``.
    ``run_record`` calls this inside a function body.
    """
    if isinstance(config, FakeProviderConfig):
        return FakeProvider(
            rules=[(rule.match, rule.reply) for rule in config.rules],
            default_reply=config.default_reply,
        )
    # Import here: only this provider needs httpx.
    from evalpin.providers.openai_compat import OpenAICompatibleProvider

    key = environ.get(config.api_key_env)
    if not key:
        raise ValueError("The environment variable that api_key_env names is not set or is empty.")
    return OpenAICompatibleProvider(
        base_url=config.base_url, api_key=SecretStr(key), environ=environ
    )
