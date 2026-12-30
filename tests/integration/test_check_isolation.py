"""``evalpin check`` uses no network, no provider, and no API key (#25).

The tests run the installed command in a child process, with the Markdown report and the job
summary on. ``sitecustomize.py`` puts a guard into the child before evalpin starts. The guard blocks
and lists each socket call. It also lists the loaded modules, the environment variables that
the process reads, and its child processes. The audit events come from the C code of Python, so the
guard also finds a socket that does not use the module ``socket``.

Limits: the guard does not see a socket of a compiled extension, or the sockets of ``git``. For these,
the CI job ``example-check`` runs ``check`` in a network namespace that has no route.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Final, NamedTuple

import pytest

from evalpin import scorefile
from evalpin.config import load_project
from evalpin.messages import ProviderResponse, Usage
from evalpin.paths import score_file_path
from evalpin.recordings import make_recording, write_recording
from evalpin.run_check import evaluate, prepare

KEY: Final = "MY_API_KEY"
COMMAND: Final = Path(sys.executable).parent / "evalpin"
# git commands that read only the local repository.
LOCAL_GIT: Final = {
    *("cat-file", "diff", "for-each-ref", "ls-files", "ls-tree", "rev-list", "rev-parse"),
}
CLIENTS: Final = (
    *("aiohttp", "anthropic", "evalpin.providers", "h11", "http.client", "httpcore", "httpx"),
    *("litellm", "openai", "requests", "ssl", "urllib.request", "urllib3"),
)

GUARD: Final = """
import atexit, json, os, sys

log = {"sockets": [], "children": [], "reads": [], "copies": []}
path = os.environ["GUARD_LOG"]

def hook(event, args):
    if event.startswith("socket."):
        log["sockets"].append(event)
        raise RuntimeError("the guard blocks " + event)
    if event in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn"):
        argv = args[1] if event == "subprocess.Popen" else [event]
        # On Windows it is one text.
        log["children"].append(argv.split() if isinstance(argv, str) else list(argv))

class Environ(type(os.environ)):
    def __getitem__(self, name):
        log["reads"].append(os.fsdecode(name))
        return super().__getitem__(name)

    def items(self):  # a copy of all variables, for a child process
        log["copies"].append(sys._getframe(1).f_globals["__name__"])
        return [(name, super(Environ, self).__getitem__(name)) for name in self]

def write():
    log["modules"] = sorted(sys.modules)
    with open(path, "w") as file:
        json.dump(log, file)

atexit.register(write)
os.environ.__class__ = Environ
sys.addaudithook(hook)
"""


class Result(NamedTuple):
    code: int
    output: str  # stdout, stderr, the report, and the job summary
    broken: list[str]  # the rules that the process broke
    children: list[list[str]]


def broken_rules(log: dict[str, list[str]], children: list[list[str]]) -> list[str]:
    """Return one text for each rule that the process broke."""
    loaded = [m for m in log["modules"] if any(m == c or m.startswith(f"{c}.") for c in CLIENTS)]
    return [
        *(f"socket: {event}" for event in log["sockets"]),
        *(f"module: {name}" for name in loaded),
        *(f"key: {name}" for name in log["reads"] if name == KEY),
        *(
            f"copy of the environment: {name}"
            for name in log["copies"]
            if name != "evalpin.baseref"
        ),
        *(f"process: {c}" for c in children if c[0] != "git" or c[1] not in LOCAL_GIT),
    ]


def guarded(argv: list[str], cwd: Path, files: Path, **env: str) -> Result:
    """Run a command with the guard."""
    files.mkdir()
    (files / "sitecustomize.py").write_text(GUARD, encoding="utf-8")
    log_file, summary = files / "log.json", files / "summary.md"
    result = subprocess.run(  # noqa: S603  # fixed commands of the tests
        argv,
        cwd=cwd,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(files),
            "PYTHONPATH": str(files),
            "GUARD_LOG": str(log_file),
            "GITHUB_STEP_SUMMARY": str(summary),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    log = json.loads(log_file.read_text(encoding="utf-8"))
    report = cwd / "report.md"
    texts = [file.read_text(encoding="utf-8") for file in (report, summary) if file.exists()]
    return Result(
        result.returncode,
        "\n".join([result.stdout, result.stderr, *texts]),
        broken_rules(log, log["children"]),
        log["children"],
    )


def git(cwd: Path, *argv: str) -> None:
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
    subprocess.run(  # noqa: S603
        ["git", *identity, *argv],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def record(root: Path, reply: str) -> None:
    """Write the recordings and the score file of the project, with no provider."""
    project = load_project(root / "evalpin.yaml")
    response = ProviderResponse(
        text=reply, finish_reason="stop", model="m-1", usage=Usage(1, 1), raw={}
    )
    for prepared in prepare(project):
        write_recording(prepared.path, make_recording(prepared.material, response, Decimal(0)))
    metrics = scorefile.from_metrics(evaluate(project).metrics)
    scorefile.write_if_changed(
        score_file_path(root), scorefile.updated(None, metrics, config_suites=["qa"])
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A project with a live provider, which is committed as ``origin/main``."""
    root = tmp_path / "repo"
    root.mkdir()
    (root / "evalpin.yaml").write_text(
        "version: 1\nproviders:\n  llm:\n    type: openai-compatible\n"
        f"    base_url: https://api.openai.com/v1\n    api_key_env: {KEY}\n"
        "suites:\n  - name: qa\n    provider: llm\n    model: m-1\n"
        "    prompt: prompt.yaml\n    cases: cases.jsonl\n"
        "    graders:\n      - {id: g, type: exact, gate: {min: 0.5, max_drop: 0.1}}\n",
        encoding="utf-8",
    )
    (root / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: 'Say {{ q }}'}\n", encoding="utf-8"
    )
    (root / "cases.jsonl").write_text(
        '{"id": "c-1", "vars": {"q": "one"}, "expected": "good"}\n', encoding="utf-8"
    )
    record(root, "good")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return root


def break_nothing(_root: Path) -> None:
    """Keep the state of the base branch."""


def break_score(root: Path) -> None:
    record(root, "bad")


def break_prompt(root: Path) -> None:
    path = root / "prompt.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("Say", "Tell"), encoding="utf-8")


def break_config(root: Path) -> None:
    path = root / "evalpin.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "unknown: 1\n", encoding="utf-8")


def break_base(root: Path) -> None:
    git(root, "update-ref", "-d", "refs/remotes/origin/main")


# --- the real command ---


@pytest.mark.parametrize(
    ("change", "code", "name", "runs_git"),
    [
        (break_nothing, 0, "OK", True),
        (break_score, 1, "GATE_FAILED", True),
        (break_config, 2, "USAGE_ERROR", False),
        (break_base, 2, "USAGE_ERROR", True),
        (break_prompt, 3, "STALE", True),
    ],
)
def test_check_uses_no_network_no_provider_and_no_key(
    repo: Path, tmp_path: Path, change: object, code: int, name: str, runs_git: bool
) -> None:
    assert callable(change)
    change(repo)
    argv = [str(COMMAND), "check", "--report-md", "report.md"]
    outputs = []
    # The value "qa" is in the output. If check gave the key to the redactor, the output would
    # have "***" in its place.
    for number, key in enumerate(({}, {KEY: "my-canary"}, {KEY: "qa"})):
        result = guarded(argv, repo, tmp_path / f"guard-{number}", GITHUB_BASE_REF="main", **key)
        assert result.code == code, result.output
        assert result.broken == []
        assert bool(result.children) == runs_git
        assert result.output.count(f"## evalpin check: exit {code} {name}") == 2
        outputs.append(result.output)
    assert outputs[0] == outputs[1] == outputs[2]
    assert "qa" in outputs[0] or name == "USAGE_ERROR"


# --- the guard finds each problem ---


@pytest.mark.parametrize(
    ("script", "problem"),
    [
        ("import socket; socket.socket()", "socket: socket.__new__"),
        ("import _socket; _socket.socket()", "socket: socket.__new__"),
        ("import socket; socket.getaddrinfo('x.invalid', 1)", "socket: socket.getaddrinfo"),
        ("import httpx", "module: httpx"),
        ("import evalpin.providers", "module: evalpin.providers"),
        ("import evalpin.providers.openai_compat", "module: evalpin.providers.openai_compat"),
        (f"import os; os.getenv('{KEY}')", f"key: {KEY}"),
        (f"import os; '{KEY}' in os.environ", f"key: {KEY}"),
        ("import os; os.environ.copy()", f"key: {KEY}"),
        ("import os; dict(os.environ.items())", "copy of the environment: __main__"),
        (
            "import subprocess; subprocess.run(['git', 'fetch'], capture_output=True)",
            "process: ['git', 'fetch']",
        ),
    ],
)
def test_the_guard_finds_a_broken_rule(tmp_path: Path, script: str, problem: str) -> None:
    argv = [sys.executable, "-c", script]
    assert problem in guarded(argv, tmp_path, tmp_path / "guard", **{KEY: "my-canary"}).broken


def test_the_guard_accepts_a_process_that_breaks_no_rule(tmp_path: Path) -> None:
    argv = [sys.executable, "-c", "import json, os; os.getenv('HOME')"]
    assert guarded(argv, tmp_path, tmp_path / "guard", **{KEY: "my-canary"}).broken == []
