"""The report files of ``check``, and the files that a report never replaces.

``check --report-md cases.jsonl`` is a mistake. It must not destroy a file of the project.
"""

import contextlib
import json as json_format
import os
import stat
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Final

from evalpin import json_report, paths, report
from evalpin.check_result import CheckResult
from evalpin.config import LoadedConfig
from evalpin.errors import CliUsageError, UsageError, internal_error_line
from evalpin.text import one_line

SUMMARY_VARIABLE: Final = "GITHUB_STEP_SUMMARY"


@contextlib.contextmanager
def standard_output() -> Iterator[int | None]:
    """Give a second descriptor of the standard output for the run, or None if there is none.

    It has the same position in the file. It still names the file after a write error, when the
    command puts the null device on the output.
    """
    output = None
    with contextlib.suppress(OSError, ValueError):  # the output has no descriptor
        if sys.__stdout__ is not None:  # None if the caller closed it
            output = os.dup(sys.__stdout__.fileno())
    try:
        yield output
    finally:
        if output is not None:
            os.close(output)


@dataclass(slots=True)
class ReportFiles:
    """The files that the user asked for. A path that is refused becomes None."""

    config: Path
    markdown: Path | None
    json: Path | None
    summary: str
    output: int | None = None  # see standard_output
    inputs_known: bool = False

    def refuse_own_files(self) -> None:
        """Refuse the config, the files in ``.evalpin/``, and one path for two reports."""
        data = self.config.parent / paths.DATA_DIR

        def is_own(path: Path) -> bool:
            folders = Path(os.path.realpath(path)).parents
            return _same_file(path, self.config) or any(_same_file(x, data) for x in folders)

        self._refuse(is_own, f"the config or a file in {paths.DATA_DIR}/")
        others = [other for other in (self.markdown, self.summary) if other]
        if self.json is not None and any(_same_file(self.json, other) for other in others):
            self.markdown, self.json, self.summary = None, None, ""
            raise CliUsageError(
                "the file of --report-json is also the file of the Markdown report",
                fix="Use a different path for each report.",
            )

    def accept(self, loaded: LoadedConfig) -> None:
        """Refuse the prompt and cases files of all suites. Then make an old JSON report empty.

        A run that is killed writes no report. An empty file is not JSON, so nobody can read the
        result of an earlier run as the result of this run.
        """
        names = {name for suite in loaded.config.suites for name in (suite.prompt, suite.cases)}
        inputs = [loaded.resolve(name) for name in names]
        self.inputs_known = True
        self._refuse(
            lambda path: any(_same_file(path, item) for item in inputs),
            "a prompt file or a cases file of the config",
        )
        # If this write fails, the write at the end fails too, and it reports the error.
        with contextlib.suppress(OSError, UsageError):
            if self.json is not None and self.json.is_file():  # a pipe would see an end here
                self.write_file(b"", self.json, self.config.parent)

    def _refuse(self, is_wrong: Callable[[Path], bool], what: str) -> None:
        """Forget each path that is wrong, and raise for the first one."""
        flags: list[str] = []
        if self.markdown is not None and is_wrong(self.markdown):
            self.markdown = None
            flags.append("--report-md")
        if self.json is not None and is_wrong(self.json):
            self.json = None
            flags.append("--report-json")
        if flags:
            fix = "Use a different path for the report."
            raise CliUsageError(f"the file of {flags[0]} is {what}", fix=fix)

    def write(self, result: CheckResult, project: Path) -> list[str]:
        """Write the reports of a result. Return the warnings. A bug in a report is only a warning.

        A report file that cannot be written is exit 2, because the user asked for it.
        """
        return [
            *self._attempt(partial(self.write_markdown, partial(report.render, result), project)),
            *self._attempt(partial(self._write_json, partial(json_report.render, result), project)),
        ]

    def write_error(self, exc: Exception) -> list[str]:
        """Write the reports of a run that stopped with an error. Return the warnings.

        If evalpin did not read the config, a path can be a file of the project. Then the report
        replaces only an empty file or an earlier report. A second error never gets out.
        """
        project, warnings = self.config.parent, list[str]()
        if not self.inputs_known:
            self.markdown = self._replaceable(self.markdown, warnings)
            self.json = self._replaceable(self.json, warnings)
        markdown = partial(self.write_markdown, partial(report.render_error, exc), project)
        try:
            warnings += self._attempt(markdown)
        except UsageError:  # the report file; the job summary can still show the error
            self.markdown = None
            warnings += self._attempt(markdown)
        try:
            render = partial(json_report.render_error, exc)
            warnings += self._attempt(partial(self._write_json, render, project))
        except UsageError as error:
            # The first error can be this one. Then the command prints it.
            if str(error) != str(exc):
                warnings.append(f"warning: {error.what}: {error.why}")
        return warnings

    def _attempt(self, job: Callable[[], list[str]]) -> list[str]:
        try:
            return job()
        except UsageError:  # the report file cannot be written
            raise
        except Exception as exc:  # noqa: BLE001 - a bug in the report changes no result
            return [f"warning: the report is not complete: {internal_error_line(exc)}"]

    def _write_json(self, render: Callable[[], bytes], project: Path) -> list[str]:
        if self.json is not None:
            self.write_file(render(), self.json, project)
        return []

    def write_markdown(self, render: Callable[[], bytes], project: Path) -> list[str]:
        """Write the report file and append to the job summary. Return the warnings.

        A job summary that cannot be written is a warning: the result of the gate does not depend
        on it. With ``--report-md "$GITHUB_STEP_SUMMARY"`` both are one file. Then the report is
        appended one time, so the text of an earlier command of the step stays.
        """
        if self.markdown is None and not self.summary:
            return []
        data = render()
        if self.markdown is not None and self.write_file(data, self.markdown, project):
            return []
        if self.summary:
            try:
                self._append(data, Path(self.summary), project, lambda _info: True)
            except OSError as exc:
                reason = exc.strerror or type(exc).__name__
                return [f"warning: cannot write the job summary ({SUMMARY_VARIABLE}): {reason}"]
        return []

    def write_file(self, data: bytes, path: Path, project: Path) -> bool:
        """Write a report file. Return True if it is the job summary, and then append to it."""
        try:
            return self._append(data, path, project, partial(self._is_summary, path))
        except OSError as exc:
            fix = "Use a path in a folder that exists and that you can write to."
            raise UsageError(
                f"cannot write the report {one_line(path.as_posix())}",
                why=one_line(exc.strerror or type(exc).__name__),
                fix=exc.fix if isinstance(exc, paths.RefusedOutputError) else fix,
            ) from None

    def _append(
        self, data: bytes, path: Path, project: Path, keep: Callable[[os.stat_result], bool]
    ) -> bool:
        """Write to a file. If ``keep`` is true for it, its text stays. Return this.

        No write goes through a symbolic link that a pull request can add: see
        ``paths.open_output``. If it is the file of the standard output, the data goes through the
        descriptor of the output. The other descriptor has its own position, so the next line of
        the output would replace a part of the data.
        """
        fd = paths.open_output(path, project)
        try:
            info = os.fstat(fd)
            kept = keep(info)
            if self._is_output(info) and self.output is not None:
                paths.write_output(self.output, data)
            elif kept:
                # Another command of the step can write first. Do not continue its last line.
                paths.write_output(fd, b"\n" + data if info.st_size else data)
            else:
                if stat.S_ISREG(info.st_mode):  # not a pipe or a terminal, such as /dev/stdout
                    os.ftruncate(fd, 0)
                    os.lseek(fd, 0, os.SEEK_SET)  # on macOS, it has the position of the output
                paths.write_output(fd, data)
            return kept
        finally:
            os.close(fd)

    def _is_output(self, info: os.stat_result) -> bool:
        """Return whether ``info`` is of the file of the standard output.

        On Windows a pipe, a console, and NUL all have the file number 0, so it proves nothing.
        """
        if self.output is None or info.st_ino == 0:
            return False
        return os.path.samestat(info, os.fstat(self.output))

    def _is_summary(self, path: Path, info: os.stat_result) -> bool:
        """Return whether ``path``, an open file with ``info``, is the job summary."""
        if not self.summary:
            return False
        try:
            if os.path.realpath(path) == os.path.realpath(self.summary):
                return True
            return info.st_ino != 0 and os.path.samestat(info, Path(self.summary).stat())
        except (OSError, ValueError):  # there is no such file
            return False

    def _replaceable(self, path: Path | None, warnings: list[str]) -> Path | None:
        """Return the path if a report there destroys no file of the project."""
        if path is None or self.keeps_text(path) or _may_replace(path):
            return path
        warnings.append(
            f"warning: {one_line(path.as_posix())} has no report: it is not an earlier report of "
            "evalpin, and evalpin did not read the config, so it can be a file of the project"
        )
        return None

    def keeps_text(self, path: Path) -> bool:
        """Return whether a report at ``path`` replaces no text of the file.

        This opens the file, because on macOS ``stat`` of ``/dev/stdout`` does not give the numbers
        of the open file. It does not open a pipe: the reader would see an end.
        """
        with contextlib.suppress(OSError, ValueError):
            if path.is_file():
                with path.open("rb+", buffering=0) as file:
                    info = os.fstat(file.fileno())
                return self._is_output(info) or self._is_summary(path, info)
        return False


def _same_file(path: Path, other: Path | str) -> bool:
    """Return whether two paths are one file. The file does not have to exist."""
    with contextlib.suppress(OSError, ValueError):
        if os.path.realpath(path) == os.path.realpath(other):
            return True
        return path.samefile(other)  # a hard link, or a name in upper case
    return False


def _may_replace(path: Path) -> bool:
    """Return whether there is no file, or an empty file, or an earlier report of ``check``."""
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return True
        data = path.read_bytes()
        if data.startswith(report.TITLE.encode()):
            return True
        document = json_format.loads(data)
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(document, dict) and {"report_version", "evalpin_version"} <= document.keys()
