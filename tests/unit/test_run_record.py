"""Tests for the calls of the record pipeline with the fake provider (#14)."""

from __future__ import annotations

import json
import re
import socket
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

import evalpin.providers
from evalpin.cli import main
from evalpin.config import load_project
from evalpin.errors import (
    BudgetExceeded,
    CliUsageError,
    ConfigError,
    EvalpinError,
    KeyMaterialError,
    LiveRulesError,
    ProviderFailure,
    UsageError,
)
from evalpin.ledger import usd
from evalpin.messages import ProviderRequest, ProviderResponse, Usage
from evalpin.paths import recording_path
from evalpin.providers import ServerError
from evalpin.record_styled import RecordOutput
from evalpin.recordings import Fresh, classify, make_recording, read_recording, write_recording
from evalpin.run_check import prepare
from evalpin.run_record import run_record

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise RuntimeError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def _config(
    *, suites: list[str], max_calls: int | None = None, extra_provider: bool = False
) -> str:
    text = "version: 1\nproviders:\n  demo:\n    type: fake\n    rules:\n"
    text += '      - {match: "case-1", reply: "one"}\n      - {match: "case-2", reply: "two"}\n'
    text += '    default_reply: "other"\n'
    if extra_provider:
        text += (
            "  remote:\n    type: openai-compatible\n"
            "    base_url: https://api.example.com/v1\n    api_key_env: EXAMPLE_KEY\n"
        )
    if max_calls is not None:
        text += f"live:\n  max_calls: {max_calls}\n"
    text += "suites:\n"
    for name in suites:
        provider = "remote" if name.startswith("remote") else "demo"
        text += (
            f"  - name: {name}\n    provider: {provider}\n    model: m-1\n"
            f"    prompt: prompts/{name}.yaml\n    cases: cases/{name}.jsonl\n"
            "    graders:\n      - {id: g, type: exact}\n"
        )
    return text


def _write(root: Path, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _suite_files(root: Path, name: str, n: int, word: str = "case") -> None:
    _write(
        root,
        f"prompts/{name}.yaml",
        f"messages:\n  - role: user\n    content: '{word}-{{{{ n }}}}'\n",
    )
    lines = "".join(
        f'{{"id": "c{i}", "vars": {{"n": {i}}}, "expected": "x"}}\n' for i in range(1, n + 1)
    )
    _write(root, f"cases/{name}.jsonl", lines)


def make_project(
    root: Path,
    *,
    suites: tuple[tuple[str, int], ...] = (("s1", 4),),
    max_calls: int | None = None,
    extra_provider: bool = False,
) -> Path:
    _write(
        root,
        "evalpin.yaml",
        _config(suites=[s for s, _ in suites], max_calls=max_calls, extra_provider=extra_provider),
    )
    for name, n in suites:
        _suite_files(root, name, n)
    return root / "evalpin.yaml"


def go(
    config: Path,
    lines: list[str],
    *,
    suites: tuple[str, ...] = (),
    max_calls: int | None = None,
    max_cost: Decimal | None = None,
) -> str:
    """Run it as the command does. Return the last line: the result."""
    output = RecordOutput(lines.append)
    code = 70
    try:
        run_record(
            config=config,
            suites=suites,
            max_cost=max_cost,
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


def done(lines: list[str]) -> list[str]:
    """Return the names of the recorded cases."""
    return [line.split()[1] for line in lines if re.match(r"  ✓ \S+/", line)]


def snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(p): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def files_in(root: Path) -> list[Path]:
    """Every JSON file under .evalpin: the recordings and the score file."""
    return sorted((root / ".evalpin").rglob("*.json")) if (root / ".evalpin").exists() else []


# 1
def test_first_run_records_all_cases(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    lines: list[str] = []
    result = go(config, lines)
    assert result == "result: exit 0 OK (4 of 4 recordings written, 4 calls, $0.00)"
    assert lines == [
        "evalpin record  4 calls",
        "",
        "  ✓ s1/c1  1 in, 1 out  $0.00",
        "  ✓ s1/c2  1 in, 1 out  $0.00",
        "  ✓ s1/c3  1 in, 1 out  $0.00",
        "  ✓ s1/c4  1 in, 1 out  $0.00",
        "",
        "✓ DONE  4 of 4 recordings are written. The cost is $0.00.",
        "",
        "  ✓ s1  4 of 4 recordings  4 in, 4 out  $0.00",
        "",
        "  score    s1/g  0.0000",
        "",
        "  next     Run `evalpin check`, then commit the files in .evalpin/.",
        "",
        "result: exit 0 OK (4 of 4 recordings written, 4 calls, $0.00)",
    ]
    expected = {"c1": "one", "c2": "two", "c3": "other", "c4": "other"}
    for case_id, text in expected.items():
        path = recording_path(tmp_path, "s1", case_id)
        assert path.exists()
        assert read_recording(path).response.text == text
        key = read_recording(path).request_key
        assert isinstance(classify(path, key), Fresh)


# 2
def test_second_run_makes_no_call_and_changes_no_file(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    go(config, [])
    before = snapshot(tmp_path)
    lines: list[str] = []
    result = go(config, lines)
    assert result == "result: exit 0 OK (4 recordings are fresh, 0 calls, $0.00)"
    assert lines == [
        "✓ DONE  Each recording is fresh. No call was necessary.",
        "",
        "  score    s1/g  0.0000",
        "",
        "result: exit 0 OK (4 recordings are fresh, 0 calls, $0.00)",
    ]
    assert snapshot(tmp_path) == before


# #24
def test_two_new_cases_with_50_fresh_recordings_give_exactly_two_calls(tmp_path: Path) -> None:
    config = make_project(tmp_path, suites=(("s1", 50),))
    assert ", 50 calls, " in go(config, [])
    score_file = tmp_path / ".evalpin" / "scores.json"
    before = snapshot(tmp_path / ".evalpin" / "recordings")
    _suite_files(tmp_path, "s1", 52)
    lines: list[str] = []
    result = go(config, lines)
    assert result == "result: exit 0 OK (2 of 2 recordings written, 2 calls, $0.00)"
    assert lines[0] == "evalpin record  2 calls, 50 recordings are fresh"
    assert done(lines) == ["s1/c51", "s1/c52"]
    after = snapshot(tmp_path / ".evalpin" / "recordings")
    assert after.keys() - before.keys() == {
        str(recording_path(tmp_path, "s1", case)) for case in ("c51", "c52")
    }
    assert {name: after[name] for name in before} == before  # the same bytes and the same times
    assert b'"case_count": 52' in score_file.read_bytes()


# 3
def test_call_cap_stops_and_the_next_run_continues(tmp_path: Path) -> None:
    config = make_project(tmp_path, suites=(("s1", 10),))
    lines: list[str] = []
    with pytest.raises(BudgetExceeded) as exc_info:
        go(config, lines, max_calls=3)
    assert exc_info.value.exit_code == 4
    assert exc_info.value.why == "The run made 3 of 3 calls"
    assert exc_info.value.fix == "Run record again to continue. Use --max-calls to raise the cap."
    assert len(files_in(tmp_path)) == 3
    assert lines[-3:] == [
        "  ◷ s1  3 of 10 recordings  3 in, 3 out  $0.00",
        "",
        "result: exit 4 BUDGET_EXCEEDED (3 of 10 recordings written, 3 calls, $0.00)",
    ]
    again: list[str] = []
    result = go(config, again)
    assert ", 7 calls, " in result
    assert len(files_in(tmp_path)) == 11  # 10 recordings and the score file


# 4
def test_config_max_calls_is_used_and_the_flag_wins(tmp_path: Path) -> None:
    config = make_project(tmp_path, suites=(("s1", 5),), max_calls=2)
    with pytest.raises(BudgetExceeded):
        go(config, [])
    assert len(files_in(tmp_path)) == 2
    result = go(config, [], max_calls=10)
    assert ", 3 calls, " in result


def test_a_cap_equal_to_the_planned_calls_is_not_an_error(tmp_path: Path) -> None:
    config = make_project(tmp_path, suites=(("s1", 3),))
    assert ", 3 calls, " in go(config, [], max_calls=3)


# 5
def test_stale_and_hand_edited_recordings_are_recorded_again(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    go(config, [])
    _suite_files(tmp_path, "s1", 4, word="new")  # all prompts change
    path = recording_path(tmp_path, "s1", "c1")
    result = go(config, [])
    assert ", 4 calls, " in result
    data = json.loads(path.read_text(encoding="utf-8"))
    data["response"]["text"] = "edited"
    data["key_material"]["model"] = "other-model"  # key no longer matches the stored key
    path.write_text(json.dumps(data), encoding="utf-8")
    lines: list[str] = []
    result = go(config, lines)
    assert ", 1 call, " in result
    assert done(lines) == ["s1/c1"]
    assert read_recording(path).key_material["model"] == "m-1"


# 6
def test_suite_selection(tmp_path: Path) -> None:
    config = make_project(tmp_path, suites=(("a", 2), ("b", 2)))
    lines: list[str] = []
    result = go(config, lines, suites=("b",))
    assert ", 2 calls, " in result
    assert done(lines) == ["b/c1", "b/c2"]
    assert not (tmp_path / ".evalpin/recordings/a").exists()


def test_a_broken_file_of_another_suite_does_not_stop_the_run(tmp_path: Path) -> None:
    config = make_project(tmp_path, suites=(("a", 2), ("b", 2)))
    (tmp_path / "prompts/a.yaml").write_text("messages: 1\n")
    assert ", 2 calls, " in go(config, [], suites=("b",))
    with pytest.raises(EvalpinError):
        go(config, [])


def test_unknown_suite_is_a_usage_error_and_writes_nothing(tmp_path: Path) -> None:
    config = make_project(tmp_path, suites=(("a", 2), ("b", 2)))
    with pytest.raises(CliUsageError) as exc_info:
        go(config, [], suites=("b", "zzz"))
    assert exc_info.value.exit_code == 2
    assert exc_info.value.what == 'unknown suite "zzz"'
    assert exc_info.value.fix == "Use one of: a, b."
    assert files_in(tmp_path) == []


def test_repeated_suite_name_counts_once(tmp_path: Path) -> None:
    config = make_project(tmp_path, suites=(("a", 2), ("b", 2)))
    result = go(config, [], suites=("b", "b", "a", "b"))
    assert ", 4 calls, " in result


# 7
def test_openai_compatible_provider_with_no_spend_cap_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_project(tmp_path, suites=(("a", 2), ("remote", 2)), extra_provider=True)

    def fail(_config: object, **_kw: object) -> None:
        raise AssertionError("a provider was built")

    monkeypatch.setattr(evalpin.providers, "build_provider", fail)
    with pytest.raises(LiveRulesError) as exc_info:
        go(config, [])
    assert exc_info.value.exit_code == 2
    assert exc_info.value.what == "a live run needs a spend cap"
    assert exc_info.value.fix == "Use --max-cost or set live.max_cost_usd."
    assert files_in(tmp_path) == []
    monkeypatch.undo()
    assert ", 2 calls, " in go(config, [], suites=("a",))


@pytest.mark.parametrize("bad", [Decimal(0), Decimal(-1), Decimal("NaN"), Decimal("Infinity")])
def test_a_bad_max_cost_is_a_usage_error_before_the_project_is_loaded(
    tmp_path: Path, bad: Decimal
) -> None:
    with pytest.raises(CliUsageError) as exc_info:
        run_record(
            config=tmp_path / "missing.yaml",
            suites=(),
            max_cost=bad,
            max_calls=None,
            environ={},
            emit=lambda _event: None,
        )
    assert exc_info.value.exit_code == 2
    assert exc_info.value.what == "--max-cost must be more than 0"


def test_a_cap_adds_a_line_with_the_possible_cost(tmp_path: Path) -> None:
    config = make_project(tmp_path, suites=(("s1", 2),))
    lines: list[str] = []
    go(config, lines, max_cost=Decimal("0.05"))
    assert lines[:3] == [
        "evalpin record  2 calls",
        "  highest possible cost $0.00 with no retry, spend cap $0.05",
        "",
    ]


# 8 and 9
class StubProvider:
    type_name = "stub"

    def __init__(self, fail_on: int | None = None) -> None:
        self.fail_on = fail_on
        self.calls = 0
        self.closed = 0

    def complete(self, _request: ProviderRequest) -> ProviderResponse:
        self.calls += 1
        if self.calls == self.fail_on:
            raise ServerError("boom")
        return ProviderResponse(text="ok", usage=None, finish_reason=None, model=None, raw={})

    def close(self) -> None:
        self.closed += 1


def test_provider_error_becomes_provider_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_project(tmp_path, suites=(("s1", 3),))
    stub = StubProvider(fail_on=2)
    monkeypatch.setattr(evalpin.providers, "build_provider", lambda _c, **_kw: stub)
    lines: list[str] = []
    with pytest.raises(ProviderFailure) as exc_info:
        go(config, lines)
    assert exc_info.value.exit_code == 5
    assert isinstance(exc_info.value.cause, ServerError)
    assert exc_info.value.what == "s1/c2: the provider call failed"
    assert exc_info.value.why == "boom"
    assert len(files_in(tmp_path)) == 1
    assert lines == [
        "evalpin record  3 calls",
        "",
        "  ✓ s1/c1  no usage  $0.00",
        "  ✕ s1/c2  no recording  $0.00",
        "",
        "✕ STOP  1 of 3 recordings are written. An error in evalpin stopped the run.",
        "",
        "  ✕ s1  1 of 3 recordings  no usage  $0.00",
        "    s1/c2 has no recording. The provider bills nothing for this case.",
        "",
        "result: exit 5 PROVIDER_ERROR (1 of 3 recordings written, 2 calls, $0.00)",
    ]
    assert stub.closed == 1


def test_no_planned_call_builds_no_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_project(tmp_path)
    go(config, [])

    def fail(_config: object, **_kw: object) -> None:
        raise AssertionError("a provider was built")

    monkeypatch.setattr(evalpin.providers, "build_provider", fail)
    assert ", 0 calls, " in go(config, [])


def test_one_provider_for_each_id_is_closed_after_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_project(tmp_path, suites=(("a", 2), ("b", 2)))
    built: list[StubProvider] = []

    def build(_config: object, **_kw: object) -> StubProvider:
        built.append(StubProvider())
        return built[-1]

    monkeypatch.setattr(evalpin.providers, "build_provider", build)
    result = go(config, [])
    assert ", 4 calls, " in result
    assert len(built) == 1
    assert built[0].closed == 1


def test_provider_is_closed_when_the_build_of_another_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_project(tmp_path, suites=(("a", 1), ("b", 1)))
    text = (tmp_path / "evalpin.yaml").read_text(encoding="utf-8")
    text = text.replace("  demo:", "  demo2:\n    type: fake\n  demo:", 1)
    text = text.replace("name: b\n    provider: demo", "name: b\n    provider: demo2")
    (tmp_path / "evalpin.yaml").write_text(text, encoding="utf-8")
    built: list[StubProvider] = []

    def build(_config: object, **_kw: object) -> StubProvider:
        if built:
            raise RuntimeError("cannot build")
        built.append(StubProvider())
        return built[0]

    monkeypatch.setattr(evalpin.providers, "build_provider", build)
    with pytest.raises(RuntimeError, match="cannot build"):
        go(config, [])
    assert built[0].closed == 1


def test_usage_none_progress_line_and_token_sums(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_project(tmp_path, suites=(("s1", 2),))

    class Mixed(StubProvider):
        def complete(self, _request: ProviderRequest) -> ProviderResponse:
            self.calls += 1
            usage = Usage(3, 5) if self.calls == 1 else None
            return ProviderResponse(text="ok", usage=usage, finish_reason=None, model=None, raw={})

    monkeypatch.setattr(evalpin.providers, "build_provider", lambda _c, **_kw: Mixed())
    lines: list[str] = []
    go(config, lines)
    assert lines[2:4] == [
        "  ✓ s1/c1  3 in, 5 out  $0.00",
        "  ✓ s1/c2  no usage  $0.00",
    ]
    assert lines[7:10] == [
        "  ✓ s1  2 of 2 recordings  3 in, 5 out  $0.00",
        "",
        "  score    s1/g  0.0000",
    ]


# 10
def test_key_material_error_becomes_an_evalpin_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_project(tmp_path)

    def bad(_material: object) -> str:
        raise KeyMaterialError("nan is not allowed")

    monkeypatch.setattr("evalpin.run_check.request_key", bad)
    with pytest.raises(KeyMaterialError) as exc_info:
        go(config, [])
    assert exc_info.value.exit_code == 2
    assert exc_info.value.where == "s1/c1"  # the same text as in check
    assert exc_info.value.what == "the request has no valid key"
    assert exc_info.value.why == "nan is not allowed"
    assert files_in(tmp_path) == []


# 11
@pytest.mark.parametrize(
    ("value", "text"),
    [
        (Decimal(0), "$0.00"),
        (Decimal("1.5"), "$1.50"),
        (Decimal("0.01"), "$0.01"),
        (Decimal("0.01974"), "$0.01974"),
        (Decimal("0.0003948"), "$0.0003948"),
        (Decimal("1E-7"), "$0.0000001"),
        (Decimal(12), "$12.00"),
        (Decimal("1E+3"), "$1000.00"),
        (Decimal("1E+30"), f"$1{'0' * 30}.00"),
        (Decimal("9" * 29 + ".125"), f"${'9' * 29}.125"),
    ],
)
def test_usd_format(value: Decimal, text: str) -> None:
    assert usd(value) == text


# R1
@pytest.mark.parametrize("value", [0, -1])
def test_max_calls_below_one_is_a_usage_error(tmp_path: Path, value: int) -> None:
    config = make_project(tmp_path)
    with pytest.raises(CliUsageError) as exc_info:
        go(config, [], max_calls=value)
    assert exc_info.value.exit_code == 2
    assert exc_info.value.what == "--max-calls must be at least 1"
    assert list(tmp_path.rglob(".evalpin")) == []


# R2
def test_any_other_exception_still_emits_one_summary_and_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_project(tmp_path, suites=(("s1", 3),))

    class Boom(StubProvider):
        def complete(self, request: ProviderRequest) -> ProviderResponse:
            if self.calls == 1:
                self.calls += 1
                raise RuntimeError("kaput")
            return super().complete(request)

    stub = Boom()
    monkeypatch.setattr(evalpin.providers, "build_provider", lambda _c, **_kw: stub)
    lines: list[str] = []
    with pytest.raises(RuntimeError, match="kaput"):
        go(config, lines)
    assert "  ✕ s1/c2  no recording  $0.00" in lines
    assert lines[-4:] == [
        "  ✕ s1  1 of 3 recordings  no usage  $0.00",
        "    s1/c2 has no recording. The provider bills nothing for this case.",
        "",
        "result: exit 70 INTERNAL_ERROR (1 of 3 recordings written, 2 calls, $0.00)",
    ]
    assert stub.closed == 1


# R3
def test_a_write_error_is_a_usage_error_with_one_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The target becomes a folder after the write probe, so the second write fails."""
    config = make_project(tmp_path, suites=(("s1", 3),))

    class Blocker(StubProvider):
        def complete(self, request: ProviderRequest) -> ProviderResponse:
            if self.calls == 1:
                recording_path(tmp_path, "s1", "c2").mkdir()
            return super().complete(request)

    stub = Blocker()
    monkeypatch.setattr(evalpin.providers, "build_provider", lambda _c, **_kw: stub)
    lines: list[str] = []
    with pytest.raises(UsageError) as exc_info:
        go(config, lines)
    assert exc_info.value.exit_code == 2
    assert exc_info.value.what == "cannot write the recording .evalpin/recordings/s1/c2.json"
    assert exc_info.value.fix == "Check the permissions and the free space of the folder."
    assert lines[-1] == ("result: exit 2 USAGE_ERROR (1 of 3 recordings written, 2 calls, $0.00)")
    assert recording_path(tmp_path, "s1", "c1").is_file()
    assert stub.closed == 1


# R4
def test_a_template_error_has_exit_code_2(tmp_path: Path) -> None:
    config = make_project(tmp_path, suites=(("s1", 1),))
    _write(tmp_path, "prompts/s1.yaml", "messages:\n  - role: user\n    content: '{{ nope }}'\n")
    with pytest.raises(Exception) as exc_info:  # noqa: PT011
        go(config, [])
    assert getattr(exc_info.value, "exit_code", None) == 2


def test_the_template_errors_of_all_suites_come_in_one_run(tmp_path: Path) -> None:
    config = make_project(tmp_path, suites=(("s1", 1), ("s2", 1)))
    for name in ("s1", "s2"):
        _write(
            tmp_path, f"prompts/{name}.yaml", "messages:\n  - {role: user, content: '{{ no }}'}\n"
        )
    with pytest.raises(ConfigError) as exc_info:
        go(config, [])
    assert [issue.file for issue in exc_info.value.issues] == ["prompts/s1.yaml", "prompts/s2.yaml"]


def test_a_duplicate_case_id_has_exit_code_2(tmp_path: Path) -> None:
    config = make_project(tmp_path, suites=(("s1", 1),))
    line = '{"id": "c1", "vars": {"n": 1}, "expected": "x"}\n'
    _write(tmp_path, "cases/s1.jsonl", line * 2)
    with pytest.raises(Exception) as exc_info:  # noqa: PT011
        go(config, [])
    assert getattr(exc_info.value, "exit_code", None) == 2


def test_a_garbage_recording_is_recorded_again(tmp_path: Path) -> None:
    config = make_project(tmp_path, suites=(("s1", 1),))
    go(config, [])
    path = recording_path(tmp_path, "s1", "c1")
    path.write_bytes(b"\xff\xfe\x00garbage")
    assert ", 1 call, " in go(config, [])
    assert ", 0 calls, " in go(config, [])
    assert isinstance(classify(path, read_recording(path).request_key), Fresh)


def test_the_provider_is_closed_on_the_budget_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_project(tmp_path, suites=(("s1", 3),))
    stub = StubProvider()
    monkeypatch.setattr(evalpin.providers, "build_provider", lambda _c, **_kw: stub)
    with pytest.raises(BudgetExceeded):
        go(config, [], max_calls=1)
    assert stub.closed == 1


def _project_with_a_live_suite(root: Path) -> None:
    """Write a fake and a live suite. Their prompts have words that are also in the keys below."""
    config = _config(suites=["fake", "remote"], extra_provider=True)
    price = "    prices: {m-1: {input_per_mtok: 1, output_per_mtok: 1}}\n"
    config = config.replace("EXAMPLE_KEY\n", f"EXAMPLE_KEY\n{price}")
    config = config.replace("    prompt:", "    params: {max_tokens: 10}\n    prompt:")
    _write(root, "evalpin.yaml", config)
    for name in ("fake", "remote"):
        _suite_files(root, name, 1, word="Answer my key")


@pytest.mark.parametrize("key", ["my key-123", "Answer key", "my\nkey-123", "good-key-123"])
def test_a_word_of_a_key_does_not_change_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], key: str
) -> None:
    """``record`` refuses a key with a space only if a live call needs it."""
    _project_with_a_live_suite(tmp_path)
    args = ["record", "--config", str(tmp_path / "evalpin.yaml")]
    monkeypatch.setenv("EXAMPLE_KEY", key)
    assert main([*args, "--dry-run"]) == 0
    out, err = capsys.readouterr()
    assert "key from providers.remote.api_key_env\n" in out
    assert "result: exit 0 OK (dry run, 2 calls," in out
    assert ("***" in out, err) == (False, "")

    if key != "good-key-123":
        assert main([*args, "--max-cost", "1"]) == 2
        err = capsys.readouterr().err
        assert 'the API key of the provider "remote" cannot be used' in err
        assert "***" not in err

    live = prepare(load_project(tmp_path / "evalpin.yaml", suites=["remote"]))[0]
    reply = ProviderResponse("x", usage=None, finish_reason="stop", model=None, raw={})
    write_recording(live.path, make_recording(live.material, reply, Decimal(0)))
    assert main(args) == 0  # only the fake suite needs a call
    assert "1 of 1 recording written" in capsys.readouterr().out
