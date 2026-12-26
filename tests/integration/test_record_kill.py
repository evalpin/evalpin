"""A kill at each step of ``record`` leaves complete files (#84).

A child process stops itself with SIGKILL at one file operation. So each kill has an exact place,
and the test does not depend on time. ``os.write`` stops after half of the bytes.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from evalpin import cli

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork and SIGKILL")

CONFIG = """\
version: 1
providers:
  demo: {type: fake, rules: [{match: new, reply: x}]}  # the score goes from 0 to 1
suites:
  - name: s1
    provider: demo
    model: m-1
    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - {id: g, type: exact}
"""

# Fork one child for each step, until a child ends the run with no kill. Print the exit statuses.
KILL_EACH_STEP = """
import json, os, signal, sys
from pathlib import Path
from evalpin import cli
import evalpin.providers.fake, evalpin.record_styled, evalpin.run_record  # one time, not per child

os.fsync = lambda fd: None  # a kill of the process does not lose the page cache

def patch(last):
    steps = 0
    def wrap(name):
        real = getattr(os, name)
        def call(*args, **kwargs):
            nonlocal steps
            steps += 1
            if steps == last:
                if name == "write":
                    real(args[0], bytes(args[1])[: len(args[1]) // 2])
                os.kill(os.getpid(), signal.SIGKILL)
            return real(*args, **kwargs)
        setattr(os, name, call)
    for name in ("open", "write", "fsync", "close", "replace"):
        wrap(name)

statuses = []
while not statuses or statuses[-1] < 0:
    step = len(statuses) + 1
    pid = os.fork()
    if pid == 0:
        os.chdir(Path(sys.argv[1]) / str(step))
        patch(step)
        os._exit(cli.main(["record"]))
    statuses.append(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))
os.write(2, json.dumps(statuses).encode())
"""

MAX_STEPS = 60


def write_project(root: Path, word: str) -> None:
    (root / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
    (root / "prompt.yaml").write_text(
        f"messages:\n  - {{role: user, content: '{word} {{{{ n }}}}'}}\n", encoding="utf-8"
    )
    (root / "cases.jsonl").write_text(
        "".join(f'{{"id": "c{n}", "vars": {{"n": "{n}"}}, "expected": "x"}}\n' for n in "123"),
        encoding="utf-8",
    )


def files(root: Path) -> dict[str, bytes]:
    """Return each file that evalpin reads. It ignores a name that starts with a point."""
    data = root / ".evalpin"
    return {
        path.relative_to(data).as_posix(): path.read_bytes()
        for path in sorted(data.rglob("*"))
        if path.is_file() and not path.name.startswith(".")
    }


def test_a_kill_at_each_step_leaves_complete_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two recordings are stale and one is missing. A kill leaves the old or the new bytes."""
    start = tmp_path / "start"
    start.mkdir()
    write_project(start, "old")
    monkeypatch.setattr(os, "fsync", lambda _fd: None)
    monkeypatch.chdir(start)
    assert cli.main(["record"]) == 0
    (start / ".evalpin/recordings/s1/c3.json").unlink()
    write_project(start, "new")
    old = files(start)
    for step in range(1, MAX_STEPS + 1):
        shutil.copytree(start, tmp_path / str(step))
    assert cli.main(["record"]) == 0
    new = files(start)
    assert len(new) == 4
    assert all(old.get(name) != data for name, data in new.items())

    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", KILL_EACH_STEP, str(tmp_path)],
        check=False,
        capture_output=True,
        timeout=120,
    )
    statuses = json.loads(done.stderr)
    assert statuses[-1] == 0
    assert set(statuses[:-1]) == {-signal.SIGKILL}
    assert len(statuses) > 20

    states = []
    for step in range(1, len(statuses) + 1):
        root = tmp_path / str(step)
        after = files(root)
        for name, data in after.items():
            assert data in (old.get(name), new[name]), f"step {step}: {name} is not complete"
        assert after.keys() >= old.keys(), f"step {step}: a recording is gone"
        state = sum(after.get(name) == data for name, data in new.items())
        if state not in states:  # a new run continues from each state
            monkeypatch.chdir(root)
            assert cli.main(["record"]) == 0
            assert files(root) == new
        states.append(state)
    assert states == sorted(states)
    assert set(states) == {0, 1, 2, 3, 4}  # the kills are before, between, and after the writes
    # A temporary file shows a kill in the write of its file. No file may miss this.
    cut = {path.name.split(".")[1] for path in tmp_path.rglob(".*.tmp")}
    assert cut == {"c1", "c2", "c3", "scores"}
    capsys.readouterr()
