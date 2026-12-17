"""Tests for the provider error tree."""

import pytest

from evalpin.messages import Usage
from evalpin.providers import (
    AuthError,
    BadRequest,
    ConnectionFailed,
    FatalProviderError,
    MalformedResponse,
    ProviderError,
    RateLimited,
    RequestTimeout,
    RetryableProviderError,
    ServerError,
    UnexpectedRedirect,
)

RETRYABLE = [RateLimited, ServerError, RequestTimeout, ConnectionFailed]
FATAL = [AuthError, BadRequest, UnexpectedRedirect, MalformedResponse]
ALL = [ProviderError, RetryableProviderError, FatalProviderError, *RETRYABLE, *FATAL]


@pytest.mark.parametrize("cls", RETRYABLE)
def test_retryable_tree(cls: type[ProviderError]) -> None:
    assert issubclass(cls, RetryableProviderError)
    assert issubclass(cls, ProviderError)
    assert not issubclass(cls, FatalProviderError)
    assert cls.__bases__ == (RetryableProviderError,)


@pytest.mark.parametrize("cls", FATAL)
def test_fatal_tree(cls: type[ProviderError]) -> None:
    assert issubclass(cls, FatalProviderError)
    assert issubclass(cls, ProviderError)
    assert not issubclass(cls, RetryableProviderError)
    assert cls.__bases__ == (FatalProviderError,)


def test_branches_are_direct_children_of_base() -> None:
    assert RetryableProviderError.__bases__ == (ProviderError,)
    assert FatalProviderError.__bases__ == (ProviderError,)
    assert ProviderError.__bases__ == (Exception,)
    assert not issubclass(RetryableProviderError, FatalProviderError)
    assert not issubclass(FatalProviderError, RetryableProviderError)


@pytest.mark.parametrize("cls", ALL)
def test_exception_and_mro_is_clean(cls: type[ProviderError]) -> None:
    assert issubclass(cls, Exception)
    for klass in cls.__mro__:
        module = klass.__module__
        assert not module.startswith("evalpin") or module == "evalpin.providers"


@pytest.mark.parametrize("cls", ALL)
def test_str_is_message(cls: type[ProviderError]) -> None:
    assert str(cls("the message")) == "the message"


def test_rate_limited_retry_after() -> None:
    assert RateLimited("m").retry_after_s is None
    assert RateLimited("m", retry_after_s=2.5).retry_after_s == 2.5


def test_malformed_response_usage() -> None:
    assert MalformedResponse("m").usage is None
    usage = Usage(input_tokens=3, output_tokens=4)
    assert MalformedResponse("m", usage=usage).usage == usage


@pytest.mark.parametrize("cls", ALL)
def test_status_code(cls: type[ProviderError]) -> None:
    assert cls("m").status_code is None
    assert cls("m", status_code=503).status_code == 503


def test_extra_keywords_with_status_code() -> None:
    usage = Usage(input_tokens=1, output_tokens=2)
    limited = RateLimited("m", retry_after_s=1.0, status_code=429)
    assert (limited.retry_after_s, limited.status_code) == (1.0, 429)
    malformed = MalformedResponse("m", usage=usage, status_code=200)
    assert (malformed.usage, malformed.status_code) == (usage, 200)
