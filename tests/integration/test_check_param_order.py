"""``check`` finds a new order of keys inside a param, for example in a JSON schema (#8, #17).

A model can follow the order of the properties. So the replies of the old order are no evidence
for the new order. The expected lines are written by hand.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from evalpin.errors import Findings, exit_code
from evalpin.run_check import run_check
from evalpin.run_record import run_record

if TYPE_CHECKING:
    from pathlib import Path

REASONING = "              reasoning: {type: string}\n"
ANSWER = "              answer: {type: string}\n"
CONFIG = f"""\
version: 1
providers:
  demo: {{type: fake, default_reply: "ok"}}
suites:
  - name: qa
    provider: demo
    model: fake-1
    params:
      max_tokens: 50
      response_format:
        type: json_schema
        json_schema:
          schema:
            type: object
            properties:
{REASONING}{ANSWER}    prompt: prompt.yaml
    cases: cases.jsonl
    graders:
      - {{id: exact-answer, type: exact, gate: {{min: 1.0}}}}
"""


def recorded(root: Path) -> Path:
    (root / "prompt.yaml").write_text("messages: [{role: user, content: hi}]\n", encoding="utf-8")
    (root / "cases.jsonl").write_text('{"id": "c-1", "vars": {}, "expected": "ok"}\n')
    config = root / "evalpin.yaml"
    config.write_text(CONFIG, encoding="utf-8")
    record(config)
    return config


def record(config: Path) -> None:
    run_record(
        config=config,
        suites=(),
        max_cost=None,
        max_calls=None,
        emit=lambda _event: None,
        environ={},
    )


def check(config: Path) -> tuple[Findings, list[str]]:
    lines: list[str] = []
    findings = run_check(
        config=config, suites=(), base_ref=None, report_md=None, emit=lines.append, environ={}
    )
    return findings, lines


def test_a_new_order_of_schema_properties_is_stale(tmp_path: Path) -> None:
    config = recorded(tmp_path)
    assert exit_code(check(config)[0]) == 0

    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace(REASONING + ANSWER, ANSWER + REASONING), encoding="utf-8")
    findings, lines = check(config)
    assert exit_code(findings) == 3
    start = lines.index("  stale    qa/c-1")
    schema = '{"type":"json_schema","json_schema":{"schema":{"type":"object","properties":{'
    assert lines[start + 1 : start + 6] == [
        "           The request changed. - is in the recording, + is now.",
        "",
        "           params.response_format (order of keys)",
        "           - " + schema + '"reasoning":{"type":"string"},"answer":{"type":"string"}}}}}',
        "           + " + schema + '"answer":{"type":"string"},"reasoning":{"type":"string"}}}}}',
    ]

    record(config)
    assert exit_code(check(config)[0]) == 0
    data = json.loads((tmp_path / ".evalpin/recordings/qa/c-1.json").read_bytes())
    assert data["key_material"]["object_params"]["response_format"] == (
        schema + '"answer":{"type":"string"},"reasoning":{"type":"string"}}}}}'
    )


def test_a_new_order_of_the_params_is_fresh(tmp_path: Path) -> None:
    config = recorded(tmp_path)
    text = config.read_text(encoding="utf-8")
    moved = text.replace("      max_tokens: 50\n", "").replace(
        "    prompt:", "      max_tokens: 50\n    prompt:"
    )
    assert moved != text
    config.write_text(moved, encoding="utf-8")
    assert exit_code(check(config)[0]) == 0
