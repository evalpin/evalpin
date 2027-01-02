"""``check`` never writes a report through a symbolic link that a pull request can add."""

from __future__ import annotations

import errno
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from evalpin import paths
from evalpin.errors import UsageError
from evalpin.report_files import ReportFiles

if TYPE_CHECKING:
    from collections.abc import Callable

CONFIG = """\
version: 1
providers:
  demo: {type: fake, default_reply: ok}
suites:
  - name: qa
    provider: demo
    model: fake-1
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - {id: exact-answer, type: exact, gate: {min: 0.5}}
"""
NOTES = b"my only notes\n"
# With no config, the error can replace this file. So only the rule for links protects it.
EARLIER_REPORT = b"## evalpin check: exit 0 OK\n"
NAME = "evalpin-report.md"
TITLE = "## evalpin check: exit 0 OK"
RESULT = "result: exit 0 OK"
SUMMARY_WARNING = "warning: cannot write the job summary (GITHUB_STEP_SUMMARY): "


def deliver(
    data: bytes,
    path: Path | None,
    summary: str,
    project: Path = Path(),
    output: int | None = None,
) -> list[str]:
    """Write a Markdown report, as ``check`` does."""
    files = ReportFiles(project / "evalpin.yaml", path, None, summary, output)
    return files.write_markdown(lambda: data, project)


def evalpin(
    cwd: Path, *argv: str, stdout: int | None = None, **env: str
) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_"))}
    result = subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-m", "evalpin", *argv],
        cwd=cwd,
        env={**clean, **env},
        stdout=subprocess.PIPE if stdout is None else stdout,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
        timeout=60,
    )
    assert "Traceback" not in result.stderr
    return result


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A project with fresh recordings. Each test gets a copy, because ``record`` is slow."""
    root = tmp_path_factory.mktemp("recorded")
    (root / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
    (root / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: hello}\n", encoding="utf-8"
    )
    (root / "cases.jsonl").write_text(
        '{"id": "q-1", "vars": {}, "expected": "ok"}\n', encoding="utf-8"
    )
    (root / ".git").mkdir()  # only the name is important here
    assert evalpin(root, "record").returncode == 0
    return root


@pytest.fixture
def repo(recorded: Path, tmp_path: Path) -> Path:
    """A copy of ``recorded``. ``tmp_path/notes.txt`` is a file of the user.

    ``tmp_path/elsewhere`` is a current folder that has no connection with the project.
    """
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "notes.txt").write_bytes(NOTES)
    return Path(shutil.copytree(recorded, tmp_path / "repo"))


def refused(result: subprocess.CompletedProcess[str], path: str, link: str) -> None:
    """The run has its result lines, and then exit 2 with the cause and a fix."""
    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout.splitlines()[-1] == RESULT
    assert result.stderr == (
        f"error: cannot write the report {Path(path).as_posix()}. {Path(link).as_posix()} is a symbolic link, and a pull request "
        "can add such a link. Delete the link, or use a path with no link.\n"
    )


# --- links that are refused ---


def test_a_link_at_the_path_of_the_json_report_is_refused(repo: Path, tmp_path: Path) -> None:
    (repo / "out.json").symlink_to(Path("../notes.txt"))
    refused(evalpin(repo, "check", "--report-json", "out.json"), "out.json", "out.json")
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


def test_a_link_at_the_path_is_refused(repo: Path, tmp_path: Path) -> None:
    (repo / NAME).symlink_to(Path("../notes.txt"))
    refused(evalpin(repo, "check", "--report-md", NAME), NAME, NAME)
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


def test_a_link_to_a_file_that_does_not_exist_is_refused(repo: Path, tmp_path: Path) -> None:
    (repo / NAME).symlink_to(Path("../new.txt"))
    refused(evalpin(repo, "check", "--report-md", NAME), NAME, NAME)
    assert not (tmp_path / "new.txt").exists()


def test_a_link_inside_the_project_is_refused_too(repo: Path) -> None:
    (repo / "notes.txt").write_bytes(NOTES)
    (repo / NAME).symlink_to("notes.txt")
    refused(evalpin(repo, "check", "--report-md", NAME), NAME, NAME)
    assert (repo / "notes.txt").read_bytes() == NOTES


@pytest.mark.parametrize(("folder", "link"), [("out", "out"), ("a/out", "a/out"), ("out/a", "out")])
def test_a_link_in_place_of_a_folder_is_refused(
    repo: Path, tmp_path: Path, folder: str, link: str
) -> None:
    outside = tmp_path / "outside"
    (outside / "a").mkdir(parents=True)
    for name in (outside / "notes.txt", outside / "a/notes.txt"):
        name.write_bytes(NOTES)
    (repo / "a").mkdir()
    (repo / link).symlink_to(outside)
    path = f"{folder}/notes.txt"
    refused(evalpin(repo, "check", "--report-md", path), path, link)
    assert (outside / "notes.txt").read_bytes() == NOTES
    assert (outside / "a/notes.txt").read_bytes() == NOTES


def test_a_path_that_leaves_the_folder_and_comes_back_is_refused(
    repo: Path, tmp_path: Path
) -> None:
    (repo / NAME).symlink_to(Path("../notes.txt"))
    path = f"../repo/{NAME}"
    refused(evalpin(repo, "check", "--report-md", path), path, path)
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


def test_an_absolute_path_into_the_current_folder_is_refused(repo: Path, tmp_path: Path) -> None:
    (repo / NAME).symlink_to(Path("../notes.txt"))
    path = str(repo / NAME)
    refused(evalpin(repo, "check", "--report-md", path), path, path)
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


def test_an_absolute_path_into_the_project_is_refused_from_another_folder(
    repo: Path, tmp_path: Path
) -> None:
    (repo / ".git").rmdir()
    (repo / "out").symlink_to(tmp_path)
    path = str(repo / "out/notes.txt")
    config = str(repo / "evalpin.yaml")
    result = evalpin(tmp_path / "elsewhere", "check", "--config", config, "--report-md", path)
    refused(result, path, str(repo / "out"))
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


def test_an_absolute_path_into_the_current_folder_is_refused_for_another_project(
    repo: Path, tmp_path: Path
) -> None:
    cwd = tmp_path / "elsewhere"
    (cwd / NAME).symlink_to(Path("../notes.txt"))
    path, config = str(cwd / NAME), str(repo / "evalpin.yaml")
    refused(evalpin(cwd, "check", "--config", config, "--report-md", path), path, path)
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


def test_an_absolute_path_into_the_checkout_is_refused(repo: Path, tmp_path: Path) -> None:
    """The project is a folder of the checkout, and the workflow uses the workspace path."""
    project = repo / "evals"
    project.mkdir()
    for name in ("evalpin.yaml", "prompt.yaml", "cases.jsonl", ".evalpin"):
        (repo / name).rename(project / name)
    (repo / NAME).symlink_to(Path("../notes.txt"))
    path = str(repo / NAME)
    refused(evalpin(project, "check", "--report-md", path), path, path)
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


def test_a_link_of_the_user_into_the_project_does_not_open_it(repo: Path, tmp_path: Path) -> None:
    """The first link is outside the project and is permitted. The second link is refused."""
    (repo / "out").symlink_to(tmp_path)
    (tmp_path / "alias").symlink_to(Path("repo/out"))
    path = str(tmp_path / "alias/notes.txt")
    refused(evalpin(repo, "check", "--report-md", path), path, str(repo / "out"))
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


@pytest.mark.skipif(not Path("/proc/self/cwd").exists(), reason="needs /proc")
def test_the_proc_name_of_the_current_folder_does_not_open_it(repo: Path, tmp_path: Path) -> None:
    (repo / NAME).symlink_to(Path("../notes.txt"))
    path = f"/proc/self/cwd/{NAME}"
    refused(evalpin(repo, "check", "--report-md", path), path, str(repo / NAME))
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


def test_a_run_that_stops_with_an_error_does_not_write_through_a_link(
    repo: Path, tmp_path: Path
) -> None:
    (tmp_path / "notes.txt").write_bytes(EARLIER_REPORT)
    (repo / NAME).symlink_to(Path("../notes.txt"))
    (repo / "evalpin.yaml").write_text("version: 2\n", encoding="utf-8")
    result = evalpin(repo, "check", "--report-md", NAME)
    assert result.returncode == 2
    assert "evalpin.yaml" in result.stderr
    assert (tmp_path / "notes.txt").read_bytes() == EARLIER_REPORT


def test_a_job_summary_that_is_a_link_in_the_project_is_a_warning(
    repo: Path, tmp_path: Path
) -> None:
    (repo / "summary.md").symlink_to(Path("../notes.txt"))
    result = evalpin(repo, "check", GITHUB_STEP_SUMMARY="summary.md")
    assert result.returncode == 0
    assert result.stdout.splitlines()[-1] == (
        "warning: cannot write the job summary (GITHUB_STEP_SUMMARY): summary.md is a symbolic "
        "link, and a pull request can add such a link"
    )
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


def test_a_link_to_the_job_summary_is_refused(repo: Path, tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    summary.write_bytes(b"earlier command\n")
    (repo / NAME).symlink_to(summary)
    result = evalpin(repo, "check", "--report-md", NAME, GITHUB_STEP_SUMMARY=str(summary))
    refused(result, NAME, NAME)
    text = summary.read_text(encoding="utf-8")
    assert text.startswith("earlier command\n\n## evalpin check: exit 2 USAGE_ERROR\n")


# --- the checkout, if the config folder does not lead to it ---


def _config_folder_is_gone(project: Path) -> None:
    project.rename(project.parent.parent / "moved")


def _config_folder_is_a_link_to_nothing(project: Path) -> None:
    project.rename(project.parent.parent / "moved")
    project.symlink_to("nowhere")


def _config_folder_is_a_link_to_a_project_outside(project: Path) -> None:
    project.rename(project.parent.parent / "moved")
    project.symlink_to(Path("../moved"))


def _project_is_in_a_submodule(project: Path) -> None:
    (project / ".git").write_text("gitdir: ../.git/modules/evals\n", encoding="utf-8")


@pytest.mark.parametrize("variable", [False, True], ids=["flag", "variable"])
@pytest.mark.parametrize(
    ("at", "target", "name"),
    [(NAME, "../notes.txt", NAME), ("out", "..", "out/notes.txt")],
    ids=["file", "folder"],
)
@pytest.mark.parametrize(
    ("change", "runs"),
    [
        (_config_folder_is_gone, False),
        (_config_folder_is_a_link_to_nothing, False),
        (_config_folder_is_a_link_to_a_project_outside, False),
        (_project_is_in_a_submodule, True),
    ],
)
def test_the_checkout_is_protected_in_each_state_of_the_config_folder(
    repo: Path,
    tmp_path: Path,
    change: Callable[[Path], None],
    runs: bool,
    at: str,
    target: str,
    name: str,
    variable: bool,
) -> None:
    """The current folder is outside the checkout, and the path of the report is absolute."""
    project = repo / "evals"
    project.mkdir()
    for part in ("evalpin.yaml", "prompt.yaml", "cases.jsonl", ".evalpin"):
        (repo / part).rename(project / part)
    change(project)
    (tmp_path / "notes.txt").write_bytes(EARLIER_REPORT)
    (repo / at).symlink_to(Path(target))
    path, link = str(repo / name), str(repo / at)
    argv = ["check", "--config", str(project / "evalpin.yaml")]
    if variable:
        result = evalpin(tmp_path / "elsewhere", *argv, GITHUB_STEP_SUMMARY=path)
        assert result.returncode == (0 if runs else 2)
        assert result.stdout.splitlines()[-1] == (
            f"warning: cannot write the job summary (GITHUB_STEP_SUMMARY): {Path(link).as_posix()} is a symbolic "
            "link, and a pull request can add such a link"
        )
    else:
        result = evalpin(tmp_path / "elsewhere", *argv, "--report-md", path)
        if runs:
            refused(result, path, link)
        else:
            assert (result.returncode, result.stdout) == (2, "")
            assert "evalpin.yaml" in result.stderr
    assert (tmp_path / "notes.txt").read_bytes() == EARLIER_REPORT


def test_a_submodule_does_not_open_the_repository_above_it(repo: Path, tmp_path: Path) -> None:
    """The current folder and the project are in the submodule. The link is above it."""
    above = tmp_path / "above"
    (above / ".git").mkdir(parents=True)
    (repo / ".git").rmdir()
    repo.rename(above / "sub")
    (above / "sub/.git").write_text("gitdir: ../.git/modules/sub\n", encoding="utf-8")
    (above / NAME).symlink_to(Path("../notes.txt"))
    path = str(above / NAME)
    refused(evalpin(above / "sub", "check", "--report-md", path), path, path)
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


def test_a_worktree_is_a_checkout_too(repo: Path, tmp_path: Path) -> None:
    """In a worktree, ``.git`` is a file. The pull request deleted the config folder."""
    (repo / ".git").rmdir()
    (repo / ".git").write_text("gitdir: ../main/.git/worktrees/repo\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_bytes(EARLIER_REPORT)
    (repo / NAME).symlink_to(Path("../notes.txt"))
    config, path = str(repo / "evals/evalpin.yaml"), str(repo / NAME)
    result = evalpin(tmp_path / "elsewhere", "check", "--config", config, "--report-md", path)
    assert (result.returncode, result.stdout) == (2, "")
    assert (tmp_path / "notes.txt").read_bytes() == EARLIER_REPORT


@pytest.mark.parametrize(
    "prefix",
    [
        "",
        pytest.param(
            "/", marks=pytest.mark.skipif(sys.platform == "win32", reason="not a path of Windows")
        ),
    ],
)
def test_a_git_folder_in_the_root_folder_does_not_protect_the_full_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
    real = os.path.lexists
    monkeypatch.setattr(os.path, "lexists", lambda p: os.fspath(p) == "/.git" or real(p))
    (tmp_path / "link").symlink_to(tmp_path)  # an absolute link starts at the root folder again
    deliver(b"x", Path(f"{prefix}{tmp_path}/link/r.md"), "")
    assert (tmp_path / "r.md").read_bytes() == b"x"


# --- a copy with no .git: the config folder and the current folder are protected ---


def test_a_config_folder_that_the_user_opens_through_a_link_is_protected(
    repo: Path, tmp_path: Path
) -> None:
    """The path of the report uses the real folder, and the path of the config uses the link."""
    (repo / ".git").rmdir()
    (tmp_path / "alias").symlink_to(repo)
    (repo / NAME).symlink_to(Path("../notes.txt"))
    config, path = str(tmp_path / "alias/evalpin.yaml"), str(repo / NAME)
    result = evalpin(tmp_path / "elsewhere", "check", "--config", config, "--report-md", path)
    refused(result, path, path)
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


def test_a_job_summary_in_the_project_is_protected_from_another_folder(
    repo: Path, tmp_path: Path
) -> None:
    (repo / ".git").rmdir()
    (repo / "summary.md").symlink_to(Path("../notes.txt"))
    config, summary = str(repo / "evalpin.yaml"), str(repo / "summary.md")
    cwd = tmp_path / "elsewhere"
    result = evalpin(cwd, "check", "--config", config, GITHUB_STEP_SUMMARY=summary)
    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout.splitlines()[-1].startswith(
        f"{SUMMARY_WARNING}{Path(summary).as_posix()} is a symbolic"
    )
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


@pytest.mark.parametrize("flag", [False, True], ids=["summary", "summary and refused report"])
def test_a_job_summary_in_the_project_is_protected_if_the_config_is_not_valid(
    repo: Path, tmp_path: Path, flag: bool
) -> None:
    (repo / ".git").rmdir()
    (repo / "evalpin.yaml").write_text("version: 2\n", encoding="utf-8")
    for name in ("summary.md", NAME):
        (repo / name).symlink_to(Path("../notes.txt"))
    argv = ["check", "--config", str(repo / "evalpin.yaml")]
    if flag:
        argv += ["--report-md", str(repo / NAME)]
    summary = str(repo / "summary.md")
    result = evalpin(tmp_path / "elsewhere", *argv, GITHUB_STEP_SUMMARY=summary)
    assert result.returncode == 2
    assert "evalpin.yaml" in result.stderr
    assert result.stdout.startswith(
        f"{SUMMARY_WARNING}{Path(summary).as_posix()} is a symbolic link"
    )
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


# --- a change between a check and the open call ---


needs_dir_fd = pytest.mark.skipif(
    not paths._HAS_DIR_FD, reason="this system cannot open a file in an open folder"
)


def _swap_before_open(monkeypatch: pytest.MonkeyPatch, name: str, swap: object) -> None:
    """Call ``swap`` one time, directly before ``paths`` opens ``name``."""
    real = os.open
    state = {"done": False}

    def opened(path: object, *args: object, **kwargs: object) -> int:
        if not state["done"] and os.fspath(path) == name:  # type: ignore[call-overload]
            state["done"] = True
            swap()  # type: ignore[operator]
        return real(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", opened)


def test_a_file_that_becomes_a_link_at_the_last_moment_is_refused(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    (repo / NAME).write_bytes(b"old")

    def swap() -> None:
        (repo / NAME).unlink()
        (repo / NAME).symlink_to(Path("../notes.txt"))

    _swap_before_open(monkeypatch, NAME, swap)
    with pytest.raises(UsageError, match="is a symbolic link"):
        deliver(b"x", Path(NAME), "")
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


@needs_dir_fd
def test_a_folder_that_becomes_a_link_at_the_last_moment_is_not_followed(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    (repo / "out").mkdir()

    def swap() -> None:
        (repo / "out").rename(repo / "moved")
        (repo / "out").symlink_to(tmp_path)

    _swap_before_open(monkeypatch, "notes.txt", swap)
    deliver(b"x", Path("out/notes.txt"), "")
    assert (repo / "moved/notes.txt").read_bytes() == b"x"  # the folder that was open
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


@needs_dir_fd
def test_each_folder_is_opened_in_the_folder_that_is_open(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``out`` becomes a link after ``check`` opened it and before ``check`` opens ``out/a``."""
    monkeypatch.chdir(repo)
    (repo / "out/a").mkdir(parents=True)
    (tmp_path / "outside/a").mkdir(parents=True)
    (tmp_path / "outside/a/notes.txt").write_bytes(NOTES)
    folder = (repo / "out").stat()
    real = os.open
    swaps: list[str] = []

    def opened(path: str, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        fd = real(path, flags, mode, dir_fd=dir_fd)
        if not swaps and os.path.samestat(os.fstat(fd), folder):
            swaps.append(path)
            (repo / "out").rename(repo / "moved")
            (repo / "out").symlink_to(tmp_path / "outside")
        return fd

    monkeypatch.setattr(os, "open", opened)
    deliver(b"x", Path("out/a/notes.txt"), "")
    assert len(swaps) == 1
    assert (tmp_path / "outside/a/notes.txt").read_bytes() == NOTES
    assert (repo / "moved/a/notes.txt").read_bytes() == b"x"  # the folders that were open


# --- the function for Windows, which cannot open a file in an open folder ---


@pytest.fixture(params=["folders", "compare"])
def each_function(
    repo: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """Run a test with the function of this system, and with the function for Windows."""
    monkeypatch.chdir(repo)
    if request.param == "compare":
        monkeypatch.setattr(paths, "_HAS_DIR_FD", False)


@pytest.fixture
def windows(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(repo)
    monkeypatch.setattr(paths, "_HAS_DIR_FD", False)


@pytest.mark.usefixtures("each_function")
@pytest.mark.parametrize("absolute", [False, True])
@pytest.mark.parametrize(
    ("link", "target", "path"),
    [
        (NAME, "../notes.txt", NAME),
        (NAME, "../none.txt", NAME),
        ("out", "..", "out/notes.txt"),
        ("out", "..", "out/new.txt"),
        ("out", "..", f"out/repo/{NAME}"),
    ],
)
def test_both_functions_refuse_a_link(
    repo: Path, tmp_path: Path, link: str, target: str, path: str, absolute: bool
) -> None:
    (repo / link).symlink_to(Path(target))
    before = sorted(tmp_path.iterdir())
    with pytest.raises(UsageError, match=f"{link} is a symbolic link.*Delete the link"):
        deliver(b"x", repo / path if absolute else Path(path), "")
    assert (tmp_path / "notes.txt").read_bytes() == NOTES
    assert sorted(tmp_path.iterdir()) == before


@pytest.mark.usefixtures("each_function")
@pytest.mark.parametrize("absolute", [False, True])
@pytest.mark.parametrize("path", [NAME, f"out/{NAME}", f"out/../{NAME}"])
def test_both_functions_replace_a_file_and_append_to_the_summary(
    repo: Path, path: str, absolute: bool
) -> None:
    (repo / "out").mkdir()
    target = repo / path if absolute else Path(path)
    for data in (b"the first text\n", b"new\n"):
        assert deliver(data, target, "summary.md") == []
        assert (repo / path).read_bytes() == data
    assert (repo / "summary.md").read_bytes() == b"the first text\n\nnew\n"


@pytest.mark.usefixtures("each_function")
@pytest.mark.parametrize("path", [".", "none/r.md", "evalpin.yaml/r.md"])
def test_both_functions_give_exit_2_for_a_path_that_cannot_be_a_file(path: str) -> None:
    with pytest.raises(UsageError, match="cannot write the report"):
        deliver(b"x", Path(path), "")


@pytest.mark.usefixtures("windows")
def test_a_junction_is_a_link(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only Windows has junctions, and ``is_symlink`` is false for them."""
    (repo / "out").mkdir()
    monkeypatch.setattr(Path, "is_junction", lambda path: path.name == "out")
    with pytest.raises(UsageError, match="out is a symbolic link"):
        deliver(b"x", Path("out/r.md"), "")
    assert list((repo / "out").iterdir()) == []


@pytest.mark.usefixtures("windows")
@pytest.mark.parametrize(
    ("back", "reason"), [(False, "out is a symbolic link"), (True, "The path changed while")]
)
@pytest.mark.parametrize("name", ["notes.txt", "new.txt"])
def test_a_folder_that_is_a_link_only_for_the_open_call_gets_no_text(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    back: bool,
    reason: str,
    name: str,
) -> None:
    (repo / "out").mkdir()
    (repo / "out" / name).write_bytes(b"old")
    real = os.open
    opened: list[int] = []

    def swapped(path: Path, flags: int, mode: int = 0o777) -> int:
        (repo / "out").rename(repo / "moved")
        (repo / "out").symlink_to(tmp_path)
        opened.append(real(path, flags, mode))
        if back:
            (repo / "out").unlink()
            (repo / "moved").rename(repo / "out")
        return opened[0]

    monkeypatch.setattr(os, "open", swapped)
    with pytest.raises(UsageError, match=reason):
        deliver(b"x", Path("out") / name, "")
    assert (tmp_path / "notes.txt").read_bytes() == NOTES
    assert (repo / ("out" if back else "moved") / name).read_bytes() == b"old"
    if name == "new.txt":  # the open call made an empty file
        assert (tmp_path / name).read_bytes() == b""
    with pytest.raises(OSError, match=r"Bad file descriptor|handle is invalid"):  # it is closed
        os.fstat(opened[0])


@pytest.mark.usefixtures("windows")
def test_a_file_system_with_no_file_numbers_is_refused(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the number 0 for each file, two different files look equal."""
    (repo / NAME).write_bytes(b"old")
    monkeypatch.setattr(os, "fstat", lambda _fd: os.stat_result([0o100644, 0, 5, 1, *[0] * 6]))
    message = "gives no file number.*Use an absolute path to a folder that is not in the project"
    with pytest.raises(UsageError, match=message):
        deliver(b"x", Path(NAME), "")
    (warning,) = deliver(b"x", None, NAME)
    assert warning.startswith(f"{SUMMARY_WARNING}The file system gives no file number")
    assert (repo / NAME).read_bytes() == b"old"


@pytest.mark.usefixtures("windows")
def test_a_device_with_no_file_number_works(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows, ``--report-md NUL`` drops the report, as ``/dev/null`` does on Linux."""
    device = os.stat_result([0o020000, 0, 0, 1, *[0] * 6])
    real = Path.lstat
    monkeypatch.setattr(os, "fstat", lambda _fd: device)
    with pytest.raises(UsageError, match="gives no file number"):  # the path is a normal file
        deliver(b"x", Path(NAME), "")
    monkeypatch.setattr(Path, "lstat", lambda p: device if p.name == NAME else real(p))
    assert deliver(b"x", Path(NAME), "") == []
    assert (repo / NAME).read_bytes() == b"x"


@pytest.mark.usefixtures("windows")
def test_an_open_call_that_fails_because_of_a_new_link_shows_the_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def swapped(path: Path, *_args: object) -> int:
        path.symlink_to(tmp_path / "notes.txt")
        raise OSError(errno.EINVAL, os.strerror(errno.EINVAL))

    monkeypatch.setattr(os, "open", swapped)
    with pytest.raises(UsageError, match=f"{NAME} is a symbolic link"):
        deliver(b"x", Path(NAME), "")
    assert (tmp_path / "notes.txt").read_bytes() == NOTES


# --- paths that work as before ---


@pytest.mark.parametrize("path", [NAME, f"out/{NAME}", f"./out/../{NAME}", f"../{NAME}"])
def test_a_path_with_no_link_works(repo: Path, path: str) -> None:
    (repo / "out").mkdir()
    (repo / path).write_text("old and longer than the new report\n" * 100, encoding="utf-8")
    result = evalpin(repo, "check", "--report-md", path)
    assert (result.returncode, result.stderr) == (0, "")
    text = (repo / path).read_text(encoding="utf-8")
    assert text.startswith(TITLE)
    assert "old and longer" not in text


def test_an_absolute_path_in_the_project_works(repo: Path) -> None:
    assert evalpin(repo, "check", "--report-md", str(repo / NAME)).returncode == 0
    assert (repo / NAME).read_text(encoding="utf-8").startswith(TITLE)


def test_a_project_that_the_user_opens_through_a_link_works(repo: Path, tmp_path: Path) -> None:
    (tmp_path / "alias").symlink_to(repo)
    path = tmp_path / "alias" / NAME
    for cwd, value in ((tmp_path / "alias", NAME), (tmp_path / "elsewhere", str(path))):
        path.unlink(missing_ok=True)
        config = str(tmp_path / "alias/evalpin.yaml")
        result = evalpin(cwd, "check", "--config", config, "--report-md", value)
        assert (result.returncode, result.stderr) == (0, "")
        assert path.read_text(encoding="utf-8").startswith(TITLE)


@pytest.mark.parametrize("exists", [True, False])
def test_links_of_the_user_outside_the_project_work(
    repo: Path, tmp_path: Path, exists: bool
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    if exists:
        (outside / "real.md").write_bytes(b"old")
    (outside / "link.md").symlink_to("real.md")
    (tmp_path / "folder").symlink_to(outside)
    result = evalpin(repo, "check", "--report-md", str(tmp_path / "folder/link.md"))
    assert (result.returncode, result.stderr) == (0, "")
    assert (outside / "link.md").is_symlink()
    assert (outside / "real.md").read_text(encoding="utf-8").startswith(TITLE)


def test_a_loop_of_links_outside_the_project_is_exit_2(repo: Path, tmp_path: Path) -> None:
    (tmp_path / "loop").symlink_to("loop")
    result = evalpin(repo, "check", "--report-md", str(tmp_path / "loop"))
    assert result.returncode == 2
    if sys.platform != "win32":  # Windows has a different text
        assert "Too many levels of symbolic links" in result.stderr


needs_dev_stdout = pytest.mark.skipif(not Path("/dev/stdout").exists(), reason="needs /dev/stdout")


@needs_dev_stdout
def test_dev_stdout_works_with_a_pipe_and_with_a_file(repo: Path) -> None:
    result = evalpin(repo, "check", "--report-md", "/dev/stdout")
    assert (result.returncode, result.stderr) == (0, "")
    assert f"{RESULT}\n{TITLE}" in result.stdout
    with (repo / "log.txt").open("wb") as log:
        result = evalpin(repo, "check", "--report-md", "/dev/stdout", stdout=log.fileno())
    assert (result.returncode, result.stderr) == (0, "")
    assert f"{RESULT}\n{TITLE}" in (repo / "log.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize("path", [pytest.param("/dev/stdout", marks=needs_dev_stdout), "log.txt"])
@pytest.mark.parametrize("mode", ["wb", "ab"])
@pytest.mark.parametrize(("flag", "start"), [("--report-md", TITLE), ("--report-json", "{")])
def test_a_report_in_the_file_of_the_output_deletes_no_text(
    repo: Path, tmp_path: Path, path: str, mode: str, flag: str, start: str
) -> None:
    """The file has text of an earlier command, and ``check`` prints a warning after the report."""
    with (repo / "log.txt").open(mode) as log:
        log.write(b"earlier\n")
        log.flush()
        argv = ["check", flag, path]
        result = evalpin(repo, *argv, stdout=log.fileno(), GITHUB_STEP_SUMMARY=str(tmp_path))
    assert (result.returncode, result.stderr) == (0, "")
    text = (repo / "log.txt").read_text(encoding="utf-8")
    assert text.startswith("earlier\n")
    assert text.count(f"{RESULT}\n{start}") == 1
    assert text.splitlines()[-1].startswith("warning: cannot write the job summary")


@pytest.mark.skipif(sys.platform == "win32", reason="no size limit for a process")
@pytest.mark.parametrize("path", ["/dev/stdout", "log.txt"])
@pytest.mark.parametrize("flag", ["--report-md", "--report-json"])
def test_a_full_disk_does_not_delete_the_file_of_the_output(
    repo: Path, flag: str, path: str
) -> None:
    """The file is at the size limit of the process, so each write of new text fails."""
    old = b"earlier\n" * 500
    (repo / "log.txt").write_bytes(old)
    start = (
        "import os, resource, sys; size = int(sys.argv[1]);"
        "resource.setrlimit(resource.RLIMIT_FSIZE, (size, size));"
        "os.execv(sys.executable, [sys.executable, '-m', 'evalpin', *sys.argv[2:]])"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_"))}
    with (repo / "log.txt").open("ab") as log:
        result = subprocess.run(  # noqa: S603 - fixed command, no user input
            [sys.executable, "-c", start, str(len(old)), "check", flag, path],
            cwd=repo,
            env=env,
            stdout=log,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=60,
        )
    assert result.returncode == 2
    assert result.stderr.startswith("error: cannot write to the standard output")
    assert (repo / "log.txt").read_bytes() == old


@pytest.mark.parametrize("mode", ["wb", "ab"])
def test_a_job_summary_in_the_file_of_the_output_keeps_its_place(repo: Path, mode: str) -> None:
    """The next command writes to the same output. It must not replace a part of the summary."""
    path = repo / "log.txt"
    with path.open(mode) as log:
        log.write(b"earlier\n")
        log.flush()
        result = evalpin(repo, "check", stdout=log.fileno(), GITHUB_STEP_SUMMARY=str(path))
        os.write(log.fileno(), b"next command\n")
    assert (result.returncode, result.stderr) == (0, "")
    text = path.read_text(encoding="utf-8")
    assert text.startswith("earlier\n")
    assert text.count(f"{RESULT}\n{TITLE}") == 1
    assert text.endswith("\nnext command\n")


@needs_dev_stdout
@pytest.mark.parametrize("flag", ["--report-md", "--report-json"])
def test_an_error_report_in_the_file_of_the_output_deletes_no_text(
    repo: Path, tmp_path: Path, flag: str
) -> None:
    """The config cannot be read, and there is no file for the job summary yet."""
    env = {"GITHUB_STEP_SUMMARY": str(tmp_path / "new-summary")}
    (repo / "evalpin.yaml").write_text("version: [", encoding="utf-8")
    with (repo / "log.txt").open("ab") as log:
        log.write(b"earlier\n")
        log.flush()
        result = evalpin(repo, "check", flag, "/dev/stdout", stdout=log.fileno(), **env)
    assert result.returncode == 2
    text = (repo / "log.txt").read_text(encoding="utf-8")
    assert text.startswith("earlier\n")
    assert "USAGE_ERROR" in text
    assert "has no report" not in text


@pytest.mark.skipif(not Path("/proc/self/fd").exists(), reason="/dev/stdout is not a link")
def test_dev_stdout_is_the_open_file_and_not_its_name(repo: Path) -> None:
    """Linux shows ``log.txt (deleted)`` as the name of this file."""
    with (repo / "log.txt").open("w+b") as log:
        (repo / "log.txt").unlink()
        before = set(repo.iterdir())
        result = evalpin(repo, "check", "--report-md", "/dev/stdout", stdout=log.fileno())
        assert (result.returncode, result.stderr) == (0, "")
        log.seek(0)
        assert f"{RESULT}\n{TITLE}" in log.read().decode()
    assert set(repo.iterdir()) == before


@pytest.mark.skipif(not Path("/proc/self/fd").exists(), reason="/dev/stdout is not a link")
def test_dev_stdout_works_if_the_current_folder_is_the_root_folder(repo: Path) -> None:
    config = str(repo / "evalpin.yaml")
    result = evalpin(Path("/"), "check", "--config", config, "--report-md", "/dev/stdout")
    assert (result.returncode, result.stderr) == (0, "")
    assert f"{RESULT}\n{TITLE}" in result.stdout


def test_the_job_summary_works_through_a_link_outside_the_project(
    repo: Path, tmp_path: Path
) -> None:
    (tmp_path / "runner").mkdir()
    (tmp_path / "temp").symlink_to("runner")
    real = tmp_path / "runner/summary.md"
    real.write_bytes(b"earlier command\n")
    summary = str(tmp_path / "temp/summary.md")
    for count, flags in enumerate(([], ["--report-md", summary], ["--report-md", str(real)]), 1):
        result = evalpin(repo, "check", *flags, GITHUB_STEP_SUMMARY=summary)
        assert (result.returncode, result.stderr) == (0, "")
        text = real.read_text(encoding="utf-8")
        assert text.startswith(f"earlier command\n\n{TITLE}")
        assert text.count(TITLE) == count


def test_a_job_summary_that_is_a_link_of_the_user_to_the_report_keeps_the_earlier_text(
    repo: Path, tmp_path: Path
) -> None:
    (repo / NAME).write_bytes(b"earlier command\n")
    (tmp_path / "summary.md").symlink_to(repo / NAME)
    summary = str(tmp_path / "summary.md")
    result = evalpin(repo, "check", "--report-md", NAME, GITHUB_STEP_SUMMARY=summary)
    assert (result.returncode, result.stderr) == (0, "")
    text = (repo / NAME).read_text(encoding="utf-8")
    assert text.startswith(f"earlier command\n\n{TITLE}")
    assert text.count(TITLE) == 1


# --- other kinds of files ---


def test_a_folder_at_the_path_is_exit_2(repo: Path) -> None:
    (repo / NAME).mkdir()
    result = evalpin(repo, "check", "--report-md", NAME)
    assert result.returncode == 2
    assert result.stdout.splitlines()[-1] == RESULT
    reason = "Permission denied" if sys.platform == "win32" else "Is a directory"
    assert f"cannot write the report {NAME}. {reason}." in result.stderr


def test_a_file_in_place_of_a_folder_is_exit_2(repo: Path) -> None:
    result = evalpin(repo, "check", "--report-md", "evalpin.yaml/r.md")
    assert result.returncode == 2
    reason = "No such file or directory" if sys.platform == "win32" else "Not a directory"
    assert reason in result.stderr


def test_a_file_with_only_write_permission_works(repo: Path) -> None:
    """On macOS, /dev/stdout is such a file if the output goes to a pipe."""
    (repo / NAME).touch(mode=0o200)
    result = evalpin(repo, "check", "--report-md", NAME)
    assert (result.returncode, result.stderr) == (0, "")
    (repo / NAME).chmod(0o600)
    assert (repo / NAME).read_text(encoding="utf-8").startswith(TITLE)


def test_a_report_into_the_file_of_the_output_starts_at_its_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On macOS, /dev/stdout has the same position as the output that is in the file already."""
    log = tmp_path / "log.txt"
    with log.open("wb") as output:
        output.write(b"the text of the check\n")
        output.flush()
        monkeypatch.setattr(paths, "open_output", lambda *_args: os.dup(output.fileno()))
        deliver(b"new", Path("/dev/stdout"), "")
    assert log.read_bytes() == b"new"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on this platform")
def test_a_fifo_gives_the_report_to_its_reader(repo: Path) -> None:
    """git cannot store a FIFO, so a pull request cannot add one."""
    os.mkfifo(repo / NAME)
    read: list[str] = []
    reader = threading.Thread(
        target=lambda: read.append((repo / NAME).read_text(encoding="utf-8")), daemon=True
    )
    reader.start()
    assert evalpin(repo, "check", "--report-md", NAME).returncode == 0
    reader.join(timeout=30)
    assert read[0].startswith(TITLE)


# --- one number in a recording or in the score file ---


@pytest.mark.parametrize("number", ["1e9999999999999999999", "-1E-9999999999999999999"])
@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"cost_usd": 0', '"cost_usd": {}'),
        ('"input_tokens": 1', '"input_tokens": {}'),
        ('"key_version": 1', '"key_version": {}'),
        ('"params": {}', '"params": {{"x": [{}]}}'),
    ],
)
def test_a_number_that_is_out_of_range_is_stale_and_record_repairs_it(
    repo: Path, number: str, old: str, new: str
) -> None:
    path = repo / ".evalpin/recordings/qa/q-1.json"
    good = path.read_text(encoding="utf-8")
    bad = good.replace(old, new.format(number))
    assert bad != good
    path.write_text(bad, encoding="utf-8")
    result = evalpin(repo, "check")
    assert (result.returncode, result.stderr) == (3, "")
    assert (
        "  stale    qa/q-1\n           unreadable: ValueError: a number is out of range\n"
        in result.stdout
    )
    result = evalpin(repo, "record")
    assert (result.returncode, result.stderr) == (0, "")
    assert path.read_text(encoding="utf-8") == good
    assert evalpin(repo, "check").returncode == 0


@pytest.mark.parametrize("number", ["1e9999999999999999999", "1e-9999999999999999999"])
@pytest.mark.parametrize("field", ["score_e4", "format_version"])
def test_the_score_file_with_such_a_number_is_exit_2(repo: Path, number: str, field: str) -> None:
    path = repo / ".evalpin/scores.json"
    text = re.sub(rf'"{field}": \d+', f'"{field}": {number}', path.read_text(encoding="utf-8"))
    path.write_text(text, encoding="utf-8")
    result = evalpin(repo, "check")
    assert result.returncode == 2
    assert ".evalpin/scores.json" in result.stderr
