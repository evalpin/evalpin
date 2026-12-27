"""A link in the path of the config must not lead to a file outside the git checkout."""

from __future__ import annotations

from pathlib import Path

import pytest

from evalpin.config import load_project
from evalpin.errors import ConfigError

NAME = "evalpin.yaml"
CONFIG = """\
version: 1
providers:
  demo: {type: fake}
suites:
  - name: qa
    provider: demo
    model: m
    prompt: p.yaml
    cases: c.jsonl
    graders: [{id: g, type: exact}]
"""
# YAML 1.1 reads this number as an octal number, so an error for the file shows the value.
OUTSIDE = "version: 1\nvalue: 0123456\n"


def make_project(root: Path) -> None:
    root.mkdir(parents=True)
    (root / NAME).write_text(CONFIG, encoding="utf-8")
    (root / "p.yaml").write_text("messages: [{role: user, content: hi}]\n", encoding="utf-8")
    (root / "c.jsonl").write_text('{"id": "a", "vars": {}, "expected": "x"}\n', encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """The folder ``evals`` of a checkout, with no config file."""
    make_project(tmp_path / "repo/evals")
    (tmp_path / "repo/evals" / NAME).rename(tmp_path / "repo/shared.yaml")
    (tmp_path / "repo/.git").mkdir()  # only the name is important here
    (tmp_path / "outside.yaml").write_text(OUTSIDE, encoding="utf-8")
    return tmp_path / "repo/evals"


def error_of(config: Path | str) -> str:
    with pytest.raises(ConfigError) as exc_info:
        load_project(Path(config))
    (line,) = exc_info.value.lines()
    return line


def refused(config: Path | str) -> bool:
    return error_of(config) == (
        f"error: {Path(config).as_posix()}: the path has a symbolic link that leaves the git checkout. "
        "Use a file in the checkout."
    )


@pytest.mark.parametrize("target", ["../../outside.yaml", "link", "/nowhere/x.yaml", "absolute"])
def test_a_link_out_of_the_checkout_is_refused(
    project: Path, tmp_path: Path, target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    (project / "link").symlink_to(Path("../../outside.yaml"))  # a link to a link
    absolute = target == "absolute"
    (project / NAME).symlink_to(tmp_path / "outside.yaml" if absolute else target)
    (tmp_path / "alias").symlink_to(Path("repo/evals"))  # a link of the user into the checkout
    assert refused(project / NAME)
    assert refused(tmp_path / "alias" / NAME)
    monkeypatch.chdir(tmp_path / "repo")
    assert refused(f"evals/{NAME}")
    assert refused(f"evals/../evals/{NAME}")
    monkeypatch.chdir(project)
    assert refused(NAME)


def test_a_link_into_another_checkout_is_refused(project: Path, tmp_path: Path) -> None:
    (tmp_path / "repo2/.git").mkdir(parents=True)
    (tmp_path / "repo2" / NAME).write_text(CONFIG, encoding="utf-8")
    (project / NAME).symlink_to(tmp_path / "repo2" / NAME)
    assert refused(project / NAME)


def test_a_link_in_a_worktree_is_refused(project: Path) -> None:
    """In a worktree or a submodule, ``.git`` is a file."""
    (project.parent / ".git").rmdir()
    (project.parent / ".git").write_text("gitdir: /x\n", encoding="utf-8")
    (project / NAME).symlink_to(Path("../../outside.yaml"))
    assert refused(project / NAME)


@pytest.mark.parametrize("folder", ["theirs", "a/theirs", "in/theirs", "theirs/../evals"])
def test_a_folder_that_is_a_link_out_of_the_checkout_is_refused(
    project: Path, tmp_path: Path, folder: str
) -> None:
    make_project(tmp_path / "other/evals")
    repo = project.parent
    (repo / "a").mkdir()
    (repo / "in").symlink_to("a")  # this link stays in the checkout, and the next one does not
    (repo / "theirs").symlink_to(Path("../other/evals"))
    (repo / "a/theirs").symlink_to(Path("../../other/evals"))
    assert refused(f"{repo}/{folder}/{NAME}")


def test_a_folder_that_is_a_link_in_the_checkout_works(project: Path) -> None:
    (project.parent / "shared.yaml").rename(project / NAME)
    (project.parent / "alias").symlink_to("evals")
    assert load_project(project.parent / "alias" / NAME).loaded.root == project.parent / "alias"


def test_a_path_that_leaves_the_checkout_with_no_link_works(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_project(tmp_path / "other/evals")
    (tmp_path / "theirs").symlink_to("other")  # a link of the user
    monkeypatch.chdir(project)
    load_project(Path(f"../../theirs/evals/{NAME}"))


def test_the_nearest_checkout_counts(project: Path, tmp_path: Path) -> None:
    """The home folder can be a checkout too, and its other files are not a part of the project."""
    (tmp_path / ".git").mkdir()
    (project / NAME).symlink_to(Path("../../outside.yaml"))
    assert refused(project / NAME)


def test_a_link_to_a_file_in_the_same_checkout_works(project: Path) -> None:
    (project / NAME).symlink_to(Path("../shared.yaml"))
    loaded = load_project(project / NAME).loaded
    assert loaded.root == project


def test_a_link_that_is_not_in_a_checkout_works(project: Path, tmp_path: Path) -> None:
    """This link belongs to the user. Its target can be in a checkout."""
    make_project(tmp_path / "other")
    (tmp_path / "other" / NAME).unlink()
    (tmp_path / "other" / NAME).symlink_to(project.parent / "shared.yaml")
    assert load_project(tmp_path / "other" / NAME).loaded.root == tmp_path / "other"


def test_a_link_to_itself_and_a_long_name_are_one_error(project: Path) -> None:
    (project / NAME).symlink_to(NAME)
    assert "cannot be read" in error_of(project / NAME)
    assert "cannot be read" in error_of(project / ("x" * 300))
