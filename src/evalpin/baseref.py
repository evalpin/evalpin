"""Base ref resolution, the base score file, and the changed recordings (02 section 5.4).

This is the only module of the package that starts a child process. It starts only `git`, with a
fixed argument list. Every git call goes through `_run_git`. The child environment has no
`GIT_*` variable from the parent, and git never asks for a prompt.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from evalpin.errors import BaseRefError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

NO_BASE_REF_NOTICE: Final = "no base ref; only `min` is checked"

_ORIGIN: Final = "origin/"
_SCORES_PATH: Final = ".evalpin/scores.json"
_RECORDINGS_PATH: Final = ".evalpin/recordings/"
_TIMEOUT_SECONDS: Final = 60
_STDERR_LIMIT: Final = 200
_REPO_FIX: Final = (
    "Check that the base ref and the repository are complete, for example with: git fsck"
)
_NO_REPOSITORY: Final = "not a git repository"
_NO_REPOSITORY_FIX: Final = "Run evalpin in a git repository."
_CAUSE_FIX: Final = "Correct the cause that git gives, then run evalpin again."
_BRANCH_CHARS: Final = re.compile(r"[A-Za-z0-9._/-]+")


@dataclass(frozen=True, slots=True)
class BaseScoreFile:
    """The base score file. `content` is None when the ref resolves but the path is not in it."""

    ref: str
    path: str
    content: bytes | None


@dataclass(frozen=True, slots=True)
class ChangedRecording:
    """One changed recording file. `path` is relative to the repository top level."""

    status: str
    path: str


def resolve_base_ref(cli_value: str | None, environ: Mapping[str, str]) -> str | None:
    """Return the base ref: the flag, else `origin/$GITHUB_BASE_REF`, else None. Runs no git."""
    if cli_value is not None:
        return cli_value
    branch = environ.get("GITHUB_BASE_REF", "")
    if branch:
        return f"{_ORIGIN}{branch}"
    return None


def missing_base_file_warning(path: str, ref: str) -> str:
    """Return the warning for a ref that has no score file at the path."""
    return f"no base score file at {path} on {ref}; only `min` is checked"


def _child_env() -> dict[str, str]:
    """Return the parent environment without any GIT_* variable, and with no git prompt.

    ``LC_ALL=C`` gives English messages, so ``git_prefix`` can find the case "no repository".
    """
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    return env


def _text(data: bytes) -> str:
    """Decode git output that goes back into git arguments. It must round-trip to the same bytes."""
    return data.decode("utf-8", errors="surrogateescape")


def _display(data: bytes) -> str:
    """Decode git output that is only shown to the user. A bad byte becomes U+FFFD."""
    return data.decode("utf-8", errors="replace")


def _run_git(
    config_dir: Path, args: list[str], *, fix: str, ok_codes: tuple[int, ...] = (0,)
) -> subprocess.CompletedProcess[bytes]:
    """Run `git <args>` in config_dir. Return the result if its exit code is in ok_codes."""
    if not config_dir.is_dir():
        raise BaseRefError(
            f"config directory {config_dir} not found",
            why="evalpin runs git in the config directory",
            fix="Check the path of the config file.",
        )
    try:
        # S603: fixed argument list; baseref.py is the only module that starts a process.
        # S607: git is found on PATH on purpose.
        result = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=config_dir,
            env=_child_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as exc:
        raise BaseRefError(
            "git is not installed",
            why="A base ref needs git, and evalpin could not start the `git` program",
            fix="Install git and put it on PATH, or run without a base ref.",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise BaseRefError(
            f"git did not finish in {_TIMEOUT_SECONDS} seconds",
            why=f"evalpin stopped the command `git {args[0]}`",
            fix="Check the repository, then run evalpin again.",
        ) from exc
    except OSError as exc:
        raise BaseRefError(
            "git could not start",
            why=str(exc)[:_STDERR_LIMIT],
            fix="Check that git is installed and that evalpin can run it.",
        ) from exc
    if result.returncode not in ok_codes:
        stderr = _display(result.stderr).strip()[:_STDERR_LIMIT]
        raise BaseRefError(
            f"git {args[0]} failed with exit code {result.returncode}",
            why=stderr or None,
            fix=fix,
        )
    return result


def _is_plain_branch(branch: str) -> bool:
    """Return True if the text is safe as a branch name in a refspec and in a shell command."""
    return (
        _BRANCH_CHARS.fullmatch(branch) is not None
        and ".." not in branch
        and "//" not in branch
        and not branch.startswith(("/", "."))
        and not branch.endswith(("/", ".", ".lock"))
    )


def _check_ref_form(ref: str) -> None:
    """Refuse a ref that is empty or could be read as a git option. No git runs before this."""
    if not ref.strip() or ref.startswith("-"):
        raise BaseRefError(
            f"base ref `{ref}` is not valid",
            why="A base ref must not be empty and must not start with `-`",
            fix="Give a branch, a tag, or a commit, for example: --base-ref origin/main",
        )


def git_prefix(config_dir: Path) -> str:
    """Return `git rev-parse --show-prefix` for config_dir: "" at the top, else "a/b/"."""
    try:
        result = _run_git(config_dir, ["rev-parse", "--show-prefix"], fix=_CAUSE_FIX)
    except BaseRefError as exc:
        if exc.why is not None and _NO_REPOSITORY in exc.why:
            raise BaseRefError(exc.what, why=exc.why, fix=_NO_REPOSITORY_FIX) from exc
        raise
    # Not _display: the prefix goes back into git arguments and must keep its exact bytes.
    return _text(result.stdout).removesuffix("\n")


def _resolve_commit(config_dir: Path, ref: str) -> str:
    """Return the commit id of the ref, or raise BaseRefError."""
    _check_ref_form(ref)
    result = _run_git(
        config_dir,
        ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        ok_codes=(0, 1),
        fix="Check the git repository.",
    )
    commit = _text(result.stdout).strip()
    if result.returncode == 0 and commit:
        return commit
    branch = ref[len(_ORIGIN) :]
    if ref.startswith(_ORIGIN) and _is_plain_branch(branch):
        # The text of 02 section 5.4. The fix ends with the command, with no period.
        raise BaseRefError(
            f"base ref `{ref}` not found",
            fix=(
                "Use `actions/checkout` with `fetch-depth: 0`, or run: "
                f"git fetch --no-tags --depth=1 origin "
                f"+refs/heads/{branch}:refs/remotes/origin/{branch}"
            ),
        )
    # 02 section 5.4: for a ref that is not origin/<branch>, say only that it is not found.
    raise BaseRefError(f"base ref `{ref}` not found", fix="Check the value of --base-ref.")


def read_base_score_file(config_dir: Path, ref: str) -> BaseScoreFile:
    """Read `<prefix>.evalpin/scores.json` from the ref. `content` is None if it is not there."""
    _check_ref_form(ref)
    path = f"{git_prefix(config_dir)}{_SCORES_PATH}"
    commit = _resolve_commit(config_dir, ref)
    # `:(top,literal)` stops a path that starts with ":" from being read as pathspec magic.
    listing = _run_git(
        config_dir,
        ["ls-tree", "--full-tree", "--name-only", "-z", commit, "--", f":(top,literal){path}"],
        fix=_REPO_FIX,
    )
    # Compare bytes, not decoded text: a path with a non-UTF-8 byte must still match itself.
    wanted = path.encode("utf-8", errors="surrogateescape")
    if wanted not in listing.stdout.split(b"\0"):
        return BaseScoreFile(ref=ref, path=path, content=None)
    blob = _run_git(config_dir, ["cat-file", "blob", f"{commit}:{path}"], fix=_REPO_FIX)
    return BaseScoreFile(ref=ref, path=path, content=blob.stdout)


def changed_recordings(
    config_dir: Path, ref: str, suites: Sequence[str] = ()
) -> tuple[ChangedRecording, ...]:
    """Return the recordings that changed between the ref and the work tree, sorted by path.

    ``suites`` limits the list to the folders of these suites. Empty means all recordings.
    """
    _check_ref_form(ref)
    prefix = git_prefix(config_dir)
    commit = _resolve_commit(config_dir, ref)
    # A pathspec is relative to the top level, so it does not depend on config_dir.
    folder = f":(top,literal){prefix}{_RECORDINGS_PATH}"
    pathspecs = [f"{folder}{suite}/" for suite in suites] or [folder]
    result = _run_git(
        config_dir,
        ["diff", "--name-status", "--no-renames", "--no-relative", "-z", commit, "--", *pathspecs],
        fix="Check the git repository.",
    )
    fields = _display(result.stdout).split("\0")[:-1]
    if len(fields) % 2:
        raise BaseRefError(
            "git diff gave output that evalpin cannot read",
            fix="Run the git diff command by hand to see the problem.",
        )
    changes = [
        ChangedRecording(status=status, path=path)
        for status, path in zip(fields[0::2], fields[1::2], strict=True)
    ]
    return tuple(sorted(changes, key=lambda change: change.path))
