"""Prove that the autouse fixture in conftest.py removes GITHUB_* variables."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest

# Set a variable at import time, before any fixture runs. The autouse fixture must hide it.
os.environ.setdefault("GITHUB_EVALPIN_FIXTURE_PROOF", "1")


def test_no_github_variable_is_visible() -> None:
    assert not [name for name in os.environ if name.startswith("GITHUB_")]


def test_a_test_can_set_a_github_variable_on_purpose(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_BASE_REF", "main")
    assert os.environ["GITHUB_BASE_REF"] == "main"
