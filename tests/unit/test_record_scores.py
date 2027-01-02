"""Tests for the score file that ``record`` writes at the end of a run (#14)."""

import json
from pathlib import Path
from typing import Any

import pytest

import evalpin.providers
import evalpin.run_record as run_record_module
from evalpin.config import Project
from evalpin.errors import BudgetExceeded, EvalpinError, ProviderFailure, UsageError
from evalpin.messages import ProviderRequest, ProviderResponse
from evalpin.paths import recording_path, score_file_path
from evalpin.record_events import CallsEnded, RecordEvent
from evalpin.record_styled import RecordOutput
from evalpin.run_check import Evaluation, evaluate
from evalpin.run_record import run_record

_RULES = {"q-1": "one", "q-2": "two", "q-3": "three"}
_NO_CALLS = "result: exit 0 OK (4 recordings are fresh, 0 calls, $0.00)"


def make_project(root: Path, *suites: str, gate: str = "{min: 0.7}") -> Path:
    """Write suites of 4 cases. The fake provider answers 3 of the 4 cases correctly."""
    rules = "".join(f"      - {{match: {m}, reply: {r}}}\n" for m, r in _RULES.items())
    text = f"version: 1\nproviders:\n  demo:\n    type: fake\n    rules:\n{rules}suites:\n"
    cases = [*_RULES.items(), ("q-4", "four")]
    for name in suites:
        text += (
            f"  - name: {name}\n    provider: demo\n    model: m-1\n"
            f"    prompt: {name}.yaml\n    cases: {name}.jsonl\n"
            f"    graders:\n      - {{id: exact-answer, type: exact, gate: {gate}}}\n"
        )
        (root / f"{name}.yaml").write_text("messages:\n  - {role: user, content: '{{ q }}'}\n")
        lines = [json.dumps({"id": q, "vars": {"q": q}, "expected": a}) + "\n" for q, a in cases]
        (root / f"{name}.jsonl").write_text("".join(lines))
    (root / "evalpin.yaml").write_text(text)
    return root / "evalpin.yaml"


def go(config: Path, lines: list[str], *suites: str, max_calls: int | None = None) -> str:
    """Run it as the command does. Return the last line: the result."""
    output = RecordOutput(lines.append)
    code = 70
    try:
        run_record(
            config=config,
            suites=suites,
            max_cost=None,
            max_calls=max_calls,
            environ={},
            emit=output.show,
        )
    except EvalpinError as exc:
        code = exc.exit_code
        raise
    except KeyboardInterrupt:
        code = 130
        raise
    else:
        code = 0
    finally:  # as in the command
        if output.started:
            output.finish(code)
            output.result(code)
    return lines[-1]


def scores(root: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(score_file_path(root).read_bytes())
    return data


def test_a_run_writes_the_score_file_and_the_score_lines(tmp_path: Path) -> None:
    config = make_project(tmp_path, "qa")
    lines: list[str] = []
    go(config, lines)
    assert lines[-7:] == [
        "  ✓ qa  4 of 4 recordings  4 in, 5 out  $0.00",
        "",
        "  score    qa/exact-answer  0.7500",
        "",
        "  next     Run `evalpin check`, then commit the files in .evalpin/.",
        "",
        "result: exit 0 OK (4 of 4 recordings written, 4 calls, $0.00)",
    ]
    metric = scores(tmp_path)["suites"]["qa"]["metrics"]["exact-answer"]
    assert metric.pop("grader_fingerprint").startswith("sha256:")
    assert metric == {"case_count": 4, "gate": {"min_e4": 7000}, "score_e4": 7500}


def test_no_call_and_no_change_keeps_the_bytes(tmp_path: Path) -> None:
    config = make_project(tmp_path, "qa")
    go(config, [])
    path = score_file_path(tmp_path)
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    lines: list[str] = []
    go(config, lines)
    assert lines == [
        "✓ DONE  Each recording is fresh. No call was necessary.",
        "",
        "  score    qa/exact-answer  0.7500",
        "",
        _NO_CALLS,
    ]
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_a_gate_change_is_written_with_no_call(tmp_path: Path) -> None:
    go(make_project(tmp_path, "qa"), [])
    config = make_project(tmp_path, "qa", gate="{min: 0.9}")
    assert ", 0 calls, " in go(config, [])
    assert scores(tmp_path)["suites"]["qa"]["metrics"]["exact-answer"]["gate"] == {"min_e4": 9000}


def test_a_score_edited_by_hand_is_written_again_with_no_call(tmp_path: Path) -> None:
    config = make_project(tmp_path, "qa")
    go(config, [])
    path = score_file_path(tmp_path)
    before = path.read_bytes()
    path.write_bytes(before.replace(b"7500", b"9900"))
    assert ", 0 calls, " in go(config, [])
    assert path.read_bytes() == before


def test_a_deleted_score_file_is_written_again_with_no_call(tmp_path: Path) -> None:
    config = make_project(tmp_path, "qa")
    go(config, [])
    path = score_file_path(tmp_path)
    before = path.read_bytes()
    path.unlink()
    lines: list[str] = []
    assert ", 0 calls, " in go(config, lines)
    assert lines == [
        "✓ DONE  Each recording is fresh. No call was necessary.",
        "",
        "  score    qa/exact-answer  0.7500",
        "",
        "  next     Run `evalpin check`, then commit the files in .evalpin/.",
        "",
        _NO_CALLS,
    ]
    assert path.read_bytes() == before


def test_suite_keeps_the_other_entries_and_a_removed_suite_goes(tmp_path: Path) -> None:
    config = make_project(tmp_path, "a", "b")
    go(config, [])
    (tmp_path / "a.jsonl").write_text('{"id": "q-1", "vars": {"q": "q-1"}, "expected": "one"}\n')
    old_b = scores(tmp_path)["suites"]["b"]
    lines: list[str] = []
    go(config, lines, "a")
    assert lines == [
        "✓ DONE  Each recording is fresh. No call was necessary.",
        "",
        "  score    a/exact-answer  1.0000",
        "",
        "  next     Run `evalpin check`, then commit the files in .evalpin/.",
        "",
        "result: exit 0 OK (1 recording is fresh, 0 calls, $0.00)",
    ]
    suites = scores(tmp_path)["suites"]
    assert suites["a"]["metrics"]["exact-answer"]["case_count"] == 1
    assert suites["b"] == old_b
    go(make_project(tmp_path, "b"), [])
    assert list(scores(tmp_path)["suites"]) == ["b"]


def test_record_and_check_score_with_the_same_function(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_project(tmp_path, "a", "b")
    evaluated: list[list[str]] = []

    def spy(project: Project) -> Evaluation:
        evaluated.append([files.suite.name for files in project.suites])
        return evaluate(project)

    monkeypatch.setattr(run_record_module, "evaluate", spy)
    go(config, [], "a")
    assert evaluated == [["a"]]


def test_exit_4_keeps_the_old_score_file(tmp_path: Path) -> None:
    config = make_project(tmp_path, "qa")
    go(config, [])
    before = score_file_path(tmp_path).read_bytes()
    (tmp_path / "qa.yaml").write_text("messages:\n  - {role: user, content: 'New {{ q }}'}\n")
    with pytest.raises(BudgetExceeded):
        go(config, [], max_calls=2)
    assert score_file_path(tmp_path).read_bytes() == before


def test_exit_5_writes_no_score_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Bad:
        def complete(self, _request: ProviderRequest) -> ProviderResponse:
            # A JSON reply can hold a lone surrogate. UTF-8 cannot store it.
            return ProviderResponse(
                text="\ud800", usage=None, finish_reason=None, model=None, raw={}
            )

        def close(self) -> None:
            pass

    monkeypatch.setattr(evalpin.providers, "build_provider", lambda _c, **_kw: Bad())
    lines: list[str] = []
    with pytest.raises(ProviderFailure) as info:
        go(make_project(tmp_path, "qa"), lines)
    assert info.value.exit_code == 5
    assert info.value.what == "qa/q-1: the provider response cannot be stored"
    assert info.value.why == (
        "the provider response has a lone surrogate in text; it cannot be stored as UTF-8"
    )
    # The same request can give the same reply, and the user pays for each one.
    assert info.value.fix == (
        "Remove the case, change the prompt, or raise the output limit (max_tokens or "
        "max_completion_tokens) of the suite. Run record again to continue. "
        "You can pay for this call again, and a changed prompt or param makes a new call necessary "
        "for each case of the suite."
    )
    assert lines[2:] == [
        "  ✕ qa/q-1  no recording  $0.00",
        "",
        "✕ STOP  0 of 4 recordings are written. An error in evalpin stopped the run.",
        "",
        "  ✕ qa  0 of 4 recordings  no usage  $0.00",
        "    qa/q-1 has no recording. The provider bills nothing for this case.",
        "",
        "result: exit 5 PROVIDER_ERROR (0 of 4 recordings written, 1 call, $0.00)",
    ]
    assert [p for p in (tmp_path / ".evalpin").rglob("*") if p.is_file()] == []


def test_a_bad_score_file_is_written_again_by_a_full_run(tmp_path: Path) -> None:
    config = make_project(tmp_path, "a", "b")
    go(config, [])
    path = score_file_path(tmp_path)
    good = path.read_bytes()
    path.write_bytes(b"<<<<<<< HEAD\n" + good)
    go(config, [])
    assert path.read_bytes() == good


def test_a_bad_score_file_stops_a_suite_run_before_any_call(tmp_path: Path) -> None:
    config = make_project(tmp_path, "a", "b")
    path = score_file_path(tmp_path)
    path.parent.mkdir()
    path.write_bytes(b"<<<<<<< HEAD\n")
    lines: list[str] = []
    with pytest.raises(UsageError) as info:
        go(config, lines, "a")
    assert info.value.exit_code == 2
    assert str(info.value).count("error: ") == 1
    assert lines == []
    assert path.read_bytes() == b"<<<<<<< HEAD\n"
    assert not recording_path(tmp_path, "a", "q-1").exists()


@pytest.mark.parametrize("suites", [(), ("a",)])
def test_another_format_version_stops_the_run_before_any_call(
    tmp_path: Path, suites: tuple[str, ...]
) -> None:
    config = make_project(tmp_path, "a", "b")
    path = score_file_path(tmp_path)
    path.parent.mkdir()
    path.write_bytes(b'{"format_version": 2, "new": 0.5}\n')
    lines: list[str] = []
    with pytest.raises(UsageError) as info:
        go(config, lines, *suites)
    assert info.value.exit_code == 2
    assert "the score file has format_version 2" in info.value.what
    assert lines == []
    assert path.read_bytes() == b'{"format_version": 2, "new": 0.5}\n'
    assert not recording_path(tmp_path, "a", "q-1").exists()


def test_another_format_version_during_the_run_is_not_replaced(tmp_path: Path) -> None:
    config = make_project(tmp_path, "qa")
    path = score_file_path(tmp_path)

    def emit(event: RecordEvent) -> None:
        if isinstance(event, CallsEnded):
            path.write_bytes(b'{"format_version": 2}\n')

    with pytest.raises(UsageError) as info:
        run_record(config=config, suites=(), max_cost=None, max_calls=None, environ={}, emit=emit)
    assert "the score file has format_version 2" in info.value.what
    assert path.read_bytes() == b'{"format_version": 2}\n'


def test_a_recording_that_changes_during_the_run_gives_no_score(tmp_path: Path) -> None:
    config = make_project(tmp_path, "qa")

    def emit(event: RecordEvent) -> None:
        if isinstance(event, CallsEnded):
            recording_path(tmp_path, "qa", "q-2").unlink()

    with pytest.raises(UsageError) as info:
        run_record(config=config, suites=(), max_cost=None, max_calls=None, environ={}, emit=emit)
    assert info.value.exit_code == 2
    assert info.value.what == (
        "the recording .evalpin/recordings/qa/q-2.json changed during the run"
    )
    assert not score_file_path(tmp_path).exists()


def test_a_score_file_that_cannot_be_written_is_a_usage_error(tmp_path: Path) -> None:
    config = make_project(tmp_path, "qa")
    score_file_path(tmp_path).mkdir(parents=True)
    lines: list[str] = []
    with pytest.raises(UsageError) as info:
        go(config, lines)
    assert info.value.exit_code == 2
    assert info.value.what == "cannot write the score file .evalpin/scores.json"
    assert lines == []  # found before the first call


def test_a_score_file_that_turns_into_a_folder_keeps_the_recordings(tmp_path: Path) -> None:
    config = make_project(tmp_path, "qa")

    def emit(event: RecordEvent) -> None:
        if isinstance(event, CallsEnded):
            score_file_path(tmp_path).mkdir()

    with pytest.raises(UsageError) as info:
        run_record(config=config, suites=(), max_cost=None, max_calls=None, environ={}, emit=emit)
    assert info.value.what == "cannot write the score file .evalpin/scores.json"
    assert recording_path(tmp_path, "qa", "q-4").exists()
