"""Tests for evalpin.baseref (#18).

Every test builds real git repositories in tmp_path. No network is used.
Calls to the module under test go through the thin aliases in the block "API" below,
so a rename in the module needs a change in one place.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from typing import TYPE_CHECKING, Any

import pytest

from evalpin import baseref
from evalpin.errors import BaseRefError, ExitCode, error_lines

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

# ------------------------------------------------------------------ API (change here on a rename)
NO_BASE_REF_NOTICE = baseref.NO_BASE_REF_NOTICE
resolve_base_ref = baseref.resolve_base_ref
git_prefix = baseref.git_prefix
missing_base_file_warning = baseref.missing_base_file_warning
ChangedRecording = baseref.ChangedRecording


def read_base_score_file(config_dir: Path, ref: str) -> baseref.BaseScoreFile:
    return baseref.read_base_score_file(config_dir, baseref.resolve_commit(config_dir, ref))


def changed_recordings(config_dir: Path, ref: str) -> list[tuple[str, str]]:
    """Call the module and return (status, path) pairs, to keep the expected values short."""
    base = baseref.resolve_commit(config_dir, ref)
    return [(c.status, c.path) for c in baseref.changed_recordings(config_dir, base)]


# ------------------------------------------------------------------ constants
SUB = "examples/quickstart"
TOP_SCORES = b'{"format_version": 1, "where": "top"}\n'
SUB_SCORES = b'{"format_version": 1, "where": "sub"}\r\n\n'  # CRLF and a blank line: no stripping
OTHER_SCORES = b'{"format_version": 1, "where": "other repository"}\n'


# ------------------------------------------------------------------ git helpers
def _git_env(home: Path, step: int) -> dict[str, str]:
    """Isolated environment for the git commands of the fixtures (not for the code under test)."""
    when = f"2026-01-{step:02d}T12:00:00+0000"
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".xdg"),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Test Author",
        "GIT_AUTHOR_EMAIL": "author@example.invalid",
        "GIT_COMMITTER_NAME": "Test Committer",
        "GIT_COMMITTER_EMAIL": "committer@example.invalid",
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_DATE": when,
    }


def _git(cwd: Path, *argv: str, step: int = 1) -> str:
    """Run git in cwd with the isolated environment. Return stdout."""
    # S603 and S607: the fixtures must call the real git program, and the arguments are literals.
    result = subprocess.run(  # noqa: S603
        ["git", "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false", *argv],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        cwd=cwd,
        env=_git_env(cwd.parent, step),
    )
    return result.stdout


def _write(root: Path, rel: str, data: bytes) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def _commit_all(repo: Path, message: str, step: int) -> str:
    _git(repo, "add", "-A", step=step)
    _git(repo, "commit", "-q", "-m", message, step=step)
    return _git(repo, "rev-parse", "HEAD", step=step).strip()


def _make_repo(
    root: Path,
    *,
    top_scores: bytes | None = TOP_SCORES,
    sub_scores: bytes | None = SUB_SCORES,
) -> Path:
    """Create a repository with one commit on main and the ref origin/main at that commit."""
    root.mkdir(parents=True)
    _git(root, "init", "-q")
    if top_scores is not None:
        _write(root, ".evalpin/scores.json", top_scores)
    if sub_scores is not None:
        _write(root, f"{SUB}/.evalpin/scores.json", sub_scores)
    _write(root, f"{SUB}/evalpin.yaml", b"version: 1\n")
    _write(root, f"{SUB}/.evalpin/recordings/b.json", b"b0\n")
    _write(root, f"{SUB}/.evalpin/recordings/c.json", b"c0\n")
    _write(root, f"{SUB}/.evalpin/recordings/old.json", b"a recording with enough text to match\n")
    _write(root, f"{SUB}/other.json", b"other0\n")
    sha = _commit_all(root, "base", 1)
    # No network: create the remote-tracking ref by hand.
    _git(root, "update-ref", "refs/remotes/origin/main", sha)
    return root


@pytest.fixture(autouse=True)
def _isolated_process_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The git children of the code under test must not read the user's git configuration."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".xdg"))
    (tmp_path / "home").mkdir(exist_ok=True)  # an empty home: no user git config
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return _make_repo(tmp_path / "repo")


@pytest.fixture
def sub_dir(repo: Path) -> Path:
    return repo / SUB


# ------------------------------------------------------------------ 1. resolve_base_ref
@pytest.mark.parametrize(
    ("cli_value", "environ", "expected"),
    [
        pytest.param("origin/dev", {"GITHUB_BASE_REF": "main"}, "origin/dev", id="flag-wins"),
        pytest.param("v1.2", {"GITHUB_BASE_REF": "main"}, "v1.2", id="flag-is-not-prefixed"),
        pytest.param("origin/dev", {}, "origin/dev", id="flag-without-env"),
        pytest.param(None, {"GITHUB_BASE_REF": "main"}, "origin/main", id="env-gives-origin"),
        pytest.param(
            None, {"GITHUB_BASE_REF": "release/1.0"}, "origin/release/1.0", id="env-branch-slash"
        ),
        pytest.param(None, {"GITHUB_BASE_REF": ""}, None, id="empty-env-gives-none"),
        pytest.param(None, {}, None, id="absent-env-gives-none"),
        pytest.param(None, {"GITHUB_HEAD_REF": "feature"}, None, id="other-github-var-ignored"),
    ],
)
def test_resolve_base_ref_by_flag_then_env_then_none(
    cli_value: str | None, environ: Mapping[str, str], expected: str | None
) -> None:
    assert resolve_base_ref(cli_value, environ) == expected


def test_resolve_base_ref_reads_only_the_mapping_not_the_process_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_BASE_REF", "main")
    assert resolve_base_ref(None, {}) is None


def test_no_base_ref_notice_text_is_exact() -> None:
    assert NO_BASE_REF_NOTICE == "no base ref; `max_drop` is not checked"


def test_resolve_base_ref_without_ref_starts_no_git(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No base ref and no git: no comparison, no error (02 5.4 table, last row)."""
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert resolve_base_ref(None, {"GITHUB_BASE_REF": ""}) is None


# ------------------------------------------------------------------ 2. top-level config
def test_git_prefix_is_empty_at_the_repository_top_level(repo: Path) -> None:
    assert git_prefix(repo) == ""


def test_base_score_file_at_the_top_level_has_the_plain_path_and_the_committed_bytes(
    repo: Path,
) -> None:
    result = read_base_score_file(repo, "origin/main")
    assert result.ref == "origin/main"
    assert result.path == ".evalpin/scores.json"
    assert result.content == TOP_SCORES


# ------------------------------------------------------------------ 3. sub-folder config
def test_git_prefix_in_a_sub_folder_ends_with_a_slash(sub_dir: Path) -> None:
    assert git_prefix(sub_dir) == f"{SUB}/"


def test_base_score_file_in_a_sub_folder_is_read_at_the_path_from_the_top_level(
    sub_dir: Path,
) -> None:
    result = read_base_score_file(sub_dir, "origin/main")
    assert result.path == f"{SUB}/.evalpin/scores.json"
    assert result.content == SUB_SCORES
    assert result.content != TOP_SCORES  # a base path from the wrong folder would give these


@pytest.mark.parametrize("cwd_kind", ["repo-root", "config-dir", "outside-any-repo"])
def test_base_path_does_not_depend_on_the_process_cwd(
    cwd_kind: str, repo: Path, sub_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    cwd = {"repo-root": repo, "config-dir": sub_dir, "outside-any-repo": outside}[cwd_kind]
    monkeypatch.chdir(cwd)
    assert git_prefix(sub_dir) == f"{SUB}/"
    result = read_base_score_file(sub_dir, "origin/main")
    assert result.path == f"{SUB}/.evalpin/scores.json"
    assert result.content == SUB_SCORES


def test_base_path_comes_from_the_top_level_even_when_the_cwd_is_another_repository(
    tmp_path: Path, sub_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = _make_repo(tmp_path / "other-repo", sub_scores=OTHER_SCORES)
    monkeypatch.chdir(other / SUB)
    assert read_base_score_file(sub_dir, "origin/main").content == SUB_SCORES


# ------------------------------------------------------------------ 4. file not in the ref
def test_missing_base_score_file_gives_none_content_and_the_path_that_was_looked_up(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path / "no-scores", top_scores=None, sub_scores=None)
    result = read_base_score_file(repo / SUB, "origin/main")
    assert result.ref == "origin/main"
    assert result.path == f"{SUB}/.evalpin/scores.json"
    assert result.content is None


def test_missing_base_score_file_at_the_top_level_gives_none_content(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "no-top-scores", top_scores=None)
    result = read_base_score_file(repo, "origin/main")
    assert result.path == ".evalpin/scores.json"
    assert result.content is None


def test_missing_base_file_warning_text_is_exact() -> None:
    text = missing_base_file_warning("examples/quickstart/.evalpin/scores.json", "origin/main")
    assert text == (
        "no base score file at examples/quickstart/.evalpin/scores.json on origin/main;"
        " `max_drop` and a weaker gate are not checked"
    )


def test_a_file_in_the_work_tree_but_not_in_the_ref_is_still_missing(repo: Path) -> None:
    """The base file comes from the ref, never from the work tree."""
    _git(repo, "rm", "-q", "--cached", f"{SUB}/.evalpin/scores.json")
    _git(repo, "commit", "-q", "-m", "remove scores from the index only", step=2)
    _write(repo, f"{SUB}/.evalpin/scores.json", SUB_SCORES)  # on disk again, untracked
    # origin/main still has the file. HEAD has not. Read HEAD.
    result = read_base_score_file(repo / SUB, "HEAD")
    assert result.content is None


# ------------------------------------------------------------------ 5. shallow clone
def _make_shallow_clone(tmp_path: Path) -> Path:
    origin = _make_repo(tmp_path / "origin")
    _git(origin, "checkout", "-q", "-b", "feature", step=2)
    _write(origin, "feature.txt", b"feature\n")
    _commit_all(origin, "feature work", 2)
    clone = tmp_path / "clone"
    # `git clone` runs in tmp_path. The file:// form makes --depth work. No network.
    _git(tmp_path, "clone", "-q", "--depth=1", "--branch", "feature", origin.as_uri(), str(clone))
    return clone


def test_shallow_clone_without_the_base_branch_raises_with_the_fetch_depth_fix_and_the_command(
    tmp_path: Path,
) -> None:
    clone = _make_shallow_clone(tmp_path)
    with pytest.raises(BaseRefError) as excinfo:
        read_base_score_file(clone, "origin/main")
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR
    # The exact text, in the error-line form.
    assert error_lines(excinfo.value) == [
        "error: base ref `origin/main` not found. Use `actions/checkout` with `fetch-depth: 0`,"
        " or run: git fetch --no-tags --depth=1 origin +refs/heads/main:refs/remotes/origin/main"
    ]


def test_shallow_clone_fetch_command_uses_the_branch_of_the_ref(tmp_path: Path) -> None:
    clone = _make_shallow_clone(tmp_path)
    with pytest.raises(BaseRefError) as excinfo:
        read_base_score_file(clone, "origin/release/1.0")
    text = "\n".join(error_lines(excinfo.value))
    assert (
        "git fetch --no-tags --depth=1 origin"
        " +refs/heads/release/1.0:refs/remotes/origin/release/1.0" in text
    )


def test_shallow_clone_control_the_checked_out_branch_ref_resolves(tmp_path: Path) -> None:
    """Control for the test above: the clone is valid and origin/feature is there."""
    clone = _make_shallow_clone(tmp_path)
    result = read_base_score_file(clone, "origin/feature")
    assert result.path == ".evalpin/scores.json"
    assert result.content == TOP_SCORES


# ------------------------------------------------------------------ 6. other refs that do not resolve
def test_unresolved_ref_that_is_not_origin_branch_says_not_found_without_a_fetch_hint(
    repo: Path,
) -> None:
    with pytest.raises(BaseRefError) as excinfo:
        read_base_score_file(repo, "v9.9")
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR
    text = "\n".join(error_lines(excinfo.value))
    assert text == "error: base ref `v9.9` not found. Check the value of --base-ref."
    assert "git fetch" not in text
    assert "fetch-depth" not in text


# ------------------------------------------------------------------ 7. not a git repository
@pytest.mark.parametrize("call", ["git_prefix", "read_base_score_file"])
def test_config_dir_outside_a_git_repository_raises_with_the_git_message(
    call: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LC_ALL", "C")  # git messages in English
    # The code under test removes GIT_CEILING_DIRECTORIES too, so tmp_path must be outside a repo.
    plain = tmp_path / "plain"
    plain.mkdir()
    calls: dict[str, Callable[[], object]] = {
        "git_prefix": lambda: git_prefix(plain),
        "read_base_score_file": lambda: read_base_score_file(plain, "origin/main"),
    }
    with pytest.raises(BaseRefError) as excinfo:
        calls[call]()
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR
    assert int(excinfo.value.exit_code) == 2
    assert "not a git repository" in "\n".join(error_lines(excinfo.value))


# ------------------------------------------------------------------ 8. git is not installed
@pytest.mark.parametrize("call", ["git_prefix", "read_base_score_file", "changed_recordings"])
def test_git_missing_from_path_raises_base_ref_error(
    call: str, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    calls: dict[str, Callable[[], object]] = {
        "git_prefix": lambda: git_prefix(repo),
        "read_base_score_file": lambda: read_base_score_file(repo, "origin/main"),
        "changed_recordings": lambda: changed_recordings(repo, "origin/main"),
    }
    with pytest.raises(BaseRefError) as excinfo:
        calls[call]()
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR
    assert "git" in "\n".join(error_lines(excinfo.value))


# ------------------------------------------------------------------ 9. changed recordings
def _change_recordings(repo: Path) -> None:
    """On top of the base commit: M b, D c, A d, rename old -> renamed, plus files outside."""
    rec = f"{SUB}/.evalpin/recordings"
    _write(repo, f"{rec}/b.json", b"b1 changed\n")
    (repo / rec / "c.json").unlink()
    _write(repo, f"{rec}/d.json", b"d1 new\n")
    _git(repo, "mv", f"{rec}/old.json", f"{rec}/renamed.json")
    _write(repo, f"{SUB}/other.json", b"other1 changed, outside recordings\n")
    _write(repo, f"{SUB}/.evalpin/scores.json", b"scores changed, outside recordings\n")
    _write(repo, ".evalpin/recordings/top.json", b"top-level recording, other prefix\n")
    _commit_all(repo, "change recordings", 2)


def test_changed_recordings_lists_status_and_repo_relative_path_sorted_by_path(
    repo: Path, sub_dir: Path
) -> None:
    _change_recordings(repo)
    rec = f"{SUB}/.evalpin/recordings"
    expected = [
        ("M", f"{rec}/b.json"),
        ("D", f"{rec}/c.json"),
        ("A", f"{rec}/d.json"),
        ("D", f"{rec}/old.json"),  # --no-renames: a rename is D + A
        ("A", f"{rec}/renamed.json"),
    ]
    assert changed_recordings(sub_dir, "origin/main") == expected


def test_changed_recordings_ignores_changes_outside_the_recordings_folder_of_the_config(
    repo: Path, sub_dir: Path
) -> None:
    _write(repo, f"{SUB}/other.json", b"other1\n")
    _write(repo, f"{SUB}/.evalpin/scores.json", b"changed\n")
    _write(repo, ".evalpin/recordings/top.json", b"belongs to the top-level config\n")
    _commit_all(repo, "outside only", 2)
    assert changed_recordings(sub_dir, "origin/main") == []


def test_changed_recordings_is_empty_when_nothing_changed(sub_dir: Path) -> None:
    assert changed_recordings(sub_dir, "origin/main") == []


def test_changed_recordings_at_the_top_level_uses_the_top_level_prefix(repo: Path) -> None:
    _write(repo, ".evalpin/recordings/top.json", b"new top recording\n")
    _write(repo, f"{SUB}/.evalpin/recordings/b.json", b"belongs to the sub-folder config\n")
    _commit_all(repo, "top recording", 2)
    assert changed_recordings(repo, "origin/main") == [("A", ".evalpin/recordings/top.json")]


def test_changed_recordings_is_the_same_when_the_cwd_is_elsewhere(
    repo: Path, sub_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _change_recordings(repo)
    expected = changed_recordings(sub_dir, "origin/main")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert changed_recordings(sub_dir, "origin/main") == expected
    assert len(expected) == 5


def test_changed_recordings_with_a_ref_that_does_not_resolve_raises(sub_dir: Path) -> None:
    with pytest.raises(BaseRefError):
        changed_recordings(sub_dir, "v9.9")


def test_changed_recordings_keeps_a_space_in_the_file_name(repo: Path, sub_dir: Path) -> None:
    _write(repo, f"{SUB}/.evalpin/recordings/with space.json", b"x\n")
    _commit_all(repo, "space", 2)
    assert changed_recordings(sub_dir, "origin/main") == [
        ("A", f"{SUB}/.evalpin/recordings/with space.json")
    ]


def test_changed_recordings_ignores_the_temporary_file_of_a_write_that_stopped(
    repo: Path, sub_dir: Path
) -> None:
    folder = f"{SUB}/.evalpin/recordings"
    _write(repo, f"{folder}/qa/.q-001.json.0123456789abcdef.tmp", b"{")
    _write(repo, f"{folder}/.hidden/x.json", b"{}")  # only the name of the file counts
    _commit_all(repo, "a file that a write left", 2)
    assert changed_recordings(sub_dir, "origin/main") == [("A", f"{folder}/.hidden/x.json")]


def test_changed_recordings_gives_the_real_name_for_a_non_ascii_file(
    repo: Path, sub_dir: Path
) -> None:
    """Beyond the spec: git quotes non-ASCII names unless core.quotepath=false or -z is used."""
    _write(repo, f"{SUB}/.evalpin/recordings/café.json", b"x\n")
    _commit_all(repo, "non-ascii", 2)
    assert changed_recordings(sub_dir, "origin/main") == [
        ("A", f"{SUB}/.evalpin/recordings/café.json")
    ]


# ------------------------------------------------------------------ 9b. files that git does not track
def test_a_new_recording_counts_as_added_before_git_add(repo: Path, sub_dir: Path) -> None:
    rec = f"{SUB}/.evalpin/recordings"
    _write(repo, f"{rec}/qa/new.json", b"n\n")
    _write(repo, f"{rec}/été/with space.json", b"n\n")
    _write(repo, f"{rec}/b.json", b"b1\n")
    (repo / rec / "old.json").rename(repo / rec / "renamed.json")
    _write(repo, ".evalpin/recordings/top.json", b"belongs to the top-level config\n")
    _write(repo, f"{SUB}/new.json", b"not a recording\n")
    expected = [
        ("M", f"{rec}/b.json"),
        ("D", f"{rec}/old.json"),
        ("A", f"{rec}/qa/new.json"),
        ("A", f"{rec}/renamed.json"),
        ("A", f"{rec}/été/with space.json"),
    ]
    assert changed_recordings(sub_dir, "origin/main") == expected
    _git(repo, "add", "-A")
    assert changed_recordings(sub_dir, "origin/main") == expected
    _commit_all(repo, "the same files", 2)
    assert changed_recordings(sub_dir, "origin/main") == expected


def test_a_new_file_that_is_no_recording_for_git_does_not_count(repo: Path, sub_dir: Path) -> None:
    rec = f"{SUB}/.evalpin/recordings"
    _write(repo, ".gitignore", b"ignored.json\n")
    _write(repo, f"{rec}/qa/ignored.json", b"git add leaves this out\n")
    _write(repo, f"{rec}/qa/.q-1.json.0123456789abcdef.tmp", b"{")
    _write(repo, f"{rec}/qa/.hidden.json", b"{}")
    _write(repo, f"{rec}/qa/notes.txt", b"x\n")
    _write(repo, f"{rec}/inner/z.json", b"{}")
    _git(repo / rec / "inner", "init", "-q")  # git lists only the folder: inner/
    assert changed_recordings(sub_dir, "origin/main") == []


def test_a_recording_that_only_the_index_lost_is_in_the_list_one_time(
    repo: Path, sub_dir: Path
) -> None:
    _git(repo, "rm", "-q", "--cached", f"{SUB}/.evalpin/recordings/b.json")
    assert changed_recordings(sub_dir, "origin/main") == [
        ("D", f"{SUB}/.evalpin/recordings/b.json")
    ]


def test_a_suite_limits_the_new_recordings_too(repo: Path, sub_dir: Path) -> None:
    rec = f"{SUB}/.evalpin/recordings"
    for suite in ("a", "a-b", "[a]"):
        _write(repo, f"{rec}/{suite}/x.json", b"n\n")
    base = baseref.resolve_commit(sub_dir, "origin/main")

    def paths(*suites: str) -> list[str]:
        return [c.project_path for c in baseref.changed_recordings(sub_dir, base, suites)]

    assert paths("a") == [".evalpin/recordings/a/x.json"]
    assert paths("[a]") == [".evalpin/recordings/[a]/x.json"]  # a name, and not a pattern
    assert paths("none") == []


# ------------------------------------------------------------------ 10. GIT_* variables in the parent
@pytest.mark.parametrize(
    "names",
    [("GIT_DIR",), ("GIT_DIR", "GIT_WORK_TREE"), ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")],
    ids=["git-dir", "git-dir-and-work-tree", "git-dir-work-tree-index"],
)
def test_git_variables_in_the_parent_environment_do_not_change_the_result(
    names: tuple[str, ...],
    repo: Path,
    sub_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _change_recordings(repo)
    before_prefix = git_prefix(sub_dir)
    before_file = read_base_score_file(sub_dir, "origin/main")
    before_changes = changed_recordings(sub_dir, "origin/main")

    other = _make_repo(tmp_path / "other-repo", sub_scores=OTHER_SCORES)
    values = {
        "GIT_DIR": str(other / ".git"),
        "GIT_WORK_TREE": str(other),
        "GIT_INDEX_FILE": str(other / ".git" / "index"),
    }
    for name in names:
        monkeypatch.setenv(name, values[name])

    assert git_prefix(sub_dir) == before_prefix == f"{SUB}/"
    assert read_base_score_file(sub_dir, "origin/main") == before_file
    assert before_file.content == SUB_SCORES
    assert changed_recordings(sub_dir, "origin/main") == before_changes


def test_a_git_dir_that_points_nowhere_does_not_break_the_calls(
    sub_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "does-not-exist"))
    assert git_prefix(sub_dir) == f"{SUB}/"
    assert read_base_score_file(sub_dir, "origin/main").content == SUB_SCORES


# ------------------------------------------------------------------ 11. "/" separators
def test_paths_never_contain_a_backslash(repo: Path, sub_dir: Path) -> None:
    _change_recordings(repo)
    prefix = git_prefix(sub_dir)
    result = read_base_score_file(sub_dir, "origin/main")
    changes = changed_recordings(sub_dir, "origin/main")
    assert "\\" not in prefix
    assert "\\" not in result.path
    assert result.path == prefix + ".evalpin/scores.json"
    assert changes
    assert all("\\" not in path and path.startswith(prefix) for _, path in changes)


# ------------------------------------------------------------------ 12. result types
def test_changed_recordings_returns_a_tuple_of_changed_recording_values(
    repo: Path, sub_dir: Path
) -> None:
    _change_recordings(repo)
    base = baseref.resolve_commit(sub_dir, "origin/main")
    result = baseref.changed_recordings(sub_dir, base)
    assert isinstance(result, tuple)
    assert result[0] == ChangedRecording(status="M", path=f"{SUB}/.evalpin/recordings/b.json")
    assert [c.path for c in result] == sorted(c.path for c in result)


# ------------------------------------------------------------------ 13. refused refs, no git call
@pytest.fixture
def git_must_not_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        pytest.fail("git was started")

    monkeypatch.setattr("evalpin.baseref.subprocess.run", fail)


@pytest.mark.parametrize("ref", ["", "   ", "-x", "--output=/tmp/x"])
@pytest.mark.parametrize("call", ["read_base_score_file", "changed_recordings"])
@pytest.mark.usefixtures("git_must_not_run")
def test_a_ref_that_is_empty_or_looks_like_an_option_is_refused_before_git_runs(
    call: str, ref: str, tmp_path: Path
) -> None:
    calls: dict[str, Callable[[], object]] = {
        "read_base_score_file": lambda: read_base_score_file(tmp_path, ref),
        "changed_recordings": lambda: changed_recordings(tmp_path, ref),
    }
    with pytest.raises(BaseRefError) as excinfo:
        calls[call]()
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR
    text = "\n".join(error_lines(excinfo.value))
    assert f"base ref `{ref}` is not valid" in text


# ------------------------------------------------------------------ 14. timeout, env, bytes, errors
def test_a_git_timeout_raises_base_ref_error(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(*_args: object, **_kwargs: object) -> None:
        raise subprocess.TimeoutExpired(cmd="git", timeout=60)

    monkeypatch.setattr("evalpin.baseref.subprocess.run", slow)
    with pytest.raises(BaseRefError) as excinfo:
        git_prefix(repo)
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR
    assert "did not finish" in "\n".join(error_lines(excinfo.value))


def test_the_child_has_no_git_variable_from_the_parent_and_no_prompt_and_no_stdin(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_run = subprocess.run
    calls: list[dict[str, object]] = []

    def spy(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append({"args": args, **kwargs})
        return real_run(args, **kwargs)  # type: ignore[no-any-return,call-overload]

    monkeypatch.setenv("GIT_DIR", str(repo / "nowhere"))
    monkeypatch.setenv("GIT_INDEX_FILE", "x")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "1")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "https")
    monkeypatch.setenv("KEEP_ME", "yes")
    monkeypatch.setattr("evalpin.baseref.subprocess.run", spy)
    read_base_score_file(repo, "origin/main")
    # show-prefix, the refs, the commit, HEAD, ls-tree, cat-file
    assert len(calls) == 6
    for call in calls:
        env = call["env"]
        assert isinstance(env, dict)
        assert {k: v for k, v in env.items() if k.startswith("GIT_")} == {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "fetch.bundleURI",
            "GIT_CONFIG_VALUE_0": "",
        }
        assert env["KEEP_ME"] == "yes"
        assert call["stdin"] == subprocess.DEVNULL
        assert call["check"] is False
        assert call["timeout"] == 60  # a git that waits must not stop CI for hours
        args = call["args"]
        assert isinstance(args, list)
        assert args[0] == "git"


def test_the_base_file_keeps_crlf_and_trailing_bytes_unchanged(sub_dir: Path) -> None:
    result = read_base_score_file(sub_dir, "origin/main")
    assert result.content == b'{"format_version": 1, "where": "sub"}\r\n\n'


def test_a_git_failure_gives_base_ref_error_with_the_git_message(repo: Path, sub_dir: Path) -> None:
    """The score path is a directory in the ref: cat-file fails, and the error shows git's text."""
    _git(repo, "rm", "-q", "-r", "--cached", f"{SUB}/.evalpin/scores.json")
    (repo / SUB / ".evalpin" / "scores.json").unlink()
    _write(repo, f"{SUB}/.evalpin/scores.json/inner.txt", b"x\n")
    _commit_all(repo, "scores.json is a directory", 2)
    with pytest.raises(BaseRefError) as excinfo:
        read_base_score_file(sub_dir, "HEAD")
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR
    assert excinfo.value.why  # git's own text, not empty


def test_a_config_dir_that_does_not_exist_is_not_reported_as_a_missing_git(
    tmp_path: Path,
) -> None:
    with pytest.raises(BaseRefError) as excinfo:
        git_prefix(tmp_path / "missing")
    text = "\n".join(error_lines(excinfo.value))
    assert "not found" in text
    assert "not installed" not in text


# ------------------------------------------------------------------ 15. review fixes
@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not permit this file name")
def test_a_config_dir_that_starts_with_a_colon_is_not_read_as_pathspec_magic(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path / "colon-repo")
    committed = b'{"format_version": 1, "where": "colon"}\n'
    _write(repo, ":x/y/.evalpin/scores.json", committed)
    _commit_all(repo, "colon dir", 2)
    result = read_base_score_file(repo / ":x" / "y", "HEAD")
    assert result.path == ":x/y/.evalpin/scores.json"
    assert result.content == committed


def test_diff_relative_in_the_git_config_does_not_change_the_paths(
    repo: Path, sub_dir: Path
) -> None:
    _git(repo, "config", "diff.relative", "true")
    _change_recordings(repo)
    paths = [path for _, path in changed_recordings(sub_dir, "origin/main")]
    assert len(paths) == 5
    assert all(path.startswith(f"{SUB}/.evalpin/recordings/") for path in paths)


@pytest.mark.parametrize("call", ["git_prefix", "read_base_score_file", "changed_recordings"])
def test_a_config_path_that_is_a_file_raises_base_ref_error(call: str, tmp_path: Path) -> None:
    a_file = tmp_path / "scores.json"
    a_file.write_bytes(b"{}\n")
    calls: dict[str, Callable[[], object]] = {
        "git_prefix": lambda: git_prefix(a_file),
        "read_base_score_file": lambda: read_base_score_file(a_file, "origin/main"),
        "changed_recordings": lambda: changed_recordings(a_file, "origin/main"),
    }
    with pytest.raises(BaseRefError) as excinfo:
        calls[call]()
    text = "\n".join(error_lines(excinfo.value))
    assert "not found" in text
    assert "not installed" not in text


def test_an_os_error_when_git_starts_gives_base_ref_error(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("permission denied: " + "x" * 500)

    monkeypatch.setattr("evalpin.baseref.subprocess.run", denied)
    with pytest.raises(BaseRefError) as excinfo:
        git_prefix(repo)
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR
    assert excinfo.value.what == "git could not start"
    assert excinfo.value.why is not None
    assert excinfo.value.why == ("permission denied: " + "x" * 500)[:200]
    assert excinfo.value.fix == "Check that git is installed and that evalpin can run it."


def test_a_diff_output_with_an_odd_field_count_gives_base_ref_error(
    sub_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = baseref._run_git

    def odd(
        config_dir: Path, args: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        if args[0] == "diff":
            return subprocess.CompletedProcess(args, 0, stdout=b"M\0a\0X\0", stderr=b"")
        return real(config_dir, args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("evalpin.baseref._run_git", odd)
    with pytest.raises(BaseRefError) as excinfo:
        changed_recordings(sub_dir, "origin/main")
    assert error_lines(excinfo.value) == [
        "error: git diff gave output that evalpin cannot read."
        " Run the git diff command by hand to see the problem."
    ]


@pytest.mark.parametrize(
    "ref", ["origin/main^", "origin/main^{tree}", "origin/a;touch x", "origin/a b"]
)
def test_a_bad_branch_text_gets_no_fetch_hint(ref: str, repo: Path) -> None:
    with pytest.raises(BaseRefError) as excinfo:
        read_base_score_file(repo, ref)
    assert error_lines(excinfo.value) == [
        f"error: base ref `{ref}` not found. Check the value of --base-ref."
    ]


@pytest.mark.parametrize("branch", ["a..b", "a//b", "/a", ".a", "a/", "a.", "a.lock", ""], ids=repr)
def test_branch_names_that_break_the_conservative_rule_get_no_fetch_hint(
    branch: str, repo: Path
) -> None:
    with pytest.raises(BaseRefError) as excinfo:
        read_base_score_file(repo, f"origin/{branch}")
    assert "git fetch" not in "\n".join(error_lines(excinfo.value))


def test_a_branch_with_a_slash_still_gets_the_fetch_hint(repo: Path) -> None:
    with pytest.raises(BaseRefError) as excinfo:
        read_base_score_file(repo, "origin/release/1.0")
    assert error_lines(excinfo.value) == [
        "error: base ref `origin/release/1.0` not found. Use `actions/checkout` with"
        " `fetch-depth: 0`, or run: git fetch --no-tags --depth=1 origin"
        " +refs/heads/release/1.0:refs/remotes/origin/release/1.0"
    ]


def test_each_git_failure_has_its_own_fix_text(repo: Path, sub_dir: Path, tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(BaseRefError) as excinfo:
        git_prefix(plain)
    assert excinfo.value.fix == "Run evalpin in a git repository."
    _git(repo, "rm", "-q", "-r", "--cached", f"{SUB}/.evalpin/scores.json")
    (repo / SUB / ".evalpin" / "scores.json").unlink()
    _write(repo, f"{SUB}/.evalpin/scores.json/inner.txt", b"x\n")
    _commit_all(repo, "scores.json is a directory", 2)
    with pytest.raises(BaseRefError) as excinfo:
        read_base_score_file(sub_dir, "HEAD")
    assert excinfo.value.fix == (
        "Check that the base ref and the repository are complete, for example with: git fsck"
    )


# ------------------------------------------------------------------ 16. one name, more meanings
def _next_commit(repo: Path, text: bytes = b"next\n") -> str:
    """Commit a change on top of the base. Return the commit id."""
    _write(repo, "next.txt", text)
    return _commit_all(repo, "next", 2)


def _resolve_error(repo: Path, ref: str) -> str:
    with pytest.raises(BaseRefError) as excinfo:
        baseref.resolve_commit(repo, ref)
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR
    return "\n".join(error_lines(excinfo.value))


def test_origin_branch_is_only_the_remote_branch(repo: Path) -> None:
    base = _git(repo, "rev-parse", "HEAD").strip()
    head = _next_commit(repo)
    for rival in ("refs/origin/main", "refs/tags/origin/main", "refs/heads/origin/main"):
        _git(repo, "update-ref", rival, head)
    _git(repo, "update-ref", "refs/tags/refs/remotes/origin/main", head)
    _git(repo, "update-ref", "refs/tags/remotes/origin/main", head)
    for ref in ("origin/main", "remotes/origin/main", "refs/remotes/origin/main"):
        assert baseref.resolve_commit(repo, ref) == baseref.BaseCommit(ref, base, "", is_head=False)
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    for ref in ("origin/main", "remotes/origin/main", "refs/remotes/origin/main"):
        error = _resolve_error(repo, ref)
        assert f"base ref `{ref}` not found" in error
        assert error.endswith("+refs/heads/main:refs/remotes/origin/main")


def test_a_branch_below_the_name_is_not_the_branch(repo: Path) -> None:
    """for-each-ref takes a name also as a folder and as a pattern."""
    _git(repo, "update-ref", "refs/remotes/origin/release/1.0", "HEAD")
    for ref in ("origin/release", "origin/*", "origin/", "refs/heads", "refs/heads/*"):
        assert f"base ref `{ref}` not found" in _resolve_error(repo, ref)


def test_a_suffix_goes_to_the_remote_branch(repo: Path) -> None:
    base = _git(repo, "rev-parse", "HEAD").strip()
    head = _next_commit(repo)
    _git(repo, "update-ref", "refs/remotes/origin/main", head)
    _git(repo, "update-ref", "refs/tags/origin/main", base)
    assert baseref.resolve_commit(repo, "origin/main~1").commit == base
    assert baseref.resolve_commit(repo, "origin/main^0").commit == head


@pytest.mark.parametrize("same_commit", [False, True])
def test_a_tag_and_a_branch_with_one_name_are_refused(repo: Path, same_commit: bool) -> None:
    base = _git(repo, "rev-parse", "HEAD").strip()
    head = _next_commit(repo)
    _git(repo, "update-ref", "refs/heads/v1", base)
    _git(repo, "update-ref", "refs/tags/v1", base if same_commit else head)
    assert _resolve_error(repo, "v1") == (
        "error: base ref `v1` is ambiguous. In this repository, `v1` can be refs/tags/v1 or"
        " refs/heads/v1. Use one full name: --base-ref refs/tags/v1 or --base-ref refs/heads/v1"
    )
    assert "--base-ref refs/heads/v1~1" in _resolve_error(repo, "v1~1")
    assert baseref.resolve_commit(repo, "refs/heads/v1").commit == base
    assert baseref.resolve_commit(repo, "heads/v1").commit == base


def test_the_git_configuration_cannot_hide_an_ambiguous_name(repo: Path) -> None:
    _git(repo, "config", "core.warnAmbiguousRefs", "false")
    _git(repo, "tag", "main")
    assert "`main` is ambiguous" in _resolve_error(repo, "main")


@pytest.mark.parametrize("ref", ["upstream/main", "upstream"])
def test_a_tag_with_the_name_of_another_remote_is_refused(repo: Path, ref: str) -> None:
    _git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    _git(repo, "symbolic-ref", "refs/remotes/upstream/HEAD", "refs/remotes/upstream/main")
    assert baseref.resolve_commit(repo, ref).ref == ref
    _git(repo, "tag", ref)
    assert "is ambiguous" in _resolve_error(repo, ref)


@pytest.mark.parametrize("form", ["{}", "v1.0-3-g{}"], ids=["short-id", "describe"])
def test_a_tag_with_the_name_of_a_short_commit_id_is_refused(repo: Path, form: str) -> None:
    """git takes the tag first, and it prints no warning for a short id."""
    base = _git(repo, "rev-parse", "HEAD").strip()
    head = _next_commit(repo)
    name = form.format(base[:10])
    assert baseref.resolve_commit(repo, name).commit == base
    _git(repo, "tag", name, head)
    assert _resolve_error(repo, name).endswith(
        f"Use one full name: --base-ref refs/tags/{name} or --base-ref {base}"
    )


def test_a_tag_whose_name_is_the_short_id_of_a_file_is_not_ambiguous(repo: Path) -> None:
    """A file is not a commit, so the name has one meaning. A name in hexadecimal is also fine."""
    blob = _git(repo, "rev-parse", "HEAD:.evalpin/scores.json").strip()[:10]
    head = _next_commit(repo)
    for name in (blob, "deadbeef"):
        _git(repo, "tag", name, head)
        assert baseref.resolve_commit(repo, name).commit == head


def test_a_full_commit_id_is_always_that_commit(repo: Path) -> None:
    base = _git(repo, "rev-parse", "HEAD").strip()
    head = _next_commit(repo)
    _git(repo, "update-ref", f"refs/tags/{base}", head)
    assert baseref.resolve_commit(repo, base).commit == base


def test_a_tag_with_the_name_of_a_special_ref_is_refused(repo: Path) -> None:
    """`git fetch origin main` and then `--base-ref FETCH_HEAD` is a usual way to get the base."""
    base = _git(repo, "rev-parse", "HEAD").strip()
    head = _next_commit(repo)
    _git(repo, "fetch", "-q", ".", "refs/remotes/origin/main")
    assert baseref.resolve_commit(repo, "FETCH_HEAD").commit == base
    _git(repo, "update-ref", "refs/tags/FETCH_HEAD", head)
    assert f"refs/tags/FETCH_HEAD or {base}" in _resolve_error(repo, "FETCH_HEAD")


def test_forms_with_no_ref_name_and_the_upstream_form_resolve(repo: Path) -> None:
    base = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "config", "branch.main.remote", "origin")
    _git(repo, "config", "branch.main.merge", "refs/heads/main")
    _git(repo, "config", "remote.origin.url", "https://example.invalid/x")
    _git(repo, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    _next_commit(repo)
    for ref in ("@{upstream}", "main@{upstream}", "HEAD~1", "@~1"):
        assert baseref.resolve_commit(repo, ref).commit == base


def test_same_commit_notice_text_is_exact() -> None:
    assert baseref.same_commit_notice("origin/main") == (
        "base ref `origin/main` is the same commit as HEAD; only uncommitted changes are compared"
    )


@pytest.mark.parametrize("digits", [4, 41, 63, 65])
def test_a_tag_with_a_long_or_short_name_in_hexadecimal_resolves(repo: Path, digits: int) -> None:
    for name in ("0" * digits, f"v1-3-g{'0' * digits}"):
        assert f"base ref `{name}` not found" in _resolve_error(repo, name)
        _git(repo, "tag", name)
        assert baseref.resolve_commit(repo, name).is_head is True


def test_is_head_tells_if_the_base_is_the_commit_of_head(repo: Path, sub_dir: Path) -> None:
    for ref in ("HEAD", "origin/main", "main"):
        assert baseref.resolve_commit(sub_dir, ref).is_head is True
    _next_commit(repo)
    assert baseref.resolve_commit(sub_dir, "origin/main").is_head is False
    _git(repo, "checkout", "-q", "--orphan", "empty")  # HEAD has no commit
    assert baseref.resolve_commit(sub_dir, "origin/main").is_head is False


def test_changed_files_gives_only_the_named_files(repo: Path, sub_dir: Path) -> None:
    _write(repo, f"{SUB}/cases/a.jsonl", b"x\n")
    _write(repo, f"{SUB}/cases/b.jsonl", b"x\n")
    _write(repo, "cases/a.jsonl", b"x\n")
    _commit_all(repo, "cases", 2)
    base = baseref.resolve_commit(sub_dir, "origin/main")
    assert baseref.changed_files(sub_dir, base, ["cases/a.jsonl"]) == (f"{SUB}/cases/a.jsonl",)
    assert baseref.changed_files(sub_dir, base, ["cases/*"]) == ()
    assert baseref.changed_files(sub_dir, base, []) == ()


# ------------------------------------------------------------------ the files of the base
def _base(repo: Path, folder: Path) -> baseref.BaseCommit:
    _commit_all(repo, "files", 2)
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    return baseref.resolve_commit(folder, "origin/main")


def test_base_files_are_the_committed_bytes_and_not_those_of_the_work_tree(
    repo: Path, sub_dir: Path
) -> None:
    folder = ".evalpin/recordings/qa"
    contents = {
        f"{folder}/a.json": b"line\r\nno line break at the end",
        f"{folder}/b.json": b"",
        f"{folder}/c.json": b"\x00\xff\n\n",
        f"{folder}/same-as-a.json": b"line\r\nno line break at the end",
        ".evalpin/recordings/tone/t.json": b"tone\n",
    }
    for name, data in contents.items():
        _write(sub_dir, name, data)
    base = _base(repo, sub_dir)
    for name in contents:
        _write(sub_dir, name, b"changed")
    assert baseref.read_base_files(sub_dir, base, list(contents)) == contents
    one = f"{folder}/c.json"
    assert baseref.read_base_files(sub_dir, base, [one]) == {one: contents[one]}


def test_a_file_that_is_not_a_regular_file_in_the_base_is_left_out(
    repo: Path, sub_dir: Path
) -> None:
    folder = sub_dir / ".evalpin/recordings/qa"
    _write(sub_dir, ".evalpin/recordings/qa/dir.json/x", b"x")
    (folder / "link.json").symlink_to("/etc/passwd")
    base = _base(repo, sub_dir)
    names = [f".evalpin/recordings/qa/{name}.json" for name in ("dir", "link", "not-there")]
    assert baseref.read_base_files(sub_dir, base, names) == {}


def test_a_folder_of_the_base_gives_its_regular_files_that_are_wanted(
    repo: Path, sub_dir: Path
) -> None:
    folder = ".evalpin/recordings/qa"
    for name in ("a.tone.json", "b.tone.json", "a.json", "below/c.tone.json"):
        _write(sub_dir, f"{folder}/{name}", name.encode())
    (sub_dir / folder / "link.tone.json").symlink_to("/etc/passwd")
    base = _base(repo, sub_dir)
    _write(sub_dir, f"{folder}/a.tone.json", b"changed later")
    found = baseref.read_base_folder(sub_dir, base, folder, lambda name: "tone" in name)
    assert found == {"a.tone.json": b"a.tone.json", "b.tone.json": b"b.tone.json"}
    assert baseref.read_base_folder(sub_dir, base, f"{folder}-other", lambda _name: True) == {}


@pytest.mark.skipif(sys.platform != "linux", reason="the system does not permit this folder name")
def test_a_project_folder_with_a_name_that_is_not_utf_8(repo: Path) -> None:
    """git gives the bytes of the folder, and they must go back into git with no change."""
    folder = repo / os.fsdecode(b"caf\xe9")
    _write(folder, ".evalpin/scores.json", b"scores")
    _write(folder, ".evalpin/recordings/qa/a.json", b"a")
    base = _base(repo, folder)
    assert os.fsencode(base.prefix) == b"caf\xe9/"
    assert baseref.read_base_score_file(folder, base).content == b"scores"
    recordings = ".evalpin/recordings/qa"
    assert baseref.list_base_folder(folder, base, recordings) == ["a.json"]
    assert baseref.read_base_folder(folder, base, recordings, lambda _name: True) == {
        "a.json": b"a"
    }
    file = f"{recordings}/a.json"
    assert baseref.read_base_files(folder, base, [file]) == {file: b"a"}


def test_no_base_file_starts_no_git(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = baseref.resolve_commit(repo, "origin/main")
    monkeypatch.setattr("evalpin.baseref.subprocess.run", None)
    assert baseref.read_base_files(repo, base, []) == {}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not permit this file name")
def test_git_gets_no_name_of_a_file_on_its_standard_input(
    repo: Path, sub_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = ".evalpin/recordings/qa/a\nHEAD.json"
    _write(sub_dir, name, b"text")
    base = _base(repo, sub_dir)
    real, given = subprocess.run, []

    def spy(args: list[str], **kwargs: Any) -> object:
        given.append(kwargs.get("input"))
        return real(args, **kwargs)

    monkeypatch.setattr("evalpin.baseref.subprocess.run", spy)
    assert baseref.read_base_files(sub_dir, base, [name]) == {name: b"text"}
    (data,) = [item for item in given if item is not None]
    assert re.fullmatch(rb"[0-9a-f]{40}\n", data)


def test_an_object_that_git_does_not_have_is_left_out() -> None:
    output = b"aa blob 3\nx\ny\nbb missing\ncc blob 0\n\n"
    assert baseref._batch_contents(output) == {b"aa": b"x\ny", b"cc": b""}


def test_list_base_folder_has_the_regular_files_of_one_folder_only(repo: Path) -> None:
    folder = "project/.evalpin/recordings/qa"
    for name in ("q-1.json", "q-2.json", "sub/q-3.json"):
        _write(repo, f"{folder}/{name}", b"{}")
    _write(repo, "project/.evalpin/recordings/qa-2/q-4.json", b"{}")
    (repo / folder / "q-5.json").symlink_to("q-1.json")
    commit = _commit_all(repo, "recordings", 7)
    (repo / folder / "q-2.json").unlink()  # the commit counts, and not the worktree
    base = baseref.resolve_commit(repo / "project", commit)
    names = baseref.list_base_folder(repo / "project", base, ".evalpin/recordings/qa")
    assert names == ["q-1.json", "q-2.json"]
    assert baseref.list_base_folder(repo / "project", base, ".evalpin/recordings/no") == []


@pytest.mark.parametrize("sub", ["", "project"])
def test_read_base_files_reads_a_file_that_is_in_no_folder(repo: Path, sub: str) -> None:
    root = repo / sub
    for name in ("c.jsonl", "cases/c.jsonl", "c.jsonl.old/x"):
        _write(root, name, name.encode())
    commit = _commit_all(repo, "cases", 7)
    base = baseref.resolve_commit(root, commit)
    files = ["c.jsonl", "cases/c.jsonl", "no.jsonl"]
    found = baseref.read_base_files(root, base, files)
    assert found == {"c.jsonl": b"c.jsonl", "cases/c.jsonl": b"cases/c.jsonl"}
