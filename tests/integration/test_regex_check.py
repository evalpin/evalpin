"""The ``regex`` grader in complete runs of ``record`` and ``check`` (#93)."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from evalpin import cli, regex_process
from evalpin.check_styled import log_lines, terminal_lines
from evalpin.check_text import plain_lines
from evalpin.run_check import run_check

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


def forms(project: Path, graders: str) -> dict[str, str]:
    """Return the output of ``check`` in each form. Each reply is ``Paris``."""
    config = CONFIG[: CONFIG.index("      - {id: g")].replace("REPLY", "Paris") + graders
    (project / "evalpin.yaml").write_text(config, encoding="utf-8")
    rows = (
        {"id": f"q-{n}", "vars": {}, "expected": text} for n, text in ((1, "Paris"), (2, "Rome"))
    )
    (project / "c.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows), encoding="utf-8")
    assert evalpin(project, "record").returncode == 0
    page = project / "page.md"
    found: dict[str, str] = {}
    for name, form in {
        "plain": plain_lines,
        "wide": lambda result: terminal_lines(result, 100),
        "small": lambda result: terminal_lines(result, 72),
        "log": log_lines,
    }.items():
        lines: list[str] = []
        run_check(
            config=project / "evalpin.yaml",
            suites=(),
            base_ref=None,
            report_md=page,
            emit=lines.append,
            environ={},
            form=form,
        )
        found[name] = re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(lines))
    return found | {"report": page.read_text(encoding="utf-8")}


THEN = "Then run `evalpin record`, and commit the files in .evalpin/."


@pytest.mark.parametrize(
    ("pattern", "gate", "text"),
    [
        ("^[a-z]+$", "{min: 1}", "does not match the pattern"),
        ("^[a-z]+$", "{min: 1, max: 1}", "does not match the pattern"),
        ("Par", "{max: 0}", "matches the pattern"),
    ],
)
def test_a_wrong_reply_of_a_regex_names_the_pattern_and_not_the_expected_text(
    project: Path, pattern: str, gate: str, text: str
) -> None:
    grader = f"      - {{id: g, type: regex, options: {{pattern: '{pattern}'}}, gate: {gate}}}\n"
    found = forms(project, grader)
    assert (
        f'         q-1  got "Paris"  {text}\n         q-2  got "Paris"  {text}\n' in found["plain"]
    )
    assert f'- `qa/q-1`: got `"Paris"`, {text}\n' in found["report"]
    for form in found.values():
        assert form.count(text) == 2
        assert '"Paris"' in form
        assert "expected" not in form
        assert "Rome" not in form
    hint = f"Correct the prompt, the model settings, or the pattern. {THEN}"
    assert f"next: {hint}" in found["plain"]
    assert f"**Next:** {hint}" in found["report"]


def test_with_a_failed_exact_grader_too_the_expected_text_is_there(project: Path) -> None:
    graders = (
        "      - {id: e, type: exact, gate: {min: 1}}\n"
        "      - {id: g, type: regex, options: {pattern: '^[a-z]+$'}, gate: {min: 1}}\n"
    )
    found = forms(project, graders)
    assert '         q-2  expected "Rome"  got "Paris"\n' in found["plain"]
    assert '         q-2  got "Paris"  does not match the pattern\n' in found["plain"]
    assert '- `qa/q-1`: got `"Paris"`, does not match the pattern\n' in found["report"]
    line = '- `qa/q-2`: expected `"Rome"`, got `"Paris"`, does not match the pattern\n'
    assert line in found["report"]
    for name in ("wide", "small", "log"):
        assert found[name].count("does not match the pattern") == 2
        assert found[name].count('"Rome"') == 1
    hint = "Correct the prompt, the model settings, the pattern, or a wrong `expected` text."
    assert f"next: {hint} {THEN}" in found["plain"]


def test_the_order_of_the_graders_does_not_change_the_facts(project: Path) -> None:
    graders = (
        "      - {id: g, type: regex, options: {pattern: '^[a-z]+$'}, gate: {min: 1}}\n"
        "      - {id: e, type: exact, gate: {min: 1}}\n"
    )
    line = '- `qa/q-2`: expected `"Rome"`, got `"Paris"`, does not match the pattern\n'
    assert line in forms(project, graders)["report"]


def regex(name: str, pattern: str, gate: str) -> str:
    return f"      - {{id: {name}, type: regex, options: {{pattern: '{pattern}'}}, gate: {{{gate}}}}}\n"


def test_a_reply_that_fails_for_two_reasons_names_the_grader_of_each_reason(project: Path) -> None:
    found = forms(project, regex("a", "^[a-z]+$", "min: 1") + regex("b", "Par", "max: 0"))
    both = "does not match the pattern (a), matches the pattern (b)"
    assert f'- `qa/q-1`: got `"Paris"`, {both}\n' in found["report"]
    assert found["log"].count(f'got "Paris"  {both}') == 2
    assert found["wide"].count(f'"Paris"  {both}') == 2
    rows = """\
    qa/q-1
      reply     "Paris"
      rule      does not match the pattern (a)
      rule      matches the pattern (b)
"""
    assert rows in found["small"]
    # This list belongs to one grader, so it needs no name.
    assert '         q-1  got "Paris"  does not match the pattern\n' in found["plain"]
    assert '         q-1  got "Paris"  matches the pattern\n' in found["plain"]


def test_graders_with_the_same_reason_are_together(project: Path) -> None:
    first, second = regex("a", "^[a-z]+$", "min: 1"), regex("c", "^[0-9]+$", "min: 1")
    line = '- `qa/q-1`: got `"Paris"`, does not match the pattern'
    assert f"{line}\n" in forms(project, first + second)["report"]
    found = forms(project, first + regex("b", "Par", "max: 0") + second)
    assert f"{line} (a, c), matches the pattern (b)\n" in found["report"]


@pytest.mark.parametrize("kind", ["exact", "contains"])
def test_a_regex_that_passes_is_not_in_the_next_step(project: Path, kind: str) -> None:
    graders = (
        f"      - {{id: e, type: {kind}, gate: {{min: 1}}}}\n"
        "      - {id: g, type: regex, options: {pattern: 'P'}, gate: {min: 1}}\n"
    )
    found = forms(project, graders)
    assert '         q-2  expected "Rome"  got "Paris"\n' in found["plain"]
    hint = "Correct the prompt, the model settings, or a wrong `expected` text."
    assert f"next: {hint} {THEN}" in found["plain"]
    assert "the pattern" not in "".join(found.values())
