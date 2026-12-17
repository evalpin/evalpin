"""The rendered text is equal in two processes (03 section 7.1).

Two renders in one process can agree by accident: a memory address or a hash order can stay
the same. So each render runs in its own interpreter, with its own hash seed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

SCRIPT = """
import json, sys
from evalpin.render import make_environment

env = make_environment()
variables = {"d": {"k": 1, "a": [2]}, "xs": ["b", "a", "b"], "n": 1.5, "s": "Gr\\u00fc\\u00dfe"}
results = []
for template in json.load(sys.stdin):
    try:
        results.append(["text", env.from_string(template).render(variables)])
    except Exception as exc:
        results.append(["error", f"{type(exc).__name__}: {exc}"])
json.dump(results, sys.stdout)
"""

GOOD = [
    "{{ s | upper }} {{ n }} {{ d }}",
    "{% for k, v in d | dictsort %}{{ k }}={{ v }};{% endfor %}",
    "{{ xs | unique | join(',') }}",
    "{{ xs | map('upper') | list }}",
    "{{ xs | groupby('0') }}",
    "{{ d | tojson }}{{ d | pprint }}{{ d | xmlattr }}",
    "{{ '%s' | format(d.items()) }}",
    "{{ '' ~ range(3) ~ dict(a=1) ~ namespace(a=1) }}",
    "{% for x in xs %}{{ '' ~ loop }}{% endfor %}",
    "{% macro m(a) %}{{ a }}{% endmacro %}{{ '' ~ m ~ self }}{{ m(1) }}",
]
BAD = [
    "{{ d.keys }}",
    "{{ '%s' | format(d.keys) }}",
    "{{ d.items | string }}",
    "{{ d.keys | pprint }}",
    "{{ 'x' ~ (xs | map('upper')) }}",
    "{{ 'x' ~ (xs | reverse) }}",
    "{{ [xs | batch(2)] | string }}",
    "{% for x in xs %}{{ '' ~ loop.cycle }}{% endfor %}",
    "{% block b %}{% endblock %}{{ '' ~ self.b }}",
    "{{ '' ~ range }}",
    "{{ '' ~ namespace(f=d.keys) }}",
]


def render_in_child(seed: str) -> list[list[str]]:
    result = subprocess.run(  # noqa: S603 - fixed command, no user input
        [sys.executable, "-c", SCRIPT],
        input=json.dumps(GOOD + BAD),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
        env={**os.environ, "PYTHONHASHSEED": seed},
    )
    rendered: list[list[str]] = json.loads(result.stdout)
    return rendered


def test_two_processes_render_the_same_text() -> None:
    first = render_in_child("1")
    assert first == render_in_child("2")
    assert [kind for kind, _ in first] == ["text"] * len(GOOD) + ["error"] * len(BAD)
    for _, text in first:
        assert " at 0x" not in text
