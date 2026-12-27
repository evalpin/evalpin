"""Tests for evalpin.paths (#9). Expected values come from the interface spec, not from the code."""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

import pytest

from evalpin import paths
from evalpin.paths import (
    DATA_DIR,
    RECORDINGS_DIR,
    atomic_write_bytes,
    read_bytes_nofollow,
    recording_path,
    recordings_root,
    with_links,
)


class NetworkBlockedError(Exception):
    """Raised when a test tries to use the network."""


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise NetworkBlockedError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def names(directory: Path) -> list[str]:
    return sorted(entry.name for entry in directory.iterdir())


def test_constants() -> None:
    assert DATA_DIR == ".evalpin"
    assert RECORDINGS_DIR == "recordings"


def test_recordings_root(tmp_path: Path) -> None:
    assert recordings_root(tmp_path) == tmp_path / ".evalpin" / "recordings"


def test_recording_path(tmp_path: Path) -> None:
    expected = tmp_path / ".evalpin" / "recordings" / "support-qa" / "q-001.json"
    assert recording_path(tmp_path, "support-qa", "q-001") == expected


def test_atomic_write_creates_parent_dirs_and_writes_exact_bytes(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "c" / "file.json"
    data = b'{"x": 1}\r\n\x00\xff caf\xc3\xa9\n'
    atomic_write_bytes(target, data)
    assert target.read_bytes() == data


def test_atomic_write_empty_data(tmp_path: Path) -> None:
    target = tmp_path / "empty.bin"
    atomic_write_bytes(target, b"")
    assert target.read_bytes() == b""


def test_atomic_write_replaces_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "file.json"
    target.write_bytes(b"old content that is longer than the new content")
    atomic_write_bytes(target, b"new")
    assert target.read_bytes() == b"new"


def test_atomic_write_leaves_no_temp_file_after_success(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "file.json"
    atomic_write_bytes(target, b"one")
    atomic_write_bytes(target, b"two")
    assert names(tmp_path / "sub") == ["file.json"]


def test_atomic_write_handles_short_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_write = os.write

    def short_write(fd: int, data: bytes) -> int:
        return real_write(fd, data[:3])

    monkeypatch.setattr(os, "write", short_write)
    target = tmp_path / "file.json"
    payload = b"0123456789abcdef" * 10
    atomic_write_bytes(target, payload)
    assert target.read_bytes() == payload
    assert names(tmp_path) == ["file.json"]


def test_files_are_opened_as_binary_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without O_BINARY, Windows changes each line end and stops to read at the byte 0x1a."""
    binary = 1 << 30
    real_binary = getattr(os, "O_BINARY", 0)
    real = os.open
    seen: list[bool] = []

    def opened(path: Path, flags: int, mode: int = 0o777) -> int:
        seen.append(bool(flags & binary))
        return real(path, flags & ~binary | real_binary, mode)

    monkeypatch.setattr(os, "O_BINARY", binary, raising=False)
    monkeypatch.setattr(os, "open", opened)
    target = tmp_path / "file.json"
    atomic_write_bytes(target, b"a\nb\x1ac\r\n")
    assert read_bytes_nofollow(target) == b"a\nb\x1ac\r\n"
    assert seen == [True, True]


@pytest.mark.parametrize("failing", ["write", "fsync"])
def test_atomic_write_failure_keeps_old_file_and_leaves_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    target = tmp_path / "file.json"
    target.write_bytes(b"old")

    def boom(*_args: object, **_kwargs: object) -> int:
        message = "disk failure"
        raise OSError(message)

    monkeypatch.setattr(os, failing, boom)
    with pytest.raises(OSError, match="disk failure"):
        atomic_write_bytes(target, b"new content")
    assert target.read_bytes() == b"old"
    assert names(tmp_path) == ["file.json"]


def test_atomic_write_failure_for_new_file_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: object, **_kwargs: object) -> int:
        message = "disk failure"
        raise OSError(message)

    monkeypatch.setattr(os, "fsync", boom)
    target = tmp_path / "file.json"
    with pytest.raises(OSError, match="disk failure"):
        atomic_write_bytes(target, b"new")
    assert names(tmp_path) == []


def test_atomic_write_failure_of_replace_removes_temp_and_reraises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: object, **_kwargs: object) -> None:
        message = "replace failure"
        raise OSError(message)

    monkeypatch.setattr(os, "replace", boom)
    target = tmp_path / "file.json"
    target.write_bytes(b"old")
    with pytest.raises(OSError, match="replace failure"):
        atomic_write_bytes(target, b"new")
    assert target.read_bytes() == b"old"
    assert names(tmp_path) == ["file.json"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such file modes")
def test_atomic_write_mode_follows_umask(tmp_path: Path) -> None:
    old_umask = os.umask(0o022)
    try:
        target = tmp_path / "file.json"
        atomic_write_bytes(target, b"x")
    finally:
        os.umask(old_umask)
    assert target.stat().st_mode & 0o777 == 0o644


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such file modes")
def test_atomic_write_mode_follows_a_stricter_umask(tmp_path: Path) -> None:
    old_umask = os.umask(0o077)
    try:
        target = tmp_path / "file.json"
        atomic_write_bytes(target, b"x")
    finally:
        os.umask(old_umask)
    assert target.stat().st_mode & 0o777 == 0o600


def test_atomic_write_ends_with_os_replace_from_same_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    replace_calls: list[tuple[Path, Path]] = []
    real_replace = os.replace
    real_fsync = os.fsync

    def recording_replace(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        events.append("replace")
        replace_calls.append((Path(source), Path(target)))
        real_replace(source, target)

    def recording_fsync(fd: int) -> None:
        events.append("fsync")
        real_fsync(fd)

    monkeypatch.setattr(os, "replace", recording_replace)
    monkeypatch.setattr(os, "fsync", recording_fsync)
    target = tmp_path / "dir" / "file.json"
    atomic_write_bytes(target, b"data")
    assert len(replace_calls) == 1
    source, replaced = replace_calls[0]
    assert replaced == target
    assert source.parent == target.parent
    assert source != target
    assert source.name.startswith(".file.json.")
    assert source.name.endswith(".tmp")
    assert events[-1] == "replace"
    assert "fsync" in events[:-1]
    assert target.read_bytes() == b"data"


def test_atomic_write_interrupt_in_write_closes_fd_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[int] = []
    real_close = os.close

    def tracking_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    def interrupt(*_args: object, **_kwargs: object) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "write", interrupt)
    monkeypatch.setattr(os, "close", tracking_close)
    with pytest.raises(KeyboardInterrupt):
        atomic_write_bytes(tmp_path / "file.json", b"x")
    assert len(closed) == 1
    assert names(tmp_path) == []


def test_atomic_write_failure_of_close_does_not_close_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[int] = []
    real_close = os.close

    def failing_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)
        message = "close failure"
        raise OSError(message)

    monkeypatch.setattr(os, "close", failing_close)
    with pytest.raises(OSError, match="close failure"):
        atomic_write_bytes(tmp_path / "file.json", b"x")
    assert len(closed) == 1
    assert names(tmp_path) == []


@pytest.mark.parametrize(
    ("target", "short"),
    [
        ("\\\\?\\C:\\repo\\a.jsonl", "C:\\repo\\a.jsonl"),
        ("\\\\?\\UNC\\server\\share\\a", "\\\\server\\share\\a"),
        ("\\\\?\\Volume{1}\\a", "\\\\?\\Volume{1}\\a"),
        ("C:\\repo", "C:\\repo"),
        ("..\\a", "..\\a"),
    ],
)
def test_short_form_of_a_windows_target(target: str, short: str) -> None:
    """With the long form, ``with_links`` does not see that the target is in the project."""
    assert paths._short_form(target) == short


def test_with_links_gives_each_link_and_the_real_file(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "data").mkdir(parents=True)
    (root / "data" / "real.jsonl").touch()
    (root / "data" / "second").symlink_to("real.jsonl")
    (root / "first").symlink_to(Path("data/second"))  # Windows does not follow "/"
    (root / "folder").symlink_to(root / "data")  # an absolute target
    (tmp_path / "alias").symlink_to("root")  # a link above root does not count
    for base in (root, tmp_path / "alias"):
        assert with_links(base, "data/real.jsonl") == ["data/real.jsonl"]
        assert with_links(base, "./data/../data/real.jsonl") == ["data/real.jsonl"]
        assert with_links(base, "first") == ["first", "data/second", "data/real.jsonl"]
        # ``..`` after a link starts at the target of the link
        assert with_links(base, "folder/../first") == [
            "folder",
            "first",
            "data/second",
            "data/real.jsonl",
        ]


def test_with_links_leaves_out_a_part_outside_the_root_and_ends_in_a_loop(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "outside").symlink_to("root/real")
    (root / "link").symlink_to("../outside")
    assert with_links(root, "link") == ["link", "real"]
    (root / "loop").symlink_to("loop")
    assert set(with_links(root, "loop")) == {"loop", "."}
