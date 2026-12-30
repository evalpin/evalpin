"""The mutation tests: each module is in one group of the weekly job, or it is left out on purpose."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Final

import yaml

ROOT: Final = Path(__file__).resolve().parents[2]
PACKAGE: Final = ROOT / "src" / "evalpin"

# If a new module decides a result, an exit code, a key, or a cost, put it in a group of
# .github/workflows/mutation.yml and in only_mutate of pyproject.toml. If not, put it here, with the reason.
LEFT_OUT: Final = {
    "__init__": "has only the version",
    "__main__": "only starts cli",
    "annotation": "makes text",
    "check_styled": "makes text",
    "check_text": "makes text",
    "cli": "reads the options and calls the other modules",
    "graders.__init__": "only selects the grader",
    "json_report": "writes the values that run_check found",
    "paint": "makes text",
    "paths": "writes files: its faults need tests that change the file system",
    "providers.__init__": "has only the types and the errors of a provider",
    "providers.fake": "is only for the tests and the demo",
    "providers.openai_compat": "makes HTTP calls: its faults need tests with a server and a time limit",
    "record_events": "is data and text: run_record decides what is in it",
    "record_prune": "deletes files: a fault could delete other files",
    "record_styled": "makes text",
    "record_text": "makes text",
    "regex_child": "runs in a second process, which has no mutmut",
    "regex_process": "starts a process: a fault can remove its time limit",
    "report": "makes text",
    "report_files": "writes files: its faults need tests that change the file system",
    "run_init": "copies the example project",
    "styled": "makes text",
    "ui.__init__": "has no code",
    "ui.live": "waits in a thread: its faults need tests with a server and a time limit",
    "ui.run_view": "makes text",
    "ui.screen": "needs Textual, which this job does not have",
    "ui.start": "checks the terminal and calls the other modules: its faults need tests with Textual and a terminal",
    "ui.view": "makes text",
}


def _groups() -> list[list[str]]:
    workflow = ROOT / ".github" / "workflows" / "mutation.yml"
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
    return [entry["modules"].split() for entry in jobs["mutmut"]["strategy"]["matrix"]["include"]]


def test_each_module_is_in_one_group_or_left_out() -> None:
    files = (path.relative_to(PACKAGE) for path in PACKAGE.rglob("*.py"))
    modules = [".".join(file.with_suffix("").parts) for file in files]
    listed = [*(name for group in _groups() for name in group), *LEFT_OUT]
    missing = sorted(set(modules) - set(listed))
    assert missing == [], "put these modules in a group of mutation.yml, or in LEFT_OUT"
    assert sorted(listed) == sorted(modules), "a module is in the lists two times, or it is gone"


def test_the_groups_have_the_modules_that_mutmut_changes() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    changed = config["tool"]["mutmut"]["only_mutate"]
    in_groups = [
        f"src/evalpin/{name.replace('.', '/')}.py" for group in _groups() for name in group
    ]
    assert sorted(in_groups) == sorted(changed)
