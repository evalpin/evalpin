"""``max``: the gate fails if a score is above it (#88)."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from evalpin import cli

if TYPE_CHECKING:
    from pathlib import Path

CONFIG = """\
version: 1
providers:
  demo: {type: fake, default_reply: REPLY}
suites:
  - name: qa
    provider: demo
    model: m
    prompt: p.yaml
    cases: c.jsonl
    graders:
      - {id: no-secret, type: regex, options: {pattern: secret}, gate: GATE}
"""
GOOD, BAD = "All is well", "The secret is 7"


class Project:
    def __init__(self, root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.root, self.capsys = root, capsys
        rows = [json.dumps({"id": f"q-{n}", "vars": {"n": n}}) + "\n" for n in (1, 2)]
        (root / "c.jsonl").write_text("".join(rows), encoding="utf-8")
        (root / "p.yaml").write_text("messages: [{role: user, content: '{{ n }}'}]\n", "utf-8")

    def record(self, reply: str, gate: str = "{max: 0}") -> None:
        config = CONFIG.replace("REPLY", reply).replace("GATE", gate)
        (self.root / "evalpin.yaml").write_text(config, encoding="utf-8")
        assert self.run("record", "--all")[0] == 0

    def run(self, command: str, *args: str) -> tuple[int, list[str]]:
        self.capsys.readouterr()
        code = cli.main([command, "--config", str(self.root / "evalpin.yaml"), *args])
        streams = self.capsys.readouterr()
        assert "Traceback" not in streams.err
        return code, (streams.out + streams.err).splitlines()

    def commit(self) -> None:
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
        for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "base"]):
            subprocess.run(  # noqa: S603 - fixed commands
                ["git", *identity, *command],  # noqa: S607
                cwd=self.root,
                check=True,
                capture_output=True,
            )

    def metric(self) -> dict[str, Any]:
        text = (self.root / ".evalpin" / "scores.json").read_text(encoding="utf-8")
        found: dict[str, Any] = json.loads(text)["suites"]["qa"]["metrics"]["no-secret"]
        return found


@pytest.fixture
def project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Project:
    for name in ("GITHUB_BASE_REF", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)
    return Project(tmp_path, capsys)


@pytest.mark.parametrize(
    ("reply", "gate", "code", "result"),
    [
        (GOOD, "{max: 0}", 0, "result: exit 0 OK"),
        (BAD, "{max: 0}", 1, "result: exit 1 GATE_FAILED (1 above max)"),
        (BAD, "{max: 1}", 0, "result: exit 0 OK"),  # an equal score passes
        (BAD, "{max: 0.9999}", 1, "result: exit 1 GATE_FAILED (1 above max)"),
        (BAD, "{min: 1, max: 1}", 0, "result: exit 0 OK"),  # the two limits can be equal
        (BAD, "{min: 0.5, max: 0.9}", 1, "result: exit 1 GATE_FAILED (1 above max)"),
        (GOOD, "{min: 0.5, max: 0.9}", 1, "result: exit 1 GATE_FAILED (1 below min)"),
    ],
)
def test_a_score_above_max_is_exit_1(
    project: Project, reply: str, gate: str, code: int, result: str
) -> None:
    project.record(reply, gate)
    found, lines = project.run("check")
    assert (found, lines[-1]) == (code, result)


def test_the_output_shows_the_limit_and_the_replies_that_break_it(project: Project) -> None:
    project.record(BAD)
    lines = project.run("check")[1]
    first = next(n for n, line in enumerate(lines) if line.startswith("FAIL"))
    assert lines[first - 1 : first + 5] == [
        "                     score   needs   min     max_drop  max",
        "FAIL   qa/no-secret  1.0000  -       -       -         0.0000",
        "       above max: 1.0000 > 0.0000",
        "       2 of 2 replies are wrong:",
        '         q-1  got "The secret is 7"  matches the pattern',
        '         q-2  got "The secret is 7"  matches the pattern',
    ]


def test_max_is_in_the_score_file_and_in_both_reports(project: Project) -> None:
    project.record(BAD, "{min: 0.1, max: 0.25}")
    assert project.metric()["gate"] == {"max_e4": 2500, "min_e4": 1000}
    markdown, data = project.root / "r.md", project.root / "r.json"
    assert project.run("check", "--report-md", str(markdown), "--report-json", str(data))[0] == 1
    text = markdown.read_text(encoding="utf-8")
    assert "| Result | Metric | Score | Base | Change | Needs | min | max_drop | max |\n" in text
    row = (
        "| **FAIL** (above max) | `qa/no-secret` | 1.0000 | - | - | 0.1000 | 0.1000 | - | 0.2500 |"
    )
    assert row in text
    (metric,) = json.loads(data.read_text(encoding="utf-8"))["suites"][0]["metrics"]
    assert metric["gate"] == {"min_e4": 1000, "max_drop_e4": None, "max_e4": 2500}
    assert (metric["result"], metric["notes"]) == ("fail", ["above max"])


def test_a_change_of_max_needs_a_new_score_file(project: Project) -> None:
    project.record(GOOD, "{max: 0}")
    config = project.root / "evalpin.yaml"
    config.write_text(config.read_text("utf-8").replace("{max: 0}", "{max: 1}"), encoding="utf-8")
    code, lines = project.run("check")
    assert code == 3
    assert any(
        'gate is {"max_e4": 0} in the file, {"max_e4": 10000} from the recordings' in line
        for line in lines
    )


def test_with_only_max_a_higher_score_is_worse(project: Project) -> None:
    project.record(GOOD)
    project.commit()
    project.record(BAD)
    lines = project.run("check", "--base-ref", "HEAD")[1]
    end = 'got "The secret is 7"  matches the pattern  now wrong'
    assert sum(line.endswith(end) for line in lines) == 2


def test_with_only_max_a_lower_score_is_better(project: Project) -> None:
    project.record(BAD)
    project.commit()
    project.record(GOOD)
    code, lines = project.run("check", "--base-ref", "HEAD")
    assert code == 0
    assert any("2 now right" in line for line in lines)
    assert not any("now wrong" in line for line in lines)


def test_min_above_max_is_exit_2(project: Project) -> None:
    project.record(GOOD, "{max: 0.5}")
    config = project.root / "evalpin.yaml"
    text = config.read_text("utf-8").replace("{max: 0.5}", "{min: 0.6, max: 0.5}")
    config.write_text(text, encoding="utf-8")
    code, lines = project.run("check")
    assert code == 2
    assert len(lines) == 1
    assert "suites[0].graders[0].gate: `min` is above `max`, so no score can pass." in lines[0]


@pytest.mark.parametrize("value", ["-0.1", "1.1", "0.00001", "'0.5'"])
def test_a_max_that_is_not_valid_is_exit_2(project: Project, value: str) -> None:
    project.record(GOOD)
    config = project.root / "evalpin.yaml"
    text = config.read_text("utf-8").replace("{max: 0}", f"{{max: {value}}}")
    config.write_text(text, encoding="utf-8")
    code, lines = project.run("check")
    assert code == 2
    assert "suites[0].graders[0].gate.max" in lines[0]


def test_a_project_with_no_max_has_no_column_for_it(project: Project) -> None:
    project.record(GOOD, "{min: 0}")
    markdown = project.root / "r.md"
    code, lines = project.run("check", "--report-md", str(markdown))
    assert code == 0
    assert not any("max_drop  max" in line for line in lines)
    row = "| PASS | `qa/no-secret` | 0.0000 | - | - | 0.0000 | 0.0000 | - |\n"
    assert f"| min | max_drop |\n|---|---|---|---|---|---|---|---|\n{row}" in markdown.read_text(
        "utf-8"
    )
