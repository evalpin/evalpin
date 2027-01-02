"""Tests for ``record --prune``: it deletes each orphan recording, and no other file (#69)."""

from __future__ import annotations

import os
import shutil
import sys
from typing import TYPE_CHECKING

import pytest

import evalpin.providers
from evalpin import cli
from evalpin.providers import ServerError
from evalpin.providers.fake import FakeProvider

if TYPE_CHECKING:
    from pathlib import Path

    from evalpin.messages import ProviderRequest, ProviderResponse

SUITE = """\
  - name: NAME
    provider: demo
    model: m-1
    prompt: prompt.yaml
    cases: NAME.jsonl
    graders:
      - {id: g, type: exact}
"""
DATA = ".evalpin/recordings"


def write_project(root: Path, suites: dict[str, str]) -> None:
    """Write a project. ``suites`` has the case ids of each suite, one letter each."""
    text = "version: 1\nproviders:\n  demo: {type: fake}\nsuites:\n"
    text += "".join(SUITE.replace("NAME", name) for name in suites)
    (root / "evalpin.yaml").write_text(text, encoding="utf-8")
    (root / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: '{{ n }}'}\n", encoding="utf-8"
    )
    for name, ids in suites.items():
        lines = [f'{{"id": "{i}", "vars": {{"n": "{i}"}}, "expected": "x"}}\n' for i in ids]
        (root / f"{name}.jsonl").write_text("".join(lines), encoding="utf-8")


def files(root: Path) -> set[str]:
    folder = root / DATA
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if not p.is_dir()}


@pytest.fixture
def project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Path:
    """Return a project with the orphans ``one/c``, ``two/b``, ``old/a``, and ``old/b``."""
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    write_project(root, {"one": "abc", "two": "ab", "old": "ab"})
    assert cli.main(["record"]) == 0
    write_project(root, {"one": "ab", "two": "a"})
    assert cli.main(["record"]) == 0  # the scores
    capsys.readouterr()
    return root


KEPT = {"one/a.json", "one/b.json", "two/a.json"}
ORPHANS = {"one/c.json", "two/b.json", "old/a.json", "old/b.json"}


def listed(out: str, tag: str) -> list[str]:
    """Return the names in the block with this tag."""
    block = out.partition(f"\n  {tag:7}  ")[2].partition("\n\n")[0]
    return [line.strip() for line in block.splitlines()]


def test_it_deletes_exactly_the_orphans_and_prints_their_paths(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["record", "--prune"]) == 0
    assert files(project) == KEPT
    assert (project / DATA / "old").is_dir()  # a folder stays
    out = capsys.readouterr().out
    assert listed(out, "deleted") == [
        f"{DATA}/one/c.json",
        f"{DATA}/two/b.json",
        f"{DATA}/old/a.json",
        f"{DATA}/old/b.json",
    ]
    assert "  next     Run `evalpin check`, then commit" in out
    assert cli.main(["check"]) == 0
    assert "orphan" not in capsys.readouterr().out
    assert cli.main(["record", "--prune"]) == 0  # with an empty folder
    assert "  deleted  " not in capsys.readouterr().out
    assert files(project) == KEPT


def test_a_run_with_no_prune_deletes_nothing(project: Path) -> None:
    assert cli.main(["record"]) == 0
    assert files(project) == KEPT | ORPHANS


def test_a_dry_run_prints_the_paths_and_deletes_nothing(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["record", "--prune", "--dry-run"]) == 0
    assert files(project) == KEPT | ORPHANS
    out = capsys.readouterr().out
    assert set(listed(out, "orphan")) == {f"{DATA}/{name}" for name in ORPHANS}
    assert "deleted" not in out


def test_with_a_suite_only_its_folder_counts(project: Path) -> None:
    assert cli.main(["record", "--prune", "--suite", "two"]) == 0
    assert files(project) == (KEPT | ORPHANS) - {"two/b.json"}


def test_a_run_that_stops_deletes_nothing(project: Path) -> None:
    """The case ``c`` has a new name ``d``. Its old recording goes only after the new one is there."""
    write_project(project, {"one": "abde", "two": "a"})
    assert cli.main(["record", "--prune", "--max-calls", "1"]) == 4
    assert files(project) == KEPT | ORPHANS | {"one/d.json"}
    assert cli.main(["record", "--prune"]) == 0
    assert files(project) == KEPT | {"one/d.json", "one/e.json"}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not permit these file names")
def test_a_file_that_is_not_a_recording_stays_with_a_warning(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = project / DATA / "one"
    good = (folder / "c.json").read_bytes()
    stay = {
        "notes.json": b'{"my": "notes"}',
        "empty.json": b"",
        "half.json": good[: len(good) // 2],
        "future.json": good.replace(b'"format_version": 1', b'"format_version": 2'),
        # evalpin writes no capital letter. No file has this name in small letters: macOS would
        # take the two names for the same file.
        "X.json": good,
        "a b.json": good,
        "a\nresult: exit 0 OK.json": good,
        "readme.md": b"text",
        ".c.json": good,
        ".a.json.0123456789abcdef.tmp": b"half",
    }
    for name, data in stay.items():
        (folder / name).write_bytes(data)
    capital = project / DATA / "Big"
    capital.mkdir()
    (capital / "a.json").write_bytes(good)
    (project / ".evalpin/.scores.json.0123456789abcdef.tmp").write_bytes(b"half")
    assert cli.main(["record", "--prune"]) == 0
    assert files(project) == KEPT | {f"one/{name}" for name in stay} | {"Big/a.json"}
    assert (project / ".evalpin/.scores.json.0123456789abcdef.tmp").exists()
    lines = capsys.readouterr().out.splitlines()
    first, second = (line for line in lines if line.startswith("  warning  "))
    assert first.startswith(
        "  warning  not deleted, because they are not the recording of a case (8): "
    )
    for name in ("notes", "empty", "half", "future", "X", "a b"):
        assert f"{DATA}/one/{name}.json" in first
    assert f"{DATA}/Big/a.json" in first
    assert second == (
        "  warning  temporary files. If no other run is active, delete them (2): "
        f"{DATA}/one/.a.json.0123456789abcdef.tmp, .evalpin/.scores.json.0123456789abcdef.tmp"
    )
    assert sum(line.startswith("result: ") for line in lines) == 1


@pytest.mark.parametrize(
    ("old", "new"), [("one/a.json", "one/A.json"), ("one", "One")], ids=["file", "folder"]
)
def test_a_recording_with_a_capital_letter_in_its_name_is_not_deleted(
    project: Path, old: str, new: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """macOS ignores this letter. So there the file is the recording of the case, and in use."""
    data = project / DATA
    before = (data / "one/a.json").read_bytes()
    (data / old).rename(data / new)
    renamed = data / ("one/A.json" if old == "one/a.json" else "One/a.json")
    assert cli.main(["record", "--prune"]) == 0
    assert renamed.read_bytes() == before
    name = renamed.relative_to(project).as_posix()
    out = capsys.readouterr().out
    assert name in out.split("they are not the recording of a case", 1)[1].splitlines()[0]
    assert cli.main(["check"]) in (0, 1)  # each recording is there. The replies are wrong


@pytest.mark.parametrize("folder", ["one", "old"])
def test_a_link_to_a_file_stays_and_so_does_its_target(
    project: Path, tmp_path: Path, folder: str
) -> None:
    target = tmp_path / "outside.json"
    shutil.copy(project / DATA / "one/c.json", target)
    link = project / DATA / folder / "link.json"
    link.symlink_to(target)
    assert cli.main(["record", "--prune"]) == 0
    assert link.is_symlink()
    assert target.exists()
    assert files(project) == KEPT | {f"{folder}/link.json"}


@pytest.mark.parametrize("link", [".evalpin", DATA, f"{DATA}/one"])
def test_a_link_in_place_of_a_folder_stops_the_run(
    project: Path, tmp_path: Path, link: str, capsys: pytest.CaptureFixture[str]
) -> None:
    outside = tmp_path / "outside"
    (project / link).rename(outside)
    (project / link).symlink_to(outside)
    before = {path: path.read_bytes() for path in outside.rglob("*.json")}
    assert cli.main(["record", "--prune"]) == 2
    assert "is a symbolic link" in capsys.readouterr().err
    assert {path: path.read_bytes() for path in outside.rglob("*.json")} == before


def test_a_link_in_place_of_a_removed_suite_is_not_followed(project: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    (project / DATA / "old").rename(outside)
    (project / DATA / "old").symlink_to(outside)
    assert cli.main(["record", "--prune"]) == 0
    assert sorted(path.name for path in outside.iterdir()) == ["a.json", "b.json"]


class Meddler(FakeProvider):
    """A provider that changes the project during the call."""

    def __init__(self, project: Path, change: str) -> None:
        super().__init__(rules=[], default_reply="x")
        self.folder = project / DATA / "one"
        self.change = change

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        path = self.folder / "c.json"
        if self.change == "content":
            path.write_bytes(path.read_bytes() + b"\n")
        elif self.change == "time":  # the same bytes, written again
            os.utime(path, ns=(1, 1))
        elif self.change == "cases":  # the user puts the case back
            write_project(self.folder.parents[2], {"one": "abcd", "two": "a"})
        elif self.change == "error":
            (self.folder.parents[2] / "one.jsonl").write_text("{", encoding="utf-8")
        elif self.change == "link":
            path.rename(self.folder / "moved.txt")
            path.symlink_to("moved.txt")
        elif self.change == "gone":
            path.unlink()
        elif self.change == "folder":
            path.unlink()
            path.mkdir()
        return super().complete(request)


@pytest.mark.parametrize("change", ["content", "time", "cases", "link", "folder", "gone"])
def test_a_file_that_changes_during_the_run_stays(
    project: Path,
    change: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_project(project, {"one": "abd", "two": "a"})
    meddler = Meddler(project, change)
    monkeypatch.setattr(evalpin.providers, "build_provider", lambda *_a, **_k: meddler)
    assert cli.main(["record", "--prune"]) == 0
    out = capsys.readouterr().out
    assert f"{DATA}/one/c.json" not in listed(out, "deleted")
    why = "because the files or the cases changed during the run"
    text = f"  warning  not deleted, {why} (1): {DATA}/one/c.json"
    assert (text in out) == (change != "gone")
    assert os.path.lexists(project / DATA / "one/c.json") == (change != "gone")
    assert not (project / DATA / "old/a.json").exists()


@pytest.mark.parametrize("args", [[], ["--suite", "one"]])
def test_an_error_in_the_cases_after_the_calls_deletes_nothing(
    project: Path,
    args: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_project(project, {"one": "abd", "two": "a"})
    meddler = Meddler(project, "error")
    monkeypatch.setattr(evalpin.providers, "build_provider", lambda *_a, **_k: meddler)
    assert cli.main(["record", "--prune", *args]) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("error: one.jsonl")
    assert "  deleted  " not in captured.out
    assert "  next " not in captured.out
    assert files(project) == KEPT | ORPHANS | {"one/d.json"}


@pytest.mark.parametrize(
    ("error", "code"), [(ServerError("HTTP 500"), 5), (KeyboardInterrupt, 130)]
)
def test_a_failed_call_deletes_nothing(
    project: Path,
    error: BaseException,
    code: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_project(project, {"one": "abd", "two": "a"})

    class Failing(FakeProvider):
        def complete(self, _request: ProviderRequest) -> ProviderResponse:
            raise error

    provider = Failing(rules=[], default_reply="x")
    monkeypatch.setattr(evalpin.providers, "build_provider", lambda *_a, **_k: provider)
    assert cli.main(["record", "--prune"]) == code
    assert files(project) == KEPT | ORPHANS


def test_a_recording_of_another_config_in_the_folder_goes_too(project: Path) -> None:
    """The reference says so. Each config needs its own folder."""
    text = (project / "evalpin.yaml").read_text(encoding="utf-8")
    (project / "b.yaml").write_text(text.split("  - name: two\n")[0], encoding="utf-8")
    assert cli.main(["record", "--config", "b.yaml", "--prune"]) == 0
    assert files(project) == {"one/a.json", "one/b.json"}


def test_a_folder_that_becomes_a_link_during_the_run_is_not_followed(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_project(project, {"one": "abd", "two": "a"})
    outside = tmp_path / "outside"

    class Swap(FakeProvider):
        def complete(self, request: ProviderRequest) -> ProviderResponse:
            (project / DATA / "old").rename(outside)
            (project / DATA / "old").symlink_to(outside)
            return super().complete(request)

    provider = Swap(rules=[], default_reply="x")
    monkeypatch.setattr(evalpin.providers, "build_provider", lambda *_a, **_k: provider)
    assert cli.main(["record", "--prune"]) == 2
    assert sorted(path.name for path in outside.iterdir()) == ["a.json", "b.json"]


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="root and Windows can write to a read-only folder",
)
def test_a_file_that_cannot_be_deleted_is_exit_2_with_one_line(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = project / DATA / "old"
    folder.chmod(0o500)
    try:
        assert cli.main(["record", "--prune"]) == 2
    finally:
        folder.chmod(0o700)
    captured = capsys.readouterr()
    assert captured.err.startswith(f"error: cannot delete the recording {DATA}/old/a.json. ")
    assert captured.err.count("\n") == 1
    # It names what is gone.
    assert listed(captured.out, "deleted") == [f"{DATA}/one/c.json", f"{DATA}/two/b.json"]
    assert "  next " not in captured.out  # the error says what to do
