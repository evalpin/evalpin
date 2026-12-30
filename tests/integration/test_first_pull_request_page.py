"""The commands of ``docs/first-pull-request.md`` run with the scripts of the GitHub Action (#74)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

ROOT: Final = Path(__file__).resolve().parents[2]
BIN: Final = Path(sys.executable).parent
TEXT: Final = (ROOT / "docs" / "first-pull-request.md").read_text(encoding="utf-8")
BLOCKS: Final[dict[str, str]] = dict(
    re.findall(r"<!-- ([a-z]+: \S+) -->\n```[a-z]+\n(.*?)```\n", TEXT, re.S)
)
WORKFLOW: Final = Path(".github", "workflows", "evalpin.yml")
SHA: Final = "0123456789abcdef0123456789abcdef01234567"


def shell(cwd: Path, script: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run a script as GitHub runs a step with ``shell: bash``."""
    return subprocess.run(  # noqa: S603  # text of the page and of the action
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],  # noqa: S607
        cwd=cwd,
        env={
            "PATH": os.pathsep.join([str(BIN), os.environ["PATH"]]),
            "HOME": str(cwd.parent),
            "GIT_CONFIG_NOSYSTEM": "1",
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A new repository with an empty remote. ``git clone`` sets an upstream, and ``git init`` does not."""
    (tmp_path / "temp" / "evalpin").mkdir(parents=True)
    (tmp_path / "temp" / "evalpin" / "bin").symlink_to(BIN)
    result = shell(
        tmp_path,
        f"""
        export HOME={tmp_path}
        git config --global user.name test
        git config --global user.email test@example.invalid
        git config --global init.defaultBranch main
        git init -q --bare origin.git
        git init -q project
        git -C project remote add origin {(tmp_path / "origin.git").as_uri()}
        """,
    )
    assert result.returncode == 0, result.stderr
    return tmp_path / "project"


def run(project: Path, name: str) -> None:
    """Run each command of a block. A comment has its exit code, or the code is 0."""
    for line in BLOCKS[f"commands: {name}"].splitlines():
        command, _, code = line.partition("# exit ")
        result = shell(project, command)
        assert result.returncode == int(code or 0), line + result.stdout + result.stderr


def action(project: Path, branch: str) -> tuple[int, str, str]:
    """Run the workflow of the page on a branch. Return the exit code, the log, and the job summary."""
    folder = project.parent
    origin = (folder / "origin.git").as_uri()
    checkout = f"rm -rf checkout summary.md && git clone -q --depth=1 -b {branch} {origin} checkout"
    result = shell(folder, checkout, HOME=str(folder))
    assert result.returncode == 0, result.stderr
    step = yaml.safe_load((folder / "checkout" / WORKFLOW).read_text(encoding="utf-8"))
    env = {
        "CONFIG": step["jobs"]["check"]["steps"][1]["with"]["config"],
        "GITHUB_ACTIONS": "true",
        "GITHUB_BASE_REF": "main",
        "GITHUB_STEP_SUMMARY": str(folder / "summary.md"),
        "RUNNER_TEMP": str(folder / "temp"),
    }
    steps: list[dict[str, Any]] = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))[
        "runs"
    ]["steps"]
    for name in ("Fetch the base branch", "Run evalpin check"):
        (script,) = [each["run"] for each in steps if each.get("name") == name]
        result = shell(folder / "checkout", script, **env)
    log = re.sub(r" +$", "", re.sub(r"\x1b\[[0-9;]*m", "", result.stdout), flags=re.M)
    return result.returncode, log, (folder / "summary.md").read_text(encoding="utf-8")


def replace(path: Path, old: str, new: str) -> None:
    """Do a change that the page tells the reader to do."""
    assert f"`{old}`" in TEXT
    assert f"`{new}`" in TEXT
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_each_block_has_a_marker() -> None:
    assert TEXT.count("\n```") == 2 * len(BLOCKS) + 2  # and the command that shows the SHA


def test_the_workflow_has_pins_and_the_release_of_the_command() -> None:
    workflow = BLOCKS["file: workflow"].replace("COMMIT_SHA", SHA)
    data = yaml.safe_load(workflow)
    assert data["permissions"] == {}
    assert data[True] == "pull_request"  # YAML 1.1 reads the key `on` as true
    assert list(data["jobs"]) == ["check"]
    assert data["jobs"]["check"]["permissions"] == {"contents": "read"}
    uses = re.findall(r"uses: (\S+)", workflow)
    assert [name.split("@")[0] for name in uses] == ["actions/checkout", "evalpin/evalpin"]
    assert all(re.fullmatch(r"\S+@[0-9a-f]{40}", name) for name in uses)
    recipe = (ROOT / "docs" / "ci-recipe.md").read_text(encoding="utf-8")
    assert uses[0] in recipe
    (release,) = re.findall(r"@COMMIT_SHA # (v\S+)", TEXT)
    assert f"/commits/{release} " in TEXT


@pytest.mark.skipif(sys.platform == "win32", reason="the script needs bash")
def test_the_example_of_the_page(project: Path) -> None:
    config, prompt = project / "evalpin.yaml", project / "prompts" / "qa.yaml"
    run(project, "suite")
    run(project, "branch")
    (project / WORKFLOW).parent.mkdir(parents=True)
    workflow = BLOCKS["file: workflow"].replace("COMMIT_SHA", SHA)
    (project / WORKFLOW).write_text(workflow, encoding="utf-8")
    zizmor = shell(project, "zizmor --offline --no-progress .github/workflows")
    assert zizmor.returncode == 0, zizmor.stdout + zizmor.stderr
    run(project, "workflow")
    code, log, summary = action(project, "add-evalpin")
    assert (code, log) == (0, BLOCKS["output: workflow"])
    assert summary.startswith("## evalpin check: exit 0 OK")
    merge = "git push -q origin add-evalpin:main"
    assert shell(project, merge).returncode == 0

    run(project, "change")
    replace(prompt, "Answer briefly.", "Answer in words.")
    run(project, "push-change")
    code, log, _ = action(project, "answer-in-words")
    assert code == 3
    assert BLOCKS["output: stale"] in log

    replace(config, 'reply: "7"', "reply: seven")
    run(project, "record")
    run(project, "push-record")
    code, log, summary = action(project, "answer-in-words")
    assert code == 1
    assert BLOCKS["output: worse"] in log
    assert "now wrong" in summary

    replace(prompt, "Answer in words.", "Answer in words, but write numbers in digits.")
    replace(config, "reply: seven", 'reply: "7"')
    run(project, "correct")
    code, log, _ = action(project, "answer-in-words")
    assert (code, log) == (0, BLOCKS["output: correct"])
    assert shell(project, "git status --short").stdout == ""
