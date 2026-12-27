"""``check`` never gets an object from a remote, also not in a partial clone (#19).

In a partial clone, git gets a missing object from the remote when a command reads it. The remote
of these tests is a local folder with a ``file://`` URL, so no test opens a socket.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest

from evalpin import baseref
from evalpin.errors import BaseRefError, error_lines, exit_code
from evalpin.run_check import run_check
from evalpin.run_record import run_record

if TYPE_CHECKING:
    from pathlib import Path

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
      - {id: exact-answer, type: exact, gate: {max_drop: 0.1}}
"""
COMMAND = "git fetch --refetch --no-filter origin"
# The text of git is between the two parts. It is different in each version of git.
ERROR_START = "error: git cannot read the base commit in this partial clone. git "
ERROR_END = (
    "). A clone that was made with a filter does not have all objects, and `check` does not use "
    "the network. Use a clone with no filter: in `actions/checkout`, remove `filter` and "
    "`sparse-checkout`. Or run: " + COMMAND
)


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))


def git(cwd: Path, *argv: str) -> str:
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
    return subprocess.run(  # noqa: S603
        ["git", *identity, "-c", "init.defaultBranch=main", *argv],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def record(root: Path, *expected: str) -> None:
    """Write one case for each expected text. Each reply is ``ok``."""
    rows = [{"id": f"q-{n}", "vars": {}, "expected": text} for n, text in enumerate(expected)]
    (root / "cases.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), "utf-8")
    run_record(
        config=root / "evalpin.yaml",
        suites=(),
        max_cost=None,
        max_calls=None,
        emit=lambda _event: None,
        environ={},
    )
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", "change")


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    """The branch ``main`` has the score 1.0000, and the branch ``pr`` has 0.5000."""
    root = tmp_path / "remote"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "uploadpack.allowFilter", "true")
    (root / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
    (root / "prompt.yaml").write_text("messages: [{role: user, content: hi}]\n", encoding="utf-8")
    record(root, "ok", "ok")
    git(root, "switch", "-q", "-c", "pr")
    record(root, "ok", "no")
    return root


def clone(remote: Path, *options: str) -> Path:
    target = remote.parent / "clone"
    git(remote.parent, "clone", "-q", "-b", "pr", *options, f"file://{remote}", str(target))
    return target


def missing_objects(repo: Path) -> int:
    listing = git(repo, "rev-list", "--objects", "--all", "--missing=print")
    return sum(line.startswith("?") for line in listing.splitlines())


def check(root: Path) -> tuple[int, list[str]]:
    lines: list[str] = []
    findings = run_check(
        config=root / "evalpin.yaml",
        suites=(),
        base_ref="origin/main",
        report_md=None,
        emit=lines.append,
        environ={},
    )
    return int(exit_code(findings)), lines


def check_error(root: Path) -> str:
    """Run ``check``. It must stop with the message for a partial clone. Return the message."""
    with pytest.raises(BaseRefError) as info:
        check(root)
    assert info.value.exit_code == 2
    (line,) = error_lines(info.value)
    assert line.startswith(ERROR_START)
    assert line.endswith(ERROR_END)
    assert " failed with exit code 128 (" in line
    assert "fatal: " in line
    return line


DROP = "FAIL   qa/exact-answer  0.5000  1.0000  0.9000  -       0.1000"


@pytest.fixture(params=["all variables", "a git with no GIT_NO_LAZY_FETCH"])
def _git_version(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """An old git ignores ``GIT_NO_LAZY_FETCH``. The other variables must be sufficient then."""
    if request.param != "all variables":
        monkeypatch.delitem(baseref._NO_NETWORK, "GIT_NO_LAZY_FETCH")


@pytest.mark.usefixtures("_git_version")
@pytest.mark.parametrize("what", ["blob:none", "tree:0"])
def test_a_missing_object_is_exit_2_and_is_not_fetched(remote: Path, what: str) -> None:
    root = clone(remote, f"--filter={what}")
    before = missing_objects(root)
    assert before > 0
    check_error(root)
    assert missing_objects(root) == before


@pytest.mark.usefixtures("_git_version")
def test_a_missing_folder_is_not_an_empty_list_of_changes(remote: Path) -> None:
    """The score file is in the clone, but the list of the base recordings is not."""
    record(remote, "ok", "no", "ok")  # one more recording, so the folder is different
    root = clone(remote, "--filter=tree:3")  # 3 levels: not the files in recordings/qa
    assert check_error(root).startswith(f"{ERROR_START}diff failed ")


def test_a_filter_of_fetch_also_makes_a_partial_clone(remote: Path) -> None:
    """``actions/checkout`` does not run ``git clone``. It runs ``git fetch`` with the filter."""
    root = remote.parent / "fetched"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "remote", "add", "origin", f"file://{remote}")
    git(root, "fetch", "-q", "--filter=blob:none", "origin")
    git(root, "switch", "-q", "pr")
    check_error(root)


def test_the_same_failure_in_a_full_clone_keeps_its_message(remote: Path) -> None:
    root = clone(remote)
    score_file = git(root, "rev-parse", "origin/main:.evalpin/scores.json").strip()
    pack = next((root / ".git/objects/pack").glob("*.pack"))
    loose = remote / ".git/objects"
    for path in (root / ".git/objects/pack").iterdir():
        path.chmod(0o600)  # Windows does not delete a read-only file
        path.unlink()
    assert not pack.exists()
    shutil.copytree(loose, root / ".git/objects", dirs_exist_ok=True)
    blob = root / ".git/objects" / score_file[:2] / score_file[2:]
    blob.chmod(0o600)
    blob.unlink()
    with pytest.raises(BaseRefError) as info:
        check(root)
    assert info.value.what == "git cat-file failed with exit code 128"
    assert info.value.fix == (
        "Check that the base ref and the repository are complete, for example with: git fsck"
    )


@pytest.mark.parametrize("depth", [(), ("--depth=1", "--no-single-branch")])
@pytest.mark.parametrize("what", ["blob:none", "tree:0"])
def test_the_command_of_the_message_works(remote: Path, what: str, depth: tuple[str, ...]) -> None:
    root = clone(remote, f"--filter={what}", *depth)
    command = check_error(root).partition("Or run: ")[2]
    assert command == COMMAND
    git(root, *command.split()[1:])
    code, lines = check(root)
    assert (code, lines[3]) == (1, DROP)


@pytest.mark.usefixtures("_git_version")
def test_a_protocol_setting_of_the_user_does_not_open_the_network(
    remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = clone(remote, "--filter=blob:none")
    for scope in ("--global", "--local"):
        git(root, "config", scope, "protocol.allow", "always")
        git(root, "config", scope, "protocol.file.allow", "always")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file:https:ssh")
    monkeypatch.setenv("GIT_NO_LAZY_FETCH", "0")
    before = missing_objects(root)
    check_error(root)
    assert missing_objects(root) == before


@pytest.mark.usefixtures("_git_version")
def test_a_bundle_uri_does_not_give_the_object(remote: Path) -> None:
    """A git with ``fetch.bundleURI`` reads it before it looks at the permitted protocols."""
    root = clone(remote, "--filter=blob:none")
    bundle = remote.parent / "all.bundle"
    git(remote, "bundle", "create", "-q", str(bundle), "--all")
    git(root, "config", "fetch.bundleURI", f"file://{bundle}")
    before = missing_objects(root)
    check_error(root)
    assert missing_objects(root) == before


def test_a_partial_clone_that_has_the_base_files_works(remote: Path) -> None:
    git(remote, "switch", "-q", "-c", "same", "main")
    root = clone(remote, "--filter=blob:none", "-b", "same")
    assert missing_objects(root) > 0
    code, lines = check(root)
    assert code == 0
    assert lines[3] == "PASS   qa/exact-answer  1.0000  1.0000  0.9000  -       0.1000"


def test_a_commit_that_is_not_in_the_clone_is_not_fetched(remote: Path) -> None:
    root = clone(remote, "--filter=blob:none")
    git(remote, "commit", "-q", "--allow-empty", "-m", "later")
    commit = git(remote, "rev-parse", "HEAD").strip()
    with pytest.raises(BaseRefError, match="not found"):
        run_check(
            config=root / "evalpin.yaml",
            suites=(),
            base_ref=commit,
            report_md=None,
            emit=lambda _event: None,
            environ={},
        )


@pytest.mark.parametrize("kind", ["usual", "shallow", "worktree", "alternates"])
def test_other_clones_do_not_change(remote: Path, kind: str) -> None:
    if kind == "shallow":
        root = clone(remote, "--depth=1", "--no-single-branch")
        assert git(root, "rev-parse", "--is-shallow-repository") == "true\n"
    elif kind == "alternates":
        root = remote.parent / "shared"
        git(remote.parent, "clone", "-q", "--shared", "-b", "pr", str(remote), str(root))
        assert (root / ".git/objects/info/alternates").is_file()
    else:
        root = clone(remote)
    if kind == "worktree":
        git(root, "worktree", "add", "-q", "--detach", str(remote.parent / "tree"), "origin/pr")
        root = remote.parent / "tree"
        assert (root / ".git").is_file()
    code, lines = check(root)
    assert code == 1
    assert lines[0] == "evalpin check  1 suite, 2 cases, base origin/main"
    assert lines[3:5] == [
        DROP,
        "       over max_drop: dropped 0.5000 from origin/main, the limit is 0.1000",
    ]
    assert [line for line in lines if line.startswith(("notice: ", "warning: "))] == [
        "notice: cases file changed: cases.jsonl"
    ]
    assert lines[-1] == "result: exit 1 GATE_FAILED (1 over max_drop)"


def test_a_problem_with_the_git_config_keeps_the_first_error(
    remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = clone(remote, "--filter=blob:none")
    monkeypatch.setattr(baseref, "_PARTIAL_CLONE_KEYS", "(")  # git config fails
    with pytest.raises(BaseRefError, match="git cat-file failed with exit code 128"):
        check(root)
