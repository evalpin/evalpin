"""Import isolation in a fresh interpreter.

The child process imports every ``evalpin`` module except ``evalpin.providers``
and its submodules, and ``evalpin.ui.screen``, which needs the extra ``ui``. Then it reports which network clients and which provider
modules are in ``sys.modules``. Both lists must be empty.

``socket`` is not asserted because the standard library (``email.utils``, used by
``importlib.metadata``) imports it. The static test in
``tests/unit/test_import_rules.py`` covers ``socket``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

SCRIPT = """
import importlib
import json
import pkgutil
import sys

WATCHED = (
    "httpx",
    "httpcore",
    "requests",
    "urllib3",
    "aiohttp",
    "openai",
    "anthropic",
    "litellm",
    "evalpin.providers",
    "textual",
)


def is_providers(name):
    return name == "evalpin.providers" or name.startswith("evalpin.providers.")


def import_all(package):
    imported = [package.__name__]
    for info in pkgutil.iter_modules(package.__path__, package.__name__ + "."):
        if is_providers(info.name) or info.name == "evalpin.ui.screen":
            continue
        module = importlib.import_module(info.name)
        if info.ispkg:
            imported.extend(import_all(module))
        else:
            imported.append(info.name)
    return imported


import evalpin

imported = import_all(evalpin)
loaded = sorted(
    name
    for name in sys.modules
    if any(name == w or name.startswith(w + ".") for w in WATCHED)
)
print(json.dumps({"imported": imported, "loaded": loaded}))
"""


def test_check_side_modules_do_not_load_a_network_client_or_the_providers() -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", SCRIPT],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert {"evalpin.messages", "evalpin.ui.start"} <= set(report["imported"])
    assert report["loaded"] == []


FAKE_SCRIPT = """
import json
import sys

import evalpin.providers
from evalpin.config import FakeProviderConfig
from evalpin.messages import Message, ProviderRequest

WATCHED = (
    "httpx",
    "httpcore",
    "requests",
    "urllib3",
    "aiohttp",
    "openai",
    "anthropic",
    "litellm",
)

provider = evalpin.providers.build_provider(
    FakeProviderConfig.model_validate({"type": "fake"}), environ={}
)
response = provider.complete(
    ProviderRequest(
        model="fake-1", messages=(Message("user", "hi"),), params={}, timeout_s=30.0
    )
)
loaded = sorted(
    name
    for name in sys.modules
    if any(name == w or name.startswith(w + ".") for w in WATCHED)
)
print(json.dumps({"text": response.text, "loaded": loaded}))
"""


def test_a_fake_only_record_run_does_not_load_an_http_client() -> None:
    """A fake-only record run must not load an HTTP client.

    So the openai-compatible module must be imported lazily inside ``build_provider``.
    """
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", FAKE_SCRIPT],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["text"] == "fake reply"
    assert report["loaded"] == []


RECORD_SCRIPT = """
import json
import sys
from decimal import Decimal
from pathlib import Path

from evalpin.run_record import run_record

providers_before = "evalpin.providers" in sys.modules
root = Path(sys.argv[1])
(root / "prompts").mkdir()
(root / "cases").mkdir()
(root / "evalpin.yaml").write_text(
    "version: 1\\nproviders:\\n  demo:\\n    type: fake\\nsuites:\\n"
    "  - name: s1\\n    provider: demo\\n    model: m-1\\n"
    "    prompt: prompts/s1.yaml\\n    cases: cases/s1.jsonl\\n"
    "    graders:\\n      - {id: g, type: exact}\\n",
    encoding="utf-8",
)
(root / "prompts" / "s1.yaml").write_text(
    "messages:\\n  - role: user\\n    content: 'hi {{ n }}'\\n", encoding="utf-8"
)
(root / "cases" / "s1.jsonl").write_text(
    '{"id": "c1", "vars": {"n": 1}, "expected": "x"}\\n', encoding="utf-8"
)
events = []
run_record(
    config=root / "evalpin.yaml",
    suites=(),
    max_cost=None,
    max_calls=None,
    environ={},
    emit=events.append,
)
WATCHED = (
    "httpx",
    "httpcore",
    "requests",
    "urllib3",
    "aiohttp",
    "openai",
    "anthropic",
    "litellm",
)
loaded = sorted(
    name
    for name in sys.modules
    if any(name == w or name.startswith(w + ".") for w in WATCHED)
)
calls = sum(type(event).__name__ == "CallDone" for event in events)
print(json.dumps({"calls": calls, "loaded": loaded, "providers_before": providers_before}))
"""


def test_run_record_with_a_fake_only_project_does_not_load_an_http_client(
    tmp_path: Path,
) -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", RECORD_SCRIPT, str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["providers_before"] is False
    assert report["calls"] == 1
    assert report["loaded"] == []
