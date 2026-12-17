"""Paths of the data folder and atomic file writes (#9)."""

import contextlib
import errno
import os
import secrets
import stat
from pathlib import Path
from typing import Final

from evalpin.errors import ConfigError, ConfigIssue

DATA_DIR: Final = ".evalpin"
RECORDINGS_DIR: Final = "recordings"


def recordings_root(root: Path) -> Path:
    """Return the folder of all recordings. ``root`` is the config directory."""
    return root / DATA_DIR / RECORDINGS_DIR


def recording_path(root: Path, suite: str, case_id: str) -> Path:
    """Return the path of the recording of one case. Config checks the names."""
    return recordings_root(root) / suite / f"{case_id}.json"


_LINK_PROBLEM: Final = (
    "is a symbolic link. evalpin does not follow symbolic links under .evalpin/. "
    "Replace the link with the real file or folder."
)


def _link_error(part: Path) -> ConfigError:
    return ConfigError([ConfigIssue(part.as_posix(), "", _LINK_PROBLEM)])


def refuse_symlinks(path: Path) -> None:
    """Raise ``ConfigError`` if ``.evalpin`` or a part below it is a symbolic link.

    The check goes from the outside in. A part that does not exist ends the check,
    because a write may create it. A path with no ``.evalpin`` part is not checked.
    """
    parts = path.parts
    if DATA_DIR not in parts:
        return
    start = parts.index(DATA_DIR)
    for end in range(start + 1, len(parts) + 1):
        part = Path(*parts[:end])
        try:
            info = os.lstat(part)
        except FileNotFoundError:
            return
        if stat.S_ISLNK(info.st_mode):
            raise _link_error(part)


def read_bytes_nofollow(path: Path) -> bytes:
    """Read a regular file under ``.evalpin/`` and never follow a symbolic link.

    A symbolic link raises ``ConfigError`` (exit 2). Any other file that is not a regular
    file (a folder, a FIFO, a device) raises ``OSError``, so the caller treats it as an
    unreadable file. ``O_NONBLOCK`` stops a FIFO from blocking the open call.
    """
    refuse_symlinks(path)
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise _link_error(path) from exc
        raise
    try:
        mode = os.fstat(fd).st_mode
        if stat.S_ISDIR(mode):
            raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(path))
        if not stat.S_ISREG(mode):
            raise OSError(errno.EINVAL, "Not a regular file", str(path))
        chunks: list[bytes] = []
        while chunk := os.read(fd, 1 << 20):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


# Linux follows at most 40 links in one path.
_MAX_LINKS: Final = 40


def with_links(root: Path, relative: str) -> list[str]:
    """Return each symbolic link on the way to the file, then the real file. Relative to ``root``.

    A change of one of them can change the content that evalpin reads at ``relative``. A part
    outside ``root`` is left out.
    """
    root = root.resolve()
    current = root
    parts = list(reversed(Path(relative).parts))
    found: list[Path] = []
    while parts and len(found) <= _MAX_LINKS:
        part = parts.pop()
        step = current.parent if part == ".." else current / part
        if step.is_symlink():
            found.append(step)
            parts.extend(reversed(step.readlink().parts))
        else:
            current = step
    return [
        path.relative_to(root).as_posix() for path in (*found, current) if path.is_relative_to(root)
    ]


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` so that ``path`` never holds a partial file.

    The function writes a temporary file in the same folder and then calls ``os.replace``.
    """
    refuse_symlinks(path)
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
