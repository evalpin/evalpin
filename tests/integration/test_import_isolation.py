"""Import isolation in a fresh interpreter (03 section 5.4, layer 3).

The child process imports every ``evalpin`` module except ``evalpin.providers``
and its submodules. Then it reports which network clients and which provider
modules are in ``sys.modules``. Both lists must be empty.

``socket`` is not asserted because the standard library (``email.utils``, used by
``importlib.metadata``) imports it. The static test in
``tests/unit/test_import_rules.py`` covers ``socket``.
"""

from __future__ import annotations

import json
import subprocess
import sys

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
)


def is_providers(name):
    return name == "evalpin.providers" or name.startswith("evalpin.providers.")


def import_all(package):
    imported = [package.__name__]
    for info in pkgutil.iter_modules(package.__path__, package.__name__ + "."):
        if is_providers(info.name):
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
    assert "evalpin.messages" in report["imported"]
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

provider = evalpin.providers.build_provider(FakeProviderConfig.model_validate({"type": "fake"}))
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
