"""``docs/ci-recipe.md``: the workflows pass zizmor, and their commands do what the page says (#44)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

ROOT: Final = Path(__file__).resolve().parents[2]
TEXT: Final = (ROOT / "docs" / "ci-recipe.md").read_text(encoding="utf-8")
README: Final = (ROOT / "README.md").read_text(encoding="utf-8")
BIN: Final = Path(sys.executable).parent
VERSION: Final = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
    "version"
]
BLOCKS: Final[dict[str, str]] = {
    name: textwrap.dedent(body)
    for name, body in re.findall(
        r"^ *<!-- (?:workflow|steps|output|commands): ([a-z ]+) -->\n *```[a-z]+\n(.*?)^ *```$",
        TEXT,
        re.S | re.M,
    )
}


def replace_last_step(workflow: str, steps: str) -> str:
    start = workflow.rindex("      - run: ")
    return workflow[:start] + textwrap.indent(steps, "      ")


def workflows() -> dict[str, str]:
    """Return each workflow that a reader can make from the page, and the one of the README."""
    check = BLOCKS["check"]
    queue = check.replace("on: pull_request\n", BLOCKS["queue trigger"])
    readme = re.search(r"```yaml\n(name: evalpin\n.*?)```", README, re.S)
    assert queue != check
    assert readme is not None
    return {
        "check": check,
        "report": replace_last_step(check, BLOCKS["report"]),
        "queue": replace_last_step(queue, BLOCKS["queue"]),
        "live-refresh": BLOCKS["live refresh"],
        "readme": readme[1],
    }


def steps(workflow: str, job: str) -> list[dict[str, Any]]:
    found = yaml.safe_load(workflows()[workflow])["jobs"][job]["steps"]
    assert isinstance(found, list)
    return found


def command(workflow: str, job: str, part: str) -> str:
    """Return the one `run` text of a job that contains a text, with the installed evalpin."""
    runs: list[str] = [step.get("run", "") for step in steps(workflow, job)]
    texts = [text.replace(f"uvx evalpin=={VERSION} ", "evalpin ") for text in runs]
    (found,) = [text for text in texts if part in text]
    return found


def shell(cwd: Path, script: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run a script as a GitHub `run` step does: `bash -e`, with no variable of the real CI."""
    if sys.platform == "win32":
        pytest.skip("the workflow runs on Linux and needs bash")
    return subprocess.run(  # noqa: S603  # text of the page
        ["bash", "-e", "-c", script],  # noqa: S607  # bash from PATH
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
        timeout=120,
    )


def run(cwd: Path, script: str, **env: str) -> str:
    result = shell(cwd, script, **env)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def reply(project: Path, case: str) -> str:
    path = project / ".evalpin" / "recordings" / "qa" / f"{case}.json"
    text = json.loads(path.read_text(encoding="utf-8"))["response"]["text"]
    assert isinstance(text, str)
    return text


def edit_reply(project: Path, case: str, text: str) -> None:
    path = project / ".evalpin" / "recordings" / "qa" / f"{case}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["response"]["text"] = text
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A clone of a repository that has the quickstart on main. The branch is `change`."""
    origin = tmp_path / "origin.git"
    folder = tmp_path / "project"
    shutil.copytree(ROOT / "examples" / "quickstart", folder)
    run(
        folder,
        f"""
        git config --global user.name test
        git config --global user.email test@example.invalid
        git init -q --bare -b main {origin}
        git init -q -b main .
        git add .
        git commit -q -m main
        git remote add origin {origin.as_uri()}
        git push -q -u origin main
        git switch -q -c change
        """,
    )
    return folder


# --- the text of the workflows ---


@pytest.mark.parametrize("name", list(workflows()))
def test_workflow_passes_zizmor(tmp_path: Path, name: str) -> None:
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    (folder / f"{name}.yml").write_text(workflows()[name], encoding="utf-8")
    result = shell(tmp_path, "zizmor --offline --no-progress .github/workflows")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("name", list(workflows()))
def test_workflow_has_pins_and_no_dangerous_trigger(name: str) -> None:
    text = workflows()[name]
    data = yaml.safe_load(text)
    assert data["permissions"] == {}
    assert "pull_request_target" not in text
    assert "workflow_run" not in text
    uses = re.findall(r"uses: (\S+)", text)
    assert uses
    assert all(re.fullmatch(r"[\w-]+/[\w-]+@[0-9a-f]{40}", action) for action in uses)
    jobs_with_secret = [job for job in data["jobs"].values() if "secrets." in str(job)]
    for job in jobs_with_secret:
        assert job["permissions"] == {"contents": "read"}
        assert job["environment"] == "live-record"
        assert data[True].keys() == {"workflow_dispatch"}  # YAML 1.1 reads the key `on` as true
    assert len(jobs_with_secret) == (name == "live-refresh")


@pytest.mark.parametrize("page", ["README.md", "docs/ci-recipe.md"])
def test_each_setup_uv_step_has_the_same_folder_and_no_cache(page: str) -> None:
    text = (ROOT / page).read_text(encoding="utf-8")
    steps = re.findall(r"uses: astral-sh/setup-uv@.*\n +with:\n((?: {10}.*\n)+)", text)
    assert len(steps) == text.count("uses: astral-sh/setup-uv@")
    for line in ("working-directory: ${{ runner.temp }}\n", "enable-cache: false\n"):
        assert all(line in step for step in steps)


def test_the_readme_has_the_check_job_of_the_page() -> None:
    assert workflows()["readme"] == workflows()["check"]


def test_all_texts_install_the_version_of_this_commit() -> None:
    """A release changes the version in pyproject.toml, the README, and the recipe together."""
    texts = TEXT + README
    assert re.findall(r"evalpin==([^\s`]+)", texts) == [VERSION] * 8
    assert re.findall(r"--branch (\S+) https://github\.com/evalpin/evalpin\n", texts) == [
        f"v{VERSION}"
    ]
    assert "git+https" not in texts


# --- the check job ---


def test_check_job_writes_the_summary_and_the_report(project: Path, tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    ci = {"GITHUB_BASE_REF": "main", "GITHUB_STEP_SUMMARY": str(summary)}
    out = run(project, command("check", "check", "evalpin check"), **ci)
    assert out.endswith("result: exit 0 OK\n")
    assert summary.read_text(encoding="utf-8").startswith("## evalpin check: exit 0 OK\n")

    prompt = project / "prompts" / "qa.yaml"
    changed = prompt.read_text(encoding="utf-8").replace("Answer briefly", "Answer with one word")
    prompt.write_text(changed, encoding="utf-8")
    result = shell(project, command("report", "check", "evalpin check"), **ci)
    assert result.returncode == 3
    path = steps("report", "check")[-1]["with"]["path"]
    report = (project / path).read_text(encoding="utf-8")
    assert report.startswith("## evalpin check: exit 3 STALE")


def test_missing_base_branch_gives_the_error_of_the_page(project: Path, tmp_path: Path) -> None:
    run(project, "git push -q origin change")
    origin = (tmp_path / "origin.git").as_uri()
    run(tmp_path, f"git clone -q --depth=1 --branch change {origin} shallow")
    check = command("check", "check", "evalpin check")
    result = shell(tmp_path / "shallow", check, GITHUB_BASE_REF="main")
    assert result.returncode == 2
    assert result.stderr == BLOCKS["missing base"]
    fetch = result.stderr.split(", or run: ")[1]
    run(tmp_path / "shallow", fetch)
    run(tmp_path / "shallow", check, GITHUB_BASE_REF="main")


def test_merge_queue_step_compares_with_the_base_commit(project: Path) -> None:
    base = run(project, "git rev-parse main").strip()
    run(project, "git commit -q --allow-empty -m change")
    check = command("queue", "check", "evalpin check")
    env = steps("queue", "check")[-1]["env"]
    assert env == {"QUEUE_BASE": "${{ github.event.merge_group.base_sha }}"}
    assert "qa/exact-answer  0.7500  0.7500  " in run(project, check, QUEUE_BASE=base)
    assert "qa/exact-answer  0.7500  0.7500  " in run(
        project, check, QUEUE_BASE="", GITHUB_BASE_REF="main"
    )
    assert "notice: no base ref" in run(project, check, QUEUE_BASE="")


# --- pull requests from forks ---


def test_fork_steps_remove_false_replies_and_record_the_change(project: Path) -> None:
    edit_reply(project, "q-4", "Mercury")  # false: the model said Venus
    added = project / ".evalpin" / "recordings" / "qa" / "q-9.json"
    added.write_text("{}", encoding="utf-8")
    (project / ".evalpin" / "recordings" / "qa" / "q-1.json").unlink()
    cases = project / "cases" / "qa.jsonl"
    cases.write_text(cases.read_text(encoding="utf-8").replace("capital of France", "capital of X"))
    run(project, "evalpin record && git add . && git commit -q -m contributor")
    assert reply(project, "q-4") == "Mercury"

    run(project, BLOCKS["fork reset"])
    assert reply(project, "q-4") == "Venus"
    assert not added.exists()
    assert run(project, "git diff main -- .evalpin") == ""

    result = shell(project, BLOCKS["fork record"])
    assert "notice: recordings changed from the base: 1 modified (qa/q-1)\n" in result.stdout
    assert reply(project, "q-4") == "Venus"


# --- live refresh ---


def test_live_refresh_records_again_and_pushes_a_branch(project: Path, tmp_path: Path) -> None:
    edit_reply(project, "q-4", "an old reply")
    other = project / "note.txt"
    other.write_text("not in the commit", encoding="utf-8")
    record = command("live-refresh", "record", "evalpin record")
    run(project, record, SUITE="qa", MAX_COST="1.00")
    assert reply(project, "q-4") == "Venus"

    # Put in a difference, because the fake provider gives the replies of main again.
    edit_reply(project, "q-4", "a new reply")
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "gh").write_text('#!/bin/sh\ntest "$*" = "auth setup-git"\n', encoding="utf-8")
    (stub / "gh").chmod(0o755)
    push = command("live-refresh", "push", "git push")
    env = {"PATH": os.pathsep.join([str(stub), os.environ["PATH"]]), "GITHUB_RUN_ID": "42"}
    run(project, push, **env)
    changed = run(project, "git fetch -q && git diff --name-only main origin/refresh/42")
    assert changed == ".evalpin/recordings/qa/q-4.json\n"
    assert "did not change" in run(project, push, **env)


def test_live_refresh_moves_hidden_files_and_gives_the_key_to_one_step() -> None:
    record, push = steps("live-refresh", "record"), steps("live-refresh", "push")
    assert [i for i, step in enumerate(record) if "secrets." in str(step)] == [3]
    upload = record[-1]["with"]
    assert upload["include-hidden-files"] is True
    download = next(step["with"] for step in push if "download-artifact" in step.get("uses", ""))
    assert (download["name"], download["path"]) == (upload["name"], upload["path"])
