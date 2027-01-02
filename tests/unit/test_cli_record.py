"""``evalpin record`` from the command line to the files: arguments, output, and exit codes."""

from __future__ import annotations

import os
import sys
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

import evalpin.providers
import evalpin.run_record
from evalpin import cli
from evalpin.messages import ProviderResponse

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
    assert [line.split()[1] for line in lines[2:6]] == ["s1/c1", "s1/c2", "s2/c1", "s2/c2"]
    assert lines[9].startswith("  ✓ s1  2 of 2 recordings  ")
    assert lines[10].startswith("  ✓ s2  2 of 2 recordings  ")
    assert lines[12:14] == ["  scores   s1/g  1.0000", "           s2/g  1.0000"]
    assert lines[-1] == "result: exit 0 OK (4 of 4 recordings written, 4 calls, $0.00)"

    assert cli.main(["record"]) == 0
    assert capsys.readouterr().out == (
        "✓ DONE  Each recording is fresh. No call was necessary.\n\n"
        "  scores   s1/g  1.0000\n           s2/g  1.0000\n\n"
        "result: exit 0 OK (4 recordings are fresh, 0 calls, $0.00)\n"
    )


def test_suite_flag_selects_the_suites(tmp_path: Path) -> None:
    config = make_project(tmp_path)
    assert cli.main(["record", "--config", str(config), "--suite", "s2"]) == 0
    assert recorded(tmp_path) == ["s2/c1.json", "s2/c2.json"]


def test_unknown_suite_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = make_project(tmp_path)
    assert cli.main(["record", "--config", str(config), "--suite", "nope"]) == 2
    captured = capsys.readouterr()
    assert captured.err == 'error: unknown suite "nope". Use one of: s1, s2.\n'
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
    assert captured.out.splitlines()[-1] == (
        "result: exit 4 BUDGET_EXCEEDED (3 of 4 recordings written, 3 calls, $0.00)"
    )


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


class BadClose:
    """A provider whose ``close`` fails. ``error`` is what ``complete`` raises."""

    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.closed = 0

    def complete(self, request: object) -> ProviderResponse:
        del request
        if self.error is not None:
            raise self.error
        return ProviderResponse(text="ok", usage=None, finish_reason="stop", model=None, raw={})

    def close(self) -> None:
        self.closed += 1
        raise RuntimeError("private text of the close error")


@pytest.mark.parametrize(
    ("error", "code", "stderr"),
    [
        pytest.param(
            evalpin.providers.ServerError("HTTP 500"),
            5,
            "error: s1/c1: the provider call failed. HTTP 500.",
            id="provider",
        ),
        pytest.param(KeyboardInterrupt(), 130, "interrupted\n", id="interrupt"),
    ],
)
def test_an_error_of_close_does_not_replace_the_real_error(
    error: BaseException,
    code: int,
    stderr: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(evalpin.providers, "build_provider", lambda *_a, **_k: BadClose(error))
    assert cli.main(["record", "--config", str(make_project(tmp_path))]) == code
    captured = capsys.readouterr()
    assert captured.err.startswith(stderr)
    assert "private text" not in captured.out + captured.err
    assert "  ✕ s1/c1  no recording  $0.00\n" in captured.out
    assert " s1  0 of 2 recordings  " in captured.out
    warning, _, result = captured.out.splitlines()[-3:]
    assert warning.startswith("  warning  provider ")
    assert warning.endswith(" did not close (RuntimeError)")
    assert result.startswith(f"result: exit {code} ")


def test_an_error_of_close_does_not_lose_a_complete_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The recordings are paid and written. So the score file is written too, and all close."""
    built: list[BadClose] = []

    def build(*_args: object, **_kwargs: object) -> BadClose:
        built.append(BadClose())
        return built[-1]

    monkeypatch.setattr(evalpin.providers, "build_provider", build)
    config = make_project(tmp_path)
    text = config.read_text(encoding="utf-8")
    assert text.count("provider: demo") == 2
    text = text.replace("provider: demo", "provider: other", 1)
    config.write_text(
        text.replace("  demo:", "  other: {type: fake, default_reply: ok}\n  demo:", 1),
        encoding="utf-8",
    )
    assert cli.main(["record", "--config", str(config)]) == 0
    assert (tmp_path / ".evalpin" / "scores.json").exists()
    assert [provider.closed for provider in built] == [1, 1]
    captured = capsys.readouterr()
    assert captured.out.count(" did not close (RuntimeError)\n") == 2
    assert captured.err == ""


@pytest.mark.parametrize("command", ["record", "check"])
def test_a_lone_surrogate_from_a_template_exits_2(
    command: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The loader refuses one in a file, but a template expression can make one."""
    config = make_project(tmp_path)
    for prompt in tmp_path.rglob("p*.yaml"):
        prompt.write_text(
            "messages:\n  - {role: user, content: '{{ \"%c\" % 55296 }}'}\n", encoding="utf-8"
        )
    assert cli.main([command, "--config", str(config)]) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("error: s1/c1: the request ")
    assert captured.err.endswith("has a lone surrogate.\n")
    assert captured.out == ""
    assert recorded(tmp_path) == []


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
    assert captured.out.endswith(
        "\nresult: exit 130 INTERRUPTED (0 of 4 recordings written, 1 call, $0.00)\n"
    )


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
        (["--all"], {"suites": [], "max_cost": None, "max_calls": None, "replace_all": True}),
        (["--dry-run"], {"suites": [], "max_cost": None, "max_calls": None, "dry_run": True}),
    ],
)
def test_arguments_reach_the_pipeline(
    args: list[str], expected: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def fake_run_record(**kwargs: object) -> None:
        seen.update(kwargs)

    monkeypatch.setattr(evalpin.run_record, "run_record", fake_run_record)
    config = tmp_path / "x.yaml"
    assert cli.main(["record", "--config", str(config), *args]) == 0
    assert seen.pop("environ") is os.environ
    assert callable(seen.pop("emit"))
    flags = {"replace_all": False, "dry_run": False, "prune": False}
    assert seen == {"config": config, **flags, **expected}


def test_bad_config_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["record", "--config", str(tmp_path / "missing.yaml")]) == 2
    assert capsys.readouterr().err.startswith("error: ")


@pytest.mark.parametrize("closed", [("stdout",), ("stderr",), ("stdout", "stderr")])
def test_a_closed_stream_does_not_change_the_exit_code(
    closed: tuple[str, ...], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Python sets a standard stream to None when its file descriptor is closed."""
    config = str(make_project(tmp_path))
    monkeypatch.setenv("COLORTERM", "truecolor")
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)
    for name in closed:
        monkeypatch.setattr(sys, name, None)
    assert cli.main(["record", "--config", config, "--max-calls", "1"]) == 4
    assert cli.main(["record", "--config", config]) == 0
    assert cli.main(["check", "--config", config]) == 0


@pytest.mark.parametrize(
    "text", ["1_5", "0", "-1", "+5", " 5", "1.0", "x", "", "\u0665", "9" * 5000]
)
def test_the_call_cap_takes_only_plain_digits(
    text: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[object] = []
    monkeypatch.setattr("evalpin.run_record.run_record", lambda **kwargs: calls.append(kwargs))
    assert cli.main(["record", f"--max-calls={text}"]) == 2
    assert capsys.readouterr().err == (
        f'error: invalid value "{text}" for --max-calls. '
        "Use a whole number of 1 or more, for example --max-calls 200.\n"
    )
    assert calls == []
