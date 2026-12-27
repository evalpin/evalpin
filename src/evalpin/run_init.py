"""``init``: write the example project to a folder. It replaces no file and makes no call."""

import contextlib
import os
import shlex
from collections.abc import Callable, Sequence
from importlib import metadata
from pathlib import Path

from evalpin.check_text import count
from evalpin.config import one_line
from evalpin.errors import UsageError
from evalpin.paths import link_in_checkout


def example_files() -> list[tuple[str, bytes]]:
    """Return the path and the content of each file of the example. The build puts them there."""
    root = Path(str(metadata.distribution("evalpin").locate_file("evalpin/_example")))
    names = [path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()]
    if not names:
        raise UsageError(
            "the example is not in this installation of evalpin", fix="Install evalpin again."
        )
    # The files of the user come first, and then the ones of `record`.
    names.sort(key=lambda name: (name.startswith("."), name))
    return [(name, (root / name).read_bytes()) for name in names]


def run_init(folder: Path, emit: Callable[[str], None]) -> None:
    """Write the example to ``folder``: all files or none."""
    link = link_in_checkout(folder)
    if link is not None:  # `record` refuses a config in such a folder
        raise UsageError(
            f"cannot write the example to {folder.as_posix()}",
            why=f"{link.as_posix()} is a symbolic link, and a pull request can add such a link",
            fix="Use a path with no link.",
        )
    files = example_files()
    try:
        taken = _taken(folder, [name for name, _ in files])
        if not taken:
            _create(folder, files)
    except OSError as exc:
        raise UsageError(
            f"cannot write the example to {folder.as_posix()}",
            why=f"{Path(exc.filename or folder).as_posix()}: {exc.strerror}",
            fix="Use a different folder.",
        ) from exc
    if taken:
        raise UsageError(
            f"cannot write the example to {folder.as_posix()}",
            why=f"{', '.join(taken)}: already there, and init does not replace a file or follow a link",
            fix="Name a new folder, as in `evalpin init NEW_FOLDER`, or move these files first.",
        )
    emit(one_line(f"evalpin init  {folder.as_posix()}"))
    emit("")
    for name, _ in files:
        emit(one_line(f"NEW    {(folder / name).as_posix()}"))
    emit("")
    config = folder / "evalpin.yaml"
    flag = "" if folder == Path() else f" --config {shlex.quote(config.as_posix())}"
    emit(one_line(f"next: Run `evalpin check{flag}`."))
    emit("")
    emit(f"result: exit 0 OK ({count(len(files), 'file')} written)")


def _taken(folder: Path, names: Sequence[str]) -> list[str]:
    """Return what stops a write: a file that exists, or a link or a file in the place of a folder."""
    found: dict[str, None] = {}
    for name in names:
        parts = name.split("/")
        for end in range(1, len(parts) + 1):
            shown = "/".join(parts[:end])
            path = folder / shown
            is_folder = path.is_dir() and not path.is_symlink()
            if os.path.lexists(path) and (end == len(parts) or not is_folder):
                found[shown] = None
                break
    return list(found)


def _create(folder: Path, files: Sequence[tuple[str, bytes]]) -> None:
    """Create the files. After an error or Ctrl-C, delete what this call made, and nothing else."""
    made: list[Path] = []
    try:
        for name, data in files:
            path = folder / name
            for parent in reversed([p for p in path.parents if not p.exists()]):
                parent.mkdir()
                made.append(parent)
            with path.open("xb") as file:  # "x" never replaces a file
                made.append(path)
                file.write(data)
    except BaseException:
        for path in reversed(made):
            with contextlib.suppress(OSError):
                if path.is_dir():
                    path.rmdir()
                else:
                    path.unlink()
        raise
