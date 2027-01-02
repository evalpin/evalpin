"""Tests for ``record`` with the ``llm-rubric`` grader (#60). A test provider plays both models."""

from __future__ import annotations

import json
import os
import re
import sys
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

import evalpin.providers
from evalpin import cli
from evalpin.messages import ProviderRequest, ProviderResponse, Usage
from evalpin.providers import (
    AuthError,
    BadRequest,
    ConnectionFailed,
    MalformedResponse,
    RateLimited,
    ServerError,
)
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
PAY_AGAIN = (
    "you pay for these grades again, and for each grade of the grader "
    "after a changed rubric, model, or param."
)


class Models:
    """Answer each request. ``answers`` gives the answer of the judge from the number in the reply."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.built: list[str] = []
        self.answers: Callable[[int], str | Exception] = lambda _n: GOOD
        self.reply = "reply {}"
        self.finish_reason = "stop"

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
            answer = self.answers(int(number))
            self.calls.append(f"grade {number}")
            if isinstance(answer, Exception):
                raise answer
            text = answer
        return ProviderResponse(text, Usage(100, 10), self.finish_reason, None, {})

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
    assert "  score    qa/tone  1.0000" in text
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
    assert "  score    qa/tone  0.0000" in text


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


REFUSED = MalformedResponse(
    "HTTP 200 from judge: the first choice has no text content",
    usage=Usage(100, 10),
    status_code=200,
)
FILTERED = BadRequest("HTTP 400 from judge: content_filter \x1b[31m", status_code=400)


@pytest.mark.parametrize("bad", [(2, 3, 4), (1, 2, 3)])
@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        (REFUSED, "the first choice has no text content"),
        ("\ud800", "lone surrogate in text"),
    ],
)
def test_paid_answers_with_no_text_do_not_block_the_other_grades(
    project: Project,
    models: Models,
    bad: tuple[int, ...],
    answer: str | Exception,
    problem: str,
) -> None:
    """A refusal has no text. Without a recording, each new run would start with it again."""
    project.write(cases=6)
    models.answers = lambda n: answer if n in bad else GOOD
    code, text = project.run("record")
    assert code == 5, text
    assert f"  warning  qa/q-{bad[0]}.tone: no valid grade: " in text
    assert problem in text
    assert len(models.calls) == 6 + max(bad)  # three in a row stop the run
    models.calls.clear()
    code, text = project.run("record")
    assert code == 5, text
    good = [n for n in (4, 5, 6) if n not in bad]
    assert models.calls == [f"grade {n}" for n in (*good, *bad)]
    for n in range(1, 7):
        recording = read_recording(project.root / f".evalpin/recordings/qa/q-{n}.tone.json")
        assert recording.response.text == ("" if n in bad else GOOD)
        assert recording.cost_usd == Decimal("0.0011")
        assert recording.usage is not None
        assert (recording.usage.input_tokens, recording.usage.output_tokens) == (100, 10)
    code, text = project.run("check")
    assert code == 3, text
    assert "no valid grade: the answer has no text" in text


@pytest.mark.parametrize("bad", [(2, 3, 4), (1, 2, 3), (1, 2, 3, 4, 5, 6)])
def test_refused_requests_do_not_block_the_other_grades(
    project: Project, models: Models, bad: tuple[int, ...]
) -> None:
    """HTTP 400 is free, so there is no recording, and the limit of three does not count it."""
    project.write(cases=6)
    models.answers = lambda n: FILTERED if n in bad else GOOD
    code, text = project.run("record")
    assert code == 5, text
    assert models.calls[6:] == [f"grade {n}" for n in range(1, 7)]
    assert f"  ! qa/q-{bad[0]}.tone  skipped  $0.00" in text
    assert "  ✕ qa/" not in text  # no call stopped the run
    warning = f"  warning  qa/q-{bad[0]}.tone: no grade: HTTP 400 from judge: content_filter"
    assert warning in text
    assert "\x1b" not in text
    assert f"error: {len(bad)} grades have no valid score." in text
    # A refused request costs nothing, so the message says nothing about money.
    assert (
        "If the message names a param, correct the params of the grader. "
        "If not, remove the case, or change the rubric. "
        "Then run record again: a changed rubric, model, or param makes a new call necessary "
        "for each grade of the grader.\n"
    ) in text
    assert "pay" not in text
    names = {f"q-{n}.tone.json" for n in range(1, 7) if n not in bad}
    assert {name for name in project.files() if "tone" in name} == names
    assert not (project.root / ".evalpin/scores.json").exists()
    models.calls.clear()
    assert project.run("record")[0] == 5
    assert models.calls == [f"grade {n}" for n in bad]


def test_with_a_refused_request_and_a_paid_answer_the_message_is_about_the_paid_one(
    project: Project, models: Models
) -> None:
    models.answers = lambda n: FILTERED if n == 1 else "I refuse." if n == 2 else GOOD
    code, text = project.run("record")
    assert code == 5, text
    assert "Set response_format in the params of the grader" in text
    assert PAY_AGAIN in text


@pytest.mark.parametrize("answer", ["I refuse.", BadRequest("HTTP 400", status_code=400)])
@pytest.mark.parametrize(
    ("old", "new", "calls"),
    [("", "", 1), ("is polite", "is short", 3), ("max_tokens: 20", "max_tokens: 30", 3)],
)
def test_a_change_of_the_judge_makes_each_grade_again(
    project: Project, models: Models, answer: str | Exception, old: str, new: str, calls: int
) -> None:
    models.answers = lambda n: answer if n == 3 else GOOD
    code, text = project.run("record")
    assert code == 5, text
    assert "each grade of the grader" in text
    models.calls.clear()
    models.answers = lambda _n: GOOD
    project.write(CONFIG.replace(old, new) if old else CONFIG)
    code, text = project.run("record")
    assert (code, len(models.calls)) == (0, calls), text


@pytest.mark.parametrize("blocked", [".evalpin/recordings/qa", ".evalpin/recordings"])
def test_a_file_in_the_place_of_a_folder_is_no_bug_and_costs_no_call(
    project: Project, models: Models, blocked: str
) -> None:
    path = project.root / blocked
    path.parent.mkdir(parents=True)
    path.write_text("x", encoding="utf-8")
    code, text = project.run("record")
    assert code == 2, text
    assert "error: cannot write the recording .evalpin/recordings/qa/q-1." in text
    assert models.calls == []


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="root and Windows can open each folder"
)
def test_a_folder_that_cannot_be_opened_is_no_bug_and_costs_no_call(
    project: Project, models: Models
) -> None:
    folder = project.root / ".evalpin/recordings/qa"
    folder.mkdir(parents=True)
    folder.chmod(0)
    try:
        code, text = project.run("record")
    finally:
        folder.chmod(0o700)
    assert code == 2, text
    assert "error: cannot write the recording .evalpin/recordings/qa/q-1." in text
    assert "Permission denied" in text
    assert models.calls == []


def test_a_refused_request_does_not_start_the_count_again(project: Project, models: Models) -> None:
    project.write(cases=6)
    models.answers = lambda n: FILTERED if n == 2 else "I refuse."
    assert project.run("record")[0] == 5
    assert models.calls[6:] == [f"grade {n}" for n in (1, 2, 3, 4)]


@pytest.mark.parametrize(
    "error",
    [
        AuthError("HTTP 401 from judge", status_code=401),
        AuthError("HTTP 403 from judge", status_code=403),
        BadRequest("HTTP 404 from judge", status_code=404),
        BadRequest("HTTP 422 from judge", status_code=422),
        RateLimited("HTTP 429 from judge", status_code=429),
        ServerError("HTTP 500 from judge", status_code=500),
        ConnectionFailed("connection failed to judge"),
    ],
)
def test_a_problem_of_the_provider_stops_at_the_first_grade(
    project: Project, models: Models, error: Exception
) -> None:
    models.answers = lambda _n: error
    code, text = project.run("record")
    assert (code, models.calls[3:]) == (5, ["grade 1"]), text
    assert project.files() == ["q-1.json", "q-2.json", "q-3.json"]
    step = "Correct or remove the case, or correct the model, the params, or the rubric."
    new = "a changed rubric, model, or param makes a new call necessary for each grade"
    assert (step in text and new in text) == ("422" in str(error))


@pytest.mark.parametrize("error", [REFUSED, FILTERED])
def test_a_reply_with_no_text_still_stops_the_run(
    project: Project, models: Models, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Only a judge can have an empty answer. An empty reply would be a false reply."""

    def refuse(_request: ProviderRequest) -> ProviderResponse:
        raise error

    monkeypatch.setattr(models, "complete", refuse)
    code, text = project.run("record")
    assert code == 5
    assert "STOP " in text
    assert project.files() == []


@pytest.mark.parametrize("flags", [(), ("--all",)])
def test_the_way_out_after_all_is_a_run_without_all(
    project: Project, models: Models, flags: tuple[str, ...]
) -> None:
    models.answers = lambda n: "I refuse." if n == 1 else GOOD
    text = project.run("record", *flags)[1]
    assert ("run record again without --all" in text) == bool(flags)
    assert PAY_AGAIN in text
    models.reply = "x" * 9000 + " {}"
    models.answers = lambda _n: GOOD
    project.write(CONFIG.replace("max_tokens: 50", "max_tokens: 60"))
    code, text = project.run("record", *flags, "--max-cost", "0.05")
    assert code == 4, text
    assert ("without --all and with a higher --max-cost" in text) == bool(flags)
    assert "with a higher --max-cost" in text


def test_an_answer_with_no_valid_score_does_not_stop_the_other_grades(
    project: Project, models: Models
) -> None:
    models.answers = lambda n: "I refuse." if n == 1 else GOOD
    code, text = project.run("record")
    assert code == 5, text
    assert models.calls[3:] == ["grade 1", "grade 2", "grade 3"]
    assert not (project.root / ".evalpin/scores.json").exists()
    assert "  warning  qa/q-1.tone: no valid grade: the answer is not one JSON object" in text
    assert "changed during the run" not in text
    assert (
        "Set response_format in the params of the grader to {type: json_object} if the server knows it, "
        "or use a different judge model. You can also remove the case, or change the rubric. "
        f"Then run record again: {PAY_AGAIN}"
    ) in " ".join(text.split())
    assert "max_tokens" not in text
    models.calls.clear()
    models.answers = lambda _n: GOOD
    code, text = project.run("record")
    assert (code, models.calls) == (0, ["grade 1"]), text


def test_the_next_step_names_each_cause(project: Project, models: Models) -> None:
    models.answers = lambda n: "reply 1" if n == 1 else '{"score": 5, "rea' if n == 2 else FILTERED
    models.finish_reason = "length"
    code, text = project.run("record")
    assert code == 5, text
    assert (
        "Read the reply: it can be an attempt to influence the judge. "
        "Raise the output limit (max_tokens or max_completion_tokens) of the grader. "
        "You can also remove the case, or change the rubric. Then run record again"
    ) in " ".join(text.split())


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


def test_the_limit_of_all_grades_counts_the_money_for_the_replies(
    project: Project, models: Models
) -> None:
    models.reply = "x" * 9000 + " {}"
    text = project.run("record", "--max-cost", "0.05")[1]
    found = re.search(r"3 grades can cost up to \$(\d+\.\d+)", text)
    assert found is not None
    grades, replies = Decimal(found[1]), Decimal("0.00033")  # 3 replies with 100 + 10 tokens
    for cap, code, calls in ((grades, 4, 3), (grades + replies, 0, 6)):
        models.calls.clear()
        result, text = project.run("record", "--all", "--max-cost", str(cap))
        assert (result, len(models.calls)) == (code, calls), text


def test_a_link_in_the_place_of_a_grade_stops_before_the_first_call(
    project: Project, models: Models, tmp_path: Path
) -> None:
    """The reply of the case is not known yet, so no grade is read before the calls."""
    folder = project.root / ".evalpin/recordings/qa"
    folder.mkdir(parents=True)
    target = tmp_path / "target.json"
    target.write_text("mine", encoding="utf-8")
    (folder / "q-2.tone.json").symlink_to(target)
    code, text = project.run("record")
    assert (code, models.calls) == (2, []), text
    assert "q-2.tone.json" in text
    assert "symbolic link" in text
    assert target.read_text(encoding="utf-8") == "mine"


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
    assert "The run needs 6 calls, and the cap is 5" in text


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
    assert "smaller output limit of the suite" in text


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


@pytest.mark.usefixtures("models")
def test_the_estimate_uses_the_longest_reply_of_a_fake_provider(project: Project) -> None:
    """A judge can cost money when the replies cost nothing. The rules of the config are known."""

    def estimate(default: str, rule: str) -> Decimal:
        bot = (
            f"type: fake\n    default_reply: {default}\n    rules: [{{match: x, reply: {rule}}}]\n"
        )
        start, end = CONFIG.index("type: openai-compatible"), CONFIG.index("  judge:")
        project.write(CONFIG[:start] + bot + CONFIG[end:])
        text = project.run("record", "--dry-run")[1]
        found = re.search(r"estimated cost \$([\d.]+)", text)
        assert found is not None, text
        return Decimal(found[1])

    small = estimate("a", "b")
    # 3 cases: 99 more bytes for the judge, at 10 USD for 1,000,000 tokens.
    assert estimate("a" * 100, "b") - small == Decimal("0.00297")
    assert estimate("a", "é" * 50) - small == Decimal("0.00297")


def test_a_reply_that_changes_during_the_run_stops_before_the_grades(
    project: Project, models: Models
) -> None:
    """The new file is a valid recording, but of another request: the one of ``q-2``."""
    folder = project.root / ".evalpin/recordings/qa"
    build = models.complete

    def complete(request: ProviderRequest) -> ProviderResponse:
        if request.messages[-1].content == "Question 3":
            (folder / "q-1.json").write_bytes((folder / "q-2.json").read_bytes())
        return build(request)

    models.complete = complete  # type: ignore[method-assign]
    code, text = project.run("record")
    assert (code, models.calls) == (2, ["reply 1", "reply 2", "reply 3"]), text
    assert "error: the recording .evalpin/recordings/qa/q-1.json changed during the run." in text


def test_ctrl_c_in_a_call_shows_only_the_cost_of_this_call(
    project: Project, models: Models
) -> None:
    def interrupt(_number: int) -> str:
        raise KeyboardInterrupt

    models.answers = interrupt
    code, text = project.run("record")
    assert code == 130, text
    spent = re.search(r"calls, \$([\d.]+)\)", text)
    failed = re.search(r"✕ qa/q-1\.tone .*\$([\d.]+)", text)
    assert spent is not None, text
    assert failed is not None, text
    replies = 3 * Decimal("0.00011")  # 110 tokens at 1 USD for 1,000,000
    assert Decimal(failed[1]) == Decimal(spent[1]) - replies


def test_three_answers_in_a_row_stop_the_run_and_name_the_judge(
    project: Project, models: Models
) -> None:
    project.write(cases=5)
    models.answers = lambda _n: "I refuse."
    code, text = project.run("record")
    assert (code, len(models.calls)) == (5, 5 + 3), text
    assert "error: 3 answers in a row of the judge qa/tone have no valid score." in text
    assert (
        "Grades (3): qa/q-1.tone, qa/q-2.tone, qa/q-3.tone; the last problem: the answer is" in text
    )


def test_a_new_pass_at_needs_new_scores_and_no_call(project: Project, models: Models) -> None:
    """The grades are 5, 4, 3. The mean is 0.75, and with ``pass_at: 4`` it is 2/3."""
    models.answers = lambda n: json.dumps({"score": 6 - n})
    scores = project.root / ".evalpin/scores.json"
    assert "  score    qa/tone  0.7500" in project.run("record")[1]
    before = scores.read_bytes()
    models.calls.clear()
    project.write(CONFIG.replace("polite.}", "polite., pass_at: 4}"))
    code, text = project.run("check")
    assert code == 3
    assert "qa/tone: the file has the scores of a different grader config" in text
    code, text = project.run("record")
    assert code == 0, text
    assert "  score    qa/tone  0.6667" in text
    assert project.run("check")[0] == 0
    project.write()
    assert project.run("record")[0] == 0
    assert scores.read_bytes() == before
    assert models.calls == []
