"""Base ref resolution, the base score file, and the changed recordings.

This is the only module of the package that starts a child process. It starts only `git`, with a
fixed argument list. Every git call goes through `_run_git`. The child environment has no
`GIT_*` variable from the parent, and git never asks for a prompt. No git child uses the network,
also not in a partial clone, where git gets a missing object from the remote by default.

`resolve_commit` finds the commit of the base ref one time, and all reads use that commit. It does
not let git select between two refs with one name: each person who can push a tag could then
replace the base branch.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from evalpin.errors import BaseRefError, redact

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence
    from pathlib import Path

NO_BASE_REF_NOTICE: Final = "no base ref; `max_drop` is not checked"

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
# git sets at least one of these when it makes a partial clone.
_PARTIAL_CLONE_KEYS: Final = (
    r"^(extensions\.partialclone|remote\..*\.(promisor|partialclonefilter))$"
)
_NO_NETWORK: Final = {
    # No protocol is permitted. This variable has priority over each `protocol.*` setting.
    "GIT_ALLOW_PROTOCOL": "",
    # Do not start a fetch for a missing object. A git from before May 2024 ignores this.
    "GIT_NO_LAZY_FETCH": "1",
    # Such a git can read `fetch.bundleURI` before it looks at the permitted protocols. The empty
    # value replaces the setting of the user.
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "fetch.bundleURI",
    "GIT_CONFIG_VALUE_0": "",
}
_BRANCH_CHARS: Final = re.compile(r"[A-Za-z0-9._/-]+")
_SUFFIX: Final = re.compile(r"[~^:]|@\{")  # no ref name has one of these
_FULL_ID: Final = re.compile(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}")
# Also the form of `git describe`. No id has more than 64 digits, and a new git aborts on more.
_SHORT_ID: Final = re.compile(r"(?:.*-g)?([0-9a-fA-F]{4,64})")


@dataclass(frozen=True, slots=True)
class BaseCommit:
    """The commit of the base ref. Every read of the base uses it, so all reads agree.

    `ref` is the text for messages. `prefix` is the result of `git_prefix`. `is_head` is True if
    HEAD is the same commit, so only changes that are not committed can differ from the base.
    """

    ref: str
    commit: str
    prefix: str
    is_head: bool


@dataclass(frozen=True, slots=True)
class BaseScoreFile:
    """The base score file. `content` is None when the ref resolves but the path is not in it."""

    ref: str
    path: str
    content: bytes | None


@dataclass(frozen=True, slots=True)
class ChangedRecording:
    """One changed recording file. `path` is relative to the repository top level.

    `prefix` is the folder of the config in the repository: "" at the top, else "a/b/".
    """

    status: str
    path: str
    prefix: str = field(default="", compare=False)

    @property
    def project_path(self) -> str:
        """Return the path from the folder of the config, as in the other messages."""
        return self.path.removeprefix(self.prefix)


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
    return f"no base score file at {path} on {ref}; `max_drop` and a weaker gate are not checked"


def same_commit_notice(ref: str) -> str:
    """Return the notice for a base ref that is the commit of HEAD."""
    return f"base ref `{ref}` is the same commit as HEAD; only uncommitted changes are compared"


def _child_env() -> dict[str, str]:
    """Return the parent environment without any GIT_* variable, with no prompt and no network.

    ``LC_ALL=C`` gives English messages, so ``git_prefix`` can find the case "no repository".
    """
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env |= _NO_NETWORK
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
    config_dir: Path,
    args: list[str],
    *,
    fix: str,
    ok_codes: tuple[int, ...] = (0,),
    data: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run `git <args>` in config_dir. Return the result if its exit code is in ok_codes.

    `data` is the standard input of git. It is never the standard input of evalpin.
    """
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
            stdin=subprocess.DEVNULL if data is None else None,
            input=data,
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
            why=redact(str(exc))[:_STDERR_LIMIT],
            fix="Check that git is installed and that evalpin can run it.",
        ) from exc
    if result.returncode not in ok_codes:
        stderr = redact(_display(result.stderr)).strip()[:_STDERR_LIMIT]
        raise BaseRefError(
            f"git {args[0]} failed with exit code {result.returncode}",
            why=stderr or None,
            fix=fix,
        )
    return result


def _is_partial_clone(config_dir: Path) -> bool:
    """Ask git if the clone was made with a filter, so that it can lack objects."""
    args = ["config", "--get-regexp", _PARTIAL_CLONE_KEYS]
    try:
        return _run_git(config_dir, args, fix=_REPO_FIX, ok_codes=(0, 1)).returncode == 0
    except BaseRefError:  # the error of the first command is the useful one
        return False


def _read_base(
    config_dir: Path, args: list[str], *, fix: str, data: bytes | None = None
) -> subprocess.CompletedProcess[bytes]:
    """Run a git command that reads objects of the base commit.

    The text of git for a missing object is different in each version. So if the command fails,
    the state of the clone decides the message. The text of git stays in it, because a partial
    clone can have a different problem.
    """
    try:
        return _run_git(config_dir, args, fix=fix, data=data)
    except BaseRefError as exc:
        if not _is_partial_clone(config_dir):
            raise
        cause = "" if exc.why is None else f" ({' '.join(exc.why.split())})"
        # The fix ends with the command, with no period.
        raise BaseRefError(
            "git cannot read the base commit in this partial clone",
            why=f"{exc.what}{cause}. A clone that was made with a filter does not have all "
            "objects, and `check` does not use the network",
            fix="Use a clone with no filter: in `actions/checkout`, remove `filter` and "
            "`sparse-checkout`. Or run: git fetch --refetch --no-filter origin",
        ) from exc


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


def _commit_id(config_dir: Path, revision: str) -> str | None:
    """Return the commit id of the revision, or None if git does not find a commit."""
    result = _run_git(
        config_dir,
        ["rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}"],
        ok_codes=(0, 1),
        fix="Check the git repository.",
    )
    return _text(result.stdout).strip() or None


def _existing_refs(config_dir: Path, names: Sequence[str]) -> list[str]:
    """Return the full ref names that exist. `rev-parse` cannot do this: it also tries others."""
    result = _run_git(
        config_dir, ["for-each-ref", "--format=%(refname)", *names], fix="Check the git repository."
    )
    # A name is also a pattern for git, and it finds the refs below it. Keep only equal names.
    found = set(_text(result.stdout).splitlines())
    return [name for name in names if name in found]


def _commits_with_short_id(config_dir: Path, name: str) -> list[str]:
    """Return the commits that the name can mean as a short commit id."""
    match = _SHORT_ID.fullmatch(name)
    if match is None:
        return []
    fix = "Check the git repository."
    ids = _run_git(config_dir, ["rev-parse", f"--disambiguate={match[1]}"], fix=fix).stdout.split()
    if not ids:
        return []
    # rev-list leaves out the ids of files and folders.
    listing = _run_git(config_dir, ["rev-list", "--no-walk", *map(_text, ids)], fix=fix)
    return _text(listing.stdout).split()


def _exact_revision(config_dir: Path, ref: str) -> str | None:
    """Return a revision that has one meaning for git, or None if its ref does not exist.

    `origin/<branch>` is only the remote branch. Raise BaseRefError if another short name has
    more than one meaning: git then takes a tag before a branch, and a ref before a commit id.
    """
    suffix = _SUFFIX.search(ref)
    name, rest = (ref[: suffix.start()], ref[suffix.start() :]) if suffix else (ref, "")
    if name.removeprefix("remotes/").startswith(_ORIGIN):
        name = f"refs/remotes/{name.removeprefix('remotes/')}"
    if name.startswith("refs/"):
        return f"{name}{rest}" if _existing_refs(config_dir, [name]) else None
    if _FULL_ID.fullmatch(name):
        return ref
    # The rules of `git rev-parse` for a short name, in its order.
    places = ("refs/{}", "refs/tags/{}", "refs/heads/{}", "refs/remotes/{}", "refs/remotes/{}/HEAD")
    meanings = _existing_refs(config_dir, [place.format(name) for place in places])
    if not meanings:
        return ref
    commit = _commit_id(config_dir, meanings[0])
    # git takes a special ref such as FETCH_HEAD before all refs in `places`.
    others = [_commit_id(config_dir, name), *_commits_with_short_id(config_dir, name)]
    meanings += sorted({other for other in others if other is not None and other != commit})
    if len(meanings) > 1:
        raise BaseRefError(
            f"base ref `{ref}` is ambiguous",
            why=f"In this repository, `{name}` can be {' or '.join(meanings)}",
            fix="Use one full name: "
            + " or ".join(f"--base-ref {meaning}{rest}" for meaning in meanings),
        )
    return ref


def resolve_commit(config_dir: Path, ref: str) -> BaseCommit:
    """Return the commit of the ref. Raise BaseRefError if there is none, or more than one."""
    _check_ref_form(ref)
    prefix = git_prefix(config_dir)
    revision = _exact_revision(config_dir, ref)
    commit = None if revision is None else _commit_id(config_dir, revision)
    if commit is not None:
        return BaseCommit(ref, commit, prefix, is_head=commit == _commit_id(config_dir, "HEAD"))
    branch = ref.removeprefix("refs/").removeprefix("remotes/")
    if branch.startswith(_ORIGIN) and _is_plain_branch(branch.removeprefix(_ORIGIN)):
        branch = branch.removeprefix(_ORIGIN)
        # The fix ends with the command, with no period.
        raise BaseRefError(
            f"base ref `{ref}` not found",
            fix=(
                "Use `actions/checkout` with `fetch-depth: 0`, or run: "
                f"git fetch --no-tags --depth=1 origin "
                f"+refs/heads/{branch}:refs/remotes/origin/{branch}"
            ),
        )
    # For a ref that is not origin/<branch>, say only that it is not found.
    raise BaseRefError(f"base ref `{ref}` not found", fix="Check the value of --base-ref.")


def read_base_score_file(config_dir: Path, base: BaseCommit) -> BaseScoreFile:
    """Read `<prefix>.evalpin/scores.json` from the base. `content` is None if it is not there."""
    path = f"{base.prefix}{_SCORES_PATH}"
    # `:(top,literal)` stops a path that starts with ":" from being read as pathspec magic.
    listing = _read_base(
        config_dir,
        ["ls-tree", "--full-tree", "--name-only", "-z", base.commit, "--", f":(top,literal){path}"],
        fix=_REPO_FIX,
    )
    # Compare bytes, not decoded text: a path with a non-UTF-8 byte must still match itself.
    wanted = path.encode("utf-8", errors="surrogateescape")
    if wanted not in listing.stdout.split(b"\0"):
        return BaseScoreFile(ref=base.ref, path=path, content=None)
    blob = _read_base(config_dir, ["cat-file", "blob", f"{base.commit}:{path}"], fix=_REPO_FIX)
    return BaseScoreFile(ref=base.ref, path=path, content=blob.stdout)


def read_base_files(config_dir: Path, base: BaseCommit, files: Collection[str]) -> dict[str, bytes]:
    """Return the content of each of these files that is a regular file in the base.

    ``files`` are relative to ``config_dir``. To read the content, git gets only the object ids of
    its own list, and no name, because a pull request selects the names.
    """
    wanted = {os.fsencode(f"{base.prefix}{file}"): file for file in files}
    # A file with no folder is a place of its own: its folder can be the full repository.
    places = sorted({f"{file.rpartition('/')[0]}/" if "/" in file else file for file in files})
    return _read_places(config_dir, base, places, wanted.get)


def read_base_folder(
    config_dir: Path, base: BaseCommit, folder: str, keep: Callable[[str], bool]
) -> dict[str, bytes]:
    """Return the content of each regular file in this folder of the base for that ``keep`` is true.

    ``folder`` is relative to ``config_dir``. ``keep`` gets the name of a file, and the result has
    the same names. A file in a folder below this one is left out.
    """
    start = os.fsencode(f"{base.prefix}{folder}/")

    def name_of(path: bytes) -> str | None:
        name = os.fsdecode(path.removeprefix(start))
        return name if "/" not in name and keep(name) else None

    return _read_places(config_dir, base, [f"{folder}/"], name_of)


def list_base_folder(config_dir: Path, base: BaseCommit, folder: str) -> list[str]:
    """Return the name of each regular file in this folder of the base. Read no content."""
    start = os.fsencode(f"{base.prefix}{folder}/")
    names = [
        os.fsdecode(path.removeprefix(start))
        for path in _list_files(config_dir, base, [f"{folder}/"])
    ]
    return [name for name in names if "/" not in name]


def _list_files(config_dir: Path, base: BaseCommit, places: Sequence[str]) -> dict[bytes, bytes]:
    """Return the object id of each regular file at the places, by its path in the repository.

    A place is a file, or a folder with a ``/`` at the end.
    """
    pathspecs = [f":(top,literal){base.prefix}{place}" for place in places]
    options = ["-r", "--full-tree", "-z"]
    listing = _read_base(
        config_dir, ["ls-tree", *options, base.commit, "--", *pathspecs], fix=_REPO_FIX
    )
    ids: dict[bytes, bytes] = {}
    for entry in listing.stdout.split(b"\0")[:-1]:
        info, _, name = entry.partition(b"\t")
        mode, _kind, object_id = info.split(b" ")
        if mode.startswith(b"100"):  # no symbolic link
            ids[name] = object_id
    return ids


def _read_places(
    config_dir: Path,
    base: BaseCommit,
    places: Sequence[str],
    name_of: Callable[[bytes], str | None],
) -> dict[str, bytes]:
    """Return the regular files at the places by ``name_of`` their path. ``None``: not read."""
    if not places:  # git reads an empty list as "all files"
        return {}
    ids: dict[str, bytes] = {}
    for name, object_id in _list_files(config_dir, base, places).items():
        if (file := name_of(name)) is not None:
            ids[file] = object_id
    if not ids:
        return {}
    unique = list(dict.fromkeys(ids.values()))
    output = _read_base(
        config_dir, ["cat-file", "--batch"], fix=_REPO_FIX, data=b"\n".join(unique) + b"\n"
    ).stdout
    contents = _batch_contents(output)
    return {file: contents[object_id] for file, object_id in ids.items() if object_id in contents}


def _batch_contents(output: bytes) -> dict[bytes, bytes]:
    """Read the output of `git cat-file --batch`. An object that git does not have is left out."""
    contents: dict[bytes, bytes] = {}
    at = 0
    while at < len(output):
        end = output.index(b"\n", at)
        header = output[at:end].split(b" ")
        at = end + 1
        if len(header) == 3:  # <id> <type> <size>, and not: <id> missing
            size = int(header[2])
            contents[header[0]] = output[at : at + size]
            at += size + 1  # git writes a line break after the content
    return contents


def changed_files(config_dir: Path, base: BaseCommit, files: Sequence[str]) -> tuple[str, ...]:
    """Return the files that changed between the base and the work tree, sorted.

    ``files`` are relative to ``config_dir``. The result is relative to the repository top level.
    """
    if not files:  # git reads an empty list as "all files"
        return ()
    pathspecs = [f":(top,literal){base.prefix}{file}" for file in files]
    return tuple(change.path for change in _changes(config_dir, base, pathspecs))


def changed_recordings(
    config_dir: Path, base: BaseCommit, suites: Sequence[str] = ()
) -> tuple[ChangedRecording, ...]:
    """Return the recordings that changed between the base and the work tree, sorted by path.

    A new recording is in the list before ``git add`` too, but not if git ignores it.
    ``suites`` limits the list to the folders of these suites. Empty means all recordings.
    """
    # A pathspec is relative to the top level, so it does not depend on config_dir.
    folder = f":(top,literal){base.prefix}{_RECORDINGS_PATH}"
    pathspecs = [f"{folder}{suite}/" for suite in suites] or [folder]
    changes = {change.path: change for change in _untracked(config_dir, base, pathspecs)}
    # After `git rm --cached`, a file is in both lists. The next commit deletes it.
    changes |= {change.path: change for change in _changes(config_dir, base, pathspecs)}
    # A write that stopped can leave a temporary file. No recording has such a name.
    return tuple(
        change
        for path, change in sorted(changes.items())
        if not path.rpartition("/")[2].startswith(".")
    )


def _untracked(
    config_dir: Path, base: BaseCommit, pathspecs: Sequence[str]
) -> list[ChangedRecording]:
    """Return the JSON files that git does not track and does not ignore, as added files."""
    options = ["--others", "--exclude-standard", "--full-name", "-z"]
    listing = _run_git(config_dir, ["ls-files", *options, "--", *pathspecs], fix=_REPO_FIX)
    prefix = _display(os.fsencode(base.prefix))
    paths = _display(listing.stdout).split("\0")
    return [ChangedRecording("A", path, prefix) for path in paths if path.endswith(".json")]


def _changes(
    config_dir: Path, base: BaseCommit, pathspecs: Sequence[str]
) -> tuple[ChangedRecording, ...]:
    """Return the changes between the base and the work tree, sorted by path."""
    options = ["--name-status", "--no-renames", "--no-relative", "-z"]
    result = _read_base(
        config_dir,
        ["diff", *options, base.commit, "--", *pathspecs],
        fix="Check the git repository.",
    )
    fields = _display(result.stdout).split("\0")[:-1]
    if len(fields) % 2:
        raise BaseRefError(
            "git diff gave output that evalpin cannot read",
            fix="Run the git diff command by hand to see the problem.",
        )
    prefix = _display(os.fsencode(base.prefix))  # the same text as in the paths
    changes = [
        ChangedRecording(status=status, path=path, prefix=prefix)
        for status, path in zip(fields[0::2], fields[1::2], strict=True)
    ]
    return tuple(sorted(changes, key=lambda change: change.path))
