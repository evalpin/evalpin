"""``check --write-scores`` writes the score file from the recordings, and calls no provider (#90)."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest

from evalpin import cli, paths
from evalpin.providers.fake import FakeProvider

if TYPE_CHECKING:
    from pathlib import Path

CONFIG = """\
version: 1
providers:
  demo: {type: fake, default_reply: Ok}
suites:
  - {name: a, provider: demo, model: m, prompt: a.yaml, cases: a.jsonl, graders: [GRADER_A]}
  - {name: b, provider: demo, model: m, prompt: b.yaml, cases: b.jsonl, graders: [GRADER_B]}
"""
GRADER = "{id: g, type: exact, gate: {min: 0.5}}"
WRONG = "{id: g, type: exact, gate: {min: 0.4}}"
HINT = "  next     Run `evalpin check --write-scores`, then commit .evalpin/scores.json."
WRITTEN = (
    "  notice   the new scores differ from .evalpin/scores.json. "
    "The last step of this run writes the file."
)
KEPT = (
    "  notice   the score file keeps the old scores, because a recording is stale or missing (1): b"
)


class Project:
    """Two suites, `a` and `b`, with two cases each. The reply `Ok` is right for one of them."""

    def __init__(self, root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.root, self.capsys = root, capsys
        self.config = root / "evalpin.yaml"
        self.file = root / ".evalpin" / "scores.json"
        for name in ("a", "b"):
            self.prompt(name, "hello")
            (root / f"{name}.jsonl").write_text(
                '{"id": "1", "vars": {}, "expected": "Ok"}\n{"id": "2", "vars": {}, "expected": "ok"}\n',
                encoding="utf-8",
            )
        self.graders(GRADER, GRADER)
        assert self.run("record")[0] == 0

    def prompt(self, name: str, text: str) -> None:
        content = f"messages: [{{role: user, content: {text}}}]\n"
        (self.root / f"{name}.yaml").write_text(content, encoding="utf-8")

    def graders(self, a: str, b: str) -> None:
        text = CONFIG.replace("GRADER_A", a).replace("GRADER_B", b)
        self.config.write_text(text, encoding="utf-8")

    def run(self, command: str, *args: str, config: Path | None = None) -> tuple[int, list[str]]:
        self.capsys.readouterr()
        code = cli.main([command, "--config", str(config or self.config), *args])
        streams = self.capsys.readouterr()
        assert "Traceback" not in streams.err
        return code, (streams.out + streams.err).splitlines()

    def metric(self, suite: str) -> dict[str, object]:
        data = json.loads(self.file.read_text("utf-8"))
        metric = data["suites"][suite]["metrics"]["g"]
        assert isinstance(metric, dict)
        return metric


@pytest.fixture
def project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Project:
    for name in ("GITHUB_BASE_REF", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)
    made = Project(tmp_path, capsys)

    def call(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("check must not call a provider")

    monkeypatch.setattr(FakeProvider, "complete", call)
    return made


@pytest.mark.parametrize(
    ("grader", "field", "value"),
    [
        ("{id: g, type: exact, gate: {min: 0.25}}", "gate", {"min_e4": 2500}),
        ("{id: g, type: exact, options: {casefold: true}, gate: {min: 0.5}}", "score_e4", 10000),
    ],
)
def test_a_change_of_a_grader_or_a_gate_needs_the_flag_one_time(
    project: Project, grader: str, field: str, value: object
) -> None:
    before = project.file.read_bytes()
    project.graders(grader, GRADER)
    code, lines = project.run("check")
    assert (code, HINT in lines) == (3, True)
    assert project.file.read_bytes() == before

    code, lines = project.run("check", "--write-scores")
    assert (code, WRITTEN in lines, lines[-1]) == (0, True, "result: exit 0 OK")
    assert [line for line in lines if line.startswith(("  stale ", "  next "))] == [
        "  next     Commit .evalpin/scores.json."
    ]
    assert project.metric("a")[field] == value

    after = project.file.read_bytes()
    assert project.run("check")[0] == 0
    code, lines = project.run("check", "--write-scores")
    assert (code, WRITTEN in lines) == (0, False)
    assert not any(line.startswith("  next ") for line in lines)
    assert project.file.read_bytes() == after


def test_the_file_of_check_is_the_file_of_record(project: Project) -> None:
    project.graders(WRONG, GRADER)
    old = project.file.read_bytes()
    assert project.run("record")[0] == 0  # all recordings are fresh, so it makes no call
    by_record = project.file.read_bytes()
    assert by_record != old
    project.file.write_bytes(old)
    assert project.run("check", "--write-scores")[0] == 0
    assert project.file.read_bytes() == by_record


def test_a_gate_that_fails_does_not_stop_the_write(project: Project) -> None:
    project.graders("{id: g, type: exact, gate: {min: 0.9}}", GRADER)
    code, lines = project.run("check", "--write-scores")
    assert code == 1
    assert project.metric("a")["gate"] == {"min_e4": 9000}
    (step,) = [line for line in lines if line.startswith("  next ")]
    assert step.startswith("  next     Correct the prompt")  # not only a commit of the scores


def test_a_stale_suite_keeps_its_old_scores_and_the_other_one_gets_new_ones(
    project: Project,
) -> None:
    old = project.metric("b")
    project.graders(WRONG, WRONG)
    project.prompt("b", "changed")
    code, lines = project.run("check", "--write-scores")
    assert (code, KEPT in lines, WRITTEN in lines) == (3, True, True)
    assert "  next     Run `evalpin record`, then commit the files in .evalpin/." in lines
    assert project.metric("a")["gate"] == {"min_e4": 4000}
    assert project.metric("b") == old


def test_the_flag_suite_keeps_the_scores_of_the_other_suites(project: Project) -> None:
    old = project.metric("b")
    project.graders(WRONG, WRONG)
    assert project.run("check", "--write-scores", "--suite", "a")[0] == 0
    assert (project.metric("a")["gate"], project.metric("b")) == ({"min_e4": 4000}, old)


def test_a_suite_that_left_the_config_leaves_the_file(project: Project) -> None:
    text = project.config.read_text("utf-8")
    project.config.write_text(text[: text.index("  - {name: b")], encoding="utf-8")
    assert project.run("check")[0] == 3
    assert project.run("check", "--write-scores")[0] == 0
    assert list(json.loads(project.file.read_text("utf-8"))["suites"]) == ["a"]


def test_a_missing_file_is_written_only_if_there_are_scores(project: Project) -> None:
    old = project.file.read_bytes()
    project.file.unlink()
    assert project.run("check", "--write-scores")[0] == 0
    assert project.file.read_bytes() == old
    project.file.unlink()
    project.prompt("a", "changed")
    project.prompt("b", "changed")
    assert project.run("check", "--write-scores")[0] == 3
    assert not project.file.exists()


# --- a file with no gate ---


def test_a_file_with_no_gate_is_stale_if_the_config_has_a_gate(project: Project) -> None:
    data = json.loads(project.file.read_text("utf-8"))
    for suite in data["suites"].values():
        del suite["metrics"]["g"]["gate"]
    project.file.write_text(json.dumps(data), encoding="utf-8")
    code, lines = project.run("check")
    assert (code, HINT in lines) == (3, True)
    assert any(
        line.endswith('a/g: gate is none in the file, {"min_e4": 5000} from the recordings')
        for line in lines
    )
    project.graders("{id: g, type: exact}", "{id: g, type: exact}")
    assert project.run("check")[0] == 0


# --- exit 2 leaves the file ---


def test_a_damaged_file_is_replaced_only_with_scores_for_all_suites(project: Project) -> None:
    good = project.file.read_bytes()
    project.file.write_text("<<<<<<< HEAD", encoding="utf-8")
    assert project.run("check", "--write-scores", "--suite", "a")[0] == 2
    project.prompt("b", "changed")
    assert project.run("check", "--write-scores")[0] == 2
    assert project.file.read_text("utf-8") == "<<<<<<< HEAD"
    project.prompt("b", "hello")
    assert project.run("check", "--write-scores")[0] == 0
    assert project.file.read_bytes() == good


@pytest.mark.parametrize(
    "case", ["version", "base", "report-md", "report-json", "config", "case", "suite"]
)
def test_a_run_with_exit_2_leaves_the_file_byte_for_byte(project: Project, case: str) -> None:
    project.graders(WRONG, GRADER)
    folder = project.root / "folder"
    folder.mkdir()
    args: list[str] = []
    if case == "version":
        text = project.file.read_text("utf-8")
        project.file.write_text(text.replace('"format_version": 1', '"format_version": 2'))
    elif case == "base":
        args = ["--base-ref", "no-such-ref"]
    elif case in ("report-md", "report-json"):
        args = [f"--{case}", str(folder)]
    elif case == "config":
        project.config.write_text(project.config.read_text("utf-8") + "extra: 1\n")
    elif case == "case":
        (project.root / "b.jsonl").write_text("{", encoding="utf-8")
    else:
        args = ["--suite", "no-such-suite"]
    before = project.file.read_bytes()
    code, lines = project.run("check", "--write-scores", *args)
    assert (code, any(line.startswith("error: ") for line in lines)) == (2, True)
    assert project.file.read_bytes() == before


def test_a_write_that_fails_is_exit_2_with_a_clear_line(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.graders(WRONG, GRADER)
    before = project.file.read_bytes()

    def fail(*_args: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(paths, "atomic_write_bytes", fail)
    report = project.root / "r.json"
    code, lines = project.run("check", "--write-scores", "--report-json", str(report))
    assert code == 2
    assert any("cannot write the score file .evalpin/scores.json" in line for line in lines)
    assert project.file.read_bytes() == before
    assert json.loads(report.read_text("utf-8"))["exit_code"] == 2


# --- links ---


def test_a_link_in_the_checkout_to_the_config_is_refused_as_in_record(project: Project) -> None:
    subprocess.run(["git", "init", "-q", str(project.root)], check=True, timeout=30)  # noqa: S603, S607
    (project.root / "real").mkdir()
    for path in list(project.root.iterdir()):
        if path.name not in (".git", "real"):
            path.rename(project.root / "real" / path.name)
    (project.root / "link").symlink_to("real")
    link = project.root / "link" / "evalpin.yaml"
    assert project.run("check", config=link)[0] == 0
    code, lines = project.run("check", "--write-scores", config=link)
    assert code == 2
    assert any("cannot write scores with the config" in line for line in lines)


def test_a_score_file_that_is_a_link_is_refused_and_its_target_stays(project: Project) -> None:
    target = project.root / "target.json"
    project.file.rename(target)
    project.file.symlink_to(target)
    before = target.read_bytes()
    project.graders(WRONG, GRADER)
    assert project.run("check", "--write-scores")[0] == 2
    assert target.read_bytes() == before
