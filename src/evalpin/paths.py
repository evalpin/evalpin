"""Paths of the data folder and atomic file writes (#9)."""

import contextlib
import os
import secrets
from pathlib import Path
from typing import Final

DATA_DIR: Final = ".evalpin"
RECORDINGS_DIR: Final = "recordings"


def recordings_root(root: Path) -> Path:
    """Return the folder of all recordings. ``root`` is the config directory."""
    return root / DATA_DIR / RECORDINGS_DIR


def recording_path(root: Path, suite: str, case_id: str) -> Path:
    """Return the path of the recording of one case. Config checks the names."""
    return recordings_root(root) / suite / f"{case_id}.json"


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` so that ``path`` never holds a partial file.

    The function writes a temporary file in the same folder and then calls ``os.replace``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    fd: int | None = None
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        _write_all(fd, data)
        os.fsync(fd)
        closing, fd = fd, None
        os.close(closing)
        os.replace(temp, path)  # noqa: PTH105 - the spec names os.replace as the last step
    except BaseException:
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()
        raise


SCORE_FILE: Final = "scores.json"


def score_file_path(root: Path) -> Path:
    """Return the path of the score file. ``root`` is the config directory."""
    return root / DATA_DIR / SCORE_FILE
