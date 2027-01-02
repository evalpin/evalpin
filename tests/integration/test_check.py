"""Tests of ``run_check`` with recordings of the fake provider (#13).

The expected lines and exit codes are written by hand. The recordings come from the fake
provider. No test opens a socket.
"""

from __future__ import annotations

import json
import socket
import sys
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from evalpin import scorefile
from evalpin.config import load_project
from evalpin.errors import (
    CliUsageError,
    ConfigError,
    EvalpinError,
    Findings,
    KeyMaterialError,
    exit_code,
)
from evalpin.keys import request_key
from evalpin.messages import ProviderRequest
from evalpin.paths import score_file_path
from evalpin.providers import build_provider
from evalpin.recordings import Fresh, Missing, Stale, make_recording, write_recording
from evalpin.run_check import RECORD_HINT, WRITE_HINT, evaluate, prepare, run_check

if TYPE_CHECKING:
    from pathlib import Path

NO_BASE_REF = "  notice   no base ref; `max_drop` is not checked"
OK_LINE = "result: exit 0 OK"


class NetworkBlockedError(RuntimeError):
    """Raised when a test tries to use the network."""


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in tests"
        raise NetworkBlockedError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def suite_yaml(name: str, gate: str) -> str:
    """Return a suite of the config. ``gate`` is the text after ``gate:``, or empty."""
    gate_line = f"        gate: {gate}\n" if gate else ""
    return (
        f"  - name: {name}\n"
        "    provider: demo\n"
        "    model: fake-1\n"
        f"    prompt: prompts/{name}.yaml\n"
        f"    cases: cases/{name}.jsonl\n"
        "    graders:\n"
        "      - id: exact-answer\n"
        "        type: exact\n" + gate_line
    )


def write_config(root: Path, gates: dict[str, str]) -> Path:
    """Write the config with one suite for each key of ``gates``."""
    config = root / "evalpin.yaml"
    config.write_text(
        "version: 1\n"
        "providers:\n"
        "  demo:\n"
        "    type: fake\n"
        "    rules:\n"
        '      - {match: "2+2", reply: "4"}\n'
        '      - {match: "3+3", reply: "6"}\n'
        '      - {match: "5+5", reply: "10"}\n'
        "    default_reply: unknown\n"
        "suites:\n" + "".join(suite_yaml(name, gate) for name, gate in gates.items()),
        encoding="utf-8",
    )
    return config


def case_line(case_id: str, question: str, expected: str) -> str:
    return json.dumps({"id": case_id, "vars": {"q": question}, "expected": expected}) + "\n"


# The fake provider answers "unknown" for q-004. So 3 of 4 cases are correct: 0.7500.
FOUR_CASES = (
    case_line("q-001", "2+2", "4")
    + case_line("q-002", "3+3", "6")
    + case_line("q-003", "5+5", "10")
    + case_line("q-004", "7+7", "14")
)


def write_suite_files(root: Path, name: str, cases: str = FOUR_CASES) -> None:
    for folder in ("prompts", "cases"):
        (root / folder).mkdir(exist_ok=True)
    (root / "prompts" / f"{name}.yaml").write_text(
        'messages:\n  - role: user\n    content: "Answer briefly. {{ q }}?"\n', encoding="utf-8"
    )
    (root / "cases" / f"{name}.jsonl").write_text(cases, encoding="utf-8")


def record(config: Path) -> None:
    """Write every recording with the fake provider, then the score file."""
    project = load_project(config)
    for prepared in prepare(project):
        provider = build_provider(prepared.provider, environ={})
        response = provider.complete(
            ProviderRequest(
                model=prepared.suite.model,
                messages=prepared.messages,
                params=prepared.suite.params,
                timeout_s=1,
            )
        )
        write_recording(prepared.path, make_recording(prepared.material, response, Decimal(0)))
    path = score_file_path(project.loaded.root)
    new = scorefile.updated(
        scorefile.read_score_file(path),
        scorefile.from_metrics(evaluate(project).metrics),
        config_suites=[suite.name for suite in project.loaded.config.suites],
    )
    scorefile.write_if_changed(path, new)


def make_project(root: Path, gates: dict[str, str] | None = None) -> Path:
    """Write a project with fresh recordings. Every suite scores 0.7500."""
    gates = {"qa": "{min: 0.7}"} if gates is None else gates
    for name in gates:
        write_suite_files(root, name)
    config = write_config(root, gates)
    record(config)
    return config


def check(
    config: Path,
    *suites: str,
    base_ref: str | None = None,
    report_md: Path | None = None,
) -> tuple[Findings, list[str]]:
    lines: list[str] = []
    findings = run_check(
        config=config, suites=suites, base_ref=base_ref, report_md=report_md, emit=lines.append
    )
    return findings, lines


def tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


PASSED = "✓ PASS  Every score is high enough."
ROW = "  ✓ qa/exact-answer  0.7500  ━━━━━━━━━━━━━━┃─────  needs 0.7000"
SIDES = "           The request changed. - is in the recording, + is now."
NEXT = f"  next     {RECORD_HINT}"


# --- exit 0 ---


def test_fresh_project_passes_and_writes_nothing(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    before = tree(tmp_path)
    findings, lines = check(config)
    assert findings == Findings()
    assert exit_code(findings) == 0
    assert lines == [
        PASSED,
        "",
        ROW,
        "",
        NO_BASE_REF,
        "",
        OK_LINE,
    ]
    assert tree(tmp_path) == before


def test_score_equal_to_min_passes(tmp_path: Path) -> None:
    findings, lines = check(make_project(tmp_path, {"qa": "{min: 0.75}"}))
    assert exit_code(findings) == 0
    assert lines[2] == "  ✓ qa/exact-answer  0.7500  ━━━━━━━━━━━━━━━┃────  needs 0.7500"


def test_metric_with_no_gate(tmp_path: Path) -> None:
    findings, lines = check(make_project(tmp_path, {"qa": ""}))
    assert exit_code(findings) == 0
    assert lines[:3] == [
        "✓ PASS  No score has a check.",
        "",
        "  · qa/exact-answer  0.7500  ━━━━━━━━━━━━━━━─────  no limit",
    ]


def test_max_drop_is_shown_as_not_checked(tmp_path: Path) -> None:
    gates = {"both": "{min: 0.7, max_drop: 0.05}", "drop": "{max_drop: 0.05}"}
    _, lines = check(make_project(tmp_path, gates))
    assert lines[:6] == [
        "✓ PASS  No score is too low, but only 1 of 2 have a check. "
        "max_drop is not checked for 2 scores.",
        "",
        "  ✓ both/exact-answer  0.7500  ━━━━━━━━━━━━━━┃─────  needs 0.7000",
        "    min 0.7000, max_drop 0.0500 (not checked), no base branch",
        "  ! drop/exact-answer  0.7500  ━━━━━━━━━━━━━━━─────  not checked",
        "    max_drop 0.0500 (not checked), no base branch",
    ]


# --- exit 1 ---


def test_score_below_min_fails(tmp_path: Path) -> None:
    findings, lines = check(make_project(tmp_path, {"qa": "{min: 0.9}"}))
    assert findings == Findings(gate_failed=True)
    assert exit_code(findings) == 1
    assert lines == [
        "✕ FAIL  qa has the score 0.7500. It needs 0.9000 or more.",
        "",
        "  ✕ qa/exact-answer  0.7500  ━━━━━━━━━━━━━━━───┃─  needs 0.9000",
        "    min 0.9000, no base branch",
        "",
        "  1 wrong reply",
        '    qa/q-004  "Answer briefly. 7+7?"  "14" → "unknown"',
        "",
        NO_BASE_REF,
        "",
        "  next     Correct the prompt, the model settings, or a wrong `expected` text. "
        "Then run `evalpin record`, and commit the files in .evalpin/.",
        "",
        "result: exit 1 GATE_FAILED (1 below min)",
    ]


# --- exit 2 ---


def test_unknown_suite_is_a_usage_error(tmp_path: Path) -> None:
    config = make_project(tmp_path, {"qa": "", "tone": ""})
    with pytest.raises(CliUsageError) as info:
        check(config, "nope")
    assert info.value.exit_code == 2
    assert str(info.value) == 'error: unknown suite "nope". Use one of: qa, tone.'


def test_bad_config_is_a_config_error(tmp_path: Path) -> None:
    config = tmp_path / "evalpin.yaml"
    config.write_text("version: 2\n", encoding="utf-8")
    with pytest.raises(EvalpinError) as info:
        check(config)
    assert isinstance(info.value, ConfigError)
    assert info.value.exit_code == 2


def test_empty_graders_list_cannot_remove_the_gate(tmp_path: Path) -> None:
    """The recordings are fresh, and the score file still has the metric with its gate."""
    config = make_project(tmp_path, {"qa": "{min: 0.9}"})
    text = config.read_text("utf-8")
    start = text.index("    graders:\n")
    config.write_text(text[:start] + "    graders: []\n", encoding="utf-8")
    with pytest.raises(ConfigError) as info:
        check(config)
    assert info.value.exit_code == 2
    assert info.value.lines() == [
        f"error: {config.as_posix()}: suites[0].graders: the list is empty. Add at least one grader."
    ]


@pytest.mark.parametrize("wanted", [[], ["qa"]])
def test_empty_suites_list_is_a_config_error(tmp_path: Path, wanted: list[str]) -> None:
    config = write_config(tmp_path, {})
    config.write_text(config.read_text("utf-8").replace("suites:\n", "suites: []\n"), "utf-8")
    with pytest.raises(ConfigError) as info:
        check(config, *wanted)
    assert info.value.exit_code == 2
    assert info.value.lines() == [
        f"error: {config.as_posix()}: suites: the list is empty. Add at least one suite."
    ]


def test_render_issues_of_all_suites_print_together(tmp_path: Path) -> None:
    config = make_project(tmp_path, {"one": "", "two": ""})
    for name in ("one", "two"):
        (tmp_path / "prompts" / f"{name}.yaml").write_text(
            'messages:\n  - role: user\n    content: "{{ nothing }}"\n', encoding="utf-8"
        )
        (tmp_path / "cases" / f"{name}.jsonl").write_text(case_line("q-001", "2+2", "4"), "utf-8")
    with pytest.raises(ConfigError) as info:
        check(config)
    assert [issue.file for issue in info.value.issues] == ["prompts/one.yaml", "prompts/two.yaml"]


def test_request_with_no_valid_key_names_the_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_project(tmp_path)

    def no_key(_material: object) -> str:
        raise KeyMaterialError("nan is not a finite number")

    monkeypatch.setattr("evalpin.run_check.request_key", no_key)
    with pytest.raises(KeyMaterialError) as info:
        check(config)
    assert str(info.value) == (
        "error: qa/q-001: the request has no valid key. nan is not a finite number."
    )


def test_damaged_score_file_is_a_usage_error(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    path = score_file_path(tmp_path)
    path.write_text("{", encoding="utf-8")
    with pytest.raises(scorefile.ScoreFileError) as info:
        check(config)
    assert info.value.exit_code == 2
    assert str(info.value).startswith(f"error: {path.as_posix()}: the score file cannot be read. ")
    assert str(info.value).endswith("or run `evalpin record` to write it again.")


def test_score_file_of_another_version_is_a_usage_error_and_stays(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    path = score_file_path(tmp_path)
    path.write_text('{"format_version": 2, "scores": [0.75]}', encoding="utf-8")
    before = tree(tmp_path)
    with pytest.raises(scorefile.ScoreFileVersionError) as info:
        check(config)
    assert info.value.exit_code == 2
    assert str(info.value) == (
        f"error: {path.as_posix()}: the score file has format_version 2, and this evalpin reads "
        "format_version 1. Use the evalpin version that wrote the file, or delete the file "
        "and record again."
    )
    assert tree(tmp_path) == before


# --- exit 3 ---


def test_new_case_with_no_recording_is_missing(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    cases = tmp_path / "cases" / "qa.jsonl"
    cases.write_text(FOUR_CASES + case_line("q-005", "1+1", "2"), encoding="utf-8")
    findings, lines = check(config)
    assert findings == Findings(stale=True)
    assert exit_code(findings) == 3
    assert lines == [
        "◷ STALE  1 case has no recording. Record again.",
        "",
        "  new      qa/q-005",
        "           There is no recording.",
        "",
        NO_BASE_REF,
        "",
        NEXT,
        "",
        "result: exit 3 STALE (0 stale, 1 missing)",
    ]


def test_changed_prompt_makes_every_case_stale(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    prompt = tmp_path / "prompts" / "qa.yaml"
    prompt.write_text(prompt.read_text("utf-8").replace("briefly", "now"), encoding="utf-8")
    findings, lines = check(config)
    assert exit_code(findings) == 3
    # The prompt holds the question, so each case has a different diff. It is still one change.
    assert lines[2:9] == [
        "  stale    all 4 cases of qa",
        "           The request changed. The text is different in each case; this is qa/q-001.",
        "",
        "           messages[0].content",
        "           - Answer briefly. 2+2?",
        "           + Answer now. 2+2?",
        "",
    ]
    assert lines[-1] == "result: exit 3 STALE (4 stale, 0 missing)"


def test_changed_model_shows_the_old_and_the_new_value(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    config.write_text(config.read_text("utf-8").replace("fake-1", "fake-2"), encoding="utf-8")
    findings, lines = check(config)
    assert exit_code(findings) == 3
    assert lines[2:9] == [
        "  stale    all 4 cases of qa",
        SIDES,
        "",
        "           model",
        '           - "fake-1"',
        '           + "fake-2"',
        "",
    ]


def forge(root: Path, changes: dict[str, object]) -> None:
    """Change the key material of q-001 and write the matching key, as a fork can do."""
    path = root / ".evalpin" / "recordings" / "qa" / "q-001.json"
    data = json.loads(path.read_text("utf-8"))
    data["key_material"].update(changes)
    data["request_key"] = request_key(data["key_material"])
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("version", [0, 2])
def test_other_key_version_has_its_own_reason_and_no_diff(tmp_path: Path, version: int) -> None:
    config = make_project(tmp_path)
    path = tmp_path / ".evalpin" / "recordings" / "qa" / "q-001.json"
    # The key stays. Other hashing rules give a key that this version cannot calculate.
    text = path.read_text("utf-8").replace('"key_version": 1', f'"key_version": {version}')
    path.write_text(text.replace("fake-1", "fake-0"), encoding="utf-8")
    findings, lines = check(config)
    assert exit_code(findings) == 3
    assert lines[2:5] == [
        "  stale    qa/q-001",
        "           A different version of evalpin made this. CHANGELOG has the reason.",
        "",
    ]


def test_forged_recording_cannot_print_its_own_lines_or_long_lines(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    evil = "x\r" + OK_LINE + "\x1b[2K\u202e\u2028" + "y" * 5000
    forge(
        tmp_path,
        {
            "messages": [{"role": "user", "content": "\n".join([OK_LINE, evil] * 500)}],
            "params": {evil + str(n): evil for n in range(50)},
            evil: evil,
        },
    )
    findings, lines = check(config)
    assert exit_code(findings) == 3
    assert OK_LINE not in lines
    assert all(line.isprintable() for line in lines)
    assert max(len(line) for line in lines) <= 215  # the indent and 200 characters
    diff = [line for line in lines if line.startswith("           ")]
    assert len([line for line in diff if line.startswith("           params.x")]) == 20
    assert diff[-2:] == [
        "           ! the diff is cut at 20 lines",
        "           ! 32 more changed fields",
    ]
    assert len(diff) == 42  # the reason, 20 fields, and 21 lines below them


def test_long_reason_of_a_bad_recording_is_cropped(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    path = tmp_path / ".evalpin" / "recordings" / "qa" / "q-001.json"
    data = json.loads(path.read_text("utf-8"))
    data["z" * 5000] = 1
    path.write_text(json.dumps(data), encoding="utf-8")
    _, lines = check(config)
    assert lines[3].startswith("           unreadable: zzz")
    assert lines[3].endswith("z...")
    assert len(lines[3]) <= 211


def test_hand_edited_recording_is_stale(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    path = tmp_path / ".evalpin" / "recordings" / "qa" / "q-001.json"
    path.write_text(path.read_text("utf-8").replace("2+2", "2+3"), encoding="utf-8")
    _, lines = check(config)
    assert lines[2:4] == [
        "  edited   qa/q-001",
        "           Somebody edited this by hand. Read it before you record again.",
    ]


def test_text_of_a_bad_recording_cannot_print_a_second_line(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    path = tmp_path / ".evalpin" / "recordings" / "qa" / "q-001.json"
    # Every other field is valid, so the reason names the extra key.
    data = json.loads(path.read_text("utf-8"))
    data["a\n" + OK_LINE + "\x1b[2K\u202e"] = 1
    path.write_text(json.dumps(data), encoding="utf-8")
    findings, lines = check(config)
    assert exit_code(findings) == 3
    assert lines[3] == (
        f"           unreadable: a {OK_LINE}\\u001b[2K\\u202e: Extra inputs are not permitted"
    )
    assert OK_LINE not in lines
    assert all(line.isprintable() for line in lines)


def test_suite_with_one_stale_case_has_no_scores_and_no_gate(tmp_path: Path) -> None:
    """The stale recording still has a text. A score from it fails ``min`` and must not count."""
    config = make_project(tmp_path, {"qa": "{min: 0.9}"})
    cases = tmp_path / "cases" / "qa.jsonl"
    cases.write_text(FOUR_CASES.replace("2+2", "1+1"), encoding="utf-8")
    findings, lines = check(config)
    assert findings == Findings(stale=True)
    assert lines == [
        "◷ STALE  1 of 4 recordings is stale. The requests changed. Record again.",
        "",
        "  stale    qa/q-001",
        SIDES,
        "",
        "           messages[0].content",
        "           - Answer briefly. 2+2?",
        "           + Answer briefly. 1+1?",
        "",
        NO_BASE_REF,
        "",
        NEXT,
        "",
        "result: exit 3 STALE (1 stale, 0 missing)",
    ]


def test_score_file_that_does_not_match(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    path = score_file_path(tmp_path)
    path.write_text(path.read_text("utf-8").replace("7500", "9500"), encoding="utf-8")
    findings, lines = check(config)
    assert findings == Findings(score_file_mismatch=True)
    assert exit_code(findings) == 3
    assert lines[2:] == [
        "  stale    score file does not match the recordings",
        "           qa/exact-answer: score is 0.9500 in the file, 0.7500 from the recordings",
        "",
        ROW,
        "",
        NO_BASE_REF,
        "",
        f"  next     {WRITE_HINT}",
        "",
        "result: exit 3 STALE (score file mismatch)",
    ]


def test_missing_score_file_is_a_mismatch(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    score_file_path(tmp_path).unlink()
    findings, lines = check(config)
    assert exit_code(findings) == 3
    assert "           the score file does not exist" in lines


def test_changed_gate_is_a_mismatch(tmp_path: Path) -> None:
    make_project(tmp_path)
    findings, _ = check(write_config(tmp_path, {"qa": "{min: 0.1}"}))
    assert findings == Findings(score_file_mismatch=True)


def test_suite_that_left_the_config_is_a_mismatch(tmp_path: Path) -> None:
    make_project(tmp_path, {"qa": "", "old": ""})
    config = write_config(tmp_path, {"qa": ""})
    findings, lines = check(config)
    assert findings == Findings(score_file_mismatch=True)
    assert "           old: in the file, not in the config" in lines
    assert check(config, "qa")[0] == Findings()


# --- precedence and more than one suite ---


def test_stale_suite_and_failed_gate_give_exit_3_and_both_print(tmp_path: Path) -> None:
    config = make_project(tmp_path, {"bad": "{min: 0.9}", "qa": ""})
    (tmp_path / ".evalpin" / "recordings" / "qa" / "q-002.json").unlink()
    findings, lines = check(config)
    assert findings == Findings(stale=True, gate_failed=True)
    assert exit_code(findings) == 3
    assert lines[2] == "  ✕ bad/exact-answer  0.7500  ━━━━━━━━━━━━━━━───┃─  needs 0.9000"
    assert lines[5:7] == ["  new      qa/q-002", "           There is no recording."]
    assert lines[-1] == "result: exit 3 STALE (0 stale, 1 missing, 1 below min)"


def test_suite_reads_only_that_suite(tmp_path: Path) -> None:
    config = make_project(tmp_path, {"qa": "{min: 0.7}", "tone": "{min: 0.9}"})
    (tmp_path / "cases" / "tone.jsonl").write_text("not json\n", encoding="utf-8")
    (tmp_path / "prompts" / "tone.yaml").write_text("not: a prompt\n", encoding="utf-8")
    findings, lines = check(config, "qa")
    assert findings == Findings()
    assert [line for line in lines if "tone" in line] == [
        "  notice   1 of 2 suites checked; not checked (1): tone"
    ]
    with pytest.raises(ConfigError):
        check(config)


def test_suites_print_in_config_order(tmp_path: Path) -> None:
    config = make_project(tmp_path, {"b": "", "a": "", "c": ""})
    _, lines = check(config, "a", "b", "a")
    assert [line.split()[1] for line in lines if line.startswith("  · ")] == [
        "b/exact-answer",
        "a/exact-answer",
    ]


def test_a_failed_metric_is_the_first_row(tmp_path: Path) -> None:
    config = make_project(tmp_path, {"b": "", "a": "{min: 0.7}", "c": "{min: 0.9}"})
    _, lines = check(config)
    assert [line.split("  ")[1] for line in lines if "/exact-answer" in line] == [
        "✕ c/exact-answer",
        "· b/exact-answer",
        "✓ a/exact-answer",
    ]


# --- orphan recordings ---


def recordings_dir(root: Path) -> Path:
    return root / ".evalpin" / "recordings"


def test_orphan_recordings_are_a_notice_with_no_effect_on_the_exit_code(tmp_path: Path) -> None:
    config = make_project(tmp_path, {"qa": "{min: 0.7}", "old": ""})
    write_config(tmp_path, {"qa": "{min: 0.7}"})
    record(config)
    folder = recordings_dir(tmp_path) / "qa"
    for name in ("z-9", "a-1"):
        (folder / f"{name}.json").write_text("not read", encoding="utf-8")
    (folder / "notes.txt").write_text("x", encoding="utf-8")
    before = tree(tmp_path)
    findings, lines = check(config)
    assert findings == Findings()
    assert lines == [
        PASSED,
        "",
        ROW,
        "",
        NO_BASE_REF,
        "  notice   orphan recordings (6): .evalpin/recordings/qa/a-1.json, "
        ".evalpin/recordings/qa/z-9.json, .evalpin/recordings/old/q-001.json, "
        ".evalpin/recordings/old/q-002.json, .evalpin/recordings/old/q-003.json, "
        ".evalpin/recordings/old/q-004.json",
        "",
        OK_LINE,
    ]
    assert tree(tmp_path) == before


def test_renamed_case_gives_one_missing_and_one_orphan(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    (tmp_path / "cases" / "qa.jsonl").write_text(
        FOUR_CASES.replace("q-004", "q-005"), encoding="utf-8"
    )
    findings, lines = check(config)
    assert exit_code(findings) == 3
    assert lines[2:4] == ["  new      qa/q-005", "           There is no recording."]
    assert "  notice   orphan recordings (1): .evalpin/recordings/qa/q-004.json" in lines


def test_folders_of_removed_suites_are_listed_in_name_order(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    for name in ("c", "a", "d", "b"):
        (recordings_dir(tmp_path) / name).mkdir()
        (recordings_dir(tmp_path) / name / "x.json").write_text("{}", encoding="utf-8")
    _, lines = check(config)
    assert lines[-3] == "  notice   orphan recordings (4): " + ", ".join(
        f".evalpin/recordings/{name}/x.json" for name in "abcd"
    )


def test_orphan_line_has_at_most_20_paths(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    for n in range(25):
        (recordings_dir(tmp_path) / "qa" / f"x-{n:02d}.json").write_text("{}", encoding="utf-8")
    _, lines = check(config)
    names = ", ".join(f".evalpin/recordings/qa/x-{n:02d}.json" for n in range(20))
    assert lines[-3] == f"  notice   orphan recordings (25): {names} and 5 more"


@pytest.mark.parametrize("part", [".evalpin", ".evalpin/recordings"])
def test_linked_data_folder_is_exit_2(tmp_path: Path, part: str) -> None:
    project = tmp_path / "project"
    project.mkdir()
    config = make_project(project)
    (project / part).rename(tmp_path / "outside")
    (project / part).symlink_to(tmp_path / "outside", target_is_directory=True)
    with pytest.raises(ConfigError, match="symbolic link"):
        check(config)


def test_suite_flag_lists_only_the_orphans_of_the_selected_suite(tmp_path: Path) -> None:
    config = make_project(tmp_path, {"qa": "", "tone": "", "old": ""})
    write_config(tmp_path, {"qa": "", "tone": ""})
    for name in ("qa", "tone"):
        (recordings_dir(tmp_path) / name / "x.json").write_text("{}", encoding="utf-8")
    _, lines = check(config, "tone")
    assert [line for line in lines if "orphan" in line] == [
        "  notice   orphan recordings (1): .evalpin/recordings/tone/x.json"
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not permit this file name")
def test_orphan_name_cannot_print_a_second_line(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    (recordings_dir(tmp_path) / "qa" / f"x\n{OK_LINE}\x1b[2K.json").write_text("", encoding="utf-8")
    _, lines = check(config)
    assert lines.count(OK_LINE) == 1
    assert (
        f"  notice   orphan recordings (1): .evalpin/recordings/qa/x\\n{OK_LINE}\\u001b[2K.json"
        in (lines)
    )


@pytest.mark.parametrize("part", [".evalpin", ".evalpin/recordings", ".evalpin/recordings/qa"])
def test_file_in_place_of_a_folder_is_not_a_crash(tmp_path: Path, part: str) -> None:
    write_suite_files(tmp_path, "qa")
    config = write_config(tmp_path, {"qa": ""})
    (tmp_path / part).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / part).write_text("x", encoding="utf-8")
    # The score file cannot be read either. For Windows it does not exist, so exit 3 stays.
    if part == ".evalpin" and sys.platform != "win32":
        with pytest.raises(EvalpinError) as info:
            check(config)
        assert info.value.exit_code == 2
        return
    findings, lines = check(config)
    assert exit_code(findings) == 3
    assert not any("orphan" in line for line in lines)


def test_folder_that_cannot_be_listed_is_a_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_project(tmp_path)

    def denied(*_args: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("evalpin.run_check.find_orphans", denied)
    findings, lines = check(config)
    assert exit_code(findings) == 0
    assert (
        "  notice   the orphan recordings are not known; a folder cannot be read: Permission denied"
        in lines
    )


def test_linked_folder_of_a_removed_suite_is_not_followed(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    config = make_project(project)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.json").write_text("{}", encoding="utf-8")
    (recordings_dir(project) / "gone").symlink_to(outside, target_is_directory=True)
    _, lines = check(config)
    assert not any("private" in line for line in lines)


def test_unexpected_error_is_not_hidden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = make_project(tmp_path)

    def broken(*_args: object) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr("evalpin.run_check.classify", broken)
    with pytest.raises(RuntimeError, match="broken"):  # the CLI maps it to exit 70
        check(config)


# --- evaluate ---


def test_evaluate_gives_the_status_of_each_case(tmp_path: Path) -> None:
    config = make_project(tmp_path, {"qa": "", "tone": ""})
    folder = tmp_path / ".evalpin" / "recordings" / "tone"
    (folder / "q-001.json").unlink()
    (folder / "q-002.json").replace(folder / "q-003.json")
    evaluation = evaluate(load_project(config))
    assert len(evaluation.cases) == 8
    status = {item.prepared.label: item.status for item in evaluation.cases[4:]}
    assert status["tone/q-001"] == status["tone/q-002"] == Missing()
    stale = status["tone/q-003"]
    assert isinstance(stale, Stale)
    assert stale.reason == "request changed"
    assert isinstance(status["tone/q-004"], Fresh)
    assert evaluation.scored_suites == ("qa",)
    assert [(m.suite, m.grader_id, m.score_e4) for m in evaluation.metrics] == [
        ("qa", "exact-answer", 7500)
    ]
