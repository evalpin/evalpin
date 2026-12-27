"""The mutation tests: each module is in one group of the weekly job, or it is left out on purpose."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Final

import yaml

ROOT: Final = Path(__file__).resolve().parents[2]
PACKAGE: Final = ROOT / "src" / "evalpin"

# If a new module decides a result, an exit code, a key, or a cost, put it in a group of
# .github/workflows/mutation.yml and in only_mutate of pyproject.toml. If not, put it here.
LEFT_OUT: Final = {
    # They make text or call other modules.
    *("__init__", "__main__", "check_result", "check_styled", "check_text", "cli", "json_report"),
    *("graders.__init__", "paint", "record_events", "record_styled", "record_text", "report"),
    *("report_files", "run_init", "styled"),
    # Most of the code is the text of the errors.
    "errors",
    # They write files, start a process, or call a provider. Their faults need slow tests.
    *("paths", "providers.__init__", "providers.fake", "providers.openai_compat", "record_prune"),
    *("regex_child", "regex_process", "render", "run_record", "urls"),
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
