"""Convert simple promptfoo tests to an evalpin cases file.

Only a test with a ``vars`` mapping and one ``equals`` assertion converts.
The script reports each other test on stderr and skips it. It reads the
input with ``yaml.safe_load``, so a YAML file cannot build Python objects.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml


def _case_id(test: dict[str, Any], fallback: str, used: set[str]) -> str:
    description = test.get("description")
    base = description.strip() if isinstance(description, str) and description.strip() else fallback
    case_id = base
    suffix = 2
    while case_id in used:
        case_id = f"{base}-{suffix}"
        suffix += 1
    used.add(case_id)
    return case_id


def _convert_one(test: object, fallback: str, used: set[str]) -> dict[str, Any] | str:
    if not isinstance(test, dict):
        return "the test is not a mapping"
    variables = test.get("vars")
    if not isinstance(variables, dict) or not variables:
        return "the test has no vars mapping"
    if not all(isinstance(key, str) and isinstance(value, str) for key, value in variables.items()):
        return "the vars keys and values must be strings"
    assertions = test.get("assert")
    if not isinstance(assertions, list) or len(assertions) != 1:
        return "the test must have exactly one assertion"
    assertion = assertions[0]
    if not isinstance(assertion, dict) or assertion.get("type") != "equals":
        return "the assertion is not an equals assertion"
    expected = assertion.get("value")
    if not isinstance(expected, str):
        return "the equals value is not a string"
    return {
        "id": _case_id(test, fallback, used),
        "vars": dict(variables),
        "expected": expected,
    }


def convert(tests: object) -> tuple[list[dict[str, Any]], list[str]]:
    """Return the converted cases and one skip reason for each other test."""
    if not isinstance(tests, list):
        msg = "the top-level tests value must be a list"
        raise TypeError(msg)
    cases: list[dict[str, Any]] = []
    skipped: list[str] = []
    used: set[str] = set()
    for index, test in enumerate(tests, start=1):
        result = _convert_one(test, f"case-{len(cases) + 1}", used)
        if isinstance(result, str):
            skipped.append(f"test {index}: {result}")
        else:
            cases.append(result)
    return cases, skipped


def main(argv: list[str] | None = None) -> int:
    """Convert one promptfoo YAML file and return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="the promptfoo YAML file")
    parser.add_argument("-o", "--output", type=Path, help="write JSONL here instead of stdout")
    args = parser.parse_args(argv)
    try:
        data = yaml.safe_load(args.input.read_text(encoding="utf-8"))
    except OSError as error:
        sys.stderr.write(f"error: cannot read {args.input}: {error}\n")
        return 1
    except yaml.YAMLError as error:
        sys.stderr.write(f"error: {args.input} is not valid YAML: {error}\n")
        return 1
    if not isinstance(data, dict) or "tests" not in data:
        sys.stderr.write(f"error: {args.input} has no top-level tests list\n")
        return 1
    try:
        cases, skipped = convert(data["tests"])
    except TypeError as error:
        sys.stderr.write(f"error: {args.input}: {error}\n")
        return 1
    for reason in skipped:
        sys.stderr.write(f"skipped {reason}\n")
    text = "".join(f"{json.dumps(case, ensure_ascii=False)}\n" for case in cases)
    if args.output is None:
        sys.stdout.write(text)
        return 0
    try:
        args.output.write_text(text, encoding="utf-8")
    except OSError as error:
        sys.stderr.write(f"error: cannot write {args.output}: {error}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
