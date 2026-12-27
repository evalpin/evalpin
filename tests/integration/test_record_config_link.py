"""The links in ``--config`` that a pull request can add.

``record`` never writes into a folder behind one. ``check`` and ``record`` never read a config
outside the checkout through one.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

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
CONFIG_FILE = "evalpin.yaml"


def evalpin(cwd: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_"))}
    result = subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-m", "evalpin", *argv],
        cwd=cwd,
        env=clean,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert "Traceback" not in result.stderr
    return result


def make_project(root: Path) -> None:
    """Write a project that has no recordings yet."""
    root.mkdir(parents=True)
    (root / CONFIG_FILE).write_text(CONFIG, encoding="utf-8")
    (root / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: hello}\n", encoding="utf-8"
    )
    (root / "cases.jsonl").write_text(
        '{"id": "q-1", "vars": {}, "expected": "ok"}\n', encoding="utf-8"
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A checkout with a project in ``evals``. ``tmp_path/other/evals`` is a project of the user."""
    make_project(tmp_path / "repo/evals")
    make_project(tmp_path / "other/evals")
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "repo/.git").mkdir()  # only the name is important here
    return tmp_path / "repo"


def replace_by_link(path: Path, target: str) -> None:
    path.rename(path.parent.parent / "moved")
    path.symlink_to(Path(target))  # Windows does not follow a target with "/"


def refused(result: subprocess.CompletedProcess[str], config: str, link: Path) -> None:
    assert (result.returncode, result.stdout) == (2, "")
    assert result.stderr == (
        f"error: cannot record with the config {Path(config).as_posix()}. {link.as_posix()} is a symbolic link, and a pull "
        "request can add such a link. Use a path with no link.\n"
    )


def recorded(project: Path) -> bool:
    return (project / ".evalpin/recordings/qa/q-1.json").exists()


@pytest.mark.parametrize("target", ["../other/evals", "../nowhere"])
def test_a_config_folder_that_is_a_link_is_refused(repo: Path, tmp_path: Path, target: str) -> None:
    replace_by_link(repo / "evals", target)
    before = sorted(tmp_path.rglob("*"))
    for cwd, config in (
        (repo, f"evals/{CONFIG_FILE}"),
        (repo, f"../repo/evals/{CONFIG_FILE}"),
        (tmp_path, f"repo/evals/{CONFIG_FILE}"),
        (tmp_path / "elsewhere", str(repo / "evals" / CONFIG_FILE)),
    ):
        refused(evalpin(cwd, "record", "--config", config), config, repo / "evals")
    assert sorted(tmp_path.rglob("*")) == before


def test_a_link_in_place_of_a_folder_above_the_config_folder_is_refused(
    repo: Path, tmp_path: Path
) -> None:
    (repo / "a").symlink_to(Path("../other"))
    config = f"a/evals/{CONFIG_FILE}"
    refused(evalpin(repo, "record", "--config", config), config, repo / "a")
    assert not recorded(tmp_path / "other/evals")


def test_a_link_of_the_user_does_not_open_a_link_in_the_checkout(
    repo: Path, tmp_path: Path
) -> None:
    replace_by_link(repo / "evals", "../other/evals")
    (tmp_path / "alias").symlink_to("repo")
    config = f"alias/evals/{CONFIG_FILE}"
    refused(evalpin(tmp_path, "record", "--config", config), config, repo / "evals")
    assert not recorded(tmp_path / "other/evals")


def test_links_of_the_user_outside_the_checkout_work(repo: Path, tmp_path: Path) -> None:
    (tmp_path / "alias").symlink_to("repo")
    (tmp_path / "direct").symlink_to(repo / "evals")
    (tmp_path / "theirs").symlink_to("other")
    for cwd, config in (
        (tmp_path, "alias/evals"),
        (tmp_path, "direct"),
        (tmp_path / "elsewhere", str(tmp_path / "alias/evals")),
        (tmp_path / "alias", "evals"),
        (tmp_path / "direct", "."),
        (repo, "../alias/evals"),
        (repo, "evals/../evals"),
    ):
        result = evalpin(cwd, "record", "--config", f"{config}/{CONFIG_FILE}")
        assert (result.returncode, result.stderr) == (0, ""), config
    assert recorded(repo / "evals")
    result = evalpin(repo, "record", "--config", f"../theirs/evals/{CONFIG_FILE}")
    assert (result.returncode, result.stderr) == (0, "")
    assert recorded(tmp_path / "other/evals")


def test_a_loop_of_links_through_the_checkout_is_exit_2(repo: Path, tmp_path: Path) -> None:
    """The link goes into the checkout, out of it, and to itself."""
    (tmp_path / "loop").symlink_to(Path("repo/../loop"))
    for cwd, folder in ((tmp_path, "loop"), (repo, "../loop"), (repo, str(tmp_path / "loop"))):
        result = evalpin(cwd, "record", "--config", f"{folder}/{CONFIG_FILE}")
        assert (result.returncode, result.stdout) == (2, "")
        assert result.stderr == (
            f"error: cannot follow the path {Path(folder).as_posix()}. It leaves a git checkout more than 40 times, "
            "for example because of a loop of symbolic links. Use a path with no link.\n"
        )


def test_a_path_that_leaves_the_checkout_many_times(repo: Path, tmp_path: Path) -> None:
    """A path with no loop works. At the limit, ``record`` stops and does not skip the check."""
    config = "../repo/" * 40 + f"evals/{CONFIG_FILE}"
    result = evalpin(repo, "record", "--config", config)
    assert (result.returncode, result.stderr) == (0, "")
    assert evalpin(repo, "record", "--config", f"../repo/{config}").returncode == 2
    replace_by_link(repo / "evals", "../other/evals")
    for count in (40, 41, 200):
        config = "../repo/" * count + f"evals/{CONFIG_FILE}"
        assert evalpin(repo, "record", "--config", config).returncode == 2
    assert not recorded(tmp_path / "other/evals")


def test_links_that_stay_in_the_checkout_work(repo: Path) -> None:
    """``check`` writes nothing there. A link of the file does not move the folder of the config."""
    (repo / "evals" / CONFIG_FILE).rename(repo / "shared.yaml")
    (repo / "evals" / CONFIG_FILE).symlink_to(Path("../shared.yaml"))
    config = f"evals/{CONFIG_FILE}"
    assert evalpin(repo, "record", "--config", config).returncode == 0
    assert recorded(repo / "evals")
    (repo / "alias").symlink_to("evals")
    assert evalpin(repo, "check", "--config", f"alias/{CONFIG_FILE}").returncode == 0


def test_check_refuses_a_config_folder_that_is_a_link_out_of_the_checkout(
    repo: Path, tmp_path: Path
) -> None:
    """The project there is valid and has its recordings, so only the link stops the run."""
    assert evalpin(tmp_path / "other/evals", "record").returncode == 0
    (repo / "theirs").symlink_to(Path("../other/evals"))
    config = f"theirs/{CONFIG_FILE}"
    result = evalpin(repo, "check", "--config", config)
    assert (result.returncode, result.stdout) == (2, "")
    assert result.stderr == (
        f"error: {config}: the path has a symbolic link that leaves the git checkout. "
        "Use a file in the checkout.\n"
    )


@pytest.mark.parametrize("command", ["check", "record"])
def test_a_config_file_that_is_a_link_out_of_the_checkout_is_refused(
    repo: Path, tmp_path: Path, command: str
) -> None:
    """The file is valid, so only the rule for the link stops the run. More: test_config_link.py."""
    file = repo / "evals" / CONFIG_FILE
    file.rename(tmp_path / "outside.yaml")
    file.symlink_to(Path("../../outside.yaml"))
    result = evalpin(repo, command, "--config", f"evals/{CONFIG_FILE}")
    assert (result.returncode, result.stdout) == (2, "")
    assert result.stderr == (
        f"error: evals/{CONFIG_FILE}: the path has a symbolic link that leaves the git checkout. "
        "Use a file in the checkout.\n"
    )
    assert not recorded(repo / "evals")
