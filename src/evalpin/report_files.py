"""The report files of ``check``, and the files that a report never replaces.

``check --report-md cases.jsonl`` is a mistake. It must not destroy a file of the project.
"""

import contextlib
import json as json_format
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from evalpin import json_report, paths, report
from evalpin.config import LoadedConfig, one_line
from evalpin.errors import CliUsageError, UsageError


@dataclass(slots=True)
class ReportFiles:
    """The files that the user asked for. A path that is refused becomes None."""

    config: Path
    markdown: Path | None
    json: Path | None
    summary: str
    output: int | None = None  # see report.standard_output
    inputs_known: bool = False

    def refuse_own_files(self) -> None:
        """Refuse the config, the files in ``.evalpin/``, and one path for two reports."""
        if flag := self._drop(lambda path: _is_own_file(path, self.config)):
            raise _refused(flag, f"the config or a file in {paths.DATA_DIR}/")
        if self.json is None:
            return
        for other in (self.markdown, self.summary):
            if other and _same_file(self.json, other):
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
        flag = self._drop(lambda path: any(_same_file(path, item) for item in inputs))
        self.inputs_known = True
        if flag:
            raise _refused(flag, "a prompt file or a cases file of the config")
        # If this write fails, the write at the end fails too, and it reports the error.
        with contextlib.suppress(OSError, UsageError):
            if self.json is not None and self.json.is_file():  # a pipe would see an end here
                report.write_file(b"", self.json, self.config.parent, output=self.output)

    def write_error(self, exc: Exception) -> list[str]:
        """Write the reports of a run that stopped with an error. Return the warnings.

        If evalpin did not read the config, a path can be a file of the project. Then the report
        replaces only an empty file or an earlier report.
        """
        markdown, json, warnings = self.markdown, self.json, list[str]()
        if not self.inputs_known:
            if markdown is not None and not self._can_write(markdown):
                warnings.append(_kept(markdown))
                markdown = None
            if json is not None and not self._can_write(json):
                warnings.append(_kept(json))
                json = None
        warnings += report.deliver_error(
            exc, markdown, self.summary, self.config.parent, self.output
        )
        if json is not None:
            warnings += json_report.deliver_error(exc, json, self.config.parent, self.output)
        return warnings

    def _can_write(self, path: Path) -> bool:
        return report.keeps_text(path, self.summary, self.output) or _may_replace(path)

    def _drop(self, is_wrong: Callable[[Path], bool]) -> str:
        """Forget each path that is wrong, and return the flag of the first one."""
        flags: list[str] = []
        if self.markdown is not None and is_wrong(self.markdown):
            self.markdown = None
            flags.append("--report-md")
        if self.json is not None and is_wrong(self.json):
            self.json = None
            flags.append("--report-json")
        return flags[0] if flags else ""


def _refused(flag: str, what: str) -> CliUsageError:
    return CliUsageError(
        f"the file of {flag} is {what}", fix="Use a different path for the report."
    )


def _kept(path: Path) -> str:
    return (
        f"warning: {one_line(path.as_posix())} has no report: it is not an earlier report of evalpin, "
        "and evalpin did not read the config, so it can be a file of the project"
    )


def _same_file(path: Path, other: Path | str) -> bool:
    """Return whether two paths are one file. The file does not have to exist."""
    with contextlib.suppress(OSError, ValueError):
        if os.path.realpath(path) == os.path.realpath(other):
            return True
        return path.samefile(other)  # a hard link, or a name in upper case
    return False


def _is_own_file(path: Path, config: Path) -> bool:
    if _same_file(path, config):
        return True
    data = config.parent / paths.DATA_DIR
    return any(_same_file(folder, data) for folder in Path(os.path.realpath(path)).parents)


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
