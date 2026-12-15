"""Shared fixtures. Every test runs with no GITHUB_* variable (04 section 22)."""

from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def _clear_github_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every GITHUB_* variable, so a test on a CI runner sees a clean environment."""
    for name in list(os.environ):
        if name.startswith("GITHUB_"):
            monkeypatch.delenv(name)
