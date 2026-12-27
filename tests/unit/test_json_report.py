"""The JSON report of ``check`` as data: each field, and text that a pull request controls (#61)."""

from __future__ import annotations

import json
from dataclasses import replace
from fractions import Fraction
from typing import Final

import pytest

import evalpin
from evalpin import errors, json_report
from evalpin.baseref import ChangedRecording
from evalpin.check_result import CheckResult, Note, NoteKind, StaleRecording, SuiteResult
from evalpin.errors import ConfigError, ConfigIssue
from evalpin.recordings import REQUEST_CHANGED
from evalpin.scoring import GatedMetric, GateUnits, MetricScore, NotCompared, UnscoredMetric
from evalpin.stale import Change

OLD_KEY: Final = "sha256:" + "a" * 64
NEW_KEY: Final = "sha256:" + "b" * 64


def metric(
    score: int, base: int | None, gate: GateUnits | None, why: NotCompared | None = None
) -> GatedMetric:
    scores = (("c-1", Fraction(1)),)
    return GatedMetric(MetricScore("qa", "exact", score, 1, "f", gate, scores), base, why)


def result(*metrics: GatedMetric | UnscoredMetric) -> CheckResult:
    return CheckResult(
        suites=(SuiteResult("qa", 1, metrics, {}),),
        base_ref="origin/main",
        stale=(),
        missing=(),
        differences=(),
        changed=(),
        notes=(),
        fix=None,
    )


# The numbers are from the example of the format: 0.8500 is 0.0500 below the base 0.9000.
PASSED: Final = result(metric(8500, 9000, GateUnits(7000, 500)))

GOLDEN: Final = f"""\
{{
  "base_ref": "origin/main",
  "changed_grades": {{
    "changes": [],
    "count": 0,
    "not_compared": 0
  }},
  "changed_recordings": [
    {{
      "change": "modified",
      "path": ".evalpin/recordings/qa/c-1.json"
    }}
  ],
  "differences": [],
  "evalpin_version": "{evalpin.__version__}",
  "exit_code": 3,
  "gate_weakened": null,
  "missing": [
    {{
      "case_id": "c-2",
      "grader_id": null,
      "kind": "completion",
      "suite": "qa"
    }}
  ],
  "notices": [
    "removed: old"
  ],
  "orphans": [
    ".evalpin/recordings/qa/x.json"
  ],
  "report_version": 1,
  "stale": [
    {{
      "case_id": "c-1",
      "changes": [
        {{
          "new": "Hi",
          "old": "Hello",
          "path": "messages[0].content"
        }}
      ],
      "current_key": "{NEW_KEY}",
      "grader_id": null,
      "kind": "completion",
      "message": "request changed",
      "reason": "request_changed",
      "stored_key": "{OLD_KEY}",
      "suite": "qa"
    }}
  ],
  "status": "STALE",
  "suites": [
    {{
      "case_count": 2,
      "metrics": [
        {{
          "base_score_e4": null,
          "delta_e4": null,
          "gate": {{
            "max_drop_e4": null,
            "max_e4": null,
            "min_e4": 7000
          }},
          "id": "exact",
          "notes": [],
          "result": "skipped",
          "score_e4": null
        }}
      ],
      "name": "qa"
    }}
  ],
  "suites_not_checked": [
    "other"
  ],
  "warnings": []
}}
"""


def test_golden_file_of_a_stale_run() -> None:
    changes = (Change("messages[0].content", "Hello", "Hi", is_text=True),)
    stale = replace(
        result(UnscoredMetric("qa", "exact", GateUnits(7000, None))),
        suites=(SuiteResult("qa", 2, (UnscoredMetric("qa", "exact", GateUnits(7000, None)),), {}),),
        stale=(StaleRecording("qa/c-1", REQUEST_CHANGED, changes, OLD_KEY, NEW_KEY),),
        missing=("qa/c-2",),
        changed=(ChangedRecording("M", "a/.evalpin/recordings/qa/c-1.json", "a/"),),
        notes=(Note(NoteKind.NOTICE, "removed: old"),),
        orphans=(".evalpin/recordings/qa/x.json",),
        not_checked=("other",),
    )
    assert json_report.render(stale).decode() == GOLDEN


def test_scores_and_gate_are_integers() -> None:
    document = json.loads(json_report.render(PASSED))
    assert (document["exit_code"], document["status"]) == (0, "OK")
    assert document["suites"][0]["metrics"] == [
        {
            "id": "exact",
            "score_e4": 8500,
            "base_score_e4": 9000,
            "delta_e4": -500,
            "gate": {"min_e4": 7000, "max_drop_e4": 500, "max_e4": None},
            "result": "pass",
            "notes": [],
        }
    ]


@pytest.mark.parametrize(
    ("item", "word", "notes", "code"),
    [
        (metric(6000, 6000, GateUnits(7000, 500)), "fail", ["below min"], 1),
        (metric(8000, 9000, GateUnits(7000, 500)), "fail", ["over max_drop"], 1),
        (metric(8000, 9000, None), "no_gate", [], 0),
        (
            metric(8000, None, GateUnits(None, 500), NotCompared.NO_BASE_SCORE),
            "not_checked",
            ["no base score"],
            0,
        ),
    ],
)
def test_result_words(item: GatedMetric, word: str, notes: list[str], code: int) -> None:
    document = json.loads(json_report.render(result(item)))
    assert document["exit_code"] == code
    found = document["suites"][0]["metrics"][0]
    assert (found["result"], found["notes"]) == (word, notes)


def test_a_wrong_score_file_says_why_the_exit_code_is_3() -> None:
    document = json.loads(json_report.render(replace(PASSED, differences=("qa/exact: x",))))
    assert (document["exit_code"], document["differences"]) == (3, ["qa/exact: x"])


def test_no_base_ref_does_not_say_that_nothing_changed() -> None:
    document = json.loads(json_report.render(replace(PASSED, base_ref=None, changed=None)))
    assert document["base_ref"] is None
    assert document["changed_recordings"] is None


def test_a_folder_that_cannot_be_read_does_not_say_that_there_are_no_orphans() -> None:
    assert json.loads(json_report.render(replace(PASSED, orphans=None)))["orphans"] is None
    assert json.loads(json_report.render(PASSED))["orphans"] == []


HOSTILE: Final = '"}],\n##[error]x\u202e\x1b[2K\x7f\ud800\u2028'


def test_hostile_text_stays_data() -> None:
    data = json_report.render(replace(PASSED, orphans=(HOSTILE,), base_ref=HOSTILE))
    text = data.decode("ascii")
    assert "##[" not in text
    assert all(char == "\n" or " " <= char <= "~" for char in text)
    document = json.loads(text)
    shown = HOSTILE.replace("\ud800", "\\ud800")  # a lone surrogate is a visible escape
    assert document["orphans"] == [shown]
    assert document["base_ref"] == shown


@pytest.mark.parametrize("secret", ["made-up-value", "9000", '"', "suites"])
def test_a_secret_is_removed_and_the_json_stays_valid(secret: str) -> None:
    errors.register_secret(secret)
    try:
        data = json_report.render(replace(PASSED, orphans=(f"a{secret}b",)))
    finally:
        errors.clear_secrets()
    assert json.loads(data)["orphans"] == ["a***b"]


def test_an_error_has_the_error_lines_and_no_empty_lists() -> None:
    exc = ConfigError([ConfigIssue("a.yaml", "x", "one"), ConfigIssue("a.yaml", "y", "two")])
    assert json.loads(json_report.render_error(exc)) == {
        "report_version": 1,
        "evalpin_version": evalpin.__version__,
        "exit_code": 2,
        "status": "USAGE_ERROR",
        "errors": ["error: a.yaml: x: one", "error: a.yaml: y: two"],
    }


def test_a_bug_is_an_internal_error() -> None:
    document = json.loads(json_report.render_error(TypeError("boom")))
    assert (document["exit_code"], document["status"]) == (70, "INTERNAL_ERROR")
    assert document["errors"][0].startswith("internal error: TypeError: boom.")
