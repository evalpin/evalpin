"""``CheckResult`` has the request and the reply of each case, also with no fresh recording."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from evalpin.check_result import CaseFacts, CaseState
from evalpin.config import load_project
from evalpin.messages import Message
from evalpin.run_check import collect
from evalpin.run_record import run_record
from evalpin.ui.view import View

if TYPE_CHECKING:
    from pathlib import Path

CONFIG = """\
version: 1
providers:
  demo:
    type: fake
    rules: [{match: Paris, reply: "Yes, it is."}, {match: Say nothing, reply: ""}]
    default_reply: No.
  judge: {type: fake, default_reply: '{"score": 3}'}
suites:
  - name: qa
    provider: demo
    model: fake-1
    prompt: qa.yaml
    cases: qa.jsonl
    graders:
      - {id: exact, type: exact}
      - {id: tone, type: llm-rubric, provider: judge, model: fake-2, options: {rubric: Be kind.}}
  - name: free
    provider: demo
    model: fake-1
    prompt: free.yaml
    cases: free.jsonl
    graders: [{id: any, type: regex, options: {pattern: "."}}]
"""


def write_cases(root: Path, last: str) -> None:
    rows = [
        {"id": "fresh", "vars": {"city": "Paris"}, "expected": "Yes, it is."},
        {"id": "gone", "vars": {"city": "Rome"}, "expected": "Yes"},
        {"id": "broken", "vars": {"city": "Oslo"}, "expected": "Yes"},
        {"id": "changed", "vars": {"city": last}, "expected": "[@click=app.yes]\x1b]0;"},
    ]
    (root / "qa.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), "utf-8")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A project with one fresh, one missing, one damaged, and one stale recording in ``qa``."""
    (tmp_path / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "qa.yaml").write_text(
        "messages:\n"
        "  - {role: system, content: Answer briefly.}\n"
        '  - {role: user, content: "Is {{ city }} a capital?"}\n',
        encoding="utf-8",
    )
    (tmp_path / "free.yaml").write_text("messages: [{role: user, content: '{{ q }}'}]\n", "utf-8")
    (tmp_path / "free.jsonl").write_text(
        '{"id": "one", "vars": {"q": "Hello"}}\n{"id": "empty", "vars": {"q": "Say nothing"}}\n',
        encoding="utf-8",
    )
    write_cases(tmp_path, "Bonn")
    run_record(
        config=tmp_path / "evalpin.yaml",
        suites=(),
        max_cost=None,
        max_calls=None,
        emit=lambda _event: None,
        environ={},
    )
    write_cases(tmp_path, "Bern")
    folder = tmp_path / ".evalpin" / "recordings" / "qa"
    (folder / "gone.json").unlink()
    (folder / "broken.json").write_text("{", encoding="utf-8")
    return tmp_path


def request(city: str) -> tuple[Message, ...]:
    return Message("system", "Answer briefly."), Message("user", f"Is {city} a capital?")


def test_each_case_has_its_request_and_the_recorded_reply(root: Path) -> None:
    project = load_project(root / "evalpin.yaml")
    qa, free = collect(project, (), None).suites
    assert qa.cases == (
        CaseFacts("fresh", CaseState.FRESH, request("Paris"), "Yes, it is.", "Yes, it is."),
        CaseFacts("gone", CaseState.MISSING, request("Rome"), "Yes", None),
        CaseFacts("broken", CaseState.STALE, request("Oslo"), "Yes", None),
        # The reply is the one of the old request, "Is Bonn a capital?".
        CaseFacts("changed", CaseState.STALE, request("Bern"), "[@click=app.yes]\x1b]0;", "No."),
    )
    assert free.cases == (
        CaseFacts("one", CaseState.FRESH, (Message("user", "Hello"),), None, "No."),
        # An empty reply is a reply: ``None`` is only for no recording.
        CaseFacts("empty", CaseState.FRESH, (Message("user", "Say nothing"),), None, ""),
    )
    assert [case.input for case in qa.cases] == [
        "Is Paris a capital?",
        "Is Rome a capital?",
        "Is Oslo a capital?",
        "Is Bern a capital?",
    ]


def test_a_selected_suite_has_only_its_own_cases(root: Path) -> None:
    project = load_project(root / "evalpin.yaml", suites=("free",))
    (free,) = collect(project, ("free",), None).suites
    assert [case.id for case in free.cases] == ["one", "empty"]


def test_the_cases_agree_with_the_other_facts(root: Path) -> None:
    result = collect(load_project(root / "evalpin.yaml"), (), None)
    for suite in result.suites:
        assert len(suite.cases) == suite.case_count
        fresh = [case for case in suite.cases if case.state is CaseState.FRESH]
        assert {case.id: (case.input, case.expected, case.reply) for case in fresh} == {
            name: (reply.input, reply.expected, reply.text) for name, reply in suite.replies.items()
        }
    qa = result.suites[0]
    stale = [f"qa/{case.id}" for case in qa.cases if case.state is CaseState.STALE]
    missing = [f"qa/{case.id}" for case in qa.cases if case.state is CaseState.MISSING]
    assert stale == [item.label for item in result.stale]
    assert missing == list(result.missing)


def test_the_app_shows_each_case_of_a_real_project(root: Path) -> None:
    result = collect(load_project(root / "evalpin.yaml"), (), None)
    view = View(result)
    assert view.head(100).plain.startswith("◷ STALE  2 of 10 recordings are stale")
    lines = [view.line(row, 40).plain.rstrip() for row in view.rows(every=True)]
    assert lines == [
        "all 6 cases",
        "  · qa/fresh           Yes, it is.",
        "  ◷ qa/gone",
        "  ◷ qa/broken",
        "  ◷ qa/changed         No.",
        "  ✓ free/one           No.",
        '  ✕ free/empty         ""',
    ]
    titles = [view.line(row, 40).plain.rstrip() for row in view.rows()]
    assert titles == [
        "2 changes",
        "  qa: stale                            1",
        "  qa: input                            1",
        "1 with no recording",
        "  ◷ qa/gone",
    ]
