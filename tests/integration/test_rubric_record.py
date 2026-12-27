"""Tests for ``record`` with the ``llm-rubric`` grader (#60). A test provider plays both models."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

import evalpin.providers
from evalpin import cli
from evalpin.messages import ProviderRequest, ProviderResponse, Usage
from evalpin.recordings import read_recording

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

CONFIG = """\
version: 1
providers:
  bot:
    type: openai-compatible
    base_url: https://bot.example.com/v1
    api_key_env: BOT_KEY
    prices: {m-1: {input_per_mtok: 1, output_per_mtok: 1}}
  judge:
    type: openai-compatible
    base_url: https://judge.example.com/v1
    api_key_env: JUDGE_KEY
    prices: {j-1: {input_per_mtok: 10, output_per_mtok: 10}}
live: {max_cost_usd: 1, retries: 0}
suites:
  - name: qa
    provider: bot
    model: m-1
    params: {max_tokens: 50}
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - id: tone
        type: llm-rubric
        provider: judge
        model: j-1
        params: {max_tokens: 20}
        options: {rubric: The answer is polite.}
"""
GOOD = '{"score": 5}'


class Models:
    """Answer each request. ``answers`` gives the answer of the judge from the number in the reply."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.built: list[str] = []
        self.answers: Callable[[int], str] = lambda _n: GOOD
        self.reply = "reply {}"

    def build(self, config: object, **_kwargs: object) -> Models:
        self.built.append(getattr(config, "api_key_env", "fake"))
        return self

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        last = request.messages[-1].content
        if request.model == "m-1":
            number = last.split()[-1]
            text = self.reply.format(number)
            self.calls.append(f"reply {number}")
        else:
            number = json.loads(last)["input"].split()[-1]
            text = self.answers(int(number))
            self.calls.append(f"grade {number}")
        return ProviderResponse(text, Usage(100, 10), "stop", None, {})

    def close(self) -> None:
        pass


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch) -> Models:
    found = Models()
    monkeypatch.setattr(evalpin.providers, "build_provider", found.build)
    monkeypatch.setenv("BOT_KEY", "bot-key-0123456789")  # gitleaks:allow
    monkeypatch.setenv("JUDGE_KEY", "judge-key-0123456789")  # gitleaks:allow
    monkeypatch.setenv("EVALPIN_ALLOWED_HOSTS", "bot.example.com,judge.example.com")
    return found


class Project:
    """A project on disk, and the output of each command."""

    def __init__(self, root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.root, self._capsys = root, capsys
        self.write()

    def write(self, config: str = CONFIG, cases: int = 3) -> None:
        (self.root / "evalpin.yaml").write_text(config, encoding="utf-8")
        (self.root / "prompt.yaml").write_text(
            "messages:\n  - {role: user, content: 'Question {{ n }}'}\n", encoding="utf-8"
        )
        lines = [json.dumps({"id": f"q-{n}", "vars": {"n": n}}) for n in range(1, cases + 1)]
        (self.root / "cases.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def run(self, command: str, *flags: str) -> tuple[int, str]:
        code = cli.main([command, "--config", str(self.root / "evalpin.yaml"), *flags])
        out, err = self._capsys.readouterr()
        return code, out + err

    def files(self) -> list[str]:
        return sorted(path.name for path in self.root.glob(".evalpin/recordings/qa/*"))


@pytest.fixture
def project(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Project:
    return Project(tmp_path, capsys)


def test_record_makes_all_replies_and_then_all_grades(project: Project, models: Models) -> None:
    code, text = project.run("record")
    assert code == 0, text
    assert models.calls == ["reply 1", "reply 2", "reply 3", "grade 1", "grade 2", "grade 3"]
    assert project.files() == [f"q-{n}{end}" for n in (1, 2, 3) for end in (".json", ".tone.json")]
    assert "score  qa/tone  1.0000" in text
    assert "result: exit 0 OK (6 of 6 recordings written, 6 calls, $0.00363)" in text
    code, text = project.run("check")
    assert code == 0, text


def test_both_providers_are_built_and_named_before_the_first_call(
    project: Project, models: Models
) -> None:
    text = project.run("record")[1]
    assert models.built == ["BOT_KEY", "JUDGE_KEY"]
    assert "provider bot: host bot.example.com" in text
    assert "provider judge: host judge.example.com" in text


def test_a_second_run_makes_no_call(project: Project, models: Models) -> None:
    project.run("record")
    models.calls.clear()
    code, text = project.run("record")
    assert (code, models.calls) == (0, []), text
    assert "6 recordings are fresh" in text


def test_a_new_rubric_makes_only_the_grades_again(project: Project, models: Models) -> None:
    project.run("record")
    models.calls.clear()
    project.write(CONFIG.replace("is polite", "is short"))
    code, text = project.run("record")
    assert code == 0, text
    assert models.calls == ["grade 1", "grade 2", "grade 3"]
    assert "highest possible cost" in text  # each reply is known, so this is no estimate


def test_all_makes_each_grade_again_also_for_the_same_reply(
    project: Project, models: Models
) -> None:
    project.run("record")
    models.calls.clear()
    models.answers = lambda _n: '{"score": 1}'
    code, text = project.run("record", "--all")
    assert code == 0, text
    assert len(models.calls) == 6
    assert "score  qa/tone  0.0000" in text


def test_a_new_reply_that_is_the_same_text_keeps_its_grade(
    project: Project, models: Models
) -> None:
    project.run("record")
    models.calls.clear()
    project.write(CONFIG.replace("max_tokens: 50", "max_tokens: 60"))
    code, text = project.run("record")
    assert code == 0, text
    assert models.calls == ["reply 1", "reply 2", "reply 3"]
    assert "up to 6 calls" in text
    assert "3 of 3 recordings written, 3 calls" in text


def test_the_grades_that_failed_come_last(project: Project, models: Models) -> None:
    """Three bad cases must not block the cases after them in each run (6 cases, 2 to 4 are bad)."""
    project.write(cases=6)
    models.answers = lambda n: "I refuse." if n in (2, 3, 4) else GOOD
    code, text = project.run("record")
    assert code == 5, text
    assert [call for call in models.calls if "grade" in call] == [
        f"grade {n}" for n in (1, 2, 3, 4)
    ]
    models.calls.clear()
    code, text = project.run("record")
    assert code == 5, text
    assert models.calls == [f"grade {n}" for n in (5, 6, 2, 3, 4)]
    answers = {
        n: read_recording(project.root / f".evalpin/recordings/qa/q-{n}.tone.json").response.text
        for n in range(1, 7)
    }
    assert [n for n in answers if answers[n] == GOOD] == [1, 5, 6]


def test_an_answer_with_no_valid_score_does_not_stop_the_other_grades(
    project: Project, models: Models
) -> None:
    models.answers = lambda n: "I refuse." if n == 1 else GOOD
    code, text = project.run("record")
    assert code == 5, text
    assert models.calls[3:] == ["grade 1", "grade 2", "grade 3"]
    assert not (project.root / ".evalpin/scores.json").exists()
    assert "warning: qa/q-1.tone: no valid grade: the answer is not one JSON object" in text
    assert "changed during the run" not in text
    for way_out in ("max_tokens", "rubric", "remove the case", "pays for these grades again"):
        assert way_out in text
    models.calls.clear()
    models.answers = lambda _n: GOOD
    code, text = project.run("record")
    assert (code, models.calls) == (0, ["grade 1"]), text


def test_valid_answers_start_the_count_again(project: Project, models: Models) -> None:
    project.write(cases=6)
    models.answers = lambda n: GOOD if n == 3 else "I refuse."
    project.run("record")
    assert [call for call in models.calls if "grade" in call] == [f"grade {n}" for n in range(1, 7)]


def test_the_limit_of_all_grades_is_checked_before_the_first_grade(
    project: Project, models: Models
) -> None:
    """A reply can be longer than the estimate. Then no grade is paid."""
    models.reply = "x" * 9000 + " {}"
    code, text = project.run("record", "--all", "--max-cost", "0.05")
    assert code == 4, text
    assert models.calls == ["reply 1", "reply 2", "reply 3"]
    assert "the grades do not fit in the spend cap" in text
    assert "without --all and with a higher --max-cost" in text
    models.calls.clear()
    code, text = project.run("record", "--max-cost", "1")
    assert code == 0, text
    assert models.calls == ["grade 1", "grade 2", "grade 3"]


def test_a_grade_is_a_part_of_the_estimate(project: Project, models: Models) -> None:
    code, text = project.run("record", "--dry-run")
    assert (code, models.calls) == (0, []), text
    assert "estimated cost" in text
    assert "3 grades need a reply that is not known yet" in text
    assert "highest possible cost" not in text
    assert "dry run, up to 6 calls, about $" in text
    code, text = project.run("record", "--max-cost", "0.001")
    assert (code, models.calls) == (4, []), text


def test_the_call_cap_of_all_counts_the_grades(project: Project, models: Models) -> None:
    code, text = project.run("record", "--all", "--max-calls", "5")
    assert (code, models.calls) == (4, []), text
    assert "the run needs 6 calls, and the cap is 5" in text


def test_the_call_cap_stops_the_grades_too(project: Project, models: Models) -> None:
    code, text = project.run("record", "--max-calls", "5")
    assert (code, len(models.calls)) == (4, 5), text
    code, text = project.run("record", "--max-calls", "5")
    assert (code, len(models.calls)) == (0, 6), text


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("        params: {max_tokens: 20}\n", "", "in params of the grader"),
        ("prices: {j-1:", "prices: {j-2:", 'no price for the model "j-1"'),
        ("api_key_env: JUDGE_KEY", "api_key_env: NO_KEY", 'the provider "judge" cannot be used'),
        ("judge.example.com", "other.example.com", "'other.example.com' is not allowed"),
        ("is polite", "is judge-key-0123456789", "the value of a secret"),  # gitleaks:allow
        ("max_tokens: 20", "max_tokens: 20, user: judge-key-0123456789", "the value of a secret"),
    ],
)
@pytest.mark.parametrize("known", [False, True])
def test_a_problem_of_only_the_judge_stops_before_the_first_call(
    project: Project, models: Models, known: bool, old: str, new: str, problem: str
) -> None:
    """``known``: each reply has a recording, so that only calls to the judge are planned."""
    if known:
        project.run("record")
        models.calls.clear()
    assert CONFIG.count(old) == 1
    project.write(CONFIG.replace(old, new))
    code, text = project.run("record", "--all") if known else project.run("record")
    assert (code, models.calls) == (2, []), text
    assert problem in text
    assert "judge-key-0123456789" not in text  # gitleaks:allow


def test_an_expected_text_that_is_too_large_for_the_judge_costs_nothing(
    project: Project, models: Models
) -> None:
    """The model of the suite does not get this text."""
    line = {"id": "q-1", "vars": {"n": 1}, "expected": "x" * (7 * 1024 * 1024)}
    (project.root / "cases.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    code, text = project.run("record", "--max-cost", "1000")
    assert (code, models.calls) == (2, []), text
    assert "q-1.tone.json: the request is larger than 7 MiB" in text
    assert "smaller max_tokens of the suite" in text


def test_a_reply_that_is_too_large_for_the_judge_stops_before_the_first_grade(
    project: Project, models: Models
) -> None:
    project.write(cases=2)
    models.reply = "x" * (7 * 1024 * 1024) + " {}"
    code, text = project.run("record", "--max-cost", "1000")
    assert (code, models.calls) == (2, ["reply 1", "reply 2"]), text
    assert "q-1.tone.json: the request is larger than 7 MiB" in text


def test_a_judge_needs_a_spend_cap_too(project: Project, models: Models) -> None:
    text = CONFIG.replace("max_cost_usd: 1, ", "")
    text = text.replace("  bot:\n    type: openai-compatible\n", "  bot:\n    type: fake\n")
    for line in ("base_url: https://bot.example.com/v1", "api_key_env: BOT_KEY"):
        text = text.replace(f"    {line}\n", "")
    text = text.replace("    prices: {m-1: {input_per_mtok: 1, output_per_mtok: 1}}\n", "")
    project.write(text)
    code, output = project.run("record")
    assert (code, models.calls) == (2, []), output
    assert 'suite "qa", grader "tone"' in output
    assert "a live run needs a spend cap" in output


@pytest.mark.usefixtures("models")
def test_prune_deletes_only_the_grades_that_nobody_uses(project: Project) -> None:
    project.run("record")
    folder = project.root / ".evalpin/recordings/qa"
    copy = (folder / "q-1.json").read_bytes()
    grade = (folder / "q-1.tone.json").read_bytes()
    (folder / "q-1.old.json").write_bytes(copy)  # a copy that a user made
    (folder / "q-1.notes.json").write_text("{}", encoding="utf-8")
    (folder / "q-9.Tone.json").write_bytes(grade)
    (folder / "q-9.tone.json").write_bytes(grade)
    project.write(cases=2)
    code, text = project.run("record", "--prune")
    assert code == 0, text
    assert project.files() == [
        "q-1.json",
        "q-1.notes.json",
        "q-1.old.json",
        "q-1.tone.json",
        "q-2.json",
        "q-2.tone.json",
        "q-9.Tone.json",
    ]


@pytest.mark.usefixtures("models")
def test_the_cost_of_a_grade_is_in_its_recording(project: Project) -> None:
    project.run("record")
    recording = read_recording(project.root / ".evalpin/recordings/qa/q-1.tone.json")
    assert recording.cost_usd == Decimal("0.0011")
    assert recording.key_material["kind"] == "grading"


@pytest.mark.usefixtures("models")
def test_the_estimate_uses_four_bytes_for_each_token_of_the_reply(project: Project) -> None:
    def estimate() -> Decimal:
        found = re.search(r"estimated cost \$([\d.]+)", project.run("record", "--dry-run")[1])
        assert found is not None
        return Decimal(found[1])

    small = estimate()
    project.write(CONFIG.replace("max_tokens: 50", "max_tokens: 60"))
    # 3 cases: 10 more output tokens for 1 USD, and 40 more input tokens of the judge for 10 USD.
    assert estimate() - small == Decimal("0.00123")


def test_three_answers_in_a_row_stop_the_run_and_name_the_judge(
    project: Project, models: Models
) -> None:
    project.write(cases=5)
    models.answers = lambda _n: "I refuse."
    code, text = project.run("record")
    assert (code, len(models.calls)) == (5, 5 + 3), text
    assert "error: 3 answers in a row of the judge qa/tone have no valid score." in text
    assert "grades (3): qa/q-1.tone, qa/q-2.tone, qa/q-3.tone." in text
