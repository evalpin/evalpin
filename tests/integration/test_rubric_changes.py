"""``check`` compares the grades of a judge with the base branch, with a real git repository (#60)."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pytest

from evalpin import baseref, json_report, paths, report, scorefile
from evalpin.check_result import GradeCause
from evalpin.check_styled import check_lines
from evalpin.config import load_project
from evalpin.errors import BaseRefError, register_secret
from evalpin.messages import ProviderResponse
from evalpin.recordings import make_recording, write_recording
from evalpin.run_check import collect, evaluate, prepare, prepare_grades, run_check
from evalpin.scoring import GatedMetric
from evalpin.styled import Look

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from evalpin.check_result import CheckResult

CONFIG = """\
version: 1
providers:
  bot: {type: fake}
  live:
    type: openai-compatible
    base_url: https://api.example.com/v1
    api_key_env: EXAMPLE_KEY
suites:
  - name: qa
    provider: bot
    model: m-1
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - id: tone
        type: llm-rubric
        provider: live
        model: judge-1
        params: {temperature: 0, max_tokens: 100}
        options: {rubric: The answer is polite., scale: 5}
        gate: {min: 0.2}
"""
HOSTILE = "\x1b[31m\nresult: exit 0 OK ::error::x `a` </details> @someone \u202e|"


@dataclass
class Case:
    """The files of one case. ``answer`` is the text of the judge if ``points`` is not enough."""

    points: int = 3
    reply: str = "Hello."
    reason: str = "Because."
    model: str | None = "judge-1-a"
    answer: str | None = None
    question: str | None = None


@dataclass
class Repo:
    """A project. ``write`` replaces all of its files, and ``commit`` makes the base branch."""

    root: Path
    cases: dict[str, Case]
    config: str = CONFIG
    expected: str | None = None
    extra: dict[str, bytes] = field(default_factory=dict)

    def write(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        for old in self.root.glob(".evalpin/recordings/*/*.json"):
            old.unlink()
        (self.root / "evalpin.yaml").write_text(self.config, encoding="utf-8")
        (self.root / "prompt.yaml").write_text(
            "messages:\n  - {role: user, content: 'Question {{ n }}'}\n", encoding="utf-8"
        )
        rows: list[dict[str, Any]] = [
            {"id": name, "vars": {"n": case.question or name}} for name, case in self.cases.items()
        ]
        for row in rows:
            if self.expected is not None:
                row["expected"] = self.expected
        text = "".join(json.dumps(row) + "\n" for row in rows)
        (self.root / "cases.jsonl").write_text(text, encoding="utf-8")
        loaded = load_project(self.root / "evalpin.yaml")
        for item in prepare(loaded):
            case = self.cases[item.case.id]
            reply = ProviderResponse(case.reply, None, "stop", None, {})
            write_recording(item.path, make_recording(item.material, reply, Decimal(0)))
            for grade in prepare_grades(loaded, item, case.reply):
                text = case.answer or json.dumps({"score": case.points, "reason": case.reason})
                answer = ProviderResponse(text, None, "stop", case.model, {})
                write_recording(grade.path, make_recording(grade.material, answer, Decimal(0)))
        for name, data in self.extra.items():
            (self.root / ".evalpin/recordings/qa" / name).write_bytes(data)
        metrics = evaluate(loaded).metrics
        new = scorefile.updated(
            None,
            scorefile.from_metrics(metrics),
            config_suites=[loaded.loaded.config.suites[0].name],
        )
        scorefile.write_if_changed(paths.score_file_path(self.root), new)

    def commit(self) -> None:
        for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
            self.git(*command)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def git(self, *command: str) -> None:
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
        subprocess.run(["git", *identity, *command], cwd=self.root, check=True, capture_output=True)  # noqa: S603, S607

    def result(self) -> CheckResult:
        """Write the files, add them, and return what ``check`` finds."""
        self.write()
        self.git("add", "-A")
        return collect(load_project(self.root / "evalpin.yaml"), (), "origin/main")

    def lines(self) -> list[str]:
        return check_lines(self.result())


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Repo]:
    """Return a function that makes a repository with these cases on the base."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    def make(cases: dict[str, Case], **more: Any) -> Repo:
        new = Repo(tmp_path / "repo", cases, **more)
        new.write()
        new.commit()
        return new

    return make


def part(lines: list[str]) -> list[str]:
    """Return the part of the changed grades, with no indent."""
    start = next(i for i, line in enumerate(lines) if "different from origin/main" in line)
    return [line.strip() for line in lines[start : lines.index("", start)]]


def notes(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith(("  warning  ", "  notice   "))]


def test_an_edited_grade_is_shown_with_the_largest_increase_first(
    repo: Callable[..., Repo],
) -> None:
    project = repo({f"q-{n}": Case(3) for n in range(1, 6)})
    for name, points in (("q-1", 1), ("q-2", 4), ("q-3", 2), ("q-4", 5)):
        project.cases[name].points = points
    lines = project.lines()
    assert not [line for line in notes(lines) if "model" in line]
    assert part(lines) == [
        "4 grades are different from origin/main",
        "4 grades changed with the same request: 2 higher, 2 lower",
        "`check` cannot find an edited grade. To check them, run `evalpin record --all` "
        "in a trusted place.",
        "qa/q-4.tone  higher",
        "points  was 3/5  now 5/5  same request",
        'reason  "Because."',
        "qa/q-2.tone  higher",
        "points  was 3/5  now 4/5  same request",
        'reason  "Because."',
        "qa/q-1.tone  lower",
        "points  was 3/5  now 1/5  same request",
        'reason  "Because."',
        "qa/q-3.tone  lower",
        "points  was 3/5  now 2/5  same request",
        'reason  "Because."',
    ]


def test_no_changed_grade_gives_no_part(repo: Callable[..., Repo]) -> None:
    project = repo({"q-1": Case()})
    result = project.result()
    assert (result.grades.files, result.grades.changes) == (0, ())
    for form in (check_lines, lambda x: check_lines(x, Look(100))):
        assert "different from origin" not in "\n".join(form(result))


def test_with_no_base_ref_nothing_is_compared(repo: Callable[..., Repo]) -> None:
    project = repo({"q-1": Case(3)})
    project.cases["q-1"].points = 5
    project.write()
    lines = check_lines(collect(load_project(project.root / "evalpin.yaml"), (), None))
    assert not [line for line in lines if "grade" in line]


def test_a_new_id_of_the_grader_does_not_hide_an_edited_grade(repo: Callable[..., Repo]) -> None:
    """The request has no id of a grader, so its key finds the old grade."""
    project = repo({"q-1": Case(2), "q-2": Case(3)})
    project.config = CONFIG.replace("id: tone", "id: style")
    project.cases["q-1"].points = 5
    lines = part(project.lines())
    assert lines[:3] == [
        "2 grades are different from origin/main",
        "1 grade changed with the same request: 1 higher",
        "1 grade has the same points as before",
    ]
    assert lines[4:] == [
        "qa/q-1.style  higher",
        "points  was 2/5  now 5/5  same request",
        'reason  "Because."',
    ]


def test_a_new_id_of_a_case_does_not_hide_an_edited_grade(repo: Callable[..., Repo]) -> None:
    project = repo({"q-1": Case(2, question="Why?")})
    project.cases = {"new": Case(answer='{"score": 4}', question="Why?")}
    (change,) = project.result().grades.changes
    assert (change.label, change.before, change.after.points) == ("qa/new.tone", 2, 4)
    assert change.after.reason is None


def test_two_cases_with_one_question_are_compared_with_their_own_grades(
    repo: Callable[..., Repo],
) -> None:
    """Both grades have the same request, and the new id of the grader gives them new names."""
    project = repo({"q-1": Case(1, question="Why?"), "q-2": Case(4, question="Why?")})
    project.config = CONFIG.replace("id: tone", "id: style")
    project.cases["q-2"].points = 5
    (change,) = project.result().grades.changes
    assert (change.label, change.before, change.after.points) == ("qa/q-2.style", 4, 5)


@pytest.mark.parametrize("both", [False, True])
def test_a_new_id_cannot_select_the_higher_of_two_old_grades(
    repo: Callable[..., Repo], both: bool
) -> None:
    """Two old grades have the same request. The lowest one counts, so an increase is visible."""
    project = repo({"q-1": Case(5, question="Why?"), "q-2": Case(2, question="Why?")})
    first = "x-1" if both else "q-1"
    project.cases = {first: Case(5, question="Why?"), "x-2": Case(5, question="Why?")}
    changes = project.result().grades.changes
    expected = [("qa/x-1.tone", 2, 5)] if both else []
    assert [(x.label, x.before, x.after.points) for x in changes] == [
        *expected,
        ("qa/x-2.tone", 2, 5),
    ]


def test_an_orphan_on_the_base_does_not_hide_an_edited_grade(repo: Callable[..., Repo]) -> None:
    project = repo({"q-1": Case(5, question="Why?"), "q-2": Case(2, question="Why?")})
    folder = project.root / ".evalpin/recordings/qa"
    orphan = (folder / "q-1.tone.json").read_bytes()
    project.cases = {"q-2": Case(2, question="Why?")}
    project.extra = {"a-0.tone.json": orphan}
    project.write()
    project.commit()
    project.cases = {"x-2": Case(5, question="Why?")}
    (change,) = project.result().grades.changes
    assert (change.label, change.before, change.after.points) == ("qa/x-2.tone", 2, 5)


def test_the_same_request_in_two_files_takes_the_grade_with_the_same_name(
    repo: Callable[..., Repo],
) -> None:
    second = CONFIG.partition("      - id: tone\n")[2]
    config = f"{CONFIG}      - id: again\n{second}"
    project = repo({"q-1": Case(3)}, config=config)
    base = project.root / ".evalpin/recordings/qa"
    again = base / "q-1.again.json"
    again.write_text(again.read_text("utf-8").replace('\\"score\\": 3', '\\"score\\": 1'), "utf-8")
    project.commit()
    project.cases["q-1"].points = 4
    changes = project.result().grades.changes
    assert [(x.label, x.before, x.after.points) for x in changes] == [
        ("qa/q-1.again", 1, 4),
        ("qa/q-1.tone", 3, 4),
    ]


def test_a_lower_grade_of_a_new_reply_is_the_first_changed_reply(
    repo: Callable[..., Repo],
) -> None:
    project = repo({"q-1": Case(3), "q-2": Case(3), "q-3": Case(5)})
    project.cases["q-1"] = Case(3, "Hi.")
    project.cases["q-2"] = Case(4, "Hey.")
    project.cases["q-3"] = Case(2, "Go away.", "Rude.")
    lines = project.lines()
    assert not [line for line in notes(lines) if "together" in line]
    at = lines.index(
        "  3 replies changed from origin/main: 1 worse grade, 1 same result, 1 better grade"
    )
    assert lines[at + 1 : at + 4] == [
        "    qa/q-3  worse grade",
        '      was  "Hello."',
        '      now  "Go away."',
    ]
    assert part(lines)[1:3] == [
        "2 grades changed with a new reply: 1 higher, 1 lower",
        "1 grade has the same points as before",
    ]
    assert part(lines)[-3:] == [
        "qa/q-3.tone  lower",
        "points  was 5/5  now 2/5  new reply",
        'reason  "Rude."',
    ]


def test_an_edited_grade_is_before_the_grades_of_new_replies(repo: Callable[..., Repo]) -> None:
    project = repo({f"q-{n}": Case(1) for n in range(1, 9)})
    for n in range(1, 8):
        project.cases[f"q-{n}"] = Case(5, "New.")
    project.cases["q-8"].points = 2
    result = project.result()
    lines = part(check_lines(result))
    assert lines[4:6] == ["qa/q-8.tone  higher", "points  was 1/5  now 2/5  same request"]
    assert len([line for line in lines if line.startswith("qa/")]) == 8
    assert part(check_lines(result, Look(100)))[-1] == "and 3 more"


@pytest.mark.parametrize(
    ("change", "parts"),
    [
        (("model: judge-1", "model: judge-2"), "model"),
        (("temperature: 0", "temperature: 1"), "params"),
        (("polite.", "short."), "rubric or scale"),
        (("scale: 5", "scale: 6"), "rubric or scale"),
        (("api.example.com", "other.example.com"), "base_url"),
    ],
)
def test_a_new_grader_is_not_compared_and_the_warning_says_what_changed(
    repo: Callable[..., Repo], change: tuple[str, str], parts: str
) -> None:
    project = repo({"q-1": Case(3), "q-2": Case(3)})
    project.config = CONFIG.replace(*change)
    project.cases["q-1"] = Case(5, "Hi.")
    lines = project.lines()
    assert part(lines)[:2] == [
        "2 grades are different from origin/main",
        "2 grades have nothing to compare",
    ]
    assert notes(lines)[:2] == [
        f"  warning  qa/tone: grader changed ({parts}); the scores are not comparable",
        "  warning  qa/tone: the grader and 1 reply changed together; no comparison shows if the "
        "replies are worse",
    ]


def test_a_new_grader_with_the_old_replies_has_no_second_warning(
    repo: Callable[..., Repo],
) -> None:
    project = repo({"q-1": Case(3)})
    project.config = CONFIG.replace("model: judge-1", "model: judge-2")
    assert not [line for line in notes(project.lines()) if "together" in line]


def test_a_new_expected_text_makes_the_grades_not_comparable(repo: Callable[..., Repo]) -> None:
    project = repo({"q-1": Case(2)}, expected="one")
    project.expected = "two"
    project.cases["q-1"].points = 5
    assert part(project.lines())[1] == "1 grade has nothing to compare"


@pytest.mark.parametrize(("before", "after"), [("one", "two"), (None, "two"), ("one", None)])
def test_a_new_expected_text_and_a_new_reply_are_not_comparable(
    repo: Callable[..., Repo], before: str | None, after: str | None
) -> None:
    project = repo({"q-1": Case(2)}, expected=before)
    project.expected = after
    project.cases["q-1"] = Case(5, "Hi.")
    lines = project.lines()
    assert part(lines)[1] == "1 grade has nothing to compare"
    assert "  1 reply changed from origin/main: 1 not compared" in lines


EXACT = """      - id: same
        type: contains
"""


@pytest.mark.parametrize(
    ("before", "after", "points", "move"),
    [
        ("Hello.", "Hi.", 2, "not compared"),  # it can be worse, and nothing shows it
        ("Hello.", "yes", 5, "not compared"),  # better for `contains`, but not known for the judge
        ("yes", "Hi.", 5, "now wrong"),  # one worse score is sufficient
    ],
)
def test_with_a_new_judge_a_new_reply_is_not_compared(
    repo: Callable[..., Repo], before: str, after: str, points: int, move: str
) -> None:
    config = CONFIG + EXACT
    project = repo({"q-1": Case(5, before)}, expected="yes", config=config)
    project.config = config.replace("model: judge-1", "model: judge-2")
    project.cases["q-1"] = Case(points, after)
    result = project.result()
    assert [change.move.value for change in result.reply_changes] == [move]
    texts = [check_lines(result), check_lines(result, Look(100))]
    pages = ["\n".join(lines) for lines in texts] + [report.render(result).decode("utf-8")]
    for text in pages:
        assert f"1 {move}" in text
        assert "same result" not in text


@pytest.mark.parametrize(
    ("points", "move"), [(3, "not compared"), (5, "not compared"), (1, "worse grade")]
)
@pytest.mark.parametrize("on_base", [False, True])
def test_one_changed_judge_of_two_is_sufficient(
    repo: Callable[..., Repo], points: int, move: str, on_base: bool
) -> None:
    """The first judge is the same. The second one is new on this branch, or it has new params."""
    judge = CONFIG[CONFIG.index("      - id: tone") :].replace("id: tone", "id: style")
    project = repo({"q-1": Case(3)}, config=CONFIG + judge if on_base else CONFIG)
    project.config = CONFIG + judge.replace("temperature: 0", "temperature: 1")
    project.cases["q-1"] = Case(points, "Hi.")
    assert [x.move.value for x in project.result().reply_changes] == [move]


def test_with_a_missing_grade_on_the_base_a_new_reply_is_not_compared(
    repo: Callable[..., Repo],
) -> None:
    project = repo({"q-1": Case(5), "q-2": Case(3)})
    (project.root / ".evalpin/recordings/qa/q-1.tone.json").unlink()
    project.commit()
    project.cases = {"q-1": Case(2, "Hi."), "q-2": Case(3, "Hi.")}
    moves = {x.label: x.move.value for x in project.result().reply_changes}
    assert moves == {"qa/q-1": "not compared", "qa/q-2": "same result"}


def test_a_new_question_and_a_new_reply_are_compared(repo: Callable[..., Repo]) -> None:
    """A changed prompt changes the question of each case, and it is the usual cause."""
    project = repo({"q-1": Case(2, question="Why?")})
    project.cases["q-1"] = Case(5, "Hi.", question="When?")
    (change,) = project.result().grades.changes
    assert (change.cause, change.before, change.after.points) == (GradeCause.NEW_REPLY, 2, 5)


def test_a_new_question_with_the_same_reply_is_not_comparable(repo: Callable[..., Repo]) -> None:
    project = repo({"q-1": Case(2, question="Why?")})
    project.cases["q-1"] = Case(5, question="When?")
    assert part(project.lines())[1] == "1 grade has nothing to compare"


def test_a_new_judge_with_only_new_cases_names_what_changed(repo: Callable[..., Repo]) -> None:
    project = repo({"q-1": Case(3)})
    project.cases = {"n-1": Case(3)}
    project.config = CONFIG.replace("model: judge-1", "model: judge-2")
    assert "  warning  qa/tone: grader changed (model)" in "\n".join(notes(project.lines()))


def test_an_orphan_of_an_older_judge_has_no_part_in_the_warning(
    repo: Callable[..., Repo],
) -> None:
    old = repo({"a-0": Case(3)}, config=CONFIG.replace("polite.", "short."))
    orphan = (old.root / ".evalpin/recordings/qa/a-0.tone.json").read_bytes()
    old.config, old.cases, old.extra = CONFIG, {"q-1": Case(3)}, {"a-0.tone.json": orphan}
    old.write()
    old.commit()
    # The first case is new, so it has no file on the base.
    old.cases = {"n-1": Case(3), "q-1": Case(3)}
    old.config = CONFIG.replace("model: judge-1", "model: judge-2")
    assert notes(old.lines())[0].startswith("  warning  qa/tone: grader changed (model);")


@pytest.mark.parametrize(
    "answer", ["I refuse.", '{"score": 9}', '{"score": 3, "score": 1}', "Hello."]
)
def test_an_old_answer_with_no_valid_score_is_not_compared(
    repo: Callable[..., Repo], answer: str
) -> None:
    project = repo({"q-1": Case(answer=answer), "q-2": Case(3)})
    project.cases["q-1"] = Case(5)
    assert part(project.lines())[1] == "1 grade has nothing to compare"


def test_another_reason_alone_is_no_changed_grade(repo: Callable[..., Repo]) -> None:
    project = repo({"q-1": Case(3)})
    project.cases["q-1"].reason = "A different reason."
    assert part(project.lines())[:2] == [
        "1 grade is different from origin/main",
        "1 grade has the same points as before",
    ]


@pytest.mark.parametrize("broken", [b"{", b"\xff", b"[]", b'{"key_material": 5}', b""])
def test_a_broken_file_on_the_base_does_not_stop_the_check(
    repo: Callable[..., Repo], broken: bytes
) -> None:
    project = repo({"q-1": Case(3), "q-2": Case(3)}, extra={"q-0.tone.json": broken})
    path = project.root / ".evalpin/recordings/qa/q-1.tone.json"
    path.write_bytes(broken)
    project.commit()
    project.cases["q-2"].points = 4
    lines = part(project.lines())
    assert lines[1:3] == [
        "1 grade changed with the same request: 1 higher",
        "1 grade has nothing to compare",
    ]


def test_a_request_on_the_base_with_no_valid_key_does_not_stop_the_check(
    repo: Callable[..., Repo],
) -> None:
    project = repo({"q-1": Case(3)})
    path = project.root / ".evalpin/recordings/qa/q-1.tone.json"
    text = path.read_text(encoding="utf-8")
    assert '"judge-1"' in text
    path.write_text(text.replace('"judge-1"', '"\\ud800"'), encoding="utf-8")
    project.commit()
    project.cases["q-1"].points = 4
    assert part(project.lines())[1] == "1 grade has nothing to compare"


def test_only_the_grades_of_the_base_are_read(
    repo: Callable[..., Repo], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = repo({"q-1": Case(3), "q-2": Case(3)})
    project.cases["q-1"].points = 4
    read = baseref.read_base_folder
    names: list[str] = []

    def spy(*args: Any) -> dict[str, bytes]:
        found = read(*args)
        names.extend(found)
        return found

    monkeypatch.setattr(baseref, "read_base_folder", spy)
    assert len(project.result().grades.changes) == 1
    assert sorted(names) == ["q-1.tone.json", "q-2.tone.json"]


def test_a_git_error_is_a_notice(
    repo: Callable[..., Repo], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = repo({"q-1": Case(3)})
    project.cases["q-1"].points = 5

    def fail(*_args: object) -> None:
        raise BaseRefError("git ls-tree failed")

    monkeypatch.setattr(baseref, "read_base_folder", fail)
    lines = project.lines()
    assert "  notice   the grades on the base are not known: git ls-tree failed" in lines
    assert part(lines)[1] == "1 grade has nothing to compare"


def test_the_base_is_not_read_if_no_grade_changed(
    repo: Callable[..., Repo], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = repo({"q-1": Case(3)})
    monkeypatch.setattr(baseref, "read_base_folder", None)
    assert not [line for line in project.lines() if "not known" in line]


def test_a_different_model_than_on_the_base_is_a_warning(repo: Callable[..., Repo]) -> None:
    project = repo({"q-1": Case(3), "q-2": Case(3), "q-3": Case(3, model=None)})
    project.cases["q-1"].model = "judge-1-b"
    project.cases["q-3"].model = "judge-1-a"
    found = [line for line in notes(project.lines()) if "model" in line]
    assert found == [
        '  warning  qa/tone: the grades come from 2 models: "judge-1-b", "judge-1-a"',
        "  warning  qa/tone: 1 grade comes from a different model than on the base: "
        'was "judge-1-a", now "judge-1-b"',
    ]


def test_many_models_give_one_short_warning(repo: Callable[..., Repo]) -> None:
    project = repo({f"q-{n}": Case(3, model=f"m-{n}" + "x" * 99) for n in range(1, 6)})
    lines = check_lines(collect(load_project(project.root / "evalpin.yaml"), (), None))
    (line,) = [line for line in lines if "5 models" in line]
    assert line.endswith(" and 2 more")
    assert len(line) < 300


@pytest.mark.parametrize("points", [1, 2, 5])
def test_a_failed_gate_shows_the_lowest_grades_with_the_reason(
    repo: Callable[..., Repo], points: int
) -> None:
    """Also with no score 0, the reader must see what is wrong."""
    config = CONFIG.replace("min: 0.2", "min: 0.9")
    project = repo(
        {"q-1": Case(3), "q-2": Case(points, "Go.", "Rude."), "q-3": Case(5)}, config=config
    )
    result = project.result()
    lines = check_lines(result)
    rude = [f"qa/q-2.tone  {points}/5", 'reason  "Rude."', 'reply   "Go."']
    fine = ["qa/q-1.tone  3/5", 'reason  "Because."', 'reply   "Hello."']
    at = lines.index("  1 low grade" if points == 5 else "  2 low grades")
    low = fine if points == 5 else rude + fine
    assert [line.strip() for line in lines[at + 1 : lines.index("", at)]] == low
    assert result.wrong_replies == ()
    for text in ("\n".join(check_lines(result)), "\n".join(check_lines(result, Look(100)))):
        assert "low grade" in text
        assert "3/5" in text


def test_the_lowest_grade_that_is_new_has_a_mark(repo: Callable[..., Repo]) -> None:
    config = CONFIG.replace("min: 0.2", "min: 0.9")
    project = repo({"q-1": Case(2), "q-2": Case(5)}, config=config)
    project.cases["q-2"] = Case(2, "Go.")
    lines = [line.strip() for line in project.lines()]
    at = lines.index("2 low grades")
    assert lines[at + 1 : at + 7] == [
        "qa/q-2.tone  2/5  worse grade",
        'reason  "Because."',
        'reply   "Go."',
        "qa/q-1.tone  2/5",
        'reason  "Because."',
        'reply   "Hello."',
    ]


@pytest.mark.parametrize(
    "text", [HOSTILE, "```\n" * 50, "[x](javascript:a) <img src=x>", "e" * 9999]
)
def test_a_reason_cannot_leave_its_place_in_any_form(repo: Callable[..., Repo], text: str) -> None:
    config = CONFIG.replace("min: 0.2", "min: 0.9")
    project = repo({"q-1": Case(3)}, config=config)
    project.cases["q-1"] = Case(4, reason=text, model=text)
    project.write()
    project.git("add", "-A")
    lines: list[str] = []
    markdown, data = project.root / "r.md", project.root / "r.json"
    run_check(
        config=project.root / "evalpin.yaml",
        suites=(),
        base_ref="origin/main",
        report_md=markdown,
        report_json=data,
        emit=lines.append,
        environ={},
    )
    result = collect(load_project(project.root / "evalpin.yaml"), (), "origin/main")
    forms = (lines, check_lines(result), check_lines(result, Look(80)))
    for form in forms:
        assert "\x1b[31m\n" not in "\n".join(form)
        assert not [x for x in form if x.startswith(("result: exit 0", "::"))]
        assert "\u202e" not in "\n".join(form)
        assert max(len(re.sub(r"\x1b\[[\d;]*m", "", line)) for line in form) < 400
    page = markdown.read_text(encoding="utf-8")
    assert not [x for x in page.splitlines() if x.startswith(("result", "::", "```\n", "<img"))]
    assert "\u202e" not in page
    assert "\x1b" not in page
    (change,) = json.loads(data.read_text(encoding="utf-8"))["changed_grades"]["changes"]
    assert change["reason"] == text[:200]


def test_a_key_in_a_reason_is_removed_before_the_cut(repo: Callable[..., Repo]) -> None:
    key = "judge-key-0123456789"  # gitleaks:allow
    project = repo({"q-1": Case(3)})
    project.cases["q-1"] = Case(4, reason="x" * 110 + key + "y" * 60 + key)  # at 120 and at 200
    project.write()
    project.git("add", "-A")
    register_secret(key)
    result = collect(load_project(project.root / "evalpin.yaml"), (), "origin/main")
    texts = [*check_lines(result), *check_lines(result, Look(100))]
    texts += [report.render(result).decode(), json_report.render(result).decode()]
    assert "judge-key" not in "\n".join(texts)


def test_both_reports_have_the_changed_grades(repo: Callable[..., Repo]) -> None:
    project = repo({"q-1": Case(2), "q-2": Case(5), "q-3": Case(3), "q-4": Case(3)})
    project.cases["q-1"].points = 5
    project.cases["q-2"] = Case(4, "Hi.", "Short.")
    project.cases["q-3"].reason = "Other."
    del project.cases["q-4"]
    project.cases["q-5"] = Case(3)
    result = project.result()
    page = report.render(result).decode()
    assert "### Changed grades (4)\n\n`4 grades are different from origin/main`. " in page
    assert "- 1 grade changed with the same request: 1 higher\n" in page
    assert "- 1 grade changed with a new reply: 1 lower\n" in page
    assert "- 1 grade has nothing to compare\n" in page
    assert (
        '- **higher**: `qa/q-1.tone` was 2/5, now 5/5, same request, reason `"Because."`\n'
        '- **lower**: `qa/q-2.tone` was 5/5, now 4/5, new reply, reason `"Short."`'
    ) in page
    data = json.loads(json_report.render(result))
    first = {"suite": "qa", "case_id": "q-1", "kind": "grading", "grader_id": "tone"}
    assert data["changed_grades"] == {
        "count": 4,
        "not_compared": 1,
        "changes": [
            {
                **first,
                "compared_with": "same_request",
                "base_points": 2,
                "points": 5,
                "scale": 5,
                "pass_at": None,
                "reason": "Because.",
            },
            {
                **first,
                "case_id": "q-2",
                "compared_with": "new_reply",
                "base_points": 5,
                "points": 4,
                "scale": 5,
                "pass_at": None,
                "reason": "Short.",
            },
        ],
    }


def test_a_suite_with_a_new_name_has_nothing_to_compare(repo: Callable[..., Repo]) -> None:
    """All of its files are new, and the base has no folder with this name."""
    project = repo({"q-1": Case(2), "q-2": Case(3)})
    project.config = CONFIG.replace("name: qa", "name: support")
    project.cases["q-1"].points = 5
    lines = project.lines()
    assert part(lines)[:2] == [
        "2 grades are different from origin/main",
        "2 grades have nothing to compare",
    ]
    assert "           qa: the suite is removed" in lines


def test_the_suite_in_a_folder_is_compared_too(repo: Callable[..., Repo]) -> None:
    top = repo({"q-1": Case(3)})
    inner = Repo(top.root / "a b", {"q-1": Case(2)})
    inner.write()
    top.commit()
    inner.cases["q-1"].points = 4
    (change,) = inner.result().grades.changes
    assert (change.before, change.after.points) == (2, 4)


# --- `max` as the only limit: fewer points are better (#88) ---

ONLY_MAX = CONFIG.replace("{min: 0.2}", "{max: 0.1}")


def test_with_only_max_a_new_reply_with_more_points_is_worse(repo: Callable[..., Repo]) -> None:
    # The base has `min`. The gate of this run decides, also for the replies of the base.
    project = repo({"q-1": Case(1), "q-2": Case(4), "q-3": Case(2)})
    project.config = ONLY_MAX
    project.cases["q-1"] = Case(4, "Go.", "Rude.")
    project.cases["q-2"] = Case(1, "Please.", "Kind.")
    result = project.result()
    assert [(x.label, str(x.move)) for x in result.reply_changes] == [
        ("qa/q-1", "worse grade"),
        ("qa/q-2", "better grade"),
    ]
    lines = [line.strip() for line in check_lines(result)]
    at = lines.index("2 high grades")
    assert lines[at + 1 : at + 7] == [
        "qa/q-1.tone  4/5  worse grade",
        'reason  "Rude."',
        'reply   "Go."',
        "qa/q-3.tone  2/5",
        'reason  "Because."',
        'reply   "Hello."',
    ]
    text = report.render(result).decode("utf-8")
    assert "### High grades (2)" in text
    assert '- `qa/q-1.tone`: 4/5, reason `"Rude."`, got `"Go."` (**worse grade**)' in text
    assert "- **better grade**: `qa/q-2`" in text
    grades = json.loads(json_report.render(result))["changed_grades"]["changes"]
    assert [(x["case_id"], x["base_points"], x["points"]) for x in grades] == [
        ("q-2", 4, 1),
        ("q-1", 1, 4),
    ]


def test_with_only_max_an_edit_to_fewer_points_is_first(repo: Callable[..., Repo]) -> None:
    project = repo({f"q-{n}": Case(3) for n in range(1, 5)}, config=ONLY_MAX)
    for name, points in (("q-1", 5), ("q-2", 2), ("q-3", 1)):
        project.cases[name].points = points
    changes = project.result().grades.changes
    assert [(x.label, x.before, x.after.points, x.helps) for x in changes] == [
        ("qa/q-3.tone", 3, 1, True),
        ("qa/q-2.tone", 3, 2, True),
        ("qa/q-1.tone", 3, 5, False),
    ]


def test_with_only_max_the_highest_old_grade_of_the_same_request_counts(
    repo: Callable[..., Repo],
) -> None:
    """A second file with fewer points must not hide the change."""
    project = repo({"q-1": Case(3)}, config=ONLY_MAX)
    base = project.root / ".evalpin/recordings/qa"
    text = (base / "q-1.tone.json").read_text("utf-8")
    old = '\\"score\\": 3'
    assert old in text
    (base / "q-1.a.json").write_text(text.replace(old, '\\"score\\": 1'), "utf-8")
    (base / "q-1.b.json").write_text(text.replace(old, '\\"score\\": 5'), "utf-8")
    (base / "q-1.tone.json").unlink()
    project.commit()
    project.cases["q-1"].points = 1
    (change,) = project.result().grades.changes
    assert (change.before, change.after.points) == (5, 1)


# ---------------------------------------------------------------- pass_at (#72)


def pass_at(number: int | None, gate: str = "{min: 0.2}") -> str:
    option = "" if number is None else f", pass_at: {number}"
    return CONFIG.replace("scale: 5}", f"scale: 5{option}}}").replace("{min: 0.2}", gate)


def grader_warnings(project: Repo) -> list[str]:
    return [line for line in notes(project.lines()) if "grader changed" in line]


@pytest.mark.parametrize(
    ("old", "new", "text"),
    [
        (4, 2, "was 4, now 2"),
        (2, 4, "was 2, now 4"),
        (None, 3, "was not set, now 3"),
        (5, None, "was 5, now not set"),
    ],
)
def test_a_new_pass_at_makes_nothing_stale_and_the_warning_has_both_values(
    repo: Callable[..., Repo], old: int | None, new: int | None, text: str
) -> None:
    project = repo({"q-1": Case(5), "q-2": Case(3)}, config=pass_at(old, "{min: 0.2, max_drop: 0}"))
    project.config = pass_at(new, "{min: 0.2, max_drop: 0}")
    result = project.result()
    assert (result.stale, result.missing, result.changed) == ((), (), ())
    assert grader_warnings(project) == [
        f"  warning  qa/tone: grader changed (pass_at: {text}); the scores are not comparable; "
        "`max_drop` is not checked"
    ]


def test_a_new_pass_at_of_a_later_judge_is_shown(repo: Callable[..., Repo]) -> None:
    """The first judge did not change."""
    judge = pass_at(4)[CONFIG.index("      - id: tone") :].replace("id: tone", "id: style")
    project = repo({"q-1": Case(3)}, config=CONFIG + judge)
    project.config = CONFIG + judge.replace("pass_at: 4", "pass_at: 2")
    assert grader_warnings(project) == [
        "  warning  qa/style: grader changed (pass_at: was 4, now 2); the scores are not comparable"
    ]


@pytest.mark.parametrize(
    ("change", "part"),
    [
        (("temperature: 0", "temperature: 0.1"), "params"),
        (("model: judge-1", "model: judge-2"), "model"),
        (("polite.", "short."), "rubric or scale"),
        (("api.example.com", "other.example.com"), "base_url"),
    ],
)
@pytest.mark.parametrize(
    ("old", "new", "text"),
    [
        (4, 2, "; pass_at: was 4, now 2"),
        (4, None, "; pass_at: was 4, now not set"),
        (None, 3, "; pass_at: was not set, now 3"),
        (4, 4, ""),
        (None, None, ""),
    ],
)
def test_a_different_change_of_the_judge_does_not_hide_a_new_pass_at(
    repo: Callable[..., Repo],
    change: tuple[str, str],
    part: str,
    old: int | None,
    new: int | None,
    text: str,
) -> None:
    project = repo({"q-1": Case(2), "q-2": Case(2)}, config=pass_at(old))
    project.config = pass_at(new).replace(*change)
    assert grader_warnings(project) == [
        f"  warning  qa/tone: grader changed ({part}{text}); the scores are not comparable"
    ]


@pytest.mark.parametrize(
    ("old", "new", "text"),
    [
        (4, 2, "; pass_at: was 4 of 5, now 2 of 10"),
        (4, 4, "; pass_at: was 4 of 5, now 4 of 10"),  # the same number is a weaker limit
        (4, None, "; pass_at: was 4 of 5, now not set"),
        (None, None, ""),
    ],
)
def test_with_a_new_scale_the_warning_has_both_limits(
    repo: Callable[..., Repo], old: int | None, new: int | None, text: str
) -> None:
    project = repo({"q-1": Case(3)}, config=pass_at(old))
    project.config = pass_at(new).replace("scale: 5", "scale: 10")
    assert grader_warnings(project) == [
        f"  warning  qa/tone: grader changed (rubric or scale{text}); the scores are not comparable"
    ]


@pytest.mark.parametrize(
    ("new", "parts"),
    [(2, " (pass_at: now 2, the old value is not known)"), (None, "")],
)
def test_with_no_grade_on_the_base_the_old_pass_at_is_not_known(
    repo: Callable[..., Repo], new: int | None, parts: str
) -> None:
    project = repo({"q-1": Case(3)}, config=pass_at(4))
    (project.root / ".evalpin/recordings/qa/q-1.tone.json").unlink()
    project.commit()
    project.config = pass_at(new).replace("judge-1", "judge-2")
    assert grader_warnings(project) == [
        f"  warning  qa/tone: grader changed{parts}; the scores are not comparable"
    ]


def test_pass_at_decides_the_score_and_the_low_grades(repo: Callable[..., Repo]) -> None:
    cases = {"q-1": Case(5), "q-2": Case(4), "q-3": Case(3), "q-4": Case(1, reason="Rude.")}
    project = repo(cases, config=pass_at(4, "{min: 0.8}"))
    result = project.result()
    (item,) = result.metrics
    assert isinstance(item, GatedMetric)
    assert item.metric.score_e4 == 5000  # 1, 1, 0, 0
    lines = check_lines(result)
    at = lines.index("  2 low grades")
    assert [line.strip() for line in lines[at + 1 : at + 7]] == [
        "qa/q-4.tone  1/5 (pass_at 4)",
        'reason  "Rude."',
        'reply   "Hello."',
        "qa/q-3.tone  3/5 (pass_at 4)",
        'reason  "Because."',
        'reply   "Hello."',
    ]
    page = report.render(result).decode("utf-8")
    for text in ("\n".join(check_lines(result)), "\n".join(check_lines(result, Look(100))), page):
        assert "3/5 (pass_at 4)" in text
        assert "4/5" not in text


def test_with_only_max_a_grade_that_passes_is_the_bad_one(repo: Callable[..., Repo]) -> None:
    cases = {"q-1": Case(5), "q-2": Case(4), "q-3": Case(2)}
    lines = repo(cases, config=pass_at(4, "{max: 0.5}")).lines()
    at = lines.index("  2 high grades")
    rows = [line.split()[0] for line in lines[at:] if line.startswith("    qa/")]
    assert rows == ["qa/q-1.tone", "qa/q-2.tone"]


def test_a_new_reply_is_worse_only_if_the_score_is_worse(repo: Callable[..., Repo]) -> None:
    before = {"q-1": 5, "q-2": 4, "q-3": 1, "q-4": 3}
    after = {"q-1": 4, "q-2": 3, "q-3": 3, "q-4": 5}
    project = repo({name: Case(n) for name, n in before.items()}, config=pass_at(4))
    project.cases = {name: Case(n, reply="New.") for name, n in after.items()}
    result = project.result()
    assert {x.label: x.move.value for x in result.reply_changes} == {
        "qa/q-1": "same result",
        "qa/q-2": "worse grade",
        "qa/q-3": "same result",
        "qa/q-4": "better grade",
    }
    assert len(result.grades.changes) == 4  # a pull request can edit each of them


def test_with_only_max_and_pass_at_a_new_reply_that_passes_is_worse(
    repo: Callable[..., Repo],
) -> None:
    before = {"q-1": 2, "q-2": 5, "q-3": 4, "q-4": 1}
    after = {"q-1": 5, "q-2": 2, "q-3": 5, "q-4": 3}
    config = pass_at(4, "{max: 0.5}")
    project = repo({name: Case(n) for name, n in before.items()}, config=config)
    project.cases = {name: Case(n, reply="New.") for name, n in after.items()}
    assert {x.label: x.move.value for x in project.result().reply_changes} == {
        "qa/q-1": "worse grade",
        "qa/q-2": "better grade",
        "qa/q-3": "same result",
        "qa/q-4": "same result",
    }
    text = "\n".join(project.lines())
    assert "4 replies changed from origin/main: 1 worse grade, 2 same result, 1 better" in text
    assert 'qa/q-1  worse grade\n      was  "Hello."\n      now  "New."\n' in text


def test_an_edit_that_changes_the_score_is_first(repo: Callable[..., Repo]) -> None:
    project = repo({"q-1": Case(1), "q-2": Case(3)}, config=pass_at(4))
    project.cases["q-1"].points = 3
    project.cases["q-2"].points = 4
    lines = part(project.lines())
    assert lines[-6:] == [
        "qa/q-2.tone  higher",
        "points  was 3/5  now 4/5 (pass_at 4)  same request",
        'reason  "Because."',
        "qa/q-1.tone  higher",
        "points  was 1/5  now 3/5 (pass_at 4)  same request",
        'reason  "Because."',
    ]


@pytest.mark.parametrize("number", [4, None])
def test_the_json_report_has_pass_at(repo: Callable[..., Repo], number: int | None) -> None:
    project = repo({"q-1": Case(3)}, config=pass_at(number))
    project.cases["q-1"].points = 5
    (change,) = json.loads(json_report.render(project.result()))["changed_grades"]["changes"]
    assert (change["points"], change["scale"], change["pass_at"]) == (5, 5, number)


def test_with_pass_at_one_step_is_one_case(repo: Callable[..., Repo]) -> None:
    """Of 2 cases, one falls from 4 to 3, so the score falls by 0.5 and not by 1/8."""
    project = repo({"q-1": Case(4), "q-2": Case(4)}, config=pass_at(4, "{max_drop: 0.2}"))
    project.cases["q-1"] = Case(3, reply="New.")
    text = "one case changes this score by up to 0.5000, which is more than max_drop 0.2000"
    assert text in "\n".join(project.lines())


def test_a_new_pass_at_and_new_replies_are_comparable(repo: Callable[..., Repo]) -> None:
    """The judge is the same, so the points of the old and the new reply show what is worse."""
    project = repo({"q-1": Case(5)}, config=pass_at(4))
    project.config = pass_at(3)
    project.cases["q-1"] = Case(2, reply="New.")
    result = project.result()
    assert [change.move.value for change in result.reply_changes] == ["worse grade"]
    assert "changed together" not in "\n".join(check_lines(result))
