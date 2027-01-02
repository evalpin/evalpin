"""Tests for scripts/convert_promptfoo.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from types import ModuleType

from evalpin.config import load_cases

SCRIPT = Path(__file__).parents[2] / "scripts" / "convert_promptfoo.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("convert_promptfoo", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(tmp_path: Path, text: str) -> Path:
    source = tmp_path / "promptfoo.yaml"
    source.write_text(text, encoding="utf-8")
    return source


def test_converts_the_issue_example_and_the_output_loads(tmp_path: Path) -> None:
    source = _write(
        tmp_path,
        "tests:\n"
        "  - vars: {question: 'Capital of France?'}\n"
        "    assert: [{type: equals, value: Paris}]\n"
        "  - description: capital-de\n"
        "    vars: {question: 'Capital of Germany?'}\n"
        "    assert: [{type: equals, value: Berlin}]\n",
    )
    output = tmp_path / "cases.jsonl"
    assert _load_script().main([str(source), "-o", str(output)]) == 0
    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert rows == [
        {
            "id": "case-1",
            "vars": {"question": "Capital of France?"},
            "expected": "Paris",
        },
        {
            "id": "capital-de",
            "vars": {"question": "Capital of Germany?"},
            "expected": "Berlin",
        },
    ]
    assert len(load_cases(output, "cases.jsonl", require_expected=True)) == 2


def test_skips_unsupported_tests_and_reports_each_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = _write(
        tmp_path,
        "tests:\n"
        "  - vars: {q: a}\n"
        "    assert: [{type: contains, value: x}]\n"
        "  - vars: {q: b}\n"
        "    assert: [{type: equals, value: x}, {type: equals, value: y}]\n"
        "  - assert: [{type: equals, value: x}]\n"
        "  - vars: {q: 3}\n"
        "    assert: [{type: equals, value: x}]\n"
        "  - just-a-string\n"
        "  - description: kept\n"
        "    vars: {q: c}\n"
        "    assert: [{type: equals, value: z}]\n",
    )
    assert _load_script().main([str(source)]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {
        "id": "kept",
        "vars": {"q": "c"},
        "expected": "z",
    }
    assert captured.err.count("skipped test") == 5
    assert "not an equals assertion" in captured.err
    assert "exactly one assertion" in captured.err


def test_duplicate_descriptions_get_unique_ids(tmp_path: Path) -> None:
    source = _write(
        tmp_path,
        "tests:\n"
        "  - description: same\n"
        "    vars: {q: a}\n"
        "    assert: [{type: equals, value: x}]\n"
        "  - description: same\n"
        "    vars: {q: b}\n"
        "    assert: [{type: equals, value: y}]\n",
    )
    output = tmp_path / "cases.jsonl"
    assert _load_script().main([str(source), "-o", str(output)]) == 0
    ids = [json.loads(line)["id"] for line in output.read_text(encoding="utf-8").splitlines()]
    assert ids == ["same", "same-2"]
    assert len(load_cases(output, "cases.jsonl", require_expected=True)) == 2


@pytest.mark.parametrize(
    "text",
    ["prompts: []\n", "tests: not-a-list\n", "tests: [unclosed\n"],
)
def test_a_file_without_a_tests_list_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    source = _write(tmp_path, text)
    assert _load_script().main([str(source)]) == 1
    assert capsys.readouterr().err.startswith("error:")
