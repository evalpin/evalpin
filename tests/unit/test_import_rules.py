"""Static import rules: ``check`` code cannot import a network module or the providers.

These tests parse every ``*.py`` file of the installed ``evalpin`` package with
``ast``. They never import the modules, and they scan the whole package, so a
module that another developer adds later falls under the rules at once.

Rules:

1. No module imports a network module at run time. The only exception is
   ``evalpin.providers.openai_compat``, which may import ``httpx``.
2. Only ``evalpin.run_record`` may import ``evalpin.providers`` from outside the
   package, and only inside a function body.
3. ``evalpin.messages`` imports nothing from ``evalpin``.
4. No module outside ``evalpin.providers`` calls ``__import__`` or ``import_module``
   with an argument that is not a string literal (record name ``<dynamic>``).
5. Only ``evalpin.ui.screen`` imports Textual. Only a function of ``evalpin.ui.start`` imports
   ``evalpin.ui.screen``, and only a function of ``evalpin.cli`` imports ``evalpin.ui.start``.

``exec`` and ``eval`` are already banned by the ruff ``S`` rules (S102, S307) in
``pyproject.toml``, so this test does not scan them.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import evalpin

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

# Network modules, plus the clients and SDKs that the project bans by decision (no provider
# SDKs, no LiteLLM).
NETWORK_MODULES = (
    "httpx",
    "httpcore",
    "socket",
    "ssl",
    "urllib.request",
    "http.client",
    "requests",
    "urllib3",
    "aiohttp",
    "websockets",
    "ftplib",
    "smtplib",
    "xmlrpc.client",
    "openai",
    "anthropic",
    "litellm",
)
DYNAMIC = "<dynamic>"
HTTPX_ALLOWED_IN = "evalpin.providers.openai_compat"
PROVIDERS = "evalpin.providers"
RUN_RECORD = "evalpin.run_record"
MESSAGES = "evalpin.messages"
SCREEN = "evalpin.ui.screen"
# A module, the only module that may import it, and whether the import may be at the top.
APP_IMPORTS = (
    ("textual", SCREEN, True),
    (SCREEN, "evalpin.ui.start", False),
    ("evalpin.ui", "evalpin.cli", False),
)


@dataclass(frozen=True)
class ImportRecord:
    """One import found in a source file."""

    name: str
    line: int
    runtime: bool
    top_level: bool


type ImportMap = Mapping[str, Sequence[ImportRecord]]


def _is_type_checking(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return (
        isinstance(test, ast.Attribute)
        and test.attr == "TYPE_CHECKING"
        and isinstance(test.value, ast.Name)
        and test.value.id == "typing"
    )


class _ImportCollector(ast.NodeVisitor):
    def __init__(self, module: str, *, is_package: bool) -> None:
        self.package = module if is_package else module.rpartition(".")[0]
        self.records: list[ImportRecord] = []
        self.runtime = True
        self.top_level = True
        self.importlib_names: set[str] = {"importlib"}
        self.import_module_names: set[str] = {"import_module"}

    def collect_aliases(self, tree: ast.AST) -> None:
        """Collect names bound to ``importlib`` and to ``importlib.import_module``."""
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname and alias.name == "importlib":
                        self.importlib_names.add(alias.asname)
            elif isinstance(node, ast.ImportFrom) and node.module == "importlib" and not node.level:
                for alias in node.names:
                    if alias.name == "import_module":
                        self.import_module_names.add(alias.asname or alias.name)

    def _add(self, name: str, line: int) -> None:
        self.records.append(ImportRecord(name, line, self.runtime, self.top_level))

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._add(alias.name, node.lineno)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:
            parts = self.package.split(".") if self.package else []
            keep = len(parts) - (node.level - 1)
            if keep < 1:
                return  # the import goes above the top package: not resolvable
            base = ".".join(parts[:keep])
            if node.module:
                base = f"{base}.{node.module}"
        else:
            base = node.module or ""
        self._add(base, node.lineno)
        for alias in node.names:
            if alias.name != "*":
                self._add(f"{base}.{alias.name}", node.lineno)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        dynamic = (
            isinstance(func, ast.Name)
            and (func.id == "__import__" or func.id in self.import_module_names)
        ) or (
            isinstance(func, ast.Attribute)
            and func.attr == "import_module"
            and isinstance(func.value, ast.Name)
            and func.value.id in self.importlib_names
        )
        if dynamic:
            first = node.args[0] if node.args else None
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                self._add(DYNAMIC, node.lineno)
            elif not first.value.startswith("."):
                self._add(first.value, node.lineno)
        self.generic_visit(node)

    def visit_If(self, node: ast.If) -> None:
        if not _is_type_checking(node.test):
            self.generic_visit(node)
            return
        previous = self.runtime
        self.runtime = False
        for child in node.body:
            self.visit(child)
        self.runtime = previous
        for child in node.orelse:
            self.visit(child)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        # Decorators, defaults and annotations run at import time: visit them with the
        # current ``top_level`` value. Only the body is not top level.
        for decorator in node.decorator_list:
            self.visit(decorator)
        self.visit(node.args)
        if node.returns is not None:
            self.visit(node.returns)
        previous = self.top_level
        self.top_level = False
        for child in node.body:
            self.visit(child)
        self.top_level = previous

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)


def parse_imports(source: str, module: str, *, is_package: bool = False) -> list[ImportRecord]:
    """Return the imports of one source file, with absolute dotted names."""
    collector = _ImportCollector(module, is_package=is_package)
    tree = ast.parse(source)
    collector.collect_aliases(tree)
    collector.visit(tree)
    return collector.records


def _matches(name: str, banned: str) -> bool:
    return name == banned or name.startswith(banned + ".")


def _in_providers(module: str) -> bool:
    return _matches(module, PROVIDERS)


def _lines(found: dict[tuple[str, int], str]) -> list[str]:
    return [f"{module}:{line} imports {name}" for (module, line), name in sorted(found.items())]


def _keep_shortest(found: dict[tuple[str, int], str], module: str, line: int, name: str) -> None:
    key = (module, line)
    if key not in found or len(name) < len(found[key]):
        found[key] = name


def network_violations(modules: ImportMap) -> list[str]:
    """Rule 1: runtime imports of a network module."""
    found: set[tuple[str, int, str]] = set()
    for module, records in modules.items():
        for record in records:
            if not record.runtime:
                continue
            for banned in NETWORK_MODULES:
                if not _matches(record.name, banned):
                    continue
                if module == HTTPX_ALLOWED_IN and banned == "httpx":
                    continue
                found.add((module, record.line, banned))
    return [f"{module}:{line} imports {name}" for module, line, name in sorted(found)]


def provider_import_violations(modules: ImportMap) -> list[str]:
    """Rule 2: runtime imports of ``evalpin.providers`` from outside it."""
    found: dict[tuple[str, int], str] = {}
    for module, records in modules.items():
        if _in_providers(module):
            continue
        for record in records:
            if not record.runtime or not _matches(record.name, PROVIDERS):
                continue
            if module == RUN_RECORD and not record.top_level:
                continue
            _keep_shortest(found, module, record.line, record.name)
    return _lines(found)


def messages_violations(modules: ImportMap) -> list[str]:
    """Rule 3: ``evalpin.messages`` imports nothing from ``evalpin`` (any import)."""
    found: dict[tuple[str, int], str] = {}
    for record in modules.get(MESSAGES, ()):
        if _matches(record.name, "evalpin"):
            _keep_shortest(found, MESSAGES, record.line, record.name)
    return _lines(found)


def dynamic_import_violations(modules: ImportMap) -> list[str]:
    """Rule 4: runtime dynamic imports with a non-literal name, outside the providers."""
    found: set[tuple[str, int]] = set()
    for module, records in modules.items():
        if _in_providers(module):
            continue
        found.update((module, r.line) for r in records if r.runtime and r.name == DYNAMIC)
    return [f"{module}:{line} has a dynamic import" for module, line in sorted(found)]


def app_import_violations(modules: ImportMap) -> list[str]:
    """Rule 5: runtime imports of the app from a wrong place."""
    found: dict[tuple[str, int], str] = {}
    for module, records in modules.items():
        for record in records:
            for banned, allowed_in, at_the_top in APP_IMPORTS:
                if not record.runtime or not _matches(record.name, banned):
                    continue
                if banned == "evalpin.ui" and _matches(module, banned):
                    break  # the modules of the app can use each other
                if module == allowed_in and (at_the_top or not record.top_level):
                    break
                _keep_shortest(found, module, record.line, record.name)
                break
    return _lines(found)


def _module_name(path: Path, root: Path) -> tuple[str, bool]:
    parts = list(path.relative_to(root.parent).with_suffix("").parts)
    is_package = parts[-1] == "__init__"
    if is_package:
        parts.pop()
    return ".".join(parts), is_package


def scan_package(root: Path) -> dict[str, list[ImportRecord]]:
    """Parse every ``*.py`` file under ``root`` and map module name to imports."""
    modules: dict[str, list[ImportRecord]] = {}
    for path in sorted(root.rglob("*.py")):
        name, is_package = _module_name(path, root)
        modules[name] = parse_imports(path.read_text(encoding="utf-8"), name, is_package=is_package)
    return modules


def _scan(sources: dict[str, str]) -> dict[str, list[ImportRecord]]:
    return {name: parse_imports(source, name) for name, source in sources.items()}


# ------------------------------------------------------------------ real package


@pytest.fixture(scope="module")
def package_imports() -> dict[str, list[ImportRecord]]:
    return scan_package(Path(evalpin.__file__).parent)


def test_scan_finds_the_package_and_its_known_modules(
    package_imports: dict[str, list[ImportRecord]],
) -> None:
    assert {"evalpin", "evalpin.messages"} <= set(package_imports)


def test_no_module_imports_a_network_module_except_httpx_in_openai_compat(
    package_imports: dict[str, list[ImportRecord]],
) -> None:
    violations = network_violations(package_imports)
    assert not violations, "network imports:\n" + "\n".join(violations)


def test_only_run_record_imports_the_providers_and_only_inside_a_function(
    package_imports: dict[str, list[ImportRecord]],
) -> None:
    violations = provider_import_violations(package_imports)
    assert not violations, "provider imports:\n" + "\n".join(violations)


def test_no_module_outside_providers_has_a_dynamic_import(
    package_imports: dict[str, list[ImportRecord]],
) -> None:
    violations = dynamic_import_violations(package_imports)
    assert not violations, "dynamic imports:\n" + "\n".join(violations)


def test_only_the_screen_imports_textual_and_only_a_function_loads_the_screen(
    package_imports: dict[str, list[ImportRecord]],
) -> None:
    assert SCREEN in package_imports
    violations = app_import_violations(package_imports)
    assert not violations, "imports of the app:\n" + "\n".join(violations)


@pytest.mark.parametrize(
    ("module", "source", "problem"),
    [
        (SCREEN, "from textual.app import App", None),
        ("evalpin.ui.start", "def f():\n    from evalpin.ui.screen import show", None),
        ("evalpin.cli", "def f():\n    from evalpin.ui.start import run_ui", None),
        (SCREEN, "from evalpin.ui.start import run_ui", None),
        ("evalpin.ui.start", "def f():\n    import textual", "textual"),
        ("evalpin.ui.start", "from evalpin.ui.screen import show", "evalpin.ui.screen"),
        ("evalpin.cli", "from evalpin.ui.start import run_ui", "evalpin.ui.start"),
        ("evalpin.cli", "def f():\n    from evalpin.ui import screen", "evalpin.ui.screen"),
        ("evalpin.run_check", "def f():\n    import evalpin.ui.start", "evalpin.ui.start"),
    ],
)
def test_the_rule_for_the_app_finds_a_wrong_import(
    module: str, source: str, problem: str | None
) -> None:
    line = 2 if source.startswith("def") else 1
    expected = [] if problem is None else [f"{module}:{line} imports {problem}"]
    assert app_import_violations(_scan({module: source})) == expected


def test_messages_imports_nothing_from_evalpin(
    package_imports: dict[str, list[ImportRecord]],
) -> None:
    violations = messages_violations(package_imports)
    assert not violations, "messages imports evalpin:\n" + "\n".join(violations)


# ------------------------------------------------------------------ helper self-tests


@pytest.mark.parametrize(
    ("source", "module", "is_package", "expected"),
    [
        ("import socket", "evalpin.x", False, {"socket"}),
        ("import a.b.c", "evalpin.x", False, {"a.b.c"}),
        ("import urllib.request as r", "evalpin.x", False, {"urllib.request"}),
        ("import os, sys", "evalpin.x", False, {"os", "sys"}),
        ("from http import client", "evalpin.x", False, {"http", "http.client"}),
        ("from urllib import request", "evalpin.x", False, {"urllib", "urllib.request"}),
        ("from evalpin import providers", "evalpin.x", False, {"evalpin", "evalpin.providers"}),
        ("from httpx import Client", "evalpin.x", False, {"httpx", "httpx.Client"}),
        ("from x import *", "evalpin.x", False, {"x"}),
        ("from . import providers", "evalpin.run_check", False, {"evalpin", "evalpin.providers"}),
        (
            "from ..providers import fake",
            "evalpin.graders.x",
            False,
            {"evalpin.providers", "evalpin.providers.fake"},
        ),
        (
            "from . import y",
            "evalpin.providers",
            True,
            {"evalpin.providers", "evalpin.providers.y"},
        ),
        (
            "from .y import z",
            "evalpin.providers",
            True,
            {"evalpin.providers.y", "evalpin.providers.y.z"},
        ),
        (
            "from .y import z",
            "evalpin.providers.fake",
            False,
            {"evalpin.providers.y", "evalpin.providers.y.z"},
        ),
        ("from .. import y", "evalpin.providers", True, {"evalpin", "evalpin.y"}),
        ("from ... import y", "evalpin.x", False, set()),
        (
            'import importlib\nimportlib.import_module("socket")',
            "evalpin.x",
            False,
            {"importlib", "socket"},
        ),
        ('__import__("httpx")', "evalpin.x", False, {"httpx"}),
        (
            'from importlib import import_module\nimport_module("ssl")',
            "evalpin.x",
            False,
            {"importlib", "importlib.import_module", "ssl"},
        ),
        (
            "import importlib\nimportlib.import_module(name)",
            "evalpin.x",
            False,
            {"importlib", DYNAMIC},
        ),
        (
            'import importlib as il\nil.import_module("socket")',
            "evalpin.x",
            False,
            {"importlib", "socket"},
        ),
        (
            'from importlib import import_module as im\nim("ssl")',
            "evalpin.x",
            False,
            {"importlib", "importlib.import_module", "ssl"},
        ),
        ('__import__("so" + "cket")', "evalpin.x", False, {DYNAMIC}),
        ("__import__()", "evalpin.x", False, {DYNAMIC}),
        ('def f(x=__import__("socket")): ...', "evalpin.x", False, {"socket"}),
        (
            'import importlib\nimportlib.import_module(".x", "evalpin")',
            "evalpin.x",
            False,
            {"importlib"},
        ),
    ],
)
def test_parse_imports_returns_absolute_names(
    source: str, module: str, is_package: bool, expected: set[str]
) -> None:
    names = {r.name for r in parse_imports(source, module, is_package=is_package)}
    assert names == expected


def _flags(source: str) -> dict[str, tuple[bool, bool]]:
    return {r.name: (r.runtime, r.top_level) for r in parse_imports(source, "evalpin.x")}


@pytest.mark.parametrize(
    ("source", "runtime", "top_level"),
    [
        ("import m", True, True),
        ("if TYPE_CHECKING:\n    import m", False, True),
        ("if typing.TYPE_CHECKING:\n    import m", False, True),
        ("if TYPE_CHECKING:\n    pass\nelse:\n    import m", True, True),
        ("if typing.TYPE_CHECKING:\n    pass\nelse:\n    import m", True, True),
        ("if TYPE_CHECKING:\n    pass\nelif other:\n    import m", True, True),
        ("if other:\n    import m", True, True),
        ("def f():\n    import m", True, False),
        ("async def f():\n    import m", True, False),
        ("class C:\n    def f(self):\n        import m", True, False),
        ("class C:\n    import m", True, True),
        ("def f():\n    if TYPE_CHECKING:\n        import m", False, False),
        ("if TYPE_CHECKING:\n    def f():\n        import m", False, False),
        ("def f():\n    pass\nimport m", True, True),
        ('def f(x=__import__("m")): ...', True, True),
        ('def f(*, x=__import__("m")): ...', True, True),
        ('def f(x=1, *, y=__import__("m")): ...', True, True),
        ('@__import__("m")\ndef f(): ...', True, True),
        ('def f(x: __import__("m")): ...', True, True),
        ('def f() -> __import__("m"): ...', True, True),
        ('def f(x=1):\n    __import__("m")', True, False),
        ('class C:\n    def f(self, x=__import__("m")): ...', True, True),
        ('def g():\n    def f(x=__import__("m")): ...', True, False),
    ],
)
def test_parse_imports_sets_runtime_and_top_level(
    source: str, *, runtime: bool, top_level: bool
) -> None:
    assert _flags(source)["m"] == (runtime, top_level)


def test_parse_imports_reports_line_numbers() -> None:
    records = parse_imports("import a\n\nimport b", "evalpin.x")
    assert [(r.name, r.line) for r in records] == [("a", 1), ("b", 3)]


# ------------------------------------------------------------------ rule self-tests


@pytest.mark.parametrize(
    "source",
    [
        "import socket",
        "import ssl",
        "import httpx",
        "import httpcore",
        "import requests",
        "import requests.adapters",
        "import urllib3",
        "import aiohttp",
        "import websockets",
        "import ftplib",
        "import smtplib",
        "import xmlrpc.client",
        "from xmlrpc import client",
        "import openai",
        "from anthropic import Anthropic",
        "import litellm",
        "import urllib.request as r",
        "from urllib import request",
        "from urllib.request import urlopen",
        "import http.client",
        "from http import client",
        "from socket import create_connection",
        'import importlib\nimportlib.import_module("socket")',
        '__import__("httpx")',
        'import importlib as il\nil.import_module("socket")',
        'from importlib import import_module as im\nim("ssl")',
        'def f(x=__import__("socket")): ...',
        "def f():\n    import socket",
        "if TYPE_CHECKING:\n    pass\nelse:\n    import socket",
    ],
)
def test_rule_network_flags_a_banned_import(source: str) -> None:
    violations = network_violations(_scan({"evalpin.config": source}))
    assert violations
    assert all(v.startswith("evalpin.config:") for v in violations)


@pytest.mark.parametrize(
    "source",
    [
        "import os",
        "import urllib.parse",
        "from urllib import parse",
        "from http import HTTPStatus",
        "import socketserver",
        "import asyncio",
        "import xmlrpc.server",
        "import openai_like",
        "import httpx_extra",
        "if TYPE_CHECKING:\n    import httpx",
        "if typing.TYPE_CHECKING:\n    import socket",
    ],
)
def test_rule_network_allows_other_and_type_checking_imports(source: str) -> None:
    assert network_violations(_scan({"evalpin.config": source})) == []


def test_rule_network_message_names_module_line_and_name() -> None:
    violations = network_violations(_scan({"evalpin.config": "import os\nimport socket"}))
    assert violations == ["evalpin.config:2 imports socket"]


def test_rule_network_allows_httpx_only_in_openai_compat() -> None:
    allowed = _scan({"evalpin.providers.openai_compat": "import httpx\nfrom httpx import Client"})
    assert network_violations(allowed) == []
    other = _scan({"evalpin.providers.openai_compat": "import httpx\nimport socket"})
    assert network_violations(other) == ["evalpin.providers.openai_compat:2 imports socket"]
    elsewhere = _scan({"evalpin.providers.fake": "import httpx"})
    assert network_violations(elsewhere) == ["evalpin.providers.fake:1 imports httpx"]
    config = _scan({"evalpin.config": "import httpx"})
    assert network_violations(config) == ["evalpin.config:1 imports httpx"]


@pytest.mark.parametrize(
    "source",
    [
        '__import__("so" + "cket")',
        "__import__(name)",
        "import importlib\nimportlib.import_module(name)",
        'import importlib as il\nil.import_module("so" + "cket")',
        "from importlib import import_module as im\nim(name)",
        "from importlib import import_module\nimport_module(name)",
        "def f():\n    __import__(name)",
        "def f(x=__import__(name)): ...",
    ],
)
def test_rule_dynamic_flags_a_non_literal_name(source: str) -> None:
    violations = dynamic_import_violations(_scan({"evalpin.config": source}))
    assert len(violations) == 1, source
    assert violations[0].startswith("evalpin.config:")


@pytest.mark.parametrize(
    "source",
    [
        '__import__("os")',
        'import importlib\nimportlib.import_module("json")',
        'import importlib as il\nil.import_module("json")',
        'from importlib import import_module as im\nim("json")',
        "if TYPE_CHECKING:\n    __import__(name)",
        "other.import_module(name)",
    ],
)
def test_rule_dynamic_allows_literals_and_type_checking(source: str) -> None:
    assert dynamic_import_violations(_scan({"evalpin.config": source})) == []


def test_rule_dynamic_allows_the_providers_package() -> None:
    modules = _scan({"evalpin.providers": "__import__(name)", "evalpin.providers.x": "f(x)"})
    assert dynamic_import_violations(modules) == []
    other = _scan({"evalpin.run_record": "def f():\n    __import__(name)"})
    assert dynamic_import_violations(other) == ["evalpin.run_record:2 has a dynamic import"]


def test_rule_providers_flags_check_side_modules() -> None:
    for source in (
        "import evalpin.providers",
        "from evalpin import providers",
        "from evalpin.providers import fake",
        "from . import providers",
        "from .providers.fake import FakeProvider",
        'import importlib\nimportlib.import_module("evalpin.providers.fake")',
    ):
        violations = provider_import_violations(_scan({"evalpin.run_check": source}))
        assert len(violations) == 1, source
        assert violations[0].startswith("evalpin.run_check:")


def test_rule_providers_allows_run_record_only_inside_a_function() -> None:
    top = _scan({"evalpin.run_record": "from evalpin.providers import fake"})
    assert provider_import_violations(top) == ["evalpin.run_record:1 imports evalpin.providers"]
    in_class = _scan({"evalpin.run_record": "class C:\n    import evalpin.providers"})
    assert provider_import_violations(in_class) == [
        "evalpin.run_record:2 imports evalpin.providers"
    ]
    inside = _scan({"evalpin.run_record": "def f():\n    from evalpin.providers import fake"})
    assert provider_import_violations(inside) == []
    inside_async = _scan({"evalpin.run_record": "async def f():\n    import evalpin.providers"})
    assert provider_import_violations(inside_async) == []


def test_rule_providers_ignores_type_checking_and_the_package_itself() -> None:
    guarded = _scan({"evalpin.cli": "if TYPE_CHECKING:\n    from evalpin import providers"})
    assert provider_import_violations(guarded) == []
    inner = {
        "evalpin.providers": parse_imports(
            "from . import fake", "evalpin.providers", is_package=True
        ),
        "evalpin.providers.fake": parse_imports("from .base import X", "evalpin.providers.fake"),
        "evalpin.providers.openai_compat": parse_imports(
            "from evalpin.providers import fake", "evalpin.providers.openai_compat"
        ),
    }
    assert provider_import_violations(inner) == []


def test_rule_providers_does_not_flag_similar_names() -> None:
    modules = _scan({"evalpin.cli": "import evalpin.providers_extra\nimport evalpin.messages"})
    assert provider_import_violations(modules) == []


@pytest.mark.parametrize(
    "source",
    [
        "import evalpin",
        "import evalpin.config",
        "from evalpin import config",
        "from evalpin.config import Config",
        "from . import config",
        "from .config import Config",
        "if TYPE_CHECKING:\n    from evalpin import config",
        "def f():\n    import evalpin.config",
        'import importlib\nimportlib.import_module("evalpin.config")',
    ],
)
def test_rule_messages_flags_any_evalpin_import(source: str) -> None:
    violations = messages_violations(_scan({"evalpin.messages": source}))
    assert len(violations) == 1, source
    assert violations[0].startswith("evalpin.messages:")


def test_rule_messages_allows_standard_library_imports_and_ignores_other_modules() -> None:
    clean = _scan({"evalpin.messages": "from dataclasses import dataclass\nimport evalpinx"})
    assert messages_violations(clean) == []
    other = _scan({"evalpin.config": "import evalpin.messages"})
    assert messages_violations(other) == []
    assert messages_violations({}) == []


def test_scan_package_maps_paths_to_module_names(tmp_path: Path) -> None:
    root = tmp_path / "evalpin"
    (root / "providers").mkdir(parents=True)
    (root / "__init__.py").write_text("", encoding="utf-8")
    (root / "run_check.py").write_text("from . import providers\n", encoding="utf-8")
    (root / "providers" / "__init__.py").write_text("from . import y\n", encoding="utf-8")
    (root / "providers" / "fake.py").write_text("import httpx\n", encoding="utf-8")
    modules = scan_package(root)
    assert set(modules) == {
        "evalpin",
        "evalpin.run_check",
        "evalpin.providers",
        "evalpin.providers.fake",
    }
    assert provider_import_violations(modules) == ["evalpin.run_check:1 imports evalpin.providers"]
    assert network_violations(modules) == ["evalpin.providers.fake:1 imports httpx"]
    assert "evalpin.providers.y" in {r.name for r in modules["evalpin.providers"]}
