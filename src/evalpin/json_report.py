"""The JSON report of ``check``: ``--report-json`` (#61).

Other programs read this file, so its format is a public contract. ``docs/reference.md`` has each
field. A text can come from a file of a pull request. It stays data here: each text is redacted, and
the file has only ASCII characters, so no text can end a line or send a command to a terminal.
"""

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

import evalpin
from evalpin import errors, report
from evalpin.check_result import CheckResult, GradeChange, NoteKind, StaleRecording, WeakerGate
from evalpin.recordings import (
    EDITED_BY_HAND,
    KEY_VERSION_CHANGED,
    NO_VALID_GRADE,
    REQUEST_CHANGED,
)
from evalpin.scoring import GatedMetric, UnscoredMetric

REPORT_VERSION: Final = 1
RESULTS: Final = {
    "PASS": "pass",
    "FAIL": "fail",
    "NOT CHECKED": "not_checked",
    "no gate": "no_gate",
}
# Each other reason is the text of an error of the read.
REASONS: Final = {
    REQUEST_CHANGED: "request_changed",
    KEY_VERSION_CHANGED: "key_version_changed",
    EDITED_BY_HAND: "edited_by_hand",
    NO_VALID_GRADE: "no_valid_grade",
}
UNREADABLE: Final = "unreadable"
MAX_REASON: Final = 200

type _Json = int | str | Sequence[_Json] | Mapping[str, _Json] | None


def _redacted(value: _Json) -> _Json:
    """Redact each text before it is JSON. A redaction of the JSON text could damage it.

    A lone surrogate becomes a visible escape, as in the Markdown report. Some JSON readers refuse it.
    """
    if isinstance(value, str):
        return errors.redact(value).encode("utf-8", "backslashreplace").decode("utf-8")
    if isinstance(value, Mapping):
        return {key: _redacted(item) for key, item in value.items()}
    if isinstance(value, Sequence):
        return [_redacted(item) for item in value]
    return value


def _to_bytes(code: errors.ExitCode, fields: Mapping[str, _Json]) -> bytes:
    document: dict[str, _Json] = {
        "report_version": REPORT_VERSION,
        "evalpin_version": evalpin.__version__,
        "exit_code": int(code),
        "status": code.name,
        **fields,
    }
    text = json.dumps(_redacted(document), indent=2, sort_keys=True)
    # GitHub Actions reads "##[" as a command, for example with --report-json /dev/stdout. It is
    # only in a text, never between two texts, and "\u005b" is the same character in JSON.
    return (text.replace("##[", "##\\u005b") + "\n").encode("ascii")


def _metric(item: GatedMetric | UnscoredMetric) -> _Json:
    if isinstance(item, UnscoredMetric):
        grader_id, gate = item.grader_id, item.gate
        score = base = delta = None
        word, notes = "skipped", []
    else:
        grader_id, gate = item.metric.grader_id, item.metric.gate
        score, base, delta = item.metric.score_e4, item.base_e4, item.delta_e4
        word, notes = RESULTS[item.result], report.result_reasons(item)
    return {
        "id": grader_id,
        "score_e4": score,
        "base_score_e4": base,
        "delta_e4": delta,
        "gate": None
        if gate is None
        else {"min_e4": gate.min_e4, "max_drop_e4": gate.max_drop_e4, "max_e4": gate.max_e4},
        "result": word,
        "notes": notes,
    }


def _case(label: str) -> dict[str, _Json]:
    suite, _, name = label.partition("/")
    case_id, _, grader_id = name.partition(".")
    kind = "grading" if grader_id else "completion"
    return {"suite": suite, "case_id": case_id, "kind": kind, "grader_id": grader_id or None}


def _stale(item: StaleRecording) -> _Json:
    return {
        **_case(item.label),
        "reason": REASONS.get(item.reason.partition(": ")[0], UNREADABLE),
        "message": item.reason,
        "stored_key": item.stored_key,
        "current_key": item.current_key,
        "changes": [{"path": c.path, "old": c.old, "new": c.new} for c in item.changes],
    }


def _grade_change(item: GradeChange) -> _Json:
    reason = item.after.reason
    return {
        **_case(item.label),
        "compared_with": item.cause.replace(" ", "_"),
        "base_points": item.before,
        "points": item.after.points,
        "scale": item.after.scale,
        "pass_at": item.after.pass_at,
        # Redact before the cut: a half of a key is still a secret.
        "reason": None if reason is None else errors.redact(reason)[:MAX_REASON],
    }


def _weaker(item: WeakerGate) -> _Json:
    return {
        "kind": item.kind,
        "suite": item.suite,
        "grader_id": item.grader_id,
        "base": item.before,
        "now": item.now,
        "cases": item.cases,
    }


def render(result: CheckResult) -> bytes:
    """Return the report of a run that has a result."""
    return _to_bytes(
        errors.exit_code(result.findings),
        {
            "base_ref": result.base_ref,
            "suites": [
                {
                    "name": s.name,
                    "case_count": s.case_count,
                    "metrics": [_metric(item) for item in s.metrics],
                }
                for s in result.suites
            ],
            "gate_weakened": None
            if result.weaker is None
            else [_weaker(item) for item in result.weaker],
            "suites_not_checked": result.not_checked,
            "stale": [_stale(item) for item in result.stale],
            "missing": [_case(label) for label in result.missing],
            "differences": result.differences,
            "changed_recordings": None
            if result.changed is None
            else [
                {"path": c.project_path, "change": report.status_word(c.status)}
                for c in result.changed
            ],
            "changed_grades": None
            if result.changed is None
            else {
                "count": result.grades.files,
                "not_compared": result.grades.not_compared,
                "changes": [_grade_change(item) for item in result.grades.changes],
            },
            "orphans": result.orphans,
            "warnings": [n.text for n in result.notes if n.kind is NoteKind.WARNING],
            "notices": [n.text for n in result.notes if n.kind is NoteKind.NOTICE],
        },
    )


def render_error(exc: Exception) -> bytes:
    """Return the report of a run that stopped. It has no lists: an empty list is not a result."""
    code, lines = report.error_facts(exc)
    return _to_bytes(code, {"errors": lines})


def deliver_error(
    exc: Exception, path: Path, project: Path, output: int | None = None
) -> list[str]:
    """Write the report of a failed run. Return the warnings. A second error never gets out."""
    try:
        report.write_file(render_error(exc), path, project, output=output)
    except errors.UsageError as error:
        # The first error can be this one. Then the command prints it.
        return [] if str(error) == str(exc) else [f"warning: {error.what}: {error.why}"]
    except Exception as bug:
        return [report.bug_warning(bug)]
    return []
