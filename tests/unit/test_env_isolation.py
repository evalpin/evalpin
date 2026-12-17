"""Prove that the autouse fixtures in conftest.py remove GITHUB_* variables and the network."""

from __future__ import annotations

import os
import socket
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

# Set a variable at import time, before any fixture runs. The autouse fixture must hide it.
os.environ.setdefault("GITHUB_EVALPIN_FIXTURE_PROOF", "1")


def test_no_github_variable_is_visible() -> None:
    assert not [name for name in os.environ if name.startswith("GITHUB_")]


def test_a_test_can_set_a_github_variable_on_purpose(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_BASE_REF", "main")
    assert os.environ["GITHUB_BASE_REF"] == "main"


@pytest.mark.parametrize(
    "call",
    [
        lambda: socket.create_connection(("example.invalid", 443), timeout=1),
        lambda: socket.create_connection(("127.0.0.1", 9), timeout=1),
        lambda: socket.getaddrinfo("example.invalid", 443),
        lambda: socket.socket().connect(("192.0.2.1", 9)),
        lambda: socket.socket().connect_ex(("192.0.2.1", 9)),
    ],
)
@pytest.mark.filterwarnings("ignore::ResourceWarning")  # the socket of a refused call
def test_a_socket_call_in_a_test_fails(call: Callable[[], object]) -> None:
    with pytest.raises(RuntimeError, match="the network is blocked in tests: "):
        call()
