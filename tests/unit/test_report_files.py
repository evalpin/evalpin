"""When ``check`` makes an old JSON report empty (#61)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from evalpin import report
from evalpin.config import load_project
from evalpin.report_files import ReportFiles

if TYPE_CHECKING:
    from pathlib import Path

CONFIG = """\
version: 1
providers: {d: {type: fake}}
suites:
  - name: qa
    provider: d
    model: m
    prompt: p.yaml
    cases: c.jsonl
    graders: [{id: g, type: exact}]
"""


@pytest.mark.parametrize(("kind", "writes"), [("file", [b""]), ("pipe", []), ("none", [])])
def test_only_an_existing_file_becomes_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, writes: list[bytes]
) -> None:
    """The reader of a pipe would see the end of the report after an empty write."""
    (tmp_path / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "p.yaml").write_text("messages: [{role: user, content: x}]\n", encoding="utf-8")
    (tmp_path / "c.jsonl").write_text('{"id": "a", "vars": {}, "expected": "y"}\n', "utf-8")
    out = tmp_path / "out.json"
    if kind == "file":
        out.write_text("old", encoding="utf-8")
    elif kind == "pipe":
        if not hasattr(os, "mkfifo"):
            pytest.skip("no FIFO on this platform")
        os.mkfifo(out)
    seen: list[bytes] = []
    monkeypatch.setattr(report, "write_file", lambda data, *_args, **_kw: seen.append(data))
    config = tmp_path / "evalpin.yaml"
    ReportFiles(config, None, out, "").accept(load_project(config).loaded)
    assert seen == writes
