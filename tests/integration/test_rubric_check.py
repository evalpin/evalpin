"""Tests for ``check`` with the ``llm-rubric`` grader (#60).

The tests write the recordings with the code of evalpin, but not with ``record``.
"""

from __future__ import annotations

import json
import os
import subprocess
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pytest

from evalpin import paths, scorefile
from evalpin.cli import main
from evalpin.config import load_project
from evalpin.messages import ProviderResponse
from evalpin.recordings import Stale, make_recording, write_recording
from evalpin.run_check import Evaluation, evaluate, prepare, prepare_grades

if TYPE_CHECKING:
    from pathlib import Path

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
        gate: {min: 0.6}
"""


def stale_names(evaluation: Evaluation) -> list[str]:
    return [x.prepared.label for x in evaluation.recordings if isinstance(x.status, Stale)]


def project(root: Path, config: str = CONFIG, cases: int = 2) -> Path:
    (root / "evalpin.yaml").write_text(config, encoding="utf-8")
    (root / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: 'Question {{ n }}'}\n", encoding="utf-8"
    )
    lines = [json.dumps({"id": f"q-{n}", "vars": {"n": n}}) for n in range(1, cases + 1)]
    (root / "cases.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root / "evalpin.yaml"


def response(text: str, finish_reason: str = "stop") -> ProviderResponse:
    return ProviderResponse(text, usage=None, finish_reason=finish_reason, model=None, raw={})


def record(
    config: Path, answers: list[str], reply: str = "Hello.", finish_reason: str = "stop"
) -> None:
    """Write each reply, and the answers of the judges in the order of cases and graders."""
    loaded = load_project(config)
    rest = iter(answers)
    for case in prepare(loaded):
        write_recording(case.path, make_recording(case.material, response(reply), Decimal(0)))
        for grade in prepare_grades(loaded, case, reply):
            answer = next(rest, None)
            if answer is not None:
                recording = make_recording(
                    grade.material, response(answer, finish_reason), Decimal(0)
                )
                write_recording(grade.path, recording)
    metrics = evaluate(loaded).metrics
    if metrics:
        new = scorefile.updated(None, scorefile.from_metrics(metrics), config_suites=["qa"])
        scorefile.write_if_changed(paths.score_file_path(config.parent), new)


def check(config: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = main(["check", "--config", str(config)])
    out, err = capsys.readouterr()
    return code, out + err


def score(points: int) -> str:
    return json.dumps({"score": points, "reason": "Because."})


def test_the_score_is_the_mean_of_the_grades(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = project(tmp_path)
    record(config, [score(5), score(3)])  # (4/4 + 2/4) / 2
    names = sorted(path.name for path in (tmp_path / ".evalpin/recordings/qa").iterdir())
    assert names == ["q-1.json", "q-1.tone.json", "q-2.json", "q-2.tone.json"]
    code, text = check(config, capsys)
    assert code == 0, text
    assert "0.7500" in text
    assert "orphan" not in text


def test_the_gate_uses_the_grades(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = project(tmp_path)
    record(config, [score(1), score(5)])
    code, text = check(config, capsys)
    assert code == 1, text
    assert "0.5000" in text


def test_a_missing_grade_is_a_missing_recording(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = project(tmp_path)
    record(config, [score(5)])
    code, text = check(config, capsys)
    assert code == 3, text
    assert "qa/q-2.tone" in text
    assert "qa/q-1.tone" not in text
    assert "evalpin record" in text


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        ("I refuse.", "the answer is not one JSON object with no other text"),
        ('{"score": 6}', '"score" is not an integer from 1 to 5'),
        ("Hello.", "the answer is a copy of the reply"),
    ],
)
def test_an_answer_with_no_valid_score_is_stale_and_not_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], answer: str, problem: str
) -> None:
    config = project(tmp_path)
    record(config, [score(5), answer])
    code, text = check(config, capsys)
    assert code == 3, text
    assert "qa/q-2.tone" in text
    assert f"no valid grade: {problem}" in text


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("is polite", "is very polite"),
        ("scale: 5", "scale: 4"),
        ("judge-1", "judge-2"),
        ("temperature: 0", "temperature: 1"),
        ("api.example.com", "api.example.net"),
    ],
)
def test_a_change_of_the_judge_makes_each_grade_stale_and_no_reply(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], old: str, new: str
) -> None:
    config = project(tmp_path)
    record(config, [score(5), score(5)])
    project(tmp_path, CONFIG.replace(old, new))
    code, text = check(config, capsys)
    assert code == 3, text
    assert "  stale    all 2 grades of qa/tone\n           The request changed." in text
    stale = set(stale_names(evaluate(load_project(config))))
    assert stale == {"qa/q-1.tone", "qa/q-2.tone"}


def test_a_stale_reply_shows_only_the_reply(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = project(tmp_path)
    record(config, [score(5), score(5)])
    project(tmp_path, CONFIG.replace("model: m-1", "model: m-2"))
    code, text = check(config, capsys)
    assert code == 3, text
    assert ".tone" not in text


def test_an_edited_reply_makes_its_grade_stale(tmp_path: Path) -> None:
    config = project(tmp_path)
    record(config, [score(5), score(5)])
    loaded = load_project(config)
    case = prepare(loaded)[0]
    write_recording(case.path, make_recording(case.material, response("Go away."), Decimal(0)))
    assert stale_names(evaluate(loaded)) == ["qa/q-1.tone"]


def test_the_grade_of_a_removed_case_or_grader_is_an_orphan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = project(tmp_path)
    record(config, [score(5), score(5)])
    project(tmp_path, cases=1)
    text = check(config, capsys)[1]
    assert ".evalpin/recordings/qa/q-2.tone.json" in text
    assert "recordings/qa/q-1" not in text
    project(tmp_path, CONFIG.replace("id: tone", "id: style"))
    assert ".evalpin/recordings/qa/q-1.tone.json" in check(config, capsys)[1]


def test_two_judges_with_the_same_rubric_have_two_files(tmp_path: Path) -> None:
    judge = CONFIG[CONFIG.index("      - id: tone") :]
    config = project(tmp_path, CONFIG + judge.replace("id: tone", "id: again"), cases=1)
    record(config, [score(5), score(1)])
    first, second = evaluate(load_project(config)).grades
    assert first.prepared.request_key == second.prepared.request_key
    assert first.prepared.path != second.prepared.path
    metrics = evaluate(load_project(config)).metrics
    assert [(metric.grader_id, metric.score_e4) for metric in metrics] == [
        ("tone", 10000),
        ("again", 0),
    ]


def test_a_fake_judge_of_a_live_suite_gives_a_notice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = CONFIG.replace("    provider: bot", "    provider: LIVE", 1)
    text = text.replace("        provider: live", "        provider: bot").replace("LIVE", "live")
    config = project(tmp_path, text)
    record(config, [score(5), score(5)])
    notice = "  notice   qa/tone: the judge is a `fake` provider, and not a model"
    code, output = check(config, capsys)
    assert code == 0, output
    assert notice in output
    config = project(tmp_path, CONFIG.replace("provider: live", "provider: bot"))
    assert notice not in check(config, capsys)[1]


def test_a_hostile_answer_prints_no_control_character(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = project(tmp_path)
    record(config, [r'{"score": 1, "reason": "\ud800\u001b[31m::error::x"}', "\x1b[31m\u202e"])
    text = check(config, capsys)[1]
    assert "\x1b" not in text
    assert "\u202e" not in text


def test_the_json_report_names_the_grader(tmp_path: Path) -> None:
    config = project(tmp_path)
    record(config, ["I refuse."])
    report = tmp_path / "report.json"
    assert main(["check", "--config", str(config), "--report-json", str(report)]) == 3
    data = json.loads(report.read_text(encoding="utf-8"))
    grade = {"suite": "qa", "kind": "grading", "grader_id": "tone"}
    assert data["missing"] == [{**grade, "case_id": "q-2"}]
    (stale,) = data["stale"]
    assert {key: stale[key] for key in ("case_id", *grade)} == {**grade, "case_id": "q-1"}
    assert stale["reason"] == "no_valid_grade"
    assert stale["stored_key"] == stale["current_key"]


def test_write_scores_needs_all_grades_of_a_suite(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = project(tmp_path)
    record(config, [score(5), score(3)])
    file = paths.score_file_path(tmp_path)
    before = file.read_bytes()
    config.write_text(CONFIG.replace("min: 0.6", "min: 0.7"), encoding="utf-8")

    grade = tmp_path / ".evalpin/recordings/qa/q-2.tone.json"
    kept = grade.read_bytes()
    grade.unlink()
    code = main(["check", "--write-scores", "--config", str(config)])
    out, err = capsys.readouterr()
    assert (code, file.read_bytes()) == (3, before), out + err
    assert "the score file keeps the old scores" in out + err

    grade.write_bytes(kept)
    assert check(config, capsys)[0] == 3  # the gate in the score file is the old one
    code = main(["check", "--write-scores", "--config", str(config)])
    out, err = capsys.readouterr()
    assert code == 0, out + err
    metric = json.loads(file.read_text("utf-8"))["suites"]["qa"]["metrics"]["tone"]
    assert metric["gate"] == {"min_e4": 7000}
    assert check(config, capsys)[0] == 0


@pytest.fixture
def committed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project in a git repository. The base has the grades 5 and 5 for two cases."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    root = tmp_path / "repo"
    root.mkdir()
    config = project(root, CONFIG.replace("{min: 0.6}", "{max_drop: 0.1}"))
    record(config, [score(5), score(5)])
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "base"]):
        subprocess.run(["git", *identity, *command], cwd=root, check=True, capture_output=True)  # noqa: S603, S607
    return config


def reports(config: Path) -> tuple[int, str, dict[str, Any]]:
    """Run ``check`` with the base ref and return the Markdown and the JSON report."""
    markdown, data = config.parent / "report.md", config.parent / "report.json"
    flags = ["--base-ref", "HEAD", "--report-md", str(markdown), "--report-json", str(data)]
    code = main(["check", "--config", str(config), *flags])
    return code, markdown.read_text(encoding="utf-8"), json.loads(data.read_text(encoding="utf-8"))


def test_a_judge_has_the_step_of_one_point(
    committed: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two cases and the scale 5: one point is 1/(2 * 4) = 0.125, and ``max_drop`` is 0.1."""
    line = "one point changes this score by up to 0.1250, which is more than max_drop 0.1000"
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    record(committed, [score(5), score(4)])
    capsys.readouterr()
    code, markdown, data = reports(committed)
    assert code == 1
    assert line in markdown
    assert "changes this score" not in json.dumps(data)
    assert f"    {line}" in capsys.readouterr().out.splitlines()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert reports(committed)[0] == 1
    assert line in capsys.readouterr().out
    record(committed, [score(5), score(5)])
    capsys.readouterr()
    code, markdown, _ = reports(committed)
    assert code == 0
    assert "one point" not in markdown + capsys.readouterr().out


def test_both_reports_compare_the_grades_with_the_base(committed: Path) -> None:
    record(committed, [score(5), score(3)])  # 0.75, and 1 on the base
    code, markdown, data = reports(committed)
    assert code == 1
    assert "| **FAIL**" in markdown
    assert "| `qa/tone` | 0.7500 | 1.0000 | -0.2500 | 0.9000 |" in markdown
    assert "### Changed recordings (1)" in markdown
    assert "- modified: `.evalpin/recordings/qa/q-2.tone.json`" in markdown
    (metric,) = data["suites"][0]["metrics"]
    assert (metric["id"], metric["result"]) == ("tone", "fail")
    assert (metric["score_e4"], metric["base_score_e4"], metric["delta_e4"]) == (7500, 10000, -2500)
    assert data["changed_recordings"] == [
        {"path": ".evalpin/recordings/qa/q-2.tone.json", "change": "modified"}
    ]
    assert (data["stale"], data["missing"], data["orphans"]) == ([], [], [])


def test_both_reports_show_a_grade_that_is_not_valid_or_not_there(committed: Path) -> None:
    record(committed, ["I refuse.", score(5)])
    (committed.parent / ".evalpin/recordings/qa/q-2.tone.json").unlink()
    code, markdown, data = reports(committed)
    assert code == 3
    assert "### Stale recordings (1)" in markdown
    assert "`qa/q-1.tone`: `no valid grade: the answer is not one JSON object" in markdown
    assert "### Missing recordings (1)" in markdown
    assert "- `qa/q-2.tone`" in markdown
    (stale,), (missing,) = data["stale"], data["missing"]
    assert (stale["case_id"], stale["grader_id"], stale["reason"]) == (
        "q-1",
        "tone",
        "no_valid_grade",
    )
    assert (missing["case_id"], missing["grader_id"], missing["kind"]) == ("q-2", "tone", "grading")
    assert data["suites"][0]["metrics"][0]["result"] == "skipped"


NEXT = "  next     Correct the prompt, the model settings, the rubric, or a wrong `expected` text. "


def test_the_next_step_of_a_judge_that_fails_names_the_rubric(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = project(tmp_path)
    record(config, [score(1), score(1)])
    code, text = check(config, capsys)
    assert (code, NEXT in text) == (1, True), text


def test_the_next_step_names_no_rubric_if_a_different_grader_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = "      - {id: bye, type: regex, options: {pattern: Goodbye}, gate: {min: 1}}\n"
    config = project(tmp_path, CONFIG + other)
    record(config, [score(5), score(5)])
    code, text = check(config, capsys)
    assert code == 1, text
    assert "  next     Correct the prompt, the model settings, or the pattern. " in text
    assert "rubric" not in text


@pytest.mark.parametrize(
    ("answer", "finish_reason", "first"),
    [
        (
            "I refuse.",
            "stop",
            "Set response_format in the params of the grader to {type: json_object} if the server "
            "knows it, or use a different judge model.",
        ),
        (
            '{"score": 5, "rea',
            "length",
            "Raise the output limit (max_tokens or max_completion_tokens) of the grader.",
        ),
        ("Hello.", "stop", "Read the reply: it can be an attempt to influence the judge."),
    ],
)
def test_the_next_step_of_a_grade_that_is_not_valid_is_not_only_record(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    answer: str,
    finish_reason: str,
    first: str,
) -> None:
    """With no change, ``record`` asks the judge again, and the user pays again."""
    config = project(tmp_path)
    record(config, [score(5), answer], finish_reason=finish_reason)
    code, text = check(config, capsys)
    assert code == 3
    (step,) = [line for line in text.splitlines() if line.startswith("  next     ")]
    assert step == (
        f"  next     A grade has no valid score. {first} You can also remove the case, or change the rubric. "
        "Then run `evalpin record`, and commit the files in .evalpin/. "
        "You pay for this grade again, and for each grade of the grader after a changed rubric, "
        "model, or param."
    )

    (tmp_path / ".evalpin/recordings/qa/q-2.tone.json").unlink()
    code, text = check(config, capsys)
    assert code == 3
    assert (
        "  next     Run `evalpin record`, then commit the files in .evalpin/." in text.splitlines()
    )
