"""``python -m evalpin --version`` runs in a separate process."""

from __future__ import annotations

import subprocess
import sys

import evalpin


def test_python_dash_m_prints_the_version() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "evalpin", "--version"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"evalpin {evalpin.__version__}\n"
