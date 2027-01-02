"""``action.yml``: the scripts of the GitHub Action, with real git repositories and a false ``uv`` (#30)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

ROOT: Final = Path(__file__).resolve().parents[2]
BIN: Final = Path(sys.executable).parent
ACTION: Final[dict[str, Any]] = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
STEPS: Final[list[dict[str, Any]]] = ACTION["runs"]["steps"]
needs_bash = pytest.mark.skipif(sys.platform == "win32", reason="the script needs bash")


def shell(cwd: Path, script: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run a script as GitHub runs a step with ``shell: bash``."""
    return subprocess.run(  # noqa: S603  # text of the action
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],  # noqa: S607
        cwd=cwd,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(cwd.parent),
            "GIT_CONFIG_NOSYSTEM": "1",
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def step(name: str, cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    (script,) = [s["run"] for s in STEPS if s.get("name") == name]
    return shell(cwd, script, **env)


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """A repository with the quickstart. ``main`` has two commits, and ``change`` is a pull request."""
    root = tmp_path / "origin"
    shutil.copytree(ROOT / "examples" / "quickstart", root)
    result = shell(
        root,
        """
        git config --global user.name test
        git config --global user.email test@example.invalid
        git config --global protocol.file.allow always
        git init -q -b main . && git add -A && git commit -q -m one
        git commit -q --allow-empty -m two
        git switch -q -c change && git commit -q --allow-empty -m change
        """,
    )
    assert result.returncode == 0, result.stderr
    return root


def clone(origin: Path, *options: str) -> Path:
    """Make a clone as ``actions/checkout`` does: only the branch of the pull request."""
    folder = origin.parent / "checkout"
    argv = " ".join(
        ["git clone -q --single-branch -b change", *options, origin.as_uri(), "checkout"]
    )
    result = shell(origin.parent, argv)
    assert result.returncode == 0, result.stderr
    return folder


def check(
    folder: Path, config: str = "evalpin.yaml", **env: str
) -> subprocess.CompletedProcess[str]:
    env = {"GITHUB_BASE_REF": "main", "BIN": str(BIN), **env}
    return step("Run evalpin check", folder, CONFIG=config, **env)


# --- the rules of the file ---


def test_each_action_has_a_sha_and_no_input_goes_into_a_script() -> None:
    for each in STEPS:
        if "uses" in each:
            assert re.fullmatch(r"[\w/-]+@[0-9a-f]{40}", each["uses"])
        else:
            assert "${{" not in each["run"]
            assert each["shell"] == "bash"


def test_each_uv_step_has_the_same_folder_and_no_cache() -> None:
    for each in STEPS:
        if "setup-uv" in each.get("uses", ""):
            assert each["with"]["working-directory"] == "${{ runner.temp }}"
            assert each["with"]["enable-cache"] is False
        elif re.search(r"\buvx? ", each.get("run", "")):
            assert each["working-directory"] == "${{ runner.temp }}"


def test_the_fetch_is_only_for_an_event_with_a_base_branch() -> None:
    (condition,) = [s["if"] for s in STEPS if "if" in s]
    assert condition == "github.base_ref != ''"


def test_the_action_runs_only_check() -> None:
    commands = [
        line for s in STEPS for line in s.get("run", "").splitlines() if '/evalpin" ' in line
    ]
    assert commands == [
        '"$BIN/evalpin" check --config "$CONFIG" ${BASE_REF:+--base-ref "$BASE_REF"}'
    ]


def test_the_last_step_gets_the_folder_of_the_installation() -> None:
    (install,) = [s for s in STEPS if s.get("name") == "Install evalpin"]
    assert STEPS[-1]["env"]["BIN"] == f"${{{{ steps.{install['id']}.outputs.bin }}}}"
    assert 'echo "bin=$bin" >> "$GITHUB_OUTPUT"' in install["run"]


def test_the_action_passes_zizmor() -> None:
    result = subprocess.run(  # noqa: S603  # fixed command
        [str(BIN / "zizmor"), "--offline", "--no-progress", str(ROOT / "action.yml")],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


# --- the installation ---


@pytest.fixture
def false_uv(tmp_path: Path) -> dict[str, str]:
    """A ``uv`` that writes its arguments to a file, and installs an ``evalpin`` that does the same."""
    tools = tmp_path / "tools"
    tools.mkdir()
    uv = tools / "uv"
    uv.write_text(
        '#!/bin/sh\necho "$@" >> "$HOME/calls"\n'
        '[ "$1" = check ] && exit\n'
        'env | grep "^UV_" >> "$HOME/settings"\n'
        'if [ "$1" = sync ]; then bin="$UV_PROJECT_ENVIRONMENT/$SCRIPTS"; else bin="$UV_TOOL_BIN_DIR"; fi\n'
        'mkdir -p "$bin" && cp "$0" "$bin/evalpin"\n',
        encoding="utf-8",
    )
    uv.chmod(0o755)
    (tmp_path / "temp").mkdir()
    return {
        "PATH": f"{tools}:{os.environ['PATH']}",
        "GITHUB_ACTION_PATH": "/actions/evalpin",
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "RUNNER_TEMP": str(tmp_path / "temp"),
        "SCRIPTS": "bin",
    }


LOCKED: Final = (
    "sync --no-config --project /actions/evalpin --python 3.13 --frozen --no-editable "
    "--no-default-groups --group build --no-build --no-build-isolation-package evalpin\n"
)


@needs_bash
@pytest.mark.parametrize(
    ("version", "scripts", "install"),
    [
        ("", "bin", LOCKED),
        ("", "Scripts", LOCKED),  # as on Windows
        ("0.2.0", "bin", "tool install --no-config --force --python 3.13 evalpin==0.2.0\n"),
    ],
)
def test_install(
    false_uv: dict[str, str], tmp_path: Path, version: str, scripts: str, install: str
) -> None:
    false_uv["SCRIPTS"] = scripts
    result = step("Install evalpin", tmp_path / "temp", VERSION=version, **false_uv)
    assert result.returncode == 0, result.stderr
    calls = tmp_path / "calls"
    assert calls.read_text(encoding="utf-8") == install
    assert not (tmp_path / ".local").exists()
    # The last step runs the program that this step installed.
    (output,) = (tmp_path / "output").read_text(encoding="utf-8").splitlines()
    env = {**false_uv, "BIN": output.removeprefix("bin="), "CONFIG": "a b.yaml"}
    result = step("Run evalpin check", tmp_path / "temp", **env)
    assert result.returncode == 0, result.stderr
    assert calls.read_text(encoding="utf-8") == f"{install}check --config a b.yaml\n"


@needs_bash
def test_the_settings_of_the_job_for_uv(false_uv: dict[str, str], tmp_path: Path) -> None:
    """Some settings stop the installation, or uv then gets a build tool with no hash. The rest stays."""
    job = {
        "UV_CACHE_DIR": "/shared/cache",
        "UV_HTTP_TIMEOUT": "60",
        "UV_NO_BINARY": "1",
        "UV_NO_BINARY_PACKAGE": "pyyaml",
        "UV_NO_GROUP": "build",
        "UV_NO_SOURCES": "1",
    }
    result = step("Install evalpin", tmp_path / "temp", VERSION="", **job, **false_uv)
    assert result.returncode == 0, result.stderr
    lines = (tmp_path / "settings").read_text(encoding="utf-8").splitlines()
    settings = dict(line.split("=", 1) for line in lines)
    assert settings.keys() == {"UV_CACHE_DIR", "UV_HTTP_TIMEOUT", "UV_PROJECT_ENVIRONMENT"}
    folder = (
        (tmp_path / "output").read_text(encoding="utf-8").strip()[len("bin=") : -len("/env/bin")]
    )
    assert settings["UV_CACHE_DIR"] == f"{folder}/cache"
    assert settings["UV_PROJECT_ENVIRONMENT"] == f"{folder}/env"


@needs_bash
def test_each_installation_has_a_new_folder(false_uv: dict[str, str], tmp_path: Path) -> None:
    for version in ("", "", "0.2.0", "0.2.0"):
        result = step("Install evalpin", tmp_path / "temp", VERSION=version, **false_uv)
        assert result.returncode == 0, result.stderr
    folders = (tmp_path / "output").read_text(encoding="utf-8").splitlines()
    assert len(set(folders)) == 4


@needs_bash
@pytest.mark.parametrize(
    "version",
    ["latest", "0.2", ">=0.1", "0.2.0 --index-url=https://evil.example", "0.2.0\nx", "$(id)"],
)
def test_a_version_that_is_not_exact_is_refused(
    false_uv: dict[str, str], tmp_path: Path, version: str
) -> None:
    result = step("Install evalpin", tmp_path / "temp", VERSION=version, **false_uv)
    assert result.returncode == 2
    assert result.stdout.startswith("error: the input version must be an exact version")
    assert not (tmp_path / "calls").exists()


@needs_bash
def test_an_installation_that_fails_stops_the_job(false_uv: dict[str, str], tmp_path: Path) -> None:
    """For example a wrong hash. Then no later step has a program that it can run."""
    (tmp_path / "tools" / "uv").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    for version in ("", "0.2.0"):
        result = step("Install evalpin", tmp_path / "temp", VERSION=version, **false_uv)
        assert result.returncode == 1
        assert not (tmp_path / "output").exists()


def test_the_lock_file_has_the_build_backend() -> None:
    """The backend is in two places in pyproject.toml. The Action needs the same version in both."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["dependency-groups"]["build"] == project["build-system"]["requires"]


# --- the base branch and the check ---


@needs_bash
def test_a_shallow_checkout_gets_the_base_branch(origin: Path, tmp_path: Path) -> None:
    folder = clone(origin, "--depth=1")
    assert check(folder).returncode == 2
    assert step("Fetch the base branch", folder, GITHUB_BASE_REF="main").returncode == 0
    assert shell(folder, "git rev-list --count origin/main").stdout == "1\n"  # not the full history
    summary = tmp_path / "summary.md"
    result = check(folder, GITHUB_STEP_SUMMARY=str(summary))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "needs 0.7000  0.0000\n" in result.stdout  # the change from the base
    assert summary.read_text(encoding="utf-8").startswith("## evalpin check: exit 0 OK")


@needs_bash
def test_a_full_checkout_keeps_its_history(origin: Path) -> None:
    folder = clone(origin)
    assert step("Fetch the base branch", folder, GITHUB_BASE_REF="main").returncode == 0
    count = shell(folder, "git rev-parse --is-shallow-repository; git rev-list --count origin/main")
    assert count.stdout.split() == ["false", "2"]
    assert check(folder).returncode == 0


@needs_bash
def test_a_checkout_of_some_commits_keeps_them(origin: Path) -> None:
    result = shell(
        origin,
        """
        git switch -q main && for i in 1 2 3 4 5; do git commit -q --allow-empty -m "$i"; done
        git switch -q -C change && git commit -q --allow-empty -m change
        """,
    )
    assert result.returncode == 0, result.stderr
    folder = clone(origin, "--depth=4")
    assert step("Fetch the base branch", folder, GITHUB_BASE_REF="main").returncode == 0
    assert shell(folder, "git rev-list --count HEAD").stdout == "4\n"
    assert check(folder).returncode == 0


@needs_bash
def test_base_ref_is_the_base_of_an_event_with_no_base_branch(origin: Path) -> None:
    folder = clone(origin)
    base = shell(folder, "git rev-parse HEAD~1").stdout.strip()
    no_base = check(folder, GITHUB_BASE_REF="", BASE_REF="")
    assert "no base ref" in no_base.stdout
    result = check(folder, GITHUB_BASE_REF="", BASE_REF=base)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "needs 0.7000  0.0000\n" in result.stdout  # the change from the base
    assert "no base ref" not in result.stdout
    assert check(folder, GITHUB_BASE_REF="", BASE_REF="none; exit 0").returncode == 2


@needs_bash
def test_a_fetch_that_fails_gives_exit_2_of_check_with_the_command(origin: Path) -> None:
    folder = clone(origin, "--depth=1")
    origin.rename(origin.with_name("gone"))  # for example a private repository with no credentials
    fetch = step("Fetch the base branch", folder, GITHUB_BASE_REF="main")
    assert (fetch.returncode, fetch.stdout) == (0, "warning: cannot fetch the base branch\n")
    result = check(folder)
    assert result.returncode == 2
    assert "error: base ref `origin/main` not found." in result.stderr
    assert "git fetch --no-tags --depth=1 origin +refs/heads/main:" in result.stderr


@needs_bash
def test_the_step_fails_with_the_exit_code_of_check(origin: Path) -> None:
    folder = clone(origin)
    prompt = folder / "prompts" / "qa.yaml"
    prompt.write_text(
        prompt.read_text(encoding="utf-8").replace("briefly", "in one word"), encoding="utf-8"
    )
    step("Fetch the base branch", folder, GITHUB_BASE_REF="main")
    assert check(folder).returncode == 3
    assert check(folder, config="no such file; exit 0").returncode == 2
