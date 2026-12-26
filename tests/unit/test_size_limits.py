"""A file that is too large gives a clear error, and evalpin does not read all of it (#101)."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from evalpin import paths, recordings, render
from evalpin.config import MIB, load_cases, load_project, load_prompt
from evalpin.errors import ConfigError
from evalpin.messages import JsonValue, ProviderResponse
from evalpin.providers import openai_compat
from evalpin.recordings import Stale, classify, make_recording, recording_bytes
from evalpin.run_check import prepare

if TYPE_CHECKING:
    from pathlib import Path

PROMPT = "messages: [{role: user, content: hi}]\n"
CASE = '{"id": "a", "vars": {}}\n'


def error_line(info: pytest.ExceptionInfo[ConfigError]) -> str:
    assert info.value.exit_code == 2
    (line,) = info.value.lines()
    return line


def test_a_prompt_file_at_the_limit_works_and_one_byte_more_is_exit_2(tmp_path: Path) -> None:
    path = tmp_path / "p.yaml"
    path.write_text(PROMPT + "#" * (1024 * 1024 - len(PROMPT)), encoding="utf-8")
    assert load_prompt(path, "p.yaml").messages[0].content == "hi"
    with path.open("a") as file:
        file.write("#")
    with pytest.raises(ConfigError) as info:
        load_prompt(path, "p.yaml")
    assert error_line(info) == ("error: p.yaml: the file is larger than 1 MiB. Use a smaller file.")


def test_a_cases_file_at_the_limit_works_and_one_byte_more_is_exit_2(tmp_path: Path) -> None:
    path = tmp_path / "c.jsonl"
    path.write_text(CASE + " " * (16 * 1024 * 1024 - len(CASE)), encoding="utf-8")
    assert len(load_cases(path, "c.jsonl", require_expected=False)) == 1
    with path.open("a") as file:
        file.write(" ")
    with pytest.raises(ConfigError) as info:
        load_cases(path, "c.jsonl", require_expected=False)
    assert error_line(info) == (
        "error: c.jsonl: the file is larger than 16 MiB. Use a smaller file."
    )


def test_a_recording_at_the_limit_works_and_one_byte_more_is_unreadable(tmp_path: Path) -> None:
    material: dict[str, JsonValue] = {"key_version": 1, "kind": "completion"}
    response = ProviderResponse("x", None, "stop", "m", {})
    recording = make_recording(material, response, Decimal(0))
    data = recording_bytes(recording)
    path = tmp_path / "r.json"
    path.write_bytes(data + b" " * (16 * 1024 * 1024 - len(data)))
    key = recording.request_key
    assert not isinstance(classify(path, key), Stale)
    with path.open("ab") as file:
        file.write(b" ")
    assert classify(path, key) == Stale("unreadable: the file is larger than 16 MiB", None)


def test_a_huge_file_is_not_read_completely(tmp_path: Path) -> None:
    """The file has no blocks on the disk, but a complete read needs 1 TiB of memory."""
    path = tmp_path / "huge"
    with path.open("wb") as file:
        file.truncate(1024**4)
    assert paths.read_bytes_nofollow(path, 10) == b"\0" * 10
    for load in (
        lambda: load_prompt(path, "x"),
        lambda: load_cases(path, "x", require_expected=False),
    ):
        with pytest.raises(ConfigError, match="is larger than"):
            load()
    assert isinstance(classify(path, "sha256:0"), Stale)


@pytest.mark.parametrize(
    ("count", "works"), [(1024 * 1024 // 4, True), (1024 * 1024 // 4 + 1, False)]
)
def test_the_messages_of_a_case_have_a_limit_in_bytes(
    tmp_path: Path, count: int, works: bool
) -> None:
    """The template is small, and its text is large. One character has 4 bytes here."""
    (tmp_path / "evalpin.yaml").write_text(
        "version: 1\nproviders: {d: {type: fake}}\nsuites:\n  - {name: qa, provider: d, model: m,"
        " prompt: p.yaml, cases: c.jsonl, graders: [{id: g, type: exact}]}\n",
        encoding="utf-8",
    )
    half, rest = count // 2, count - count // 2
    (tmp_path / "p.yaml").write_text(
        "messages:\n"
        f'  - {{role: system, content: "{{{{ x * {half} }}}}"}}\n'
        f'  - {{role: user, content: "{{{{ x * {rest} }}}}"}}\n',
        encoding="utf-8",
    )
    case = {"id": "a", "vars": {"x": "\U0001f600"}, "expected": "y"}
    (tmp_path / "c.jsonl").write_text(json.dumps(case), encoding="utf-8")
    project = load_project(tmp_path / "evalpin.yaml")
    if works:
        assert len(prepare(project)) == 1
        return
    with pytest.raises(ConfigError) as info:
        prepare(project)
    assert error_line(info) == (
        'error: p.yaml: messages: case "a": the messages are larger than 1 MiB. '
        "Use a shorter prompt or shorter vars."
    )


def test_record_cannot_write_a_recording_that_check_refuses() -> None:
    """The text with the longest JSON form: 6 bytes for each control character.

    The rest is for ``params`` and the other fields.
    """
    assert len(json.dumps("\x01")) - 2 == 6
    largest = 6 * render.MAX_MESSAGES_BYTES + openai_compat._MAX_BODY_BYTES
    assert largest + MIB <= recordings.MAX_BYTES
