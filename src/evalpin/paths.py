"""Paths of the data folder, atomic file writes (#9), and the output file of a flag."""

import contextlib
import errno
import os
import secrets
import stat
from collections.abc import Callable, Collection, Iterable
from pathlib import Path
from typing import Final

from evalpin.errors import ConfigError, ConfigIssue, UsageError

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


def _is_link(path: Path) -> bool:
    """Return True for a symbolic link, and for a junction of Windows, which is a link to a folder."""
    return path.is_symlink() or path.is_junction()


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
        if stat.S_ISLNK(info.st_mode) or part.is_junction():
            raise _link_error(part)


def _open_and_compare(
    path: Path, flags: int, refuse_links: Callable[[], None], *, needs_number: bool
) -> int:
    """Open a file on Windows, which has no ``O_NOFOLLOW``. Refuse it if the path has a link.

    This is for links that are in the path before evalpin starts. A program that changes the path
    during this function can defeat it. The second look and the comparison find one change, but
    not each order of changes: ``lstat`` follows links in the folders of the path. A refused file
    keeps its text, because the open call does not remove it, but an empty new file can stay.
    """
    refuse_links()
    try:
        fd = os.open(path, flags, 0o666)
    except OSError:
        refuse_links()  # only for a better message
        raise
    try:
        refuse_links()
        _refuse_other_file(fd, path, needs_number=needs_number)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _refuse_other_file(fd: int, path: Path, *, needs_number: bool) -> None:
    """Raise ``ChangedPathError`` if the open file is not the file at the path.

    Some file systems give the number 0 for each file, so two different files look equal. With
    ``needs_number``, that is an error too.
    """
    opened, at_path = os.fstat(fd), None
    with contextlib.suppress(OSError):  # there is no file at the path now
        at_path = path.lstat()
    if at_path is not None and stat.S_ISCHR(opened.st_mode) and stat.S_ISCHR(at_path.st_mode):
        return  # a device such as NUL, which has the file number 0
    if not opened.st_ino:
        if not needs_number:
            return
        raise ChangedPathError(
            errno.ENOTSUP, "The file system gives no file number, so evalpin cannot compare"
        )
    if at_path is None or not os.path.samestat(opened, at_path):
        raise ChangedPathError(errno.EBUSY, "The path changed while evalpin opened the file")


def read_bytes_nofollow(path: Path, limit: int | None = None) -> bytes:
    """Read a regular file under ``.evalpin/`` and never follow a symbolic link.

    With ``limit``, the read stops after this number of bytes.

    A symbolic link raises ``ConfigError`` (exit 2). Any other file that is not a regular
    file (a folder, a FIFO, a device) raises ``OSError``, so the caller treats it as an
    unreadable file. ``O_NONBLOCK`` stops a FIFO from blocking the open call. The protection is
    weaker on Windows: see ``_open_and_compare``.
    """
    refuse_symlinks(path)
    flags = (
        os.O_RDONLY
        | _NO_FOLLOW
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_BINARY", 0)  # Windows
    )
    try:
        if _NO_FOLLOW:
            fd = os.open(path, flags)
        else:
            # A refused recording costs a new call in each run. So the number 0 is permitted here,
            # and only the two looks for links protect the read.
            fd = _open_and_compare(path, flags, lambda: refuse_symlinks(path), needs_number=False)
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
        with open(fd, "rb", closefd=False) as file:
            return file.read(-1 if limit is None else limit)
    finally:
        os.close(fd)


# Linux follows at most 40 links in one path.
_MAX_LINKS: Final = 40


def _short_form(target: str) -> str:
    r"""Return an absolute path of Windows with no ``\\?\`` before it."""
    if target.startswith("\\\\?\\UNC\\"):
        return "\\\\" + target[8:]
    if target.startswith("\\\\?\\") and target[5:6] == ":":
        return target[4:]
    return target


def _link_target(link: Path) -> Path:
    """Return the target of a link. Windows gives the long form of an absolute target."""
    target = link.readlink()
    return Path(_short_form(str(target))) if os.name == "nt" else target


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
        if _is_link(step):
            found.append(step)
            parts.extend(reversed(_link_target(step).parts))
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
        # Without O_BINARY, Windows writes "\r\n" for each line end.
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(temp, flags, 0o666)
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


def cannot_write(what: str, exc: OSError) -> UsageError:
    """Return the error for a file that cannot be written."""
    return UsageError(
        f"cannot write the {what}",
        why=exc.strerror or type(exc).__name__,
        fix="Check the permissions and the free space of the folder.",
    )


def refuse_link_to_config(config: Path, action: str) -> None:
    """Raise if a pull request can decide in which folder evalpin writes."""
    link = link_in_checkout(config.parent)
    if link is not None:
        raise UsageError(
            f"cannot {action} with the config {config.as_posix()}",
            why=f"{link.as_posix()} is a symbolic link, and a pull request can add such a link",
            fix="Use a path with no link.",
        )


class RefusedOutputError(OSError):
    """evalpin does not write to an output file, because it can be the wrong file."""

    fix = "Use an absolute path to a folder that is not in the project."


class OutputLinkError(RefusedOutputError):
    """The path of an output file has a symbolic link that a pull request can add."""

    fix = "Delete the link, or use a path with no link."


class ChangedPathError(RefusedOutputError):
    """The open file is perhaps not the file at the path. Windows only, for output and input."""


_FOLDER_FLAGS: Final = (
    # O_PATH (Linux) needs no permission to list the folder.
    getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
)
_OUTPUT_FLAGS: Final = (
    os.O_WRONLY
    | os.O_CREAT
    | os.O_APPEND
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_BINARY", 0)  # Windows
)
# Windows cannot open a file in a folder that is open.
_HAS_DIR_FD: Final = os.open in os.supports_dir_fd
_NO_FOLLOW: Final = getattr(os, "O_NOFOLLOW", 0)
_PROC: Final = Path("/proc")


def _folder_id(path: Path) -> tuple[int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino


def _is_pull_request_folder(folder: Path, known: Collection[tuple[int, int]]) -> bool:
    """Return True for a git checkout and for a folder in ``known``.

    The root folder of the system is never one, so /dev/stdout works in each current folder.
    """
    if folder == folder.parent:
        return False
    return os.path.lexists(folder / ".git") or _folder_id(folder) in known


def _enter_pull_request(path: Path, folders: Iterable[Path]) -> tuple[Path, list[str]] | None:
    """Follow an absolute path to the first folder that a pull request can change.

    Return this folder and the parts after it. Return ``None`` if the path does not go there.
    The links before this folder belong to the user, so they are followed.

    Such a folder is a git checkout or one of ``folders``. A checkout counts for itself: a pull
    request can delete the project folder, or make it a link to a different place.
    """
    known: set[tuple[int, int]] = set()
    for folder in folders:
        with contextlib.suppress(OSError):  # the folder does not exist
            known.add(_folder_id(folder))
    current = Path(path.anchor)
    parts = list(reversed(path.parts[1:]))
    links = 0
    try:
        while parts:
            if _is_pull_request_folder(current, known):
                return current, parts[::-1]
            part = parts.pop()
            step = current.parent if part == ".." else current / part
            if not _is_link(step):
                current = step
                continue
            links += 1
            # A link such as /proc/self/fd/1 is an open file, and its text is not always a path.
            if links > _MAX_LINKS or (not parts and current.is_relative_to(_PROC)):
                return None
            target = _link_target(step)
            if target.is_absolute():
                current = Path(target.anchor)
            parts.extend(reversed(target.parts[1:] if target.is_absolute() else target.parts))
    except OSError:  # the open call gives the error
        return None
    return None


def link_in_checkout(folder: Path) -> Path | None:
    """Return the first symbolic link of the path that is in a git checkout, or ``None``.

    A pull request can add such a link, so that the folder is outside the checkout. A link
    before the checkout belongs to the user. Also a path that leaves the checkout with ``..``
    can have links until it enters a checkout again. A loop of links can do this with no end,
    so there is a limit.
    """
    path = folder.absolute()
    try:
        for _ in range(_MAX_LINKS + 1):
            entered = _enter_pull_request(path, ())
            if entered is None:
                return None
            checkout, parts = entered
            current = checkout
            for index, part in enumerate(parts):
                current = current.parent if part == ".." else current / part
                if not current.is_relative_to(checkout):
                    path = current.joinpath(*parts[index + 1 :])
                    break
                if _is_link(current):
                    return current
            else:
                return None
    except OSError:  # the read of the config gives the error
        return None
    raise UsageError(
        f"cannot follow the path {folder.as_posix()}",
        why=f"It leaves a git checkout more than {_MAX_LINKS} times, for example because of a "
        "loop of symbolic links",
        fix="Use a path with no link.",
    )


def leaves_checkout(path: Path) -> bool:
    """Return True if a link in a git checkout leads the path to a place outside this checkout.

    A pull request can add such a link, to the file or to a folder above it. A link that is not in
    a checkout belongs to the user. The nearest checkout counts: a home folder can be one too.
    """
    path = path.absolute()
    current = Path(path.anchor)
    try:
        for part in path.parts[1:]:
            step = current.parent if part == ".." else current / part
            if _is_link(step):
                target = step.resolve()
                if any(
                    _is_pull_request_folder(folder, ()) and not target.is_relative_to(folder)
                    for folder in (current, *current.parents)
                ):
                    return True
                step = target
            current = step
    except (OSError, RuntimeError):  # for example a loop: the read of the file gives the error
        return False
    return False


def _output_link_error(link: Path) -> OutputLinkError:
    return OutputLinkError(
        errno.ELOOP, f"{link.as_posix()} is a symbolic link, and a pull request can add such a link"
    )


def _open_part(folder_fd: int, name: str, flags: int, shown: Path) -> int:
    """Open one part of a path in an open folder. Never follow a symbolic link."""
    try:
        return os.open(name, flags | _NO_FOLLOW, 0o666, dir_fd=folder_fd)
    except OSError:
        # The open call refused the part. This only finds the cause for the message.
        is_link = False
        with contextlib.suppress(OSError):
            info = os.stat(name, dir_fd=folder_fd, follow_symlinks=False)
            is_link = stat.S_ISLNK(info.st_mode)
        if not is_link:
            raise
        raise _output_link_error(shown) from None


def _refuse_output_link(folder: Path, parts: Iterable[str]) -> None:
    for part in parts:
        folder /= part
        if _is_link(folder):
            raise _output_link_error(folder)


def open_output(path: Path, project: Path) -> int:
    """Open the output file of a flag or a variable to append, and return the descriptor.

    A pull request can add a symbolic link, so that evalpin writes to a file outside the
    project. A relative path must have no link. An absolute path can have links until it goes
    into the project, the current folder, or a git checkout. After that it must have no link.
    A link raises ``OutputLinkError``.

    Each folder is open before the next part is opened in it, and no open call follows a link.
    So a change of the path at the same time has no effect. Windows cannot do this, and the
    protection is weaker there: see ``_open_and_compare``.
    """
    folder, parts = Path(), list(path.parts) or ["."]
    if path.is_absolute():
        entered = _enter_pull_request(path, (project, Path()))
        if entered is None:
            return os.open(path, _OUTPUT_FLAGS, 0o666)
        folder, parts = entered
    if not _HAS_DIR_FD:
        return _open_and_compare(
            folder.joinpath(*parts),
            _OUTPUT_FLAGS,
            lambda: _refuse_output_link(folder, parts),
            needs_number=True,
        )
    fd = os.open(folder, _FOLDER_FLAGS)
    try:
        for part in parts[:-1]:
            folder /= part
            inner = _open_part(fd, part, _FOLDER_FLAGS, folder)
            os.close(fd)
            fd = inner
        return _open_part(fd, parts[-1], _OUTPUT_FLAGS, folder / parts[-1])
    finally:
        os.close(fd)


def write_output(fd: int, data: bytes) -> None:
    """Write all bytes to a descriptor of ``open_output``."""
    _write_all(fd, data)


SCORE_FILE: Final = "scores.json"


def score_file_path(root: Path) -> Path:
    """Return the path of the score file. ``root`` is the config directory."""
    return root / DATA_DIR / SCORE_FILE
