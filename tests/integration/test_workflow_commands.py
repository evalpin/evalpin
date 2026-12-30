"""No text of a pull request can put a GitHub command in the job log.

GitHub reads ``##[name]text`` at any place of a line, and ``::name::text`` at the start of a line.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

import pytest
from hypothesis import given
from hypothesis import strategies as st

from evalpin import errors, run_check
from evalpin.errors import UsageError

COMMAND = re.compile(r"##\[|::.*::")
EVIL = "##[add-mask]warning ::add-mask::error"
SHOWN = r"##\[add-mask]warning :\:add-mask::error"
CONFIG = """\
version: 1
providers:
  demo: {type: fake, default_reply: ok}
suites:
  - name: qa
    provider: demo
    model: fake-1
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - {id: exact-answer, type: exact, gate: {min: 0.5}}
"""


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("##[error]x", r"##\[error]x"),
        ("a ##[add-mask]b ##[group]c", r"a ##\[add-mask]b ##\[group]c"),
        ("###[x]", r"###\[x]"),
        ("::error::boo", r":\:error::boo"),
        ("  ::error file=a.py,line=1::boo", r"  :\:error file=a.py,line=1::boo"),
        ("x ::add-mask::a ::add-mask::b", r"x :\:add-mask:\:a :\:add-mask::b"),
        (":::a::", r":\:\:a::"),
        ("::::", r":\:::"),
        ("a\n::error::b\nc", "a\n:\\:error::b\nc"),
    ],
)
def test_a_command_is_not_a_command_after_the_change(text: str, expected: str) -> None:
    assert errors.escape_commands(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "std::vector",
        "::",
        ":::",
        "# [x]",
        "## [x]",
        "#[x]",
        "a: b",
        "https://a.example/b",
        "a::b\nc::d",
        "error: evalpin.yaml: line 1",
        r"##\[x] :\:a::",
    ],
)
def test_normal_text_stays(text: str) -> None:
    assert errors.escape_commands(text) == text


@given(st.text(alphabet=":#[]a \\\n", max_size=30))
def test_no_text_is_a_command_after_the_change(text: str) -> None:
    result = errors.escape_commands(text)
    assert not any(COMMAND.search(line) for line in result.split("\n"))
    assert errors.escape_commands(result) == result
    assert result.replace("\\", "") == text.replace("\\", "")


# --- the real command ---


def evalpin(cwd: Path, *argv: str, **env: str) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_"))}
    return subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-m", "evalpin", *argv],
        cwd=cwd,
        env={**clean, **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
    write_prompt(tmp_path, "hello")
    (tmp_path / "cases.jsonl").write_text(
        '{"id": "q-1", "vars": {}, "expected": "ok"}\n', encoding="utf-8"
    )
    assert evalpin(tmp_path, "record").returncode == 0
    return tmp_path


def write_prompt(root: Path, content: str) -> None:
    prompt = {"messages": [{"role": "user", "content": content}]}
    (root / "prompt.yaml").write_text(json.dumps(prompt), encoding="utf-8")


def _orphan(root: Path) -> None:
    if sys.platform == "win32":
        pytest.skip("Windows does not permit this file name")
    (root / f".evalpin/recordings/qa/{EVIL}.json").write_text("{}", encoding="utf-8")


def _prompt(root: Path) -> None:
    write_prompt(root, f"line 1\n{EVIL}\n{EVIL}")


def _template_error(root: Path) -> None:
    write_prompt(root, "{{ ['a']['" + EVIL + "'] }}")


def _config_key(root: Path) -> None:
    (root / "evalpin.yaml").write_text(f'{CONFIG}"{EVIL}": 1\n', encoding="utf-8")


def _recording_field(root: Path) -> None:
    path = root / ".evalpin/recordings/qa/q-1.json"
    data = {EVIL: 1, **json.loads(path.read_text(encoding="utf-8"))}
    path.write_text(json.dumps(data), encoding="utf-8")


def _score_file(root: Path) -> None:
    path = root / ".evalpin/scores.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["suites"][EVIL] = data["suites"]["qa"]
    path.write_text(json.dumps(data), encoding="utf-8")


def _nothing(_root: Path) -> None:
    pass


@pytest.mark.parametrize(
    ("change", "argv", "code"),
    [
        (_orphan, ["check"], 0),
        (_prompt, ["check"], 3),
        (_template_error, ["check"], 2),
        (_template_error, ["record"], 2),
        (_config_key, ["check"], 2),
        (_config_key, ["record"], 2),
        (_recording_field, ["check"], 3),
        (_score_file, ["check"], 2),
        (_nothing, ["check", "--suite", EVIL], 2),
        (_nothing, ["check", "--config", EVIL], 2),
        (_nothing, ["check", f"--{EVIL}"], 2),
        (_nothing, [EVIL], 2),
    ],
)
def test_the_output_and_the_report_have_no_command(
    project: Path, change: object, argv: list[str], code: int
) -> None:
    change(project)  # type: ignore[operator]
    result = evalpin(project, *argv, GITHUB_STEP_SUMMARY=str(project / "summary.md"))
    assert result.returncode == code, result.stderr
    texts = [result.stdout + result.stderr]
    if argv[0] == "check" and (project / "summary.md").exists():
        texts.append((project / "summary.md").read_text(encoding="utf-8"))
    for text in texts:
        assert r"##\[add-mask]" in text
        assert not [line for line in text.splitlines() if COMMAND.search(line)]


@pytest.mark.skipif(not Path("/dev/stdout").exists(), reason="needs /dev/stdout")
@pytest.mark.parametrize("variable", [False, True])
def test_a_report_on_stdout_has_no_command(project: Path, variable: bool) -> None:
    _orphan(project)
    if variable:
        result = evalpin(project, "check", GITHUB_STEP_SUMMARY="/dev/stdout")
    else:
        result = evalpin(project, "check", "--report-md", "/dev/stdout")
    assert result.returncode == 0
    assert result.stdout.count(SHOWN) == 2  # the line and the report
    assert not [line for line in result.stdout.splitlines() if COMMAND.search(line)]


ANNOTATION = (
    "::error title=evalpin check::The gate fails: qa/exact-answer 0.0000 (min 0.5000). "
    "The log and the job summary have the details."
)


@pytest.fixture
def failing(project: Path) -> Path:
    """Return a project with a gate that fails and a recorded reply that has a command."""
    text = CONFIG.replace("default_reply: ok", f"default_reply: '{EVIL}'")
    (project / "evalpin.yaml").write_text(text, encoding="utf-8")
    shutil.rmtree(project / ".evalpin")
    evalpin(project, "record")
    return project


def test_only_the_annotation_is_a_command(failing: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_"))}
    done = subprocess.run(
        [sys.executable, "-m", "evalpin", "check"],
        cwd=failing,
        env={**env, "GITHUB_ACTIONS": "true", "PYTHONUTF8": "1"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    lines = done.stdout.splitlines()
    assert done.returncode == 1
    assert SHOWN in done.stdout
    assert [line for line in lines if COMMAND.search(line)] == [ANNOTATION]
    assert lines[-2:] == ["result: exit 1 GATE_FAILED (1 below min)", ANNOTATION]


def test_the_annotation_is_not_in_stdout_or_in_a_report(failing: Path) -> None:
    done = evalpin(
        failing, "check", "--report-json", "r.json", "--report-md", "r.md", GITHUB_ACTIONS="true"
    )
    assert done.returncode == 1
    assert done.stderr == ANNOTATION + "\n"
    texts = [done.stdout, *((failing / name).read_text("utf-8") for name in ("r.json", "r.md"))]
    assert not [text for text in texts if "::error title" in text]


@pytest.mark.parametrize("value", [None, "", "false", "1"])
def test_there_is_no_annotation_outside_of_github_actions(failing: Path, value: str | None) -> None:
    done = evalpin(failing, "check", **({} if value is None else {"GITHUB_ACTIONS": value}))
    assert (done.returncode, done.stderr) == (1, "")


def test_there_is_no_annotation_if_check_passes(project: Path) -> None:
    done = evalpin(project, "check", GITHUB_ACTIONS="true")
    assert (done.returncode, done.stderr) == (0, "")


def test_a_file_gets_no_annotation(failing: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_"))}
    with (failing / "log.txt").open("wb") as log:
        done = subprocess.run(
            [sys.executable, "-m", "evalpin", "check"],
            cwd=failing,
            env={**env, "GITHUB_ACTIONS": "true"},
            stdout=log,
            stderr=log,
            check=False,
            timeout=60,
        )
    assert done.returncode == 1
    assert "::error title" not in (failing / "log.txt").read_text("utf-8")


@pytest.mark.parametrize("code", [1, 3])
@pytest.mark.parametrize("kind", ["full disk", "no reader"])
def test_a_broken_stderr_does_not_change_the_exit_code(failing: Path, kind: str, code: int) -> None:
    if code == 3:
        write_prompt(failing, "new")
    if kind == "full disk":
        if not Path("/dev/full").exists():
            pytest.skip("no /dev/full on this system")
        stderr = os.open("/dev/full", os.O_WRONLY)
    else:
        reader, stderr = os.pipe()
        os.close(reader)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_"))}
    try:
        done = subprocess.run(
            [sys.executable, "-m", "evalpin", "check"],
            cwd=failing,
            env={**env, "GITHUB_ACTIONS": "true", "PYTHONUTF8": "1"},
            stdout=subprocess.PIPE,
            stderr=stderr,
            encoding="utf-8",
            check=False,
            timeout=60,
        )
    finally:
        os.close(stderr)
    assert done.returncode == code
    assert done.stdout.splitlines()[-1].startswith(f"result: exit {code} ")


@pytest.mark.parametrize("works", [True, False])
def test_the_annotation_comes_after_the_score_file(
    failing: Path, monkeypatch: pytest.MonkeyPatch, works: bool
) -> None:
    scores = failing / ".evalpin/scores.json"
    scores.unlink()
    seen: list[bool] = []

    def no_write(*_args: object) -> NoReturn:
        raise UsageError("cannot write the score file")

    def check() -> None:
        run_check.run_check(
            config=failing / "evalpin.yaml",
            suites=(),
            base_ref=None,
            report_md=None,
            write_scores=True,
            emit=lambda _line: None,
            environ={},
            annotate=lambda _result: seen.append(scores.exists()),
        )

    if works:
        check()
    else:
        monkeypatch.setattr(run_check, "write_scores", no_write)
        with pytest.raises(UsageError):
            check()
    assert seen == ([True] if works else [])


def test_a_bug_in_the_annotation_does_not_change_the_result(failing: Path) -> None:
    code = (
        "import sys; from evalpin import annotation, cli\n"
        "def broken(_): raise ValueError(sys.argv[1])\n"
        "annotation.error_command = broken\n"
        "sys.exit(cli.main(['check']))\n"
    )
    done = subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-c", code, EVIL],
        cwd=failing,
        env={**os.environ, "GITHUB_ACTIONS": "true", "PYTHONUTF8": "1"},
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    assert done.returncode == 1
    assert "warning: the annotation for GitHub Actions is missing" in done.stdout
    assert not [line for line in done.stdout.splitlines() if COMMAND.search(line)]


def test_a_bug_message_and_a_traceback_have_no_command(project: Path) -> None:
    code = (
        "import sys; from evalpin import cli, run_check\n"
        "def broken(**_): print(sys.argv[1], file=sys.stderr); raise ValueError(sys.argv[1])\n"
        "run_check.run_check = broken\n"
        "sys.exit(cli.main(['check']))\n"
    )
    result = subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-c", code, EVIL],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 70
    assert result.stderr.count(SHOWN) == 2
    assert not [line for line in result.stderr.splitlines() if COMMAND.search(line)]
