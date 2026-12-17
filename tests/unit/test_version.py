"""The package exposes a version."""

from __future__ import annotations

import evalpin


def test_version_is_a_non_empty_string() -> None:
    assert isinstance(evalpin.__version__, str)
    assert evalpin.__version__
