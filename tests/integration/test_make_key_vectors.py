"""``scripts/make_key_vectors.py`` makes the file of the key vectors again, byte for byte (#98)."""

from __future__ import annotations

import runpy
import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest

from evalpin.urls import normalize_base_url

ROOT: Final = Path(__file__).resolve().parents[2]
SCRIPT: Final = ROOT / "scripts" / "make_key_vectors.py"


def test_the_script_makes_the_same_bytes() -> None:
    """With ``-I -S`` it cannot import evalpin, so its rules are independent of the package.

    If this test fails, the script is wrong. Do not change the file.
    """
    result = subprocess.run(  # noqa: S603  # fixed script
        [sys.executable, "-I", "-S", str(SCRIPT)],
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert (result.returncode, result.stderr) == (0, b"")
    assert result.stdout == (ROOT / "tests" / "vectors" / "request_key_v1.json").read_bytes()


@pytest.mark.parametrize(
    ("url", "normal"),
    [
        ("http://[::1]:8080/v1/", "http://[::1]:8080/v1"),
        ("HTTPS://[2001:DB8::1]:443/v1", "https://[2001:db8::1]/v1"),
        ("HTTP://LocalHost:80", "http://localhost"),
    ],
)
def test_the_script_and_evalpin_have_the_same_rule_for_a_url(url: str, normal: str) -> None:
    """The file has no IPv6 address, so the test of the bytes cannot see an error there."""
    assert runpy.run_path(str(SCRIPT))["normal_url"](url) == normal
    assert normalize_base_url(url) == normal
