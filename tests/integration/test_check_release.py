"""Tests for scripts/check_release.sh, the gate of the release workflow (EG-050)."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the script needs bash")

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_release.sh"

PYPROJECT = """\
[project]
name = "demo"
version = "{version}"

[tool.other]
version = "9.9.9"
"""

CHANGELOG = """\
# Changelog

## [Unreleased]

Nothing yet.

## [0.1.0] - 2027-01-17

### Added

- First release.

- Second item.

## [0.0.1] - 2026-12-01

- Old.
"""

MARKER = '    EVALPIN_VERSION: "{version}" # release version marker\n'


@dataclass
class Repo:
    path: Path
    sha: str


def _git(path: Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603  # fixed argument list, test repo
        ["git", "-C", str(path), *args],  # noqa: S607  # git from PATH
        check=True,
        capture_output=True,
        text=True,
        env=_env(),
    )
    return result.stdout.strip()


def _env(**extra: str) -> dict[str, str]:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": "/nonexistent",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    env.update(extra)
    return env


def make_repo(
    tmp_path: Path,
    *,
    version: str = "0.1.0",
    changelog: str | None = CHANGELOG,
    action: str | None = None,
) -> Repo:
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    (path / "pyproject.toml").write_text(PYPROJECT.format(version=version))
    if changelog is not None:
        (path / "CHANGELOG.md").write_text(changelog)
    if action is not None:
        (path / "action.yml").write_text(action)
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "release")
    return Repo(path, _git(path, "rev-parse", "HEAD"))


def run_script(repo: Repo, *args: str, ref: str = "main") -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603  # fixed argument list, repo script
        ["bash", str(SCRIPT), *args],  # noqa: S607  # bash from PATH
        cwd=repo.path,
        capture_output=True,
        text=True,
        check=False,
        env=_env(RELEASE_MAIN_REF=ref),
    )


def test_happy_path_writes_notes(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 0, result.stderr
    assert (repo.path / "notes.md").read_text() == (
        "### Added\n\n- First release.\n\n- Second item.\n"
    )
    assert "action.yml does not exist" in result.stdout


def test_heading_without_brackets(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, changelog="# C\n\n## 0.1.0\n\nBody line\n")
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 0, result.stderr
    assert (repo.path / "notes.md").read_text() == "Body line\n"


def test_last_section_at_end_of_file(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, changelog="## [0.1.0]\n\n\nOnly\n\n\n")
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 0, result.stderr
    assert (repo.path / "notes.md").read_text() == "Only\n"


@pytest.mark.parametrize("tag", ["v0.1", "v0.1.00", "v0.1.0-rc.1", "V0.1.0", "0.1.0", "v0.1.0+b1"])
def test_bad_tag_format(tmp_path: Path, tag: str) -> None:
    repo = make_repo(tmp_path)
    result = run_script(repo, tag, repo.sha)
    assert result.returncode == 1
    assert "not vX.Y.Z" in result.stderr
    assert not (repo.path / "notes.md").exists()


def test_commit_not_on_main(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    _git(repo.path, "checkout", "-q", "-b", "side")
    (repo.path / "x.txt").write_text("x")
    _git(repo.path, "add", "-A")
    _git(repo.path, "commit", "-q", "-m", "side")
    side = _git(repo.path, "rev-parse", "HEAD")
    result = run_script(repo, "v0.1.0", side)
    assert result.returncode == 1
    assert "is not on main" in result.stderr
    assert not (repo.path / "notes.md").exists()


def test_main_ref_missing(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    result = run_script(repo, "v0.1.0", repo.sha, ref="origin/main")
    assert result.returncode == 1
    assert 'main ref "origin/main" does not exist' in result.stderr


def test_head_is_not_tagged_commit(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo.path / "x.txt").write_text("x")
    _git(repo.path, "add", "-A")
    _git(repo.path, "commit", "-q", "-m", "later")
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 1
    assert "HEAD" in result.stderr
    assert "is not the tagged commit" in result.stderr
    assert "is not on" not in result.stderr


def test_unknown_commit(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    result = run_script(repo, "v0.1.0", "0" * 40)
    assert result.returncode == 1
    assert "does not exist" in result.stderr


def test_pyproject_version_mismatch(tmp_path: Path) -> None:
    # The [tool.other] table has version 9.9.9; only [project] counts.
    repo = make_repo(tmp_path, version="0.1.1")
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 1
    assert 'project.version is "0.1.1"' in result.stderr
    assert not (repo.path / "notes.md").exists()


def test_pyproject_other_table_version_not_used(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, version="0.1.0")
    result = run_script(repo, "v9.9.9", repo.sha)
    assert result.returncode == 1
    assert 'project.version is "0.1.0"' in result.stderr


def test_changelog_missing(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, changelog=None)
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 1
    assert "CHANGELOG.md does not exist" in result.stderr


def test_changelog_section_missing(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, version="0.2.0")
    result = run_script(repo, "v0.2.0", repo.sha)
    assert result.returncode == 1
    assert 'no section "## [0.2.0]"' in result.stderr


def test_changelog_similar_version_is_not_a_match(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, changelog="## [0.1.00]\n\nBody\n\n## 0.1.01\n\nBody\n")
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 1
    assert "no section" in result.stderr


def test_changelog_empty_body(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, changelog="## [0.1.0]\n\n   \n## [0.0.1]\n\nOld\n")
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 1
    assert "is empty" in result.stderr
    assert not (repo.path / "notes.md").exists()


def test_action_yml_matching(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, action="runs:\n  env:\n" + MARKER.format(version="0.1.0"))
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 0, result.stderr
    assert "action.yml marker is 0.1.0" in result.stdout
    assert (repo.path / "notes.md").exists()


def test_action_yml_mismatch(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, action="env:\n" + MARKER.format(version="0.0.9"))
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 1
    assert "action.yml has no line" in result.stderr
    assert not (repo.path / "notes.md").exists()


def test_action_yml_without_marker_comment(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, action='env:\n  EVALPIN_VERSION: "0.1.0"\n')
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 1
    assert "action.yml has no line" in result.stderr


def test_several_failures_reported_together(tmp_path: Path) -> None:
    repo = make_repo(
        tmp_path,
        version="0.3.0",
        changelog="## [0.0.1]\n\nOld\n",
        action="env:\n" + MARKER.format(version="0.0.9"),
    )
    _git(repo.path, "checkout", "-q", "-b", "side")
    (repo.path / "x.txt").write_text("x")
    _git(repo.path, "add", "-A")
    _git(repo.path, "commit", "-q", "-m", "side")
    side = _git(repo.path, "rev-parse", "HEAD")
    result = run_script(repo, "v0.1.0", side)
    assert result.returncode == 1
    assert "is not on main" in result.stderr
    assert 'project.version is "0.3.0"' in result.stderr
    assert "no section" in result.stderr
    assert "action.yml has no line" in result.stderr
    assert not (repo.path / "notes.md").exists()


def test_stale_notes_removed_on_failure(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo.path / "notes.md").write_text("stale")
    result = run_script(repo, "v0.1", repo.sha)
    assert result.returncode == 1
    assert not (repo.path / "notes.md").exists()


@pytest.mark.parametrize("args", [(), ("v0.1.0",), ("v0.1.0", "a", "b")])
def test_wrong_argument_count(tmp_path: Path, args: tuple[str, ...]) -> None:
    repo = make_repo(tmp_path)
    result = run_script(repo, *args)
    assert result.returncode == 2
    assert "usage:" in result.stderr
    assert not (repo.path / "notes.md").exists()


def test_large_changelog_newest_section_first(tmp_path: Path) -> None:
    filler = "".join(f"- old entry {i} with some padding text\n" for i in range(9000))
    changelog = "## [0.1.0]\n\nNew\n\n## [0.0.1]\n\n" + filler
    assert len(changelog) > 256 * 1024
    repo = make_repo(tmp_path, changelog=changelog)
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 0, result.stderr
    assert (repo.path / "notes.md").read_text() == "New\n"


def test_crlf_changelog(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo.path / "CHANGELOG.md").write_bytes(
        b"## [0.1.0]\r\n\r\nBody\r\n\r\n## [0.0.1]\r\n\r\nOld\r\n"
    )
    _git(repo.path, "commit", "-q", "-a", "-m", "crlf")
    result = run_script(repo, "v0.1.0", _git(repo.path, "rev-parse", "HEAD"))
    assert result.returncode == 0, result.stderr
    assert (repo.path / "notes.md").read_bytes() == b"Body\n"


def test_crlf_action_yml(tmp_path: Path) -> None:
    action = "env:\r\n" + MARKER.format(version="0.1.0").replace("\n", "\r\n")
    repo = make_repo(tmp_path)
    (repo.path / "action.yml").write_bytes(action.encode())
    _git(repo.path, "add", "-A")
    _git(repo.path, "commit", "-q", "-m", "action")
    result = run_script(repo, "v0.1.0", _git(repo.path, "rev-parse", "HEAD"))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("heading", ["## [0.1.0]-rc", "## 0.1.0-rc"])
def test_rc_heading_is_not_a_match(tmp_path: Path, heading: str) -> None:
    repo = make_repo(tmp_path, changelog=f"{heading}\n\nBody\n")
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 1
    assert "no section" in result.stderr


def test_dynamic_version_fails(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo.path / "pyproject.toml").write_text('[project]\nname = "demo"\ndynamic = ["version"]\n')
    _git(repo.path, "commit", "-q", "-a", "-m", "dynamic")
    result = run_script(repo, "v0.1.0", _git(repo.path, "rev-parse", "HEAD"))
    assert result.returncode == 1
    assert "cannot read project.version" in result.stderr


def test_annotated_tag_object_id(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    _git(repo.path, "tag", "-a", "v0.1.0", "-m", "x")
    tag_object = _git(repo.path, "rev-parse", "v0.1.0")
    assert tag_object != repo.sha
    result = run_script(repo, "v0.1.0", tag_object)
    assert result.returncode == 0, result.stderr


def test_duplicate_heading_first_wins(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, changelog="## [0.1.0]\n\nFirst\n\n## [0.1.0]\n\nSecond\n")
    result = run_script(repo, "v0.1.0", repo.sha)
    assert result.returncode == 0, result.stderr
    assert (repo.path / "notes.md").read_text() == "First\n"
