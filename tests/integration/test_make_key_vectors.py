"""``scripts/make_key_vectors.py`` makes the file of the key vectors again, byte for byte (#98)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[2]


def test_the_script_makes_the_same_bytes() -> None:
    """With ``-I -S`` it cannot import evalpin, so its rules are independent of the package.

    If this test fails, the script is wrong. Do not change the file.
    """
    result = subprocess.run(  # noqa: S603  # fixed script
        [sys.executable, "-I", "-S", str(ROOT / "scripts" / "make_key_vectors.py")],
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert (result.returncode, result.stderr) == (0, b"")
    assert result.stdout == (ROOT / "tests" / "vectors" / "request_key_v1.json").read_bytes()
