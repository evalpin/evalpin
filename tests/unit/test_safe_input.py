"""Tests for EG-040: no symbolic link under .evalpin/ is followed, and the template sandbox.

A fork pull request can plant a symbolic link under ``.evalpin/``. ``record`` runs on a
maintainer machine. So no read or write may leave ``.evalpin/``.
"""

from __future__ import annotations

import errno
import json
import os
import socket
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from evalpin import paths
from evalpin.config import (
    Case,
    PromptTemplate,
    SuiteConfig,
    SuiteFiles,
)
from evalpin.errors import ConfigError
from evalpin.keys import request_key
from evalpin.messages import JsonValue, ProviderResponse
from evalpin.paths import (
    DATA_DIR,
    atomic_write_bytes,
    read_bytes_nofollow,
    recording_path,
    refuse_symlinks,
)
from evalpin.recordings import (
    Missing,
    Stale,
    classify,
    find_orphans,
    make_recording,
    read_recording,
    recording_bytes,
)
from evalpin.render import make_environment, normalize, render_suite

VECTORS = Path(__file__).parent.parent / "vectors" / "request_key_v1.json"

CAN_LINK = hasattr(os, "symlink")
needs_symlink = pytest.mark.skipif(not CAN_LINK, reason="no symbolic links on this platform")
LINK_PROBLEM = (
    "is a symbolic link. evalpin does not follow symbolic links under .evalpin/. "
    "Replace the link with the real file or folder."
)


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise AssertionError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


@pytest.fixture(params=["O_NOFOLLOW", "compare"])
def each_open(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the test with the open function of Linux and macOS, and with the one of Windows."""
    if request.param == "compare":
        monkeypatch.setattr(paths, "_NO_FOLLOW", 0)


def material() -> dict[str, JsonValue]:
    data = json.loads(VECTORS.read_text(encoding="utf-8"))
    for entry in data["vectors"]:
        if entry["name"] == "completion-basic":
            return cast("dict[str, JsonValue]", entry["key_material"])
    pytest.fail("vector completion-basic not found")


def valid_bytes(text: str = "SECRET-OUTSIDE") -> bytes:
    response = ProviderResponse(text=text, usage=None, finish_reason="stop", model="m", raw={})
    return recording_bytes(make_recording(material(), response, Decimal(0)))


def key_of_material() -> str:
    return request_key(material())


def assert_link_error(error: ConfigError, link: Path) -> None:
    assert error.exit_code == 2
    (issue,) = error.issues
    assert issue.file == link.as_posix()
    assert issue.path == ""
    assert issue.problem == LINK_PROBLEM
    assert str(error) == f"error: {link.as_posix()}: {LINK_PROBLEM}"


def make_outside(tmp_path: Path) -> Path:
    """Return a folder outside the project. It holds a valid recording ``q-1.json``."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "q-1.json").write_bytes(valid_bytes())
    return outside


# --- reads through a link ---


@needs_symlink
def test_data_dir_link_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    outside = tmp_path / "outside"
    (outside / "recordings" / "s").mkdir(parents=True)
    (outside / "recordings" / "s" / "q-1.json").write_bytes(valid_bytes())
    (root / DATA_DIR).symlink_to(outside, target_is_directory=True)
    path = recording_path(root, "s", "q-1")
    with pytest.raises(ConfigError) as info:
        read_recording(path)
    assert_link_error(info.value, root / DATA_DIR)
    with pytest.raises(ConfigError) as info2:
        classify(path, key_of_material())
    assert_link_error(info2.value, root / DATA_DIR)


@needs_symlink
def test_recordings_folder_link_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / DATA_DIR).mkdir(parents=True)
    outside = tmp_path / "outside"
    (outside / "s").mkdir(parents=True)
    (outside / "s" / "q-1.json").write_bytes(valid_bytes())
    (root / DATA_DIR / "recordings").symlink_to(outside, target_is_directory=True)
    path = recording_path(root, "s", "q-1")
    with pytest.raises(ConfigError) as info:
        read_recording(path)
    assert_link_error(info.value, root / DATA_DIR / "recordings")
    with pytest.raises(ConfigError) as info2:
        classify(path, key_of_material())
    assert_link_error(info2.value, root / DATA_DIR / "recordings")


@needs_symlink
def test_suite_folder_link_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / DATA_DIR / "recordings").mkdir(parents=True)
    outside = make_outside(tmp_path)
    (root / DATA_DIR / "recordings" / "s").symlink_to(outside, target_is_directory=True)
    path = recording_path(root, "s", "q-1")
    with pytest.raises(ConfigError) as info:
        read_recording(path)
    assert_link_error(info.value, root / DATA_DIR / "recordings" / "s")
    with pytest.raises(ConfigError) as info2:
        classify(path, key_of_material())
    assert_link_error(info2.value, root / DATA_DIR / "recordings" / "s")


@needs_symlink
@pytest.mark.usefixtures("each_open")
def test_recording_file_link_is_refused_and_target_is_not_returned(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    suite = root / DATA_DIR / "recordings" / "s"
    suite.mkdir(parents=True)
    outside = make_outside(tmp_path)
    (suite / "q-1.json").symlink_to(outside / "q-1.json")
    path = recording_path(root, "s", "q-1")
    with pytest.raises(ConfigError) as info:
        read_recording(path)
    assert_link_error(info.value, suite / "q-1.json")
    with pytest.raises(ConfigError) as info2:
        classify(path, key_of_material())
    assert_link_error(info2.value, suite / "q-1.json")
    with pytest.raises(ConfigError):
        read_bytes_nofollow(path)


@needs_symlink
@pytest.mark.usefixtures("each_open")
def test_dangling_link_is_refused_not_missing(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    suite = root / DATA_DIR / "recordings" / "s"
    suite.mkdir(parents=True)
    (suite / "q-1.json").symlink_to(tmp_path / "nowhere.json")
    with pytest.raises(ConfigError) as info:
        classify(recording_path(root, "s", "q-1"), key_of_material())
    assert_link_error(info.value, suite / "q-1.json")


@needs_symlink
@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="the system has no O_NOFOLLOW")
def test_last_part_link_race_gives_the_same_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last part becomes a link after the lstat check: O_NOFOLLOW gives ELOOP."""
    suite = tmp_path / DATA_DIR / "recordings" / "s"
    suite.mkdir(parents=True)
    outside = make_outside(tmp_path)
    link = suite / "q-1.json"
    link.symlink_to(outside / "q-1.json")
    monkeypatch.setattr(paths, "refuse_symlinks", lambda _path: None)
    with pytest.raises(ConfigError) as info:
        read_bytes_nofollow(link)
    assert_link_error(info.value, link)


@needs_symlink
@pytest.mark.parametrize(
    ("back", "error"), [(True, "The path changed while"), (False, "is a symbolic link")]
)
def test_a_file_that_becomes_a_link_for_the_open_call_is_refused_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, back: bool, error: str
) -> None:
    suite = tmp_path / DATA_DIR / "recordings" / "s"
    suite.mkdir(parents=True)
    path, moved = suite / "q-1.json", suite / "moved"
    path.write_bytes(b"inside")
    outside = make_outside(tmp_path)
    real = os.open

    def swapped(file: Path, flags: int, mode: int = 0o777) -> int:
        path.rename(moved)
        path.symlink_to(outside / "q-1.json")
        fd = real(file, flags, mode)
        if back:
            path.unlink()
            moved.rename(path)
        return fd

    monkeypatch.setattr(paths, "_NO_FOLLOW", 0)
    monkeypatch.setattr(os, "open", swapped)
    with pytest.raises((ConfigError, paths.ChangedPathError), match=error):
        read_bytes_nofollow(path)


@pytest.mark.usefixtures("each_open")
def test_regular_file_is_read(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    path = recording_path(root, "s", "q-1")
    path.parent.mkdir(parents=True)
    path.write_bytes(valid_bytes("hello"))
    assert read_bytes_nofollow(path) == valid_bytes("hello")
    assert read_recording(path).response.text == "hello"


def test_empty_file_is_read(tmp_path: Path) -> None:
    path = tmp_path / DATA_DIR / "e.json"
    path.parent.mkdir()
    path.write_bytes(b"")
    assert read_bytes_nofollow(path) == b""


def test_large_file_is_read_in_full(tmp_path: Path) -> None:
    data = b"x" * ((1 << 20) + 5)
    path = tmp_path / DATA_DIR / "big.json"
    path.parent.mkdir()
    path.write_bytes(data)
    assert read_bytes_nofollow(path) == data


# --- the orphan scan ---


@needs_symlink
def test_orphan_scan_does_not_follow_a_linked_suite_folder(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / DATA_DIR / "recordings").mkdir(parents=True)
    link = root / DATA_DIR / "recordings" / "s"
    link.symlink_to(make_outside(tmp_path), target_is_directory=True)
    with pytest.raises(ConfigError) as info:
        find_orphans(link, [])
    assert_link_error(info.value, link)


def test_orphan_scan_of_a_normal_and_a_missing_folder(tmp_path: Path) -> None:
    suite = tmp_path / DATA_DIR / "recordings" / "s"
    assert find_orphans(suite, []) == ()
    suite.mkdir(parents=True)
    (suite / "old.json").write_bytes(b"{}")
    (suite / "q-1.json").write_bytes(b"{}")
    assert find_orphans(suite, ["q-1"]) == (suite / "old.json",)


# --- special files ---


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on this platform")
def test_fifo_is_unreadable_and_does_not_block(tmp_path: Path) -> None:
    path = tmp_path / "proj" / DATA_DIR / "recordings" / "s" / "q-1.json"
    path.parent.mkdir(parents=True)
    os.mkfifo(path)
    started = time.monotonic()
    status = classify(path, "0" * 64)
    assert time.monotonic() - started < 5
    assert isinstance(status, Stale)
    assert status.reason == "unreadable: OSError: Not a regular file"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on this platform")
def test_fifo_raises_os_error_not_config_error(tmp_path: Path) -> None:
    path = tmp_path / DATA_DIR / "q-1.json"
    path.parent.mkdir()
    os.mkfifo(path)
    with pytest.raises(OSError, match="Not a regular file") as info:
        read_bytes_nofollow(path)
    assert info.value.errno == errno.EINVAL


@pytest.mark.usefixtures("each_open")
def test_directory_as_recording_file_is_unreadable(tmp_path: Path) -> None:
    path = tmp_path / DATA_DIR / "recordings" / "s" / "q-1.json"
    path.mkdir(parents=True)
    error = PermissionError if sys.platform == "win32" else IsADirectoryError
    with pytest.raises(error):
        read_bytes_nofollow(path)
    status = classify(path, "0" * 64)
    assert isinstance(status, Stale)
    assert status.reason.startswith(f"unreadable: {error.__name__}")


# --- missing files and paths outside the data folder ---


@pytest.mark.usefixtures("each_open")
def test_missing_file_is_missing(tmp_path: Path) -> None:
    path = recording_path(tmp_path, "s", "q-1")
    assert classify(path, key_of_material()) == Missing()
    path.parent.mkdir(parents=True)
    assert classify(path, key_of_material()) == Missing()


def test_missing_data_dir_is_not_an_error(tmp_path: Path) -> None:
    refuse_symlinks(tmp_path / DATA_DIR / "recordings" / "s" / "q-1.json")


def test_a_junction_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only Windows has junctions. ``lstat`` does not show them as a symbolic link."""
    folder = tmp_path / DATA_DIR / "recordings"
    folder.mkdir(parents=True)
    monkeypatch.setattr(Path, "is_junction", lambda path: path == folder)
    with pytest.raises(ConfigError) as info:
        refuse_symlinks(folder / "s" / "q-1.json")
    assert_link_error(info.value, folder)


@needs_symlink
def test_path_without_data_dir_part_is_not_checked(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    (real / "f.bin").write_bytes(b"abc")
    refuse_symlinks(link / "f.bin")
    assert read_bytes_nofollow(link / "f.bin") == b"abc"
    atomic_write_bytes(link / "g.bin", b"def")
    assert (real / "g.bin").read_bytes() == b"def"


@needs_symlink
def test_link_above_the_data_dir_is_not_checked(tmp_path: Path) -> None:
    """Only the parts from ``.evalpin`` inward are checked. A link above it is the user's own."""
    real = tmp_path / "real"
    (real / DATA_DIR).mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    refuse_symlinks(link / DATA_DIR / "f.json")


# --- writes through a link ---


@needs_symlink
def test_write_under_a_linked_folder_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / DATA_DIR / "recordings").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / DATA_DIR / "recordings" / "s").symlink_to(outside, target_is_directory=True)
    path = recording_path(root, "s", "q-1")
    with pytest.raises(ConfigError) as info:
        atomic_write_bytes(path, b"data")
    assert_link_error(info.value, root / DATA_DIR / "recordings" / "s")
    assert list(outside.iterdir()) == []


@needs_symlink
def test_write_under_a_linked_data_dir_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / DATA_DIR).symlink_to(outside, target_is_directory=True)
    with pytest.raises(ConfigError) as info:
        atomic_write_bytes(recording_path(root, "s", "q-1"), b"data")
    assert_link_error(info.value, root / DATA_DIR)
    assert list(outside.iterdir()) == []


@needs_symlink
def test_write_to_a_linked_last_part_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    suite = root / DATA_DIR / "recordings" / "s"
    suite.mkdir(parents=True)
    target = tmp_path / "target.json"
    target.write_bytes(b"original")
    (suite / "q-1.json").symlink_to(target)
    with pytest.raises(ConfigError) as info:
        atomic_write_bytes(recording_path(root, "s", "q-1"), b"data")
    assert_link_error(info.value, suite / "q-1.json")
    assert target.read_bytes() == b"original"
    assert sorted(p.name for p in suite.iterdir()) == ["q-1.json"]


def test_write_creates_missing_parts(tmp_path: Path) -> None:
    path = recording_path(tmp_path, "s", "q-1")
    atomic_write_bytes(path, b"data")
    assert path.read_bytes() == b"data"


# --- Jinja ---


def make_files(content: str, case_vars: dict[str, object] | None = None) -> SuiteFiles:
    return make_files_many([content], case_vars)


def make_files_many(contents: list[str], case_vars: dict[str, object] | None = None) -> SuiteFiles:
    suite = SuiteConfig.model_validate(
        {
            "name": "smoke",
            "provider": "demo",
            "model": "m1",
            "prompt": "prompts/p.yaml",
            "cases": "cases/c.jsonl",
            "graders": [{"id": "g1", "type": "exact"}],
        }
    )
    roles = ["system"] + ["user"] * (len(contents) - 1)
    prompt = PromptTemplate.model_validate(
        {"messages": [{"role": r, "content": c} for r, c in zip(roles, contents, strict=True)]}
    )
    return SuiteFiles(
        suite=suite,
        prompt=prompt,
        prompt_display="prompts/p.yaml",
        cases=(Case.model_validate({"id": "c-1", "vars": case_vars or {}}),),
    )


def render_failure(template: str, case_vars: dict[str, object] | None = None) -> str:
    """Render one template that must fail. Return the problem text of the only issue."""
    with pytest.raises(ConfigError) as info:
        render_suite(make_environment(), make_files(template, case_vars))
    error = info.value
    assert error.exit_code == 2
    (issue,) = error.issues
    assert issue.file == "prompts/p.yaml"
    assert issue.path == "messages[0].content"
    return issue.problem


@pytest.mark.parametrize(
    ("template", "reason"),
    [
        ("{{ 1 | random }}", "No filter named 'random'"),
        ("{{ [1, 2] | random }}", "No filter named 'random'"),
        ("{{ lipsum() }}", "'lipsum' is undefined"),
        ("{{ cycler(1, 2).next() }}", "'cycler' is undefined"),
        ("{{ joiner() }}", "'joiner' is undefined"),
        ('{% include "x" %}', "no loader for this environment"),
        ('{% import "x" as m %}', "no loader for this environment"),
        ('{% from "x" import y %}', "no loader for this environment"),
        ('{% extends "x" %}', "no loader for this environment"),
    ],
)
def test_removed_features_fail_with_config_error(template: str, reason: str) -> None:
    assert reason in render_failure(template)


def test_random_filter_fails_at_compile_time() -> None:
    with pytest.raises(ConfigError) as info:
        render_suite(make_environment(), make_files("{{ 1 | random }}"))
    assert info.value.issues[0].problem == (
        "template syntax error: No filter named 'random' (line 1 of the content). "
        "Correct the template."
    )


def test_environment_has_only_the_allowed_names() -> None:
    """03 sections 7.1 and 9.4. If a Jinja upgrade adds a name, check that its output is the
    same on every run and that it is safe. Then add it here.
    """
    env = make_environment()
    assert " ".join(sorted(env.globals)) == "dict namespace range"
    assert " ".join(sorted(env.filters)) == (
        "abs attr batch capitalize center count d default dictsort e escape filesizeformat "
        "first float forceescape format groupby indent int items join last length list lower "
        "map max min pprint reject rejectattr replace reverse round safe select selectattr "
        "slice sort string striptags sum title tojson trim truncate unique upper urlencode "
        "urlize wordcount wordwrap xmlattr"
    )
    assert " ".join(sorted(env.tests)) == (
        "!= < <= == > >= boolean callable defined divisibleby eq equalto escaped even false "
        "filter float ge greaterthan gt in integer iterable le lessthan lower lt mapping ne "
        "none number odd sameas sequence string test true undefined upper"
    )


# --- no memory address in the text ---

VARS: dict[str, object] = {"d": {"k": 1}, "xs": ["b", "a"], "s": "x y"}


@pytest.mark.parametrize(
    "expression",
    [
        "'%s' | format(d.keys)",
        "'%s' % d.keys",
        "'{}'.format(d.keys)",
        "'{0.keys}'.format(d)",
        "'' ~ d.keys",
        "'' ~ d['keys']",
        "'' ~ (d | attr('keys'))",
        "'' ~ [d.keys]",
        "d.items | string",
        "d.keys | pprint",
        "[s.upper] | join",
        "d.keys | upper",
    ],
)
def test_method_never_becomes_text(expression: str) -> None:
    problem = render_failure("{{ " + expression + " }}", VARS)
    assert "a Python object of type builtin_function_or_method; print a value" in problem


@pytest.mark.parametrize(
    "call",
    [
        "map('upper')",
        "select",
        "reject('none')",
        "selectattr('upper')",
        "rejectattr('nothing')",
        "batch(1)",
        "slice(1)",
        "unique",
        "reverse",
    ],
)
def test_iterator_never_becomes_text(call: str) -> None:
    """The likely user error is a ``map`` with no ``join`` after it."""
    problem = render_failure("{{ 'x: ' ~ (xs | " + call + ") }}", VARS)
    assert "prints a Python object of type " in problem
    assert "for example with |list or |join" in problem


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("{% for k, v in d.items() %}{{ k }}={{ v }}{% endfor %}", "k=1"),
        ("{{ s.split() | join('-') }}", "x-y"),
        ("{{ '{}-{}'.format(1, 2) }}", "1-2"),
        ("{% for x in xs %}{{ loop.cycle('o', 'e') }}{{ x }}{% endfor %}", "obea"),
        ("{{ 'x: ' ~ (xs | map('upper') | join(',')) }}", "x: B,A"),
        ("{{ xs | reverse | first }}", "a"),
        ("{% for x in xs | reverse %}{{ loop.index }}{{ x }}{% endfor %}", "1a2b"),
        ("{{ xs | map('upper') | list }}", "['B', 'A']"),
        ("{{ xs | unique | sort | join }}", "ab"),
        ("{{ d.keys is callable }}", "True"),
        ("{% for i in range(2) %}{{ i }}{% endfor %}{{ dict(a=1) }}", "01{'a': 1}"),
        ("{% set n = namespace(i=1) %}{% set n.i = 2 %}{{ n.i }}", "2"),
        ("{% block b %}z{% endblock %}{{ self.b() }}", "zz"),
    ],
)
def test_calls_and_filters_still_work(template: str, expected: str) -> None:
    ((message,),) = render_suite(make_environment(), make_files(template, VARS))
    assert message.content == expected


@pytest.mark.parametrize(
    "expression",
    ["'{0.__class__}'.format(d)", "''.__class__", "d.keys._value", "xs.append(1)"],
)
def test_sandbox_still_refuses_unsafe_access(expression: str) -> None:
    assert "unsafe" in render_failure("{{ " + expression + " }}", VARS)


def test_method_object_refuses_a_call_without_the_sandbox() -> None:
    method = make_environment().getattr("x", "upper")
    with pytest.raises(TypeError, match="only in a template"):
        method()


@pytest.mark.parametrize("name", ["range", "dict", "namespace"])
def test_global_never_becomes_text(name: str) -> None:
    assert "prints a Python object of type " in render_failure("{{ '' ~ " + name + " }}")


def test_missing_key_is_still_undefined() -> None:
    assert "has no attribute 'missing'" in render_failure("{{ d.missing }}", VARS)


# --- the output is the same on every run ---

TEMPLATES: list[tuple[str, dict[str, object]]] = [
    (
        "{% for q in questions %}{{ loop.index }}. {{ q | trim | capitalize }}\n{% endfor %}",
        {"questions": ["  what is x?", "why?  "]},
    ),
    (
        "{% if score > 5 %}high{% elif score > 2 %}mid{% else %}low{% endif %}: {{ score }}",
        {"score": 3},
    ),
    (
        "Grüße, {{ name | upper }} ☃ {{ 'é' }}\n",
        {"name": "renée"},
    ),
    (
        "{{ words | sort | join(', ') }} / {{ words | length }} / {{ words | first | title }}",
        {"words": ["pear", "apple", "fig"]},
    ),
    (
        "{% set total = nums | sum %}{{ nums | map('string') | join('+') }}={{ total }}"
        "{{ '' if flag else ' (off)' }}",
        {"nums": [1, 2, 3], "flag": False},
    ),
]


def test_double_render_gives_equal_output() -> None:
    for content, case_vars in TEMPLATES:
        files = make_files(content, case_vars)
        first = render_suite(make_environment(), files)
        second = render_suite(make_environment(), files)
        assert first == second
        assert first[0][0].content == normalize(first[0][0].content)


def test_golden_output() -> None:
    content = (
        "Hi {{ name | upper }}:{% for i in items %} {{ i }}{% endfor %}\n"
        "{% if items | length > 2 %}many{% else %}few{% endif %}"
    )
    files = make_files(content, {"name": "café", "items": [1, 2, 3]})
    ((message,),) = render_suite(make_environment(), files)
    assert message.content == "Hi CAFÉ: 1 2 3\nmany"


def test_golden_output_of_unicode_template_is_nfc() -> None:
    files = make_files(TEMPLATES[2][0], TEMPLATES[2][1])
    ((message,),) = render_suite(make_environment(), files)
    assert message.content == "Grüße, RENÉE ☃ é\n"
