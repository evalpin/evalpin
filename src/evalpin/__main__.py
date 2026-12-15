"""Entry point for ``python -m evalpin`` and the ``evalpin`` command.

This is a placeholder. The CLI shell (typer) replaces it in a later issue.
"""

from __future__ import annotations

import sys

from evalpin import __version__


def main(argv: list[str] | None = None) -> int:
    """Print the version for ``--version``. Return exit code 2 for anything else."""
    args = sys.argv[1:] if argv is None else argv
    if args in (["--version"], ["-V"]):
        sys.stdout.write(f"evalpin {__version__}\n")
        return 0
    sys.stderr.write("evalpin: this development build supports only --version\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
