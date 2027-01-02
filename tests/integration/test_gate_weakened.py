"""A pull request that makes the gate weaker has a section at the top, and the same exit code (#59)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from evalpin import baseref, cli
from evalpin.errors import BaseRefError

HEAD = """\
version: 1
providers:
  demo: {type: fake, default_reply: fine}
suites:
"""
SUITE = """\
  - name: NAME
    provider: demo
    model: m
    prompt: p.yaml
    cases: c.jsonl
    graders:
"""
GRADER = "      - {id: NAME, type: regex, options: {pattern: fine}, gate: GATE}\n"
GATE = "{min: 0.5, max_drop: 0.05, max: 1}"
TITLE = "  weaker   Gate weakened from origin/main: "
HINT = "           A reviewer must accept this. It has no effect on the exit code."


class Project:
    """A project whose base branch has the cases q-1 to q-3 and the gate ``GATE``."""

    def __init__(self, root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.root, self.capsys = root, capsys
        (root / "p.yaml").write_text("messages: [{role: user, content: '{{ n }}'}]\n", "utf-8")
        self.write()
        self.record()
        self.git("init", "-q")
        self.commit()

    def write(
        self,
        gate: str = GATE,
        suites: tuple[str, ...] = ("qa",),
        graders: tuple[str, ...] = ("tone",),
        cases: tuple[str, ...] = ("q-1", "q-2", "q-3"),
    ) -> None:
        own = "".join(GRADER.replace("NAME", name).replace("GATE", gate) for name in graders)
        text = HEAD + "".join(SUITE.replace("NAME", name) + own for name in suites)
        (self.root / "evalpin.yaml").write_text(text, encoding="utf-8")
        rows = [json.dumps({"id": name, "vars": {"n": name}}) + "\n" for name in cases]
        (self.root / "c.jsonl").write_text("".join(rows), encoding="utf-8")

    def record(self) -> None:
        assert self.run("record", "--prune")[0] == 0

    def git(self, *command: str) -> None:
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
        subprocess.run(["git", *identity, *command], cwd=self.root, check=True, capture_output=True)  # noqa: S603, S607

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def run(self, command: str, *args: str) -> tuple[int, list[str]]:
        self.capsys.readouterr()
        code = cli.main([command, "--config", str(self.root / "evalpin.yaml"), *args])
        streams = self.capsys.readouterr()
        assert "Traceback" not in streams.err
        return code, (streams.out + streams.err).splitlines()

    def weaker(self, *args: str, code: int = 0) -> list[str]:
        """Return the lines of the section. It must be the first part after the summary."""
        found, lines = self.run("check", "--base-ref", "origin/main", *args)
        assert found == code, lines
        if not any(line.startswith(TITLE) for line in lines):
            return []
        assert lines[2].startswith(TITLE)
        end = lines.index("", 2)
        assert lines[end - 1] == HINT
        rows = lines[3 : end - 1]
        assert lines[2] == f"{TITLE}{len(rows)} change{'s' if len(rows) > 1 else ''}"
        return [row.strip() for row in rows]


@pytest.fixture
def project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Project:
    for name in ("GITHUB_BASE_REF", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)
    return Project(tmp_path, capsys)


@pytest.mark.parametrize(
    ("gate", "lines"),
    [
        (GATE, []),
        ("{min: 0.6, max_drop: 0.01, max: 1}", []),  # more strict
        (
            "{min: 0.4999, max_drop: 0.05, max: 1}",
            ["qa/tone: min is lower: was 0.5000, now 0.4999"],
        ),
        (
            "{min: 0.5, max_drop: 0.0501, max: 1}",
            ["qa/tone: max_drop is higher: was 0.0500, now 0.0501"],
        ),
        ("{max_drop: 0.05, max: 1}", ["qa/tone: min is removed: was 0.5000"]),
        ("{min: 0.5, max: 1}", ["qa/tone: max_drop is removed: was 0.0500"]),
        ("{min: 0.5, max_drop: 0.05}", ["qa/tone: max is removed: was 1.0000"]),
        (
            "{min: 0, max_drop: 1}",
            [
                "qa/tone: min is lower: was 0.5000, now 0.0000",
                "qa/tone: max_drop is higher: was 0.0500, now 1.0000",
                "qa/tone: max is removed: was 1.0000",
            ],
        ),
    ],
)
def test_weaker_limits(project: Project, gate: str, lines: list[str]) -> None:
    project.write(gate)
    project.record()
    assert project.weaker() == lines


def test_a_higher_max_is_weaker_and_a_lower_one_is_not(project: Project) -> None:
    project.write("{max: 0.2}")
    assert project.run("record")[0] in (0, 1)
    project.commit()
    project.write("{max: 1}")
    project.record()
    assert project.weaker() == ["qa/tone: max is higher: was 0.2000, now 1.0000"]
    project.commit()
    project.write("{max: 0.2}")
    project.run("record")
    assert project.weaker(code=1) == []


def test_a_change_to_only_max_names_the_removed_limits(project: Project) -> None:
    """It turns the direction too: with ``max`` as the only limit, a lower score is better."""
    project.write("{min: 0.5, max_drop: 0.05}")
    project.record()
    project.commit()
    project.write("{max: 1}")
    project.record()
    assert project.weaker() == [
        "qa/tone: min is removed: was 0.5000",
        "qa/tone: max_drop is removed: was 0.0500",
    ]


def test_a_removed_gate_has_a_line_for_each_limit(project: Project) -> None:
    project.write()
    config = project.root / "evalpin.yaml"
    text = config.read_text("utf-8")
    assert f", gate: {GATE}" in text
    config.write_text(text.replace(f", gate: {GATE}", ""), "utf-8")
    project.record()
    assert project.weaker() == [
        "qa/tone: min is removed: was 0.5000",
        "qa/tone: max_drop is removed: was 0.0500",
        "qa/tone: max is removed: was 1.0000",
    ]


def test_a_removed_suite_and_a_removed_grader(project: Project) -> None:
    project.write(suites=("old", "qa"), graders=("tone", "form"))
    project.record()
    project.commit()
    project.write()
    project.record()
    assert project.weaker() == ["old: the suite is removed", "qa/form: the grader is removed"]


@pytest.mark.parametrize(
    ("cases", "line"),
    [
        (("q-1", "q-2", "q-3", "q-4"), None),
        (("q-1", "q-3"), "qa: 1 of 3 cases is removed: q-2"),
        # The number of cases is the same, but one of them is not the old one.
        (("q-1", "q-2", "easy"), "qa: 1 of 3 cases is removed: q-3"),
        (("a", "b", "c", "d"), "qa: 3 of 3 cases are removed: q-1, q-2, q-3"),
    ],
)
def test_removed_cases(project: Project, cases: tuple[str, ...], line: str | None) -> None:
    project.write(cases=cases)
    project.record()
    assert project.weaker() == ([] if line is None else [line])


def test_an_orphan_on_the_base_is_not_a_removed_case(project: Project) -> None:
    folder = project.root / ".evalpin/recordings/qa"
    (folder / "unused.json").write_bytes((folder / "q-1.json").read_bytes())
    project.commit()
    (folder / "unused.json").unlink()
    assert project.weaker() == []
    project.write(cases=("q-1", "q-2"))
    project.record()
    assert project.weaker() == ["qa: 1 of 3 cases is removed: q-3"]
    project.write(cases=("q-1", "q-2", "unused"))  # the new case has the id of the orphan
    project.record()
    assert project.weaker() == ["qa: 1 of 3 cases is removed: q-3"]


def test_with_a_new_path_of_the_cases_file_only_the_numbers_count(project: Project) -> None:
    folder = project.root / ".evalpin/recordings/qa"
    (folder / "unused.json").write_bytes((folder / "q-1.json").read_bytes())
    project.commit()
    project.write(cases=("q-1", "q-2"))
    (project.root / "c.jsonl").rename(project.root / "new.jsonl")
    config = project.root / "evalpin.yaml"
    config.write_text(config.read_text("utf-8").replace("c.jsonl", "new.jsonl"), "utf-8")
    project.record()
    assert project.weaker() == [
        "qa: 1 of 3 cases is removed; the base has 2 recordings with no case now, "
        "and some had no case before: q-3, unused"
    ]


def test_with_a_new_path_a_new_case_does_not_hide_a_removed_one(project: Project) -> None:
    """The base has no file at the new path, and no orphan. The number of cases stays the same."""
    project.write(cases=("q-1", "q-2", "q-4"))
    (project.root / "c.jsonl").rename(project.root / "new.jsonl")
    config = project.root / "evalpin.yaml"
    config.write_text(config.read_text("utf-8").replace("c.jsonl", "new.jsonl"), "utf-8")
    project.record()
    assert project.weaker() == ["qa: 1 of 3 cases is removed: q-3"]


def add_orphan(project: Project) -> None:
    """Add a recording with no case. Then only the cases file of the base shows the old cases."""
    folder = project.root / ".evalpin/recordings/qa"
    (folder / "unused.json").write_bytes((folder / "q-1.json").read_bytes())


def test_a_cases_file_behind_a_link_is_read_from_the_base(project: Project) -> None:
    (project.root / "data").mkdir()
    (project.root / "c.jsonl").rename(project.root / "data/real.jsonl")
    (project.root / "c.jsonl").symlink_to(Path("data/real.jsonl"))  # Windows does not follow "/"
    add_orphan(project)
    project.commit()
    project.write(cases=("q-1", "q-2", "unused"))
    assert (project.root / "c.jsonl").is_symlink()
    project.record()
    assert project.weaker() == ["qa: 1 of 3 cases is removed: q-3"]


@pytest.mark.parametrize(
    "first",
    [
        pytest.param(b'\xef\xbb\xbf{"id": "q-3", "vars": {}}', id="byte-order-mark"),
        pytest.param(b'{"id": "q-3", "vars": {"n": "\xff"}}', id="bytes-that-are-not-UTF-8"),
        pytest.param(b"[" * 100_000 + b'\n{"id": "q-3"}', id="too-many-levels"),
        pytest.param(b'{"id": ["q-1"]}\n{"id": "q-3"}', id="an-id-that-is-a-list"),
    ],
)
def test_a_strange_line_in_the_old_cases_file_hides_no_removed_case(
    project: Project, first: bytes
) -> None:
    """The pull request corrects the file and removes ``q-3``. This is a normal run, with exit 0."""
    (project.root / "c.jsonl").write_bytes(first + b'\n{"id": "q-1"}\n{"id": "q-2"}\n')
    add_orphan(project)
    project.commit()
    project.write(cases=("q-1", "q-2", "unused"))
    project.record()
    assert project.weaker() == ["qa: 1 of 3 cases is removed: q-3"]


def test_a_score_file_that_is_older_than_the_cases_file(project: Project) -> None:
    """The score file of the base has 3 cases, and its cases file has 4."""
    scores = project.root / ".evalpin/scores.json"
    old = scores.read_bytes()
    project.write(cases=("q-1", "q-2", "q-3", "q-4"))
    project.record()
    assert scores.read_bytes() != old
    scores.write_bytes(old)
    project.commit()
    project.write()
    project.record()
    assert project.weaker() == ["qa: 1 of 4 cases is removed: q-4"]


def test_a_grade_of_a_judge_is_not_a_case(project: Project) -> None:
    folder = project.root / ".evalpin/recordings/qa"
    (folder / "q-3.tone.json").write_bytes((folder / "q-3.json").read_bytes())
    project.commit()
    project.write(cases=("q-1", "q-2"))
    project.record()
    assert project.weaker() == ["qa: 1 of 3 cases is removed: q-3"]


def test_a_base_with_no_recording_of_a_removed_case(project: Project) -> None:
    (project.root / ".evalpin/recordings/qa/q-3.json").unlink()
    project.commit()
    project.write(cases=("q-1",))
    project.record()
    assert project.weaker() == ["qa: 2 of 3 cases are removed: q-2, q-3"]


def test_a_change_that_repairs_a_missing_recording_removes_no_case(project: Project) -> None:
    recordings = project.root / ".evalpin/recordings/qa"
    (recordings / "q-3.json").unlink()
    project.commit()
    project.record()
    assert (recordings / "q-3.json").is_file()
    assert project.weaker() == []
    project.write(cases=("q-2", "q-3"))
    project.record()
    assert project.weaker() == ["qa: 1 of 3 cases is removed: q-1"]


def test_a_stale_recording_and_a_failed_gate_hide_nothing(project: Project) -> None:
    project.write("{min: 0.4, max_drop: 0.05, max: 0.9}", cases=("q-1", "q-2"))
    lines = [
        "qa/tone: min is lower: was 0.5000, now 0.4000",
        "qa: 1 of 3 cases is removed: q-3",
    ]
    project.run("record")
    assert project.weaker(code=1) == lines
    (project.root / "p.yaml").write_text(
        "messages: [{role: user, content: 'x {{ n }}'}]\n", "utf-8"
    )
    assert project.weaker(code=3) == lines


def test_with_suite_only_the_selected_suites_are_compared(project: Project) -> None:
    project.write(suites=("qa", "b"))
    project.record()
    project.commit()
    project.write("{min: 0.5}", suites=("qa", "b"), cases=("q-1", "q-2"))
    project.record()
    assert {line.partition(":")[0] for line in project.weaker("--suite", "b")} == {"b", "b/tone"}


def test_no_base_score_file_is_not_the_same_as_nothing_weaker(project: Project) -> None:
    data = project.root / "r.json"

    def found() -> Any:
        project.weaker("--report-json", str(data))
        return json.loads(data.read_text("utf-8"))["gate_weakened"]

    assert found() == []
    scores = project.root / ".evalpin/scores.json"
    content = scores.read_bytes()
    scores.unlink()
    project.commit()
    scores.write_bytes(content)
    project.write("{min: 0}")
    project.record()
    assert found() is None


def test_both_reports_have_the_section(project: Project) -> None:
    project.write("{min: 0.4, max_drop: 0.05}", cases=("q-1", "q-2"))
    project.record()
    markdown, data = project.root / "r.md", project.root / "r.json"
    project.weaker("--report-md", str(markdown), "--report-json", str(data))
    text = markdown.read_text("utf-8")
    assert (
        "### Gate weakened (3)\n\n`Gate weakened from origin/main: 3 changes`. "
        "A reviewer must accept this. It has no effect on the exit code.\n\n"
        "- `qa/tone`: `min is lower: was 0.5000, now 0.4000`\n"
        "- `qa/tone`: `max is removed: was 1.0000`\n"
        "- `qa`: `1 of 3 cases is removed: q-3`\n"
    ) in text
    assert text.index("### Gate weakened") < text.index("| Result |")
    empty: dict[str, Any] = {"cases": [], "suite": "qa", "grader_id": "tone"}
    assert json.loads(data.read_text("utf-8"))["gate_weakened"] == [
        {**empty, "kind": "min", "base": 5000, "now": 4000},
        {**empty, "kind": "max", "base": 10000, "now": None},
        {
            "kind": "cases",
            "suite": "qa",
            "grader_id": None,
            "base": 3,
            "now": 2,
            "cases": ["q-3"],
        },
    ]


def test_a_problem_of_git_is_a_notice_and_the_limits_stay(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> list[str]:
        raise BaseRefError("git ls-tree failed")

    project.write("{min: 0.4, max_drop: 0.05, max: 1}", cases=("q-1", "q-2"))
    project.record()
    monkeypatch.setattr(baseref, "list_base_folder", broken)
    assert project.weaker() == ["qa/tone: min is lower: was 0.5000, now 0.4000"]
    lines = project.run("check", "--base-ref", "origin/main")[1]
    assert "  notice   the removed cases are not known: git ls-tree failed" in lines
