"""Tests for ``record --dry-run``: the estimate, with no call and no file (#95).

The project has 3 cases. The worst case of one call is $0.0003948, so the run costs at most
$0.0011844.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

import evalpin.providers
from evalpin import cli

from .test_record_live import KEY, make_project

if TYPE_CHECKING:
    from pathlib import Path

    from .conftest import FakeOpenAIServer


def tree(root: Path) -> dict[str, tuple[bytes | None, int]]:
    """Return each file and folder with its time. A temporary file changes the time of a folder."""
    return {
        str(path): (path.read_bytes() if path.is_file() else None, path.stat().st_mtime_ns)
        for path in (root, *sorted(root.rglob("*")))
    }


def dry_run(config: Path, *more: str) -> int:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a dry run built a provider")

    before = tree(config.parent)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(evalpin.providers, "build_provider", fail)
        code = cli.main(["record", "--dry-run", "--config", str(config), *more])
    assert tree(config.parent) == before
    return code


def test_it_prints_the_estimate_with_no_cap_and_no_key(
    tmp_path: Path, fake_openai_server: FakeOpenAIServer, capsys: pytest.CaptureFixture[str]
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, cases=3)
    assert dry_run(config) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "evalpin record  3 calls",
        "  highest possible cost $0.0011844 with no retry, no spend cap",
        "  provider llm: host 127.0.0.1, key from providers.llm.api_key_env",
        "",
        "✓ DONE  The run made no call. This was a dry run. It wrote no file.",
        "",
        "result: exit 0 OK (dry run, 3 calls, at most $0.0011844 with no retry)",
    ]
    assert fake_openai_server.requests == []


@pytest.mark.parametrize(("cap", "code"), [("0.0011844", 0), ("0.0011843", 4)])
def test_the_exit_code_compares_the_estimate_with_the_cap(
    cap: str,
    code: int,
    tmp_path: Path,
    fake_openai_server: FakeOpenAIServer,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = make_project(tmp_path, fake_openai_server.base_url, cases=3)
    assert dry_run(config, "--max-cost", cap) == code
    captured = capsys.readouterr()
    name = "OK" if code == 0 else "BUDGET_EXCEEDED"
    assert (
        captured.out.splitlines()[1]
        == f"  highest possible cost $0.0011844 with no retry, spend cap ${cap}"
    )
    assert captured.out.splitlines()[-1] == (
        f"result: exit {code} {name} (dry run, 3 calls, at most $0.0011844 with no retry)"
    )
    assert captured.err.startswith("error: the worst-case estimate is above" if code else "")
    assert fake_openai_server.requests == []


@pytest.mark.parametrize(
    ("change", "text"),
    [({"params": "{}"}, "a live call needs max_tokens"), ({"prices": ""}, "has no price for")],
)
def test_a_cost_that_is_not_known_is_an_error(
    change: dict[str, str], text: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = make_project(tmp_path, "http://127.0.0.1:9/v1", **change)  # type: ignore[arg-type]
    assert dry_run(config) == 2
    captured = capsys.readouterr()
    assert text in captured.err
    assert captured.out == ""


def test_a_prompt_that_holds_the_key_is_still_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TEST_LLM_KEY", KEY)
    config = make_project(tmp_path, "http://127.0.0.1:9/v1", user=f"say {KEY}")
    assert dry_run(config) == 2
    captured = capsys.readouterr()
    assert KEY not in captured.out + captured.err


def test_a_project_with_only_fresh_recordings_costs_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = make_project(tmp_path, "http://127.0.0.1:9/v1", cases=2)
    text = config.read_text(encoding="utf-8")
    config.write_text(
        text[: text.index("  llm:")] + "  llm: {type: fake}\n" + text[text.index("suites:") :],
        encoding="utf-8",
    )
    assert cli.main(["record", "--config", str(config)]) == 0
    capsys.readouterr()
    assert dry_run(config) == 0
    assert capsys.readouterr().out.splitlines() == [
        "✓ DONE  Each recording is fresh. No call was necessary. "
        "This was a dry run. It wrote no file.",
        "",
        "result: exit 0 OK (dry run, 0 calls, at most $0.00 with no retry)",
    ]
