"""The comparison of the grades with the base, with no git. The base files are made by hand."""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from evalpin import baseref
from evalpin.check_result import GradeCause, GradeChange, GradeReview, JudgeGrade
from evalpin.config import Project, load_project
from evalpin.errors import BaseRefError
from evalpin.grade_changes import Comparison, compare
from evalpin.messages import ProviderResponse
from evalpin.recordings import Fresh, Missing, make_recording, recording_bytes
from evalpin.run_check import EvaluatedGrade, prepare, prepare_grades

if TYPE_CHECKING:
    from pathlib import Path

COMMIT = baseref.BaseCommit("main", "0" * 40, "", is_head=False)
CONFIG = """\
version: 1
providers: {bot: {type: fake}}
suites:
  - name: qa
    provider: bot
    model: m-1
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - {id: tone, type: llm-rubric, provider: bot, model: j-1, options: {rubric: Polite.}}
"""


def project(root: Path, config: str = CONFIG) -> Project:
    (root / "evalpin.yaml").write_text(config, encoding="utf-8")
    (root / "prompt.yaml").write_text(
        "messages: [{role: user, content: '{{ q }}'}]\n", encoding="utf-8"
    )
    rows = [json.dumps({"id": f"q-{n}", "vars": {"q": f"Is it {n}?"}}) for n in (1, 2, 3)]
    (root / "cases.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return load_project(root / "evalpin.yaml")


def graded(
    loaded: Project, points: tuple[int, int, int], reply: str = "Yes.", model: str | None = "j-1-a"
) -> list[EvaluatedGrade]:
    """Return the grades of the three cases."""
    found: list[EvaluatedGrade] = []
    for case, score in zip(prepare(loaded), points, strict=True):
        (prepared,) = prepare_grades(loaded, case, reply)
        text = json.dumps({"score": score, "reason": "Because."})
        response = ProviderResponse(text, None, "stop", model, {})
        recording = make_recording(prepared.material, response, Decimal(0))
        found.append(EvaluatedGrade(prepared, Fresh(recording), prepared.grader.grade(text, reply)))
    return found


def on_base(monkeypatch: pytest.MonkeyPatch, grades: list[EvaluatedGrade]) -> dict[str, bytes]:
    """Put these grades on the base. The test can change the files."""
    files: dict[str, bytes] = {}
    for item in grades:
        assert isinstance(item.status, Fresh)
        files[f"{item.prepared.name}.json"] = recording_bytes(item.status.recording)
    monkeypatch.setattr(baseref, "read_base_folder", lambda *_args: files)
    return files


def grade(points: int) -> JudgeGrade:
    return JudgeGrade(points, 5, "Because.")


def test_the_same_request_with_different_points(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = project(tmp_path)
    on_base(monkeypatch, graded(loaded, (3, 3, 3)))
    now = graded(loaded, (2, 3, 5))
    same = GradeCause.SAME_REQUEST
    assert compare(tmp_path, COMMIT, now, now) == Comparison(
        GradeReview(
            (
                GradeChange("qa/q-3.tone", same, 3, grade(5)),
                GradeChange("qa/q-1.tone", same, 3, grade(2)),
            ),
            files=3,
        ),
        old_judges={"qa/tone": now[0].prepared.material},
    )


def test_a_new_reply_has_the_change_in_points_for_its_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = project(tmp_path)
    on_base(monkeypatch, graded(loaded, (3, 3, 3), "No."))
    now = graded(loaded, (1, 3, 5))
    found = compare(tmp_path, COMMIT, now, now[:2])
    change = GradeChange("qa/q-1.tone", GradeCause.NEW_REPLY, 3, grade(1))
    assert found.review == GradeReview((change,), files=2)
    assert found.new_replies == {"qa/q-1": {"tone": -2}, "qa/q-2": {"tone": 0}}


def test_a_new_id_finds_the_same_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    on_base(monkeypatch, graded(project(tmp_path), (3, 3, 3)))
    now = graded(project(tmp_path, CONFIG.replace("id: tone", "id: style")), (3, 4, 3))
    (change,) = compare(tmp_path, COMMIT, now, now).review.changes
    assert (change.label, change.before) == ("qa/q-2.style", 3)


@pytest.mark.parametrize(
    ("old", "new", "parts"),
    [("model: j-1", "model: j-2", "model"), ("Polite.", "Short.", "rubric or scale")],
)
def test_a_different_judge_has_nothing_to_compare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old: str, new: str, parts: str
) -> None:
    on_base(monkeypatch, graded(project(tmp_path), (3, 3, 3)))
    now = graded(project(tmp_path, CONFIG.replace(old, new)), (5, 5, 5))
    found = compare(tmp_path, COMMIT, now, now)
    assert found.review == GradeReview(files=3, not_compared=3)
    assert found.changed_parts == {"qa/tone": parts}


def test_files_of_the_base_that_are_not_valid_are_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = project(tmp_path)
    files = on_base(monkeypatch, graded(loaded, (3, 3, 3)))
    files["q-1.tone.json"] = b"{"
    files["q-2.tone.json"] = files["q-2.tone.json"].replace(b'"j-1"', b'"\\ud800"')
    answer = files["q-3.tone.json"]
    files["q-3.tone.json"] = answer.replace(b'\\"score\\": 3', b'\\"score\\": 9')
    assert files["q-3.tone.json"] != answer
    now = graded(loaded, (5, 5, 5))
    assert compare(tmp_path, COMMIT, now, now).review == GradeReview(files=3, not_compared=3)


def test_a_request_with_no_key_does_not_hide_the_other_grades(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = project(tmp_path)
    files = on_base(monkeypatch, graded(loaded, (3, 3, 3)))
    files["q-1.tone.json"] = files["q-1.tone.json"].replace(b'"j-1"', b'"\\ud800"')
    now = graded(loaded, (5, 5, 5))
    review = compare(tmp_path, COMMIT, now, now).review
    assert [(change.label, change.before) for change in review.changes] == [
        ("qa/q-2.tone", 3),
        ("qa/q-3.tone", 3),
    ]
    assert (review.files, review.not_compared) == (3, 1)


def test_a_grade_that_is_not_valid_does_not_hide_a_valid_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two files of the base have the request of ``q-1``. The grade of the first is not valid."""
    files = on_base(monkeypatch, graded(project(tmp_path), (3, 3, 3)))
    valid = files.pop("q-1.tone.json")
    files["q-1.a.json"] = valid.replace(b'\\"score\\": 3', b'\\"score\\": 9')
    files["q-1.b.json"] = valid
    assert files["q-1.a.json"] != valid
    now = graded(project(tmp_path, CONFIG.replace("id: tone", "id: style")), (5, 3, 3))
    (change,) = compare(tmp_path, COMMIT, now, now).review.changes
    assert (change.label, change.before) == ("qa/q-1.style", 3)


@pytest.mark.parametrize(
    "messages",
    ["[]", "5", '[{"role": "user"}]', "[5]", '[{"content": "{"}]', '[{"content": "[]"}]'],
)
def test_a_request_of_a_different_form_on_the_base_is_not_compared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, messages: str
) -> None:
    loaded = project(tmp_path)
    files = on_base(monkeypatch, graded(loaded, (3, 3, 3), "No."))
    for name, data in files.items():
        document = json.loads(data)
        first = document["key_material"]["messages"][0]
        value = json.loads(messages)
        with_first = [first, *value] if isinstance(value, list) else value
        document["key_material"]["messages"] = with_first
        files[name] = json.dumps(document).encode()
    now = graded(loaded, (5, 5, 5))
    assert compare(tmp_path, COMMIT, now, now).review == GradeReview(files=3, not_compared=3)


def test_the_warnings_about_the_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    loaded = project(tmp_path)
    on_base(monkeypatch, graded(loaded, (3, 3, 3)))
    now = [*graded(loaded, (3, 3, 3), model="j-1-b")[:2], graded(loaded, (3, 3, 3), model="c")[2]]
    assert compare(tmp_path, COMMIT, now, now).warnings == (
        'qa/tone: the grades come from 2 models: "j-1-b", "c"',
        'qa/tone: 3 grades come from a different model than on the base: was "j-1-a", now "j-1-b"',
    )
    assert len(compare(tmp_path, None, now, now).warnings) == 1  # no base ref


def test_a_git_error_has_a_problem_and_no_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object) -> None:
        raise BaseRefError("git failed")

    monkeypatch.setattr(baseref, "read_base_folder", fail)
    now = graded(project(tmp_path), (3, 3, 3))
    assert compare(tmp_path, COMMIT, now, now[:1]) == Comparison(
        GradeReview(files=1, not_compared=1), problem="git failed"
    )


def test_a_grade_that_is_not_valid_now_is_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(baseref, "read_base_folder", None)
    items = [replace(x, status=Missing(), grade=None) for x in graded(project(tmp_path), (3, 3, 3))]
    assert compare(tmp_path, COMMIT, items, items) == Comparison()
