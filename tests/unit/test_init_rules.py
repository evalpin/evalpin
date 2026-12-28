"""Tests for the rules of ``init``: the order, what stops it, and what it deletes after an error.

``tests/integration/test_init.py`` tests the command with the real example.
"""

from __future__ import annotations

import errno
import io
from pathlib import Path

import pytest

from evalpin import run_init
from evalpin.errors import UsageError

FILES = [("evalpin.yaml", b"config"), ("a/b/c.txt", b"deep"), (".evalpin/scores.json", b"{}")]


@pytest.fixture
def here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return an empty current folder. The example has the three files of ``FILES``."""
    folder = tmp_path / "here"
    folder.mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.setattr(run_init, "example_files", lambda: FILES)
    return folder


def tree(folder: Path) -> dict[str, bytes | None]:
    """Return each path below the folder. A folder has the value ``None``."""
    return {
        path.relative_to(folder).as_posix(): None if path.is_dir() else path.read_bytes()
        for path in folder.rglob("*")
    }


def set_example(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    class Installed:
        def locate_file(self, name: str) -> Path:
            assert name == "evalpin/_example"
            return folder

    monkeypatch.setattr("importlib.metadata.distribution", lambda _name: Installed())


def test_the_files_of_the_user_come_before_the_files_of_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("z.txt", ".evalpin/a.json", "cases/q.jsonl"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(name.encode())
    set_example(monkeypatch, tmp_path)
    assert run_init.example_files() == [
        ("cases/q.jsonl", b"cases/q.jsonl"),
        ("z.txt", b"z.txt"),
        (".evalpin/a.json", b".evalpin/a.json"),
    ]


def test_an_example_with_no_file_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "only a folder").mkdir()
    set_example(monkeypatch, tmp_path)
    with pytest.raises(UsageError) as caught:
        run_init.example_files()
    assert caught.value.fix == "Install evalpin again."


def test_it_writes_all_files_and_quotes_the_path_in_the_next_command(here: Path) -> None:
    lines: list[str] = []
    run_init.run_init(Path("my demo"), lines.append)
    assert lines == [
        "evalpin init  my demo",
        "",
        "NEW    my demo/evalpin.yaml",
        "NEW    my demo/a/b/c.txt",
        "NEW    my demo/.evalpin/scores.json",
        "",
        "next: Run `evalpin check --config 'my demo/evalpin.yaml'`.",
        "",
        "result: exit 0 OK (3 files written)",
    ]
    assert tree(here / "my demo") == {
        "evalpin.yaml": b"config",
        "a": None,
        "a/b": None,
        "a/b/c.txt": b"deep",
        ".evalpin": None,
        ".evalpin/scores.json": b"{}",
    }


def test_in_the_current_folder_the_next_command_needs_no_flag(here: Path) -> None:
    lines: list[str] = []
    run_init.run_init(Path(), lines.append)
    assert "next: Run `evalpin check`." in lines
    assert (here / "evalpin.yaml").read_bytes() == b"config"


def test_it_names_each_thing_in_the_way_one_time_and_writes_nothing(here: Path) -> None:
    (here / "a").write_bytes(b"a file in the place of a folder")
    (here / "evalpin.yaml").mkdir()  # a folder in the place of a file
    before = tree(here)
    lines: list[str] = []
    with pytest.raises(UsageError) as caught:
        run_init.run_init(Path(), lines.append)
    assert caught.value.why == (
        "evalpin.yaml, a: already there, and init does not replace a file or follow a link"
    )
    assert lines == []
    assert tree(here) == before


@pytest.mark.parametrize("target_exists", [True, False])
def test_a_link_is_in_the_way_also_if_its_target_is_missing(
    here: Path, tmp_path: Path, target_exists: bool
) -> None:
    target = tmp_path / "target"
    if target_exists:
        (target / "b").mkdir(parents=True)
        (target / "b" / "c.txt").write_bytes(b"not a second name in the list")
    (here / "a").symlink_to(target, target_is_directory=True)
    assert run_init._taken(here, ["evalpin.yaml", "a/b/c.txt", "a/d.txt"]) == ["a"]


def test_a_folder_that_exists_is_not_in_the_way(here: Path) -> None:
    (here / "a" / "b").mkdir(parents=True)
    assert run_init._taken(here, ["evalpin.yaml", "a/b/c.txt"]) == []


def test_after_an_error_it_deletes_only_what_it_made(here: Path) -> None:
    (here / "a").mkdir()
    (here / "a" / "mine.txt").write_bytes(b"mine")
    before = tree(here)
    # The last file has the path of a file of the user, so its write fails.
    files = [("new/deep/x.txt", b"x"), ("a/b/c.txt", b"c"), ("a/mine.txt", b"not mine")]
    with pytest.raises(FileExistsError):
        run_init._create(here, files)
    assert tree(here) == before


def test_a_full_disk_leaves_no_part_of_a_file(here: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class FullDisk(io.FileIO):
        def write(self, data: object, /) -> int:
            assert data == b"deep"
            super().write(b"de")
            raise OSError(errno.ENOSPC, "No space left on device")

    real = Path.open

    def open_file(path: Path, mode: str) -> object:
        return FullDisk(path, mode) if path.name == "c.txt" else real(path, mode)

    monkeypatch.setattr(Path, "open", open_file)
    lines: list[str] = []
    with pytest.raises(UsageError) as caught:
        run_init.run_init(Path("demo"), lines.append)
    assert caught.value.why == "demo: No space left on device"
    assert lines == []
    assert tree(here) == {}


def test_the_cleanup_goes_on_if_one_folder_is_not_empty(
    here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.open

    def stop(path: Path, mode: str) -> object:
        if path.name == "last.txt":
            (here / "new" / "other.txt").write_bytes(b"of a different program")
            raise KeyboardInterrupt
        return real(path, mode)

    monkeypatch.setattr(Path, "open", stop)
    with pytest.raises(KeyboardInterrupt):
        run_init._create(here, [("first.txt", b"1"), ("new/x.txt", b"x"), ("last.txt", b"2")])
    monkeypatch.undo()
    assert tree(here) == {"new": None, "new/other.txt": b"of a different program"}


def test_an_error_of_the_disk_is_one_clear_error(
    here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(_folder: Path, _files: object) -> None:
        raise OSError(28, "No space left on device", "demo/evalpin.yaml")

    monkeypatch.setattr(run_init, "_create", full)
    with pytest.raises(UsageError) as caught:
        run_init.run_init(Path("demo"), print)
    error = caught.value
    assert error.lines() == [
        "error: cannot write the example to demo. demo/evalpin.yaml: No space left on device. "
        "Use a different folder."
    ]
    assert tree(here) == {}


def test_a_link_in_a_checkout_stops_it_before_it_looks_at_the_example(
    here: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "real").mkdir()
    (here / ".git").mkdir()
    (here / "demo").symlink_to(tmp_path / "real", target_is_directory=True)
    monkeypatch.setattr(run_init, "example_files", lambda: pytest.fail("not necessary"))
    with pytest.raises(UsageError) as caught:
        run_init.run_init(Path("demo"), print)
    assert caught.value.fix == "Use a path with no link."
    assert tree(tmp_path / "real") == {}
