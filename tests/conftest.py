"""Shared fixtures. Every test runs with no GITHUB_* variable and no network (04 section 22)."""

from __future__ import annotations

import os
import socket
from typing import TYPE_CHECKING, Any, Final

import pytest
from hypothesis import settings

from evalpin.errors import clear_secrets

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

# On a busy computer, one example can take longer than the default limit of 200 ms. Everything else
# stays as it is in the active profile, which is "ci" on a CI runner. Each settings() inherits this.
settings.register_profile("evalpin", settings(), deadline=None)
settings.load_profile("evalpin")


@pytest.fixture(autouse=True)
def _clear_github_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove each variable that changes the output, so a test on a CI runner sees a clean environment."""
    for name in list(os.environ):
        if name.startswith("GITHUB_") or name in ("NO_COLOR", "FORCE_COLOR"):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def _clean_secrets() -> Iterator[None]:
    """Empty the secret registry before and after each test."""
    clear_secrets()
    yield
    clear_secrets()


LOOPBACK: Final = ("127.0.0.1", "::1", "localhost")


class NetworkBlockedError(RuntimeError):
    """A test tried to use the network."""


@pytest.fixture
def allow_loopback() -> bool:
    """Tell if a test can connect to this computer. A folder with a local server overrides it."""
    return False


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch, allow_loopback: bool) -> None:
    """Block the network in the process of the test. ``test_check_isolation`` covers a child."""

    def guard(real: Callable[..., Any], host_of: Callable[..., object]) -> Callable[..., Any]:
        def guarded(*args: Any, **kwargs: Any) -> Any:
            host = host_of(*args)
            if allow_loopback and host in LOOPBACK:
                return real(*args, **kwargs)
            message = f"the network is blocked in tests: {host}"
            raise NetworkBlockedError(message)

        return guarded

    for name in ("connect", "connect_ex"):
        real = getattr(socket.socket, name)
        monkeypatch.setattr(socket.socket, name, guard(real, lambda _sock, address: address[0]))
    monkeypatch.setattr(socket, "getaddrinfo", guard(socket.getaddrinfo, lambda host, *_args: host))
