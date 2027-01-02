"""``record --prune``: delete the recordings that no case uses, and nothing else.

A file of a user must never go by mistake. So a file goes only if evalpin can read it as a
recording, and only if it is an orphan with the same state at the start and at the end of the run.
Each other file stays. No folder goes, also if it is empty then.
"""

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from evalpin import paths
from evalpin.config import (
    CASE_ID_PATTERN,
    GRADER_ID_PATTERN,
    SUITE_NAME_PATTERN,
    Project,
)
from evalpin.errors import UsageError
from evalpin.record_events import Pruned, RecordEvent, Warned
from evalpin.recordings import RecordingReadError, read_recording
from evalpin.run_check import orphan_recordings, removed_suite_dirs
from evalpin.text import one_line, path_list

# The name that ``atomic_write_bytes`` gives to its file.
_TEMPORARY: Final = re.compile(r"\..+\.json\.[0-9a-f]{16}\.tmp", re.DOTALL)

type _Emit = Callable[[RecordEvent], None]
type _State = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class Orphans:
    """The files to delete with their state, and the files that stay."""

    root: Path
    recordings: dict[Path, _State]
    others: tuple[Path, ...]
    temporary: tuple[Path, ...]

    def _names(self, found: list[Path] | tuple[Path, ...]) -> list[str]:
        return [one_line(path.relative_to(self.root).as_posix()) for path in found]

    def show(self, emit: _Emit) -> None:
        """Name the files that ``delete`` would delete, and the files that stay."""
        emit(Pruned(self._names(list(self.recordings)), deleted=False))
        self._warn([], emit)

    def delete(self, again: "Orphans", emit: _Emit) -> None:
        """Delete the recordings and name each of them, also if an error stops this.

        ``again`` is the list after the calls. A run can take long, so a case can be back in the
        cases file. Its recording is not in the new list, and it stays.
        """
        gone: list[Path] = []
        changed: list[Path] = []
        path = self.root
        try:
            for path, state in self.recordings.items():
                paths.refuse_symlinks(path.parent)
                now = _state(path)
                if now == state == again.recordings.get(path):
                    path.unlink()
                    gone.append(path)
                elif now is not None:
                    changed.append(path)
        except OSError as exc:
            raise UsageError(
                f"cannot delete the recording {self._names([path])[0]}",
                why=exc.strerror or type(exc).__name__,
                fix="Check the permissions of the folder.",
            ) from None
        finally:
            emit(Pruned(self._names(gone), deleted=True))
        self._warn(changed, emit)

    def _warn(self, changed: list[Path], emit: _Emit) -> None:
        for text, found in (
            ("not deleted, because the files or the cases changed during the run", changed),
            ("not deleted, because they are not the recording of a case", self.others),
            ("temporary files. If no other run is active, delete them", self.temporary),
        ):
            if found:
                emit(Warned(f"{text} {path_list(self._names(found))}"))


def _state(path: Path) -> _State | None:
    """Return what changes when a file is written or replaced. ``None``: there is no file."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _is_recording(path: Path) -> bool:
    """Return True for a file that evalpin wrote for a case or for the grade of a case.

    A user can copy ``c1.json`` to ``c1.old.json``. Only the recording of a grade has such a name.

    evalpin never writes a name with a capital letter. On a file system that ignores the case of
    letters, ``C1.json`` or the folder ``S1`` can be the recording of a case that is in use.
    """
    case_id, dot, grader_id = path.stem.partition(".")
    if not re.fullmatch(CASE_ID_PATTERN, case_id):
        return False
    if dot and not re.fullmatch(GRADER_ID_PATTERN, grader_id):
        return False
    if not re.fullmatch(SUITE_NAME_PATTERN, path.parent.name):
        return False
    try:
        recording = read_recording(path)
    except (RecordingReadError, FileNotFoundError):
        return False
    return not dot or recording.key_material.get("kind") == "grading"


def _temporary_files(folder: Path) -> list[Path]:
    paths.refuse_symlinks(folder)
    try:
        return sorted(path for path in folder.iterdir() if _TEMPORARY.fullmatch(path.name))
    except (FileNotFoundError, NotADirectoryError):
        return []


def find(project: Project, *, all_suites: bool) -> Orphans:
    """Find the orphans, as ``check`` does. Delete nothing."""
    root = project.loaded.root
    try:
        found = {path: _state(path) for path in orphan_recordings(project, all_suites=all_suites)}
        folders = [paths.recordings_root(root) / files.suite.name for files in project.suites]
        if all_suites:
            folders += [*removed_suite_dirs(project), paths.score_file_path(root).parent]
        temporary = [path for folder in folders for path in _temporary_files(folder)]
    except OSError as exc:
        raise UsageError(
            "cannot look for orphan recordings",
            why=exc.strerror or type(exc).__name__,
            fix="Check the permissions of the folders in .evalpin/.",
        ) from None
    recordings = {
        path: state for path, state in found.items() if state is not None and _is_recording(path)
    }
    return Orphans(
        root=root,
        recordings=recordings,
        others=tuple(path for path in found if path not in recordings),
        temporary=tuple(temporary),
    )
