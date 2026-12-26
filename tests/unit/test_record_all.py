"""Tests for ``record --all``: each case gets a new call, and a stop leaves complete files (#103)."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import evalpin.providers
from evalpin import cli
from evalpin.messages import ProviderRequest, ProviderResponse
from evalpin.record_events import Planned
from evalpin.recordings import read_recording
from evalpin.run_record import run_record

if TYPE_CHECKING:
    from evalpin.record_events import RecordEvent

CONFIG = """\
version: 1
providers:
  demo: {type: fake}
suites:
"""
SUITE = """\
  - name: NAME
    provider: demo
    model: m-1
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - {id: g, type: exact}
"""


class Model:
    """A provider that gives another reply for the same request. Call ``fail_at`` fails."""

    def __init__(self, reply: str, fail_at: int = 0) -> None:
        self.reply, self.fail_at, self.calls = reply, fail_at, 0

    def complete(self, _request: ProviderRequest) -> ProviderResponse:
        self.calls += 1
        if self.calls == self.fail_at:
            raise evalpin.providers.ServerError("HTTP 500")
        return ProviderResponse(self.reply, usage=None, finish_reason=None, model=None, raw={})

    def close(self) -> None:
        pass


def write_config(root: Path) -> str:
    """Write a project of two suites with three cases each."""
    suites = "".join(SUITE.replace("NAME", name) for name in ("s1", "s2"))
    config = root / "evalpin.yaml"
    config.write_text(CONFIG + suites, encoding="utf-8")
    (root / "prompt.yaml").write_text(
        "messages:\n  - {role: user, content: 'Say {{ word }}'}\n", encoding="utf-8"
    )
    (root / "cases.jsonl").write_text(
        "".join(f'{{"id": "c{n}", "vars": {{"word": "{n}"}}, "expected": "x"}}\n' for n in "123"),
        encoding="utf-8",
    )
    return str(config)


def replies(root: Path) -> dict[str, str]:
    """Return the reply of each recording. A file with partial content raises an error."""
    folder = root / ".evalpin" / "recordings"
    return {
        path.relative_to(folder).with_suffix("").as_posix(): read_recording(path).response.text
        for path in sorted(folder.rglob("*.json"))
    }


@pytest.fixture
def config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> str:
    """Return a project with fresh recordings and the reply ``old``. The model now says ``new``."""
    path = write_config(tmp_path)
    for reply in ("old", "new"):
        model = Model(reply)
        monkeypatch.setattr(evalpin.providers, "build_provider", lambda *_a, _m=model, **_k: _m)
        assert cli.main(["record", "--config", path]) == 0
        assert set(replies(tmp_path).values()) == {"old"}  # with no --all, no second call
    capsys.readouterr()
    return path


def test_all_replaces_each_recording(
    tmp_path: Path, config: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["record", "--all", "--config", config]) == 0
    assert replies(tmp_path) == dict.fromkeys(
        ("s1/c1", "s1/c2", "s1/c3", "s2/c1", "s2/c2", "s2/c3"), "new"
    )
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "evalpin record  6 calls"
    assert lines[-1].startswith("result: exit 0 OK (6 of 6 recordings written, 6 calls, ")


def test_all_with_a_suite_keeps_the_other_suites(tmp_path: Path, config: str) -> None:
    assert cli.main(["record", "--all", "--suite", "s2", "--config", config]) == 0
    assert replies(tmp_path) == {
        **dict.fromkeys(("s1/c1", "s1/c2", "s1/c3"), "old"),
        **dict.fromkeys(("s2/c1", "s2/c2", "s2/c3"), "new"),
    }


def test_a_call_cap_below_the_number_of_cases_stops_before_the_first_call(
    tmp_path: Path, config: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each new run starts from the first case, so such a run can never replace all recordings."""
    assert cli.main(["record", "--all", "--max-calls", "5", "--config", config]) == 4
    assert set(replies(tmp_path).values()) == {"old"}
    captured = capsys.readouterr()
    assert captured.err == (
        "error: the call cap is too low for --all. the run needs 6 calls, and the cap is 5. "
        "Raise --max-calls, or use --suite to record fewer suites.\n"
    )
    assert captured.out.splitlines()[-1] == (
        "result: exit 4 BUDGET_EXCEEDED (0 of 6 recordings written, 0 calls, $0.00)"
    )
    assert cli.main(["record", "--all", "--max-calls", "6", "--config", config]) == 0


@pytest.mark.parametrize("link", ["s2/c3.json", "s2"])
def test_a_link_in_place_of_a_recording_stops_before_the_first_call(
    tmp_path: Path,
    config: str,
    link: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A pull request can add the link. The call would cost money, and the write is refused."""
    path = tmp_path / ".evalpin" / "recordings" / link
    outside = tmp_path / "outside"
    path.rename(outside)
    path.symlink_to(outside)
    model = Model("new")
    monkeypatch.setattr(evalpin.providers, "build_provider", lambda *_a, **_k: model)
    assert cli.main(["record", "--all", "--config", config]) == 2
    assert "is a symbolic link" in capsys.readouterr().err
    assert model.calls == 0
    path.unlink()
    outside.rename(path)
    assert set(replies(tmp_path).values()) == {"old"}


@pytest.mark.parametrize("replace_all", [False, True])
def test_the_plan_says_if_a_new_run_starts_from_the_first_case(
    tmp_path: Path, replace_all: bool
) -> None:
    events: list[RecordEvent] = []
    run_record(
        config=Path(write_config(tmp_path)),
        suites=(),
        max_cost=None,
        max_calls=None,
        environ={},
        emit=events.append,
        replace_all=replace_all,
    )
    assert isinstance(events[0], Planned)
    assert events[0].replace_all is replace_all


@pytest.mark.parametrize(
    ("cap", "code", "text"),
    [
        ("6", 0, "result: exit 0 OK (dry run, 6 calls, at most $0.00 with no retry)"),
        ("5", 4, "result: exit 4 BUDGET_EXCEEDED (dry run, 6 calls, at most $0.00 with no retry)"),
    ],
)
def test_a_dry_run_counts_all_cases_and_changes_no_file(
    tmp_path: Path,
    config: str,
    cap: str,
    code: int,
    text: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """All recordings are fresh. The exit code is the one that the usual run has for the cap."""

    def state() -> dict[Path, tuple[bytes, int]]:
        found = (path for path in tmp_path.rglob("*") if path.is_file())
        return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in found}

    before = state()
    model = Model("new")
    monkeypatch.setattr(evalpin.providers, "build_provider", lambda *_a, **_k: model)
    capsys.readouterr()
    args = ["record", "--all", "--max-calls", cap, "--config", config]
    assert cli.main([*args, "--dry-run"]) == code
    assert text in capsys.readouterr().out
    assert model.calls == 0
    assert state() == before
    assert cli.main(args) == code


def test_a_failed_call_keeps_the_old_recordings_and_says_how_to_start_again(
    tmp_path: Path,
    config: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    model = Model("new", fail_at=3)
    monkeypatch.setattr(evalpin.providers, "build_provider", lambda *_a, **_k: model)
    assert cli.main(["record", "--all", "--config", config]) == 5
    assert list(replies(tmp_path).values()) == ["new", "new", "old", "old", "old", "old"]
    assert capsys.readouterr().err == (
        "error: s1/c3: the provider call failed. HTTP 500. "
        "Run record to continue with the stale and missing cases, or record --all to start again.\n"
    )


def test_a_plain_run_continues_a_stopped_run_if_all_recordings_were_stale(
    tmp_path: Path, config: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The prompt changed, and the last of 6 calls failed. One more call is sufficient."""
    prompt = tmp_path / "prompt.yaml"
    prompt.write_text(prompt.read_text().replace("Say", "Write"))
    models = [Model("new", fail_at=6), Model("new")]
    for model, more, code in zip(models, (["--all"], []), (5, 0), strict=True):
        monkeypatch.setattr(evalpin.providers, "build_provider", lambda *_a, _m=model, **_k: _m)
        assert cli.main(["record", *more, "--config", config]) == code
    assert [model.calls for model in models] == [6, 1]
    assert set(replies(tmp_path).values()) == {"new"}


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL")
@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_a_kill_leaves_complete_old_or_new_files(tmp_path: Path, config: str, step: str) -> None:
    """The process kills itself in the write of the third recording, before the step ends."""
    code = """
import os, signal, sys
import evalpin.providers
from evalpin import cli
from evalpin.messages import ProviderResponse
class Model:
    def complete(self, request):
        return ProviderResponse("new", usage=None, finish_reason=None, model=None, raw={})
    def close(self):
        pass
evalpin.providers.build_provider = lambda *args, **kwargs: Model()
step, config = sys.argv[1:]
real, calls = getattr(os, step), 0
def kill_at_three(*args):
    global calls
    calls += 1
    if calls == 3:
        os.kill(os.getpid(), signal.SIGKILL)
    return real(*args)
setattr(os, step, kill_at_three)
cli.main(["record", "--all", "--config", config])
"""
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code, step, config],
        check=False,
        capture_output=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert done.returncode == -signal.SIGKILL
    assert list(replies(tmp_path).values()) == ["new", "new", "old", "old", "old", "old"]
