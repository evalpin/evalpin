"""The ``regex`` grader in complete runs of ``record`` and ``check`` (#93)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from evalpin import cli, regex_process

needs_limits = pytest.mark.skipif(
    not regex_process.HAS_LIMITS, reason="this system has no limit for CPU time"
)

CONFIG = """\
version: 1
providers:
  demo: {type: fake, default_reply: "REPLY"}
suites:
  - name: qa
    provider: demo
    model: m
    prompt: p.yaml
    cases: c.jsonl
    graders:
      - {id: g, type: regex, options: {pattern: 'PATTERN'}, gate: {min: 1, max_drop: 0}}
"""
CLEAN = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_"))}
IDENTITY = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")


def run(cwd: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(  # noqa: S603 - fixed commands of the tests
        argv, cwd=cwd, env=CLEAN, capture_output=True, text=True, check=False, timeout=60
    )
    assert "Traceback" not in result.stderr
    return result


def evalpin(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return run(cwd, sys.executable, "-m", "evalpin", *args)


def write(root: Path, reply: str, pattern: str) -> None:
    text = CONFIG.replace("REPLY", reply).replace("PATTERN", pattern)
    (root / "evalpin.yaml").write_text(text, encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    write(tmp_path, "order 12", "[0-9]+")
    (tmp_path / "p.yaml").write_text("messages: [{role: user, content: hi}]\n", encoding="utf-8")
    cases = "".join(json.dumps({"id": f"q-{n}", "vars": {"n": n}}) + "\n" for n in range(3))
    (tmp_path / "c.jsonl").write_text(cases, encoding="utf-8")
    assert evalpin(tmp_path, "record").returncode == 0
    return tmp_path


def test_a_reply_that_the_pattern_does_not_match_any_more_fails_the_gate(project: Path) -> None:
    git = ("git", *IDENTITY)
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "base"]):
        assert run(project, *git, *args).returncode == 0
    assert evalpin(project, "check", "--base-ref", "main").returncode == 0

    write(project, "no number", "[0-9]+")
    for path in (project / ".evalpin" / "recordings" / "qa").iterdir():
        path.unlink()
    assert evalpin(project, "record").returncode == 0
    result = evalpin(project, "check", "--base-ref", "main")
    assert result.returncode == 1
    assert "3 replies changed from main: 3 now wrong" in result.stdout


def test_the_comparison_with_the_base_leaves_out_a_judge(project: Path) -> None:
    """The grade of the old reply is not known, so only ``regex`` decides if a reply is worse."""

    def add_judge() -> None:
        path = project / "evalpin.yaml"
        text = path.read_text(encoding="utf-8")
        judge = "  judge: {type: fake, default_reply: '{\"score\": 5}'}\n"
        grader = "      - {id: j, type: llm-rubric, provider: judge, model: m, options: {rubric: Good.}}\n"
        text = text.replace("suites:\n", judge + "suites:\n") + grader
        path.write_text(text, encoding="utf-8")

    git = ("git", *IDENTITY)
    add_judge()
    assert evalpin(project, "record").returncode == 0
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "base"]):
        assert run(project, *git, *args).returncode == 0
    write(project, "no number", "[0-9]+")
    add_judge()
    for path in (project / ".evalpin" / "recordings").rglob("*.json"):
        path.unlink()
    assert evalpin(project, "record").returncode == 0
    result = evalpin(project, "check", "--base-ref", "main")
    assert (result.returncode, result.stderr) == (1, "")
    assert "3 now wrong" in result.stdout


def commit_base(project: Path) -> None:
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "base"]):
        assert run(project, "git", *IDENTITY, *args).returncode == 0


def record_again(project: Path, reply: str, pattern: str) -> None:
    write(project, reply, pattern)
    for path in (project / ".evalpin" / "recordings").rglob("*.json"):
        path.unlink()
    assert evalpin(project, "record").returncode == 0


@needs_limits
@pytest.mark.parametrize(("reply", "code"), [("aaa", 0), ("c", 1)])
def test_a_slow_reply_on_the_base_is_a_notice_and_the_gate_decides(
    project: Path, reply: str, code: int
) -> None:
    record_again(project, "a" * 40 + "b", "b")
    commit_base(project)
    record_again(project, reply, "(a+)+$")  # fast for the new replies, slow for the old ones
    result = evalpin(project, "check", "--base-ref", "main")
    assert (result.returncode, result.stderr) == (code, "")
    assert "3 replies changed from main: 3 not compared" in result.stdout
    lines = [line for line in result.stdout.splitlines() if line.startswith("notice: qa/g:")]
    assert lines == [
        "notice: qa/g: the replies on the base are not compared: the pattern needs more than 2 s of "
        'CPU time at case "q-0"'
    ]


@pytest.mark.parametrize("missing", [False, True])
def test_the_comparison_runs_the_pattern_only_on_the_old_replies(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    missing: bool,
) -> None:
    """A suite with a missing recording has no scores. Then its new replies need a run too."""
    commit_base(project)
    record_again(project, "no number", "[0-9]+")
    if missing:
        (project / ".evalpin" / "recordings" / "qa" / "q-2.json").unlink()
    texts: list[list[str]] = []
    real = regex_process.matches

    def matches(pattern: str, flags: list[str], replies: list[str], *, full: bool) -> list[bool]:
        texts.append(replies)
        return real(pattern, flags, replies, full=full)

    monkeypatch.setattr("evalpin.graders.deterministic.matches", matches)
    monkeypatch.chdir(project)
    code = cli.main(["check", "--base-ref", "main"])
    out = capsys.readouterr().out
    count = 2 if missing else 3
    assert code == (3 if missing else 1)
    assert f"{count} replies changed from main: {count} now wrong" in out
    assert sorted(texts) == [["no number"] * count, ["order 12"] * count]


@needs_limits
def test_a_slow_pattern_is_exit_2_with_one_line(project: Path) -> None:
    write(project, "a" * 40 + "b", "(a+)+$")
    result = evalpin(project, "record")
    assert (result.returncode, result.stderr.splitlines()) == (
        2,
        [
            'error: qa/g: the pattern needs more than 2 s of CPU time at case "q-0". '
            "Use a simpler pattern."
        ],
    )


def children(pid: int) -> list[int]:
    text = Path(f"/proc/{pid}/task/{pid}/children").read_text("utf-8")
    return [int(child) for child in text.split()]


def is_running(pid: int) -> bool:
    """Return whether the process exists and is not dead already."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return text.rpartition(")")[2].split()[0] not in {"Z", "X"}


@pytest.mark.skipif(not Path("/proc/self/task").exists(), reason="needs /proc")
def test_ctrl_c_ends_the_process_of_the_pattern(project: Path) -> None:
    """The child ignores Ctrl-C in the engine, so the parent must stop it."""
    write(project, "a" * 40 + "b", "(a+)+$")
    # With the normal limit the child ends after 2 s, also if nobody stops it.
    script = (
        "import sys; from evalpin import cli, regex_process;"
        "regex_process.EACH_S = regex_process.TOTAL_S = 60; sys.exit(cli.main(['check']))"
    )
    evalpin(project, "record")  # it writes the recordings, and then the score stops
    with subprocess.Popen(  # noqa: S603 - a fixed command
        [sys.executable, "-c", script],
        cwd=project,
        env=CLEAN,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as parent:
        seen: dict[int, float] = {}
        child = 0
        while not child and parent.poll() is None:  # the first child only compiles, and it ends
            for pid in children(parent.pid):
                if time.monotonic() - seen.setdefault(pid, time.monotonic()) > 0.5:
                    child = pid
            time.sleep(0.02)
        assert child
        parent.send_signal(signal.SIGINT)
        _, error = parent.communicate(timeout=30)
    assert (parent.returncode, "Traceback" in error) == (130, False)
    deadline = time.monotonic() + 10
    while is_running(child) and time.monotonic() < deadline:  # the system needs some time
        time.sleep(0.02)
    assert not is_running(child)
