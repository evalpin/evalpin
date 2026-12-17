"""Shared fixtures. Every test runs with no GITHUB_* variable (04 section 22)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from evalpin.errors import clear_secrets

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def _clear_github_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every GITHUB_* variable, so a test on a CI runner sees a clean environment."""
    for name in list(os.environ):
        if name.startswith("GITHUB_"):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def _clean_secrets() -> Iterator[None]:
    """Empty the secret registry before and after each test."""
    clear_secrets()
    yield
    clear_secrets()
