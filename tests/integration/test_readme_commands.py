"""Tests for scripts/readme_commands.sh: the README quickstart and the tool agree (#40)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the script needs bash")

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "readme_commands.sh"
README = (ROOT / "README.md").read_text(encoding="utf-8")


def run(*args: str, **extra_env: str) -> tuple[int, str, str]:
    """Run the script with the evalpin of this environment on PATH."""
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]])
    result = subprocess.run(  # noqa: S603  # fixed script, files of the test
        ["bash", str(SCRIPT), *args],  # noqa: S607  # bash from PATH
        env={"PATH": path, "HOME": os.environ.get("HOME", "/tmp"), **extra_env},  # noqa: S108
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    return result.returncode, result.stdout, result.stderr


def run_text(tmp_path: Path, text: str, **extra_env: str) -> tuple[int, str, str]:
    readme = tmp_path / "README.md"
    readme.write_text(text, encoding="utf-8")
    return run(str(readme), **extra_env)


def block(commands: str, output: str | None = None) -> str:
    text = f"<!-- ci:quickstart -->\n```bash\n{commands}\n```\n"
    if output is not None:
        text += f"\n<!-- ci:output -->\n```text\n{output}\n```\n"
    return text


def test_the_readme_agrees_with_the_tool() -> None:
    code, out, err = run()
    assert (code, err) == (0, "")
    assert out.splitlines()[-1].startswith("OK: 7 README commands ran")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("evalpin check                # exit 3", "evalpin check", "exit code 3, but the README"),
        ("✓ qa/exact", "✕ qa/exact", "the output is not the output in the README"),
        ("(4 stale, 0 missing)", "(3 stale, 0 missing)", "the output is not the output"),
        ("s/Answer briefly/", "s/No such text/", "exit code 0, but the README says 3"),
        ("evalpin record               #", "evalpin rekord               #", "exit code 2"),
    ],
)
def test_a_readme_that_does_not_agree_fails(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    assert old in README
    code, _, err = run_text(tmp_path, README.replace(old, new, 1))
    assert code == 1
    assert message in err


def test_blocks_with_no_marker_do_not_run(tmp_path: Path) -> None:
    code, out, _ = run_text(tmp_path, "```bash\nexit 9\n```\n" + block("echo one"))
    assert code == 0
    assert out.splitlines()[0] == "$ echo one"


@pytest.mark.parametrize(
    ("expected", "code"),
    [
        ("a\nb\nc", 0),
        ("a\n...", 0),
        ("...\nc", 0),
        ("a\n...\nc", 0),
        ("a\nb\n...\nc\n...", 0),  # "..." can stand for no line
        ("a\nb", 1),
        ("a\nb\nc\nd", 1),
        ("...\nb", 1),
        ("c\n...\na", 1),
    ],
)
def test_three_dots_stand_for_any_lines(tmp_path: Path, expected: str, code: int) -> None:
    assert run_text(tmp_path, block(r"printf 'a\nb\nc\n'", expected))[0] == code


def test_stderr_is_part_of_the_output(tmp_path: Path) -> None:
    assert run_text(tmp_path, block("echo problem >&2", "problem"))[0] == 0


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("No marker at all.\n", "has no command with the marker"),
        ("<!-- ci:quickstart -->\n\n```bash\ntrue\n```\n", "the line after the marker"),
        ("<!-- ci:quickstart -->\n```sh\ntrue\n```\n", "the line after the marker"),
        ("<!-- ci:quickstart -->\n```bash\ntrue\n", "does not end"),
        ("text <!-- ci:quickstart -->\n```bash\ntrue\n```\n", "alone on its line"),
        (block("echo a \\\necho b"), "one command on one line"),
    ],
)
def test_a_wrong_block_fails(tmp_path: Path, text: str, message: str) -> None:
    code, _, err = run_text(tmp_path, text)
    assert code == 1
    assert message in err


def test_the_commands_get_no_key_and_no_ci_variable(tmp_path: Path) -> None:
    command = 'test -z "${OPENAI_API_KEY:-}${GITHUB_BASE_REF:-}"'
    code, _, err = run_text(tmp_path, block(command), OPENAI_API_KEY="k", GITHUB_BASE_REF="main")
    assert (code, err) == (0, "")


def test_wrong_usage_exits_2(tmp_path: Path) -> None:
    assert run(str(tmp_path / "missing.md"))[0] == 2
    assert run("a", "b")[0] == 2
