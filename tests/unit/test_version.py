"""The package exposes a version, and the entry point prints it."""

from __future__ import annotations

import pytest

import evalpin
from evalpin.__main__ import main


def test_version_is_a_non_empty_string() -> None:
    assert isinstance(evalpin.__version__, str)
    assert evalpin.__version__


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_main_prints_the_version(flag: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([flag]) == 0
    assert capsys.readouterr().out == f"evalpin {evalpin.__version__}\n"


def test_main_rejects_other_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check"]) == 2
    assert "only --version" in capsys.readouterr().err
