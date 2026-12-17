"""``evalpin record`` from the command line to the files: arguments, output, and exit codes."""

from __future__ import annotations

import os
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

import evalpin.providers
import evalpin.run_record
from evalpin import cli
from evalpin.run_record import RecordResult

if TYPE_CHECKING:
    from pathlib import Path

SUITE = """\
  - name: {name}
    provider: {provider}
    model: m-1
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - {{id: g, type: exact}}
"""
CONFIG = """\
version: 1
providers:
  demo:
    type: fake
    default_reply: "ok"
  remote:
    type: openai-compatible
    base_url: https://api.example.com/v1
    api_key_env: EXAMPLE_KEY
suites:
"""


def make_project(root: Path, *, provider: str = "demo") -> Path:
    """Two suites with two cases each."""
    suites = "".join(SUITE.format(name=name, provider=provider) for name in ("s1", "s2"))
    (root / "evalpin.yaml").write_text(CONFIG + suites, encoding="utf-8")
    (root / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: 'Say {{ word }}'}\n", encoding="utf-8"
    )
    (root / "cases.jsonl").write_text(
        '{"id": "c1", "vars": {"word": "a"}, "expected": "ok"}\n'
        '{"id": "c2", "vars": {"word": "b"}, "expected": "ok"}\n',
        encoding="utf-8",
    )
    return root / "evalpin.yaml"


def recorded(root: Path) -> list[str]:
    folder = root / ".evalpin" / "recordings"
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*.json"))


def test_record_writes_the_recordings_and_prints_to_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(tmp_path)
    monkeypatch.chdir(tmp_path)  # the default of --config is evalpin.yaml
    assert cli.main(["record"]) == 0
    assert recorded(tmp_path) == ["s1/c1.json", "s1/c2.json", "s2/c1.json", "s2/c2.json"]
    captured = capsys.readouterr()
    assert captured.err == ""
    lines = captured.out.splitlines()
    assert [line.split(" ")[0] for line in lines[:-1]] == ["s1/c1", "s1/c2", "s2/c1", "s2/c2"]
    assert lines[-1].startswith("calls: 4, cost: $0.00, tokens: ")
    assert lines[-1].endswith(", recordings written: 4")

    assert cli.main(["record"]) == 0
    assert capsys.readouterr().out == (
        "calls: 0, cost: $0.00, tokens: 0 in, 0 out, recordings written: 0\n"
    )


def test_suite_flag_selects_the_suites(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    assert cli.main(["record", "--config", str(config), "--suite", "s2"]) == 0
    assert recorded(tmp_path) == ["s2/c1.json", "s2/c2.json"]


def test_unknown_suite_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = make_project(tmp_path)
    assert cli.main(["record", "--config", str(config), "--suite", "nope"]) == 2
    captured = capsys.readouterr()
    assert captured.err == 'error: unknown suite "nope". Use one of these suites: s1, s2.\n'
    assert captured.out == ""
    assert recorded(tmp_path) == []


def test_call_cap_exits_4_and_keeps_the_work(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = make_project(tmp_path)
    assert cli.main(["record", "--config", str(config), "--max-calls", "3"]) == 4
    assert recorded(tmp_path) == ["s1/c1.json", "s1/c2.json", "s2/c1.json"]
    captured = capsys.readouterr()
    assert captured.err.startswith("error: the call cap is reached. ")
    assert captured.out.splitlines()[-1].endswith(", recordings written: 3")


def test_provider_error_exits_5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Down:
        def complete(self, request: object) -> None:
            del request
            raise evalpin.providers.ServerError("HTTP 500")

        def close(self) -> None:
            pass

    monkeypatch.setattr(evalpin.providers, "build_provider", lambda *_a, **_k: Down())
    assert cli.main(["record", "--config", str(make_project(tmp_path))]) == 5
    err = capsys.readouterr().err
    assert err.startswith("error: s1/c1: the provider call failed. ")
    assert err.count("\n") == 1


def test_interrupt_exits_130_after_the_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Interrupted:
        def complete(self, request: object) -> None:
            del request
            raise KeyboardInterrupt

        def close(self) -> None:
            pass

    monkeypatch.setattr(evalpin.providers, "build_provider", lambda *_a, **_k: Interrupted())
    assert cli.main(["record", "--config", str(make_project(tmp_path))]) == 130
    captured = capsys.readouterr()
    assert captured.err == "interrupted\n"
    assert captured.out.endswith("recordings written: 0\n")


@pytest.mark.parametrize(
    "value", ["0", "0.00", "-1", "NaN", "inf", "1_5", "1e3", "$1", "", "\u0661"]
)
def test_bad_spend_cap_exits_2_before_any_work(
    value: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = make_project(tmp_path)
    assert cli.main(["record", "--config", str(config), f"--max-cost={value}"]) == 2
    assert capsys.readouterr().err == (
        f'error: invalid value "{value}" for --max-cost. '
        "Use a number of US dollars above 0, for example --max-cost 1.50.\n"
    )
    assert recorded(tmp_path) == []


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], {"suites": [], "max_cost": None, "max_calls": None}),
        (
            ["--suite", "b", "--suite", "a", "--max-cost", "1.50", "--max-calls", "3"],
            {"suites": ["b", "a"], "max_cost": Decimal("1.50"), "max_calls": 3},
        ),
    ],
)
def test_arguments_reach_the_pipeline(
    args: list[str], expected: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def fake_run_record(**kwargs: object) -> RecordResult:
        seen.update(kwargs)
        return RecordResult(calls=0, cost_usd=Decimal(0), recordings_written=0)

    monkeypatch.setattr(evalpin.run_record, "run_record", fake_run_record)
    config = tmp_path / "x.yaml"
    assert cli.main(["record", "--config", str(config), *args]) == 0
    assert seen.pop("environ") is os.environ
    assert seen.pop("emit") is cli._write_stdout
    assert seen == {"config": config, **expected}


@pytest.mark.xfail(
    strict=True,
    reason="config.ConfigError is not an evalpin.errors class yet, so the CLI gives exit 70 "
    "(#113 switches it after #115). Remove this mark then.",
)
def test_bad_config_exits_2(tmp_path: Path) -> None:
    assert cli.main(["record", "--config", str(tmp_path / "missing.yaml")]) == 2
