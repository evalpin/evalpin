"""Trial for the issue 73, not for merge: can evalpin open a report file on Windows without a link?

The idea: look for links, open with no O_TRUNC, look again, compare the open file with the file at the
path, and write only then. The script prints facts and always exits with 0.
"""

import contextlib
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

FLAGS = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)


def fact(name: str, value: object) -> None:
    print(f"{name}: {value}", flush=True)


def is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def junction(link: Path, target: Path) -> None:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


def links(folder: Path, parts: list[str]) -> list[str]:
    found, current = [], folder
    for part in parts:
        current = current / part
        if is_link(current):
            found.append(part)
    return found


def attempt(folder: Path, parts: list[str], data: bytes, between=lambda: None, after=lambda: None) -> str:
    path = folder.joinpath(*parts)
    if links(folder, parts):
        return "refused before the open"
    between()
    fd = os.open(path, FLAGS, 0o666)
    try:
        after()
        if links(folder, parts):
            return "refused after the open: link"
        try:
            same = os.path.samestat(os.fstat(fd), os.lstat(path))
        except OSError as exc:
            return f"refused after the open: {type(exc).__name__}"
        if not same:
            return "refused after the open: other file"
        os.ftruncate(fd, 0)
        os.write(fd, data)
        return "written"
    finally:
        os.close(fd)


def fresh(name: str) -> tuple[Path, Path]:
    root = Path(tempfile.mkdtemp(prefix=name)).resolve()
    (root / "project" / "out").mkdir(parents=True)
    (root / "outside").mkdir()
    (root / "outside" / "notes.txt").write_bytes(b"secret")
    return root / "project", root / "outside"


def main() -> None:
    fact("python", sys.version.split()[0])
    project, outside = fresh("plain")
    fact("1 a new file", attempt(project, ["out", "r.md"], b"a\nb\n"))
    fact("1 the bytes", (project / "out" / "r.md").read_bytes())
    fact("1 again, shorter", attempt(project, ["out", "r.md"], b"x\n"))
    fact("1 the bytes", (project / "out" / "r.md").read_bytes())
    fd = os.open(project / "out" / "r.md", FLAGS)
    a, b = os.fstat(fd), os.lstat(project / "out" / "r.md")
    fact("1 fstat and lstat have equal dev, ino", (a.st_dev == b.st_dev, a.st_ino == b.st_ino, a.st_ino != 0))
    os.close(fd)

    for kind in ("symlink to a file", "symlink to a folder", "junction"):
        project, outside = fresh("static")
        if kind == "symlink to a file":
            (project / "out" / "notes.txt").symlink_to(outside / "notes.txt")
        else:
            (project / "out").rmdir()
            if kind == "junction":
                junction(project / "out", outside)
            else:
                (project / "out").symlink_to(outside, target_is_directory=True)
        fact(f"2 {kind}", attempt(project, ["out", "notes.txt"], b"new"))
        fact("2 the file outside", (outside / "notes.txt").read_bytes())

    for back in (False, True):
        project, outside = fresh("race")

        def swap(project: Path = project, outside: Path = outside) -> None:
            (project / "out").rename(project / "real")
            junction(project / "out", outside)

        def undo(project: Path = project) -> None:
            (project / "out").rmdir()
            (project / "real").rename(project / "out")

        fact(f"3 a junction after the first look, removed again: {back}",
             attempt(project, ["out", "notes.txt"], b"new", swap, undo if back else lambda: None))
        fact("3 the file outside", (outside / "notes.txt").read_bytes())

    project, outside = fresh("lock")
    fd = os.open(project / "out" / "r.md", FLAGS, 0o666)
    for name, change in (
        ("rename the open file", lambda: (project / "out" / "r.md").rename(project / "x.md")),
        ("rename its folder", lambda: (project / "out").rename(project / "x")),
    ):
        try:
            change()
            fact(f"4 {name}", "possible")
        except OSError as exc:
            fact(f"4 {name}", f"refused, {exc.strerror}")
    os.close(fd)

    project, outside = fresh("loop")
    stop, counts, swaps = threading.Event(), {}, [0]

    def swapper() -> None:
        while not stop.is_set():
            with contextlib.suppress(OSError, subprocess.CalledProcessError):
                (project / "out").rename(project / "real")
            with contextlib.suppress(OSError):
                (project / "out").symlink_to(outside, target_is_directory=True)
                swaps[0] += 1
            with contextlib.suppress(OSError):
                if (project / "out").is_symlink():
                    (project / "out").rmdir()
            with contextlib.suppress(OSError):
                (project / "real").rename(project / "out")

    thread = threading.Thread(target=swapper)
    thread.start()
    end, bad = time.monotonic() + 30, 0
    while time.monotonic() < end:
        try:
            result = attempt(project, ["out", "notes.txt"], b"new")
        except OSError as exc:
            result = f"error {type(exc).__name__}"
        counts[result] = counts.get(result, 0) + 1
        bad += (outside / "notes.txt").read_bytes() != b"secret"
    stop.set()
    thread.join()
    fact("5 swaps in 30 s", swaps[0])
    fact("5 results", counts)
    fact("5 the file outside was changed", bad)

    project, outside = fresh("nul")
    os.chdir(project)
    for text in ("NUL", "nul", "out/NUL", str(project / "NUL"), r"\\.\NUL"):
        path = Path(text)
        try:
            fd = os.open(path, FLAGS, 0o666)
        except OSError as exc:
            fact(f"7 open {text}", f"{type(exc).__name__} {exc.strerror}")
            continue
        info = os.fstat(fd)
        fact(f"7 fstat {text}", (oct(info.st_mode), info.st_dev, info.st_ino))
        try:
            other = os.lstat(path)
            fact(f"7 lstat {text}", (oct(other.st_mode), other.st_dev, other.st_ino))
        except OSError as exc:
            fact(f"7 lstat {text}", f"{type(exc).__name__} {exc.strerror}")
        try:
            fact(f"7 write {text}", os.write(fd, b"new"))
        except OSError as exc:
            fact(f"7 write {text}", f"{type(exc).__name__} {exc.strerror}")
        os.close(fd)
    fact("7 the files after it", sorted(str(p.relative_to(project)) for p in project.rglob("*")))

    for name in ("CON", "NUL", "out/r.md:stream"):
        project, outside = fresh("name")
        try:
            fact(f"6 the name {name}", attempt(project, name.split("/"), b"new"))
        except OSError as exc:
            fact(f"6 the name {name}", f"{type(exc).__name__} {exc.strerror}")


if __name__ == "__main__":
    main()
