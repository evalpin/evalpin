"""``evalpin init``: the example project in a new folder (#62)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from evalpin import cli, run_init

QUICKSTART = Path(__file__).parents[2] / "examples" / "quickstart"
FILES = [
    "cases/qa.jsonl",
    "evalpin.yaml",
    "prompts/qa.yaml",
    ".evalpin/recordings/qa/q-1.json",
    ".evalpin/recordings/qa/q-2.json",
    ".evalpin/recordings/qa/q-3.json",
    ".evalpin/recordings/qa/q-4.json",
    ".evalpin/scores.json",
]


def content(root: Path) -> dict[str, bytes]:
    """Return each file and link below the folder. A folder has no content."""
    return {
        path.relative_to(root).as_posix(): b"" if path.is_dir() else path.read_bytes()
        for path in root.rglob("*")
    }


@pytest.fixture
def here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty current folder."""
    folder = tmp_path / "here"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return folder


def refused(args: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    """Run ``init``, which must give exit 2 and one line. Return the line."""
    assert cli.main(["init", *args]) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("error: cannot write the example to ")
    assert err.count("\n") == 1
    return err


def test_the_example_has_one_source() -> None:
    # The build copies the folder into the package. An old copy makes this test fail.
    committed = {name: data for name, data in content(QUICKSTART).items() if data}
    assert dict(run_init.example_files()) == committed
    assert sorted(committed) == sorted(FILES)


def test_init_writes_the_example_and_names_each_file(
    here: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["init"]) == 0
    assert capsys.readouterr() == (
        "evalpin init  .\n\n"
        + "".join(f"NEW    {name}\n" for name in FILES)
        + "\nnext: Run `evalpin check`.\n\nresult: exit 0 OK (8 files written)\n",
        "",
    )
    assert content(here) == content(QUICKSTART)


@pytest.mark.parametrize(
    ("folder", "command"),
    [
        ("demo", "evalpin check --config demo/evalpin.yaml"),
        ("a/b c", "evalpin check --config 'a/b c/evalpin.yaml'"),
    ],
)
def test_a_new_folder_and_the_next_command(
    here: Path, folder: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["init", folder]) == 0
    out = capsys.readouterr().out
    assert f"\nNEW    {folder}/evalpin.yaml\n" in out
    assert f"\nnext: Run `{command}`.\n" in out
    assert content(here / folder) == content(QUICKSTART)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not permit this file name")
def test_a_folder_name_cannot_add_a_line_or_change_the_direction_of_the_text(
    here: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = "a\nresult: exit 1 \u202ex"
    assert cli.main(["init", folder]) == 0
    out = capsys.readouterr().out
    assert out.startswith("evalpin init  a\\nresult: exit 1 \\u202ex\n\n")
    assert len(out.splitlines()) == 14
    assert "\u202e" not in out
    assert content(here / folder) == content(QUICKSTART)


@pytest.mark.parametrize("base", [[], ["--base-ref", "HEAD"]])
@pytest.mark.parametrize("folder", ["", "sub/demo"])
def test_check_and_record_are_green_after_init_in_a_git_checkout(
    here: Path, folder: str, base: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    def git(*argv: str) -> None:
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
        subprocess.run(["git", *identity, *argv], cwd=here, check=True, capture_output=True)  # noqa: S603, S607

    git("init", "-q")
    (here / "README.md").write_text("a project\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "first")
    config = ["--config", str(Path(folder, "evalpin.yaml"))]

    assert cli.main(["init", *([folder] if folder else [])]) == 0
    before = content(here / folder)
    assert cli.main(["check", *config, *base]) == 0
    assert cli.main(["record", *config]) == 0
    assert capsys.readouterr().err == ""
    assert content(here / folder) == before


def test_other_files_of_the_folder_stay(here: Path) -> None:
    (here / "prompts").mkdir()
    (here / "prompts/mine.yaml").write_text("mine", encoding="utf-8")
    (here / "README.md").write_text("mine", encoding="utf-8")
    assert cli.main(["init"]) == 0
    expected = content(QUICKSTART) | {"prompts/mine.yaml": b"mine", "README.md": b"mine"}
    assert content(here) == expected


@pytest.mark.parametrize("name", FILES)
def test_a_file_that_exists_stops_init(
    here: Path, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    (here / name).parent.mkdir(parents=True, exist_ok=True)
    (here / name).write_text("mine", encoding="utf-8")
    before = content(here)
    assert f"{name}: already there" in refused([], capsys)
    assert content(here) == before


def test_a_second_init_changes_nothing(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["init", "demo"]) == 0
    capsys.readouterr()
    (here / "demo/prompts/qa.yaml").write_text("mine", encoding="utf-8")
    before = content(here)
    assert refused(["demo"], capsys) == (
        f"error: cannot write the example to demo. {', '.join(FILES)}: already there, and init does "
        "not replace a file or follow a link. Name a new folder, as in `evalpin init NEW_FOLDER`, "
        "or move these files first.\n"
    )
    assert content(here) == before


@pytest.mark.parametrize("name", ["prompts", ".evalpin", ".evalpin/recordings", "evalpin.yaml"])
@pytest.mark.parametrize("kind", ["link", "broken link", "other"])
def test_a_link_or_a_wrong_kind_in_the_project_stops_init(
    here: Path, tmp_path: Path, name: str, kind: str, capsys: pytest.CaptureFixture[str]
) -> None:
    outside = tmp_path / "outside"
    if kind == "link":
        outside.mkdir()
    path = here / name
    path.parent.mkdir(exist_ok=True)
    if kind != "other":
        path.symlink_to(outside)
    elif name == "evalpin.yaml":
        path.mkdir()
    else:
        path.write_text("mine", encoding="utf-8")
    before = sorted(here.rglob("*"))
    assert f"{name}: already there" in refused([], capsys)
    assert sorted(here.rglob("*")) == before
    assert not outside.exists() or list(outside.iterdir()) == []


def test_a_folder_that_is_a_link(
    here: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "real").mkdir()
    (here / "demo").symlink_to(tmp_path / "real")
    # A link in a git checkout can come from a pull request. `record` refuses it too.
    (here / ".git").mkdir()
    assert "demo is a symbolic link" in refused(["demo"], capsys)
    assert list((tmp_path / "real").iterdir()) == []

    # With no checkout, the link belongs to the user.
    (here / ".git").rmdir()
    assert cli.main(["init", "demo"]) == 0
    assert content(tmp_path / "real") == content(QUICKSTART)


def test_the_folder_is_a_file(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (here / "demo").write_text("mine", encoding="utf-8")
    refused(["demo"], capsys)
    assert content(here) == {"demo": b"mine"}


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="root can write everywhere")
def test_a_folder_with_no_write_permission(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    here.chmod(0o500)
    try:
        assert "Permission denied" in refused(["demo"], capsys)
    finally:
        here.chmod(0o700)


@pytest.mark.parametrize(
    ("error", "code"), [(OSError(28, "No space left on device"), 2), (KeyboardInterrupt(), 130)]
)
def test_a_stopped_init_leaves_nothing(
    here: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException, code: int
) -> None:
    """The write of the last file stops. All or nothing, so a second ``init`` can work."""
    (here / "prompts").mkdir()
    real = Path.open

    def stop(path: Path, mode: str) -> object:
        if path.name == "scores.json":
            assert (here / "evalpin.yaml").exists()
            raise error
        return real(path, mode)

    files = run_init.example_files()
    monkeypatch.setattr(run_init, "example_files", lambda: files)
    monkeypatch.setattr(Path, "open", stop)
    assert cli.main(["init"]) == code
    assert sorted(here.rglob("*")) == [here / "prompts"]


def test_a_file_that_comes_after_the_look_is_not_replaced(
    here: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = run_init._taken

    def look(folder: Path, names: list[str]) -> list[str]:
        found = real(folder, names)
        (folder / "evalpin.yaml").write_text("mine", encoding="utf-8")
        return found

    monkeypatch.setattr(run_init, "_taken", look)
    assert "evalpin.yaml: File exists" in refused([], capsys)
    assert content(here) == {"evalpin.yaml": b"mine"}


def test_an_installation_with_no_example(
    here: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Empty:
        def locate_file(self, name: str) -> Path:
            return here / name

    monkeypatch.setattr("importlib.metadata.distribution", lambda _name: Empty())
    assert cli.main(["init"]) == 2
    assert capsys.readouterr().err == (
        "error: the example is not in this installation of evalpin. Install evalpin again.\n"
    )
