"""A file that is too large gives a clear error, and evalpin does not read all of it (#101)."""

from __future__ import annotations

import io
import json
from decimal import Decimal
from typing import TYPE_CHECKING, ClassVar

import pytest

from evalpin import config, paths, recordings, render
from evalpin.config import MIB, load_cases, load_project, load_prompt
from evalpin.errors import ConfigError, UsageError
from evalpin.messages import JsonValue, ProviderResponse, Usage
from evalpin.providers import openai_compat
from evalpin.recordings import Stale, classify, make_recording, recording_bytes
from evalpin.run_check import prepare
from evalpin.run_record import run_record

if TYPE_CHECKING:
    from pathlib import Path

PROMPT = "messages: [{role: user, content: hi}]\n"
CASE = '{"id": "a", "vars": {}, "expected": "y"}\n'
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


def error_line(info: pytest.ExceptionInfo[ConfigError]) -> str:
    assert info.value.exit_code == 2
    (line,) = info.value.lines()
    return line


def test_a_prompt_file_at_the_limit_works_and_one_byte_more_is_exit_2(tmp_path: Path) -> None:
    path = tmp_path / "p.yaml"
    path.write_text(PROMPT + "#" * (1024 * 1024 - len(PROMPT)), encoding="utf-8", newline="\n")
    assert load_prompt(path, "p.yaml").messages[0].content == "hi"
    with path.open("a") as file:
        file.write("#")
    with pytest.raises(ConfigError) as info:
        load_prompt(path, "p.yaml")
    assert error_line(info) == ("error: p.yaml: the file is larger than 1 MiB. Use a smaller file.")


def test_a_cases_file_at_the_limit_works_and_one_byte_more_is_exit_2(tmp_path: Path) -> None:
    path = tmp_path / "c.jsonl"
    path.write_text(CASE + " " * (16 * 1024 * 1024 - len(CASE)), encoding="utf-8", newline="\n")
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


def test_a_config_at_the_limit_works_and_one_byte_more_is_exit_2(tmp_path: Path) -> None:
    path = tmp_path / "evalpin.yaml"
    (tmp_path / "p.yaml").write_text(PROMPT, encoding="utf-8")
    (tmp_path / "c.jsonl").write_text(CASE, encoding="utf-8")
    path.write_text(CONFIG + "#" * (1024 * 1024 - len(CONFIG)), encoding="utf-8", newline="\n")
    assert load_project(path).loaded.config.suites[0].name == "qa"
    with path.open("a") as file:
        file.write("#")
    with pytest.raises(ConfigError) as info:
        load_project(path)
    assert error_line(info) == (
        f"error: {path.as_posix()}: the file is larger than 1 MiB. Use a smaller file."
    )


class CountedReader(io.BufferedReader):
    """An open file that keeps the number of bytes of each read call."""

    sizes: ClassVar[list[int]] = []

    def read(self, size: int | None = -1, /) -> bytes:
        data = super().read(size)
        self.sizes.append(len(data))
        return data


def test_a_file_that_is_too_large_is_not_read_completely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each load reads the limit and one byte more, and not the 1000 bytes of the file."""

    def counted(file: Path | int, _mode: str = "r", *, closefd: bool = True) -> CountedReader:
        return CountedReader(io.FileIO(file, "rb", closefd=closefd))

    path = tmp_path / "large"
    path.write_bytes(b" " * 1000)
    monkeypatch.setattr(CountedReader, "sizes", [])
    monkeypatch.setattr("pathlib.Path.open", counted)
    monkeypatch.setattr(paths, "open", counted, raising=False)  # read_bytes_nofollow has a number
    monkeypatch.setattr(config, "MAX_CONFIG_BYTES", 10)
    monkeypatch.setattr(config, "MAX_PROMPT_BYTES", 20)
    monkeypatch.setattr(config, "MAX_CASES_BYTES", 30)
    monkeypatch.setattr(recordings, "MAX_BYTES", 40)
    for load in (
        lambda: load_project(path),
        lambda: load_prompt(path, "x"),
        lambda: load_cases(path, "x", require_expected=False),
    ):
        with pytest.raises(ConfigError, match="is larger than"):
            load()
    stale = classify(path, "sha256:0")
    assert isinstance(stale, Stale)
    assert "is larger than" in stale.reason
    assert CountedReader.sizes == [11, 21, 31, 41]


@pytest.mark.parametrize(
    ("count", "works"), [(1024 * 1024 // 4, True), (1024 * 1024 // 4 + 1, False)]
)
def test_the_messages_of_a_case_have_a_limit_in_bytes(
    tmp_path: Path, count: int, works: bool
) -> None:
    """The template is small, and its text is large. One character has 4 bytes here."""
    (tmp_path / "evalpin.yaml").write_text(CONFIG, encoding="utf-8")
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
    """The request, the largest reply, and 1 MiB for the other fields fit in a recording."""
    largest = recordings.MAX_REQUEST_BYTES + openai_compat._MAX_BODY_BYTES
    assert largest + MIB <= recordings.MAX_BYTES
    # Messages at their limit fit too. A control character has the longest JSON form: 6 bytes.
    assert len(json.dumps("\x01")) - 2 == 6
    assert 6 * render.MAX_MESSAGES_BYTES < recordings.MAX_REQUEST_BYTES


def record(root: Path, *, dry_run: bool = False) -> None:
    run_record(
        config=root / "evalpin.yaml",
        suites=(),
        max_cost=None,
        max_calls=None,
        emit=lambda _event: None,
        environ={},
        dry_run=dry_run,
    )


def test_a_request_that_is_too_large_for_a_recording_stops_before_the_first_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The size is that of the file: each item of a list in ``params`` has its own line there."""
    params = "    params: {seed: 1}\n"
    (tmp_path / "evalpin.yaml").write_text(CONFIG + params, encoding="utf-8")
    (tmp_path / "p.yaml").write_text(PROMPT, encoding="utf-8")
    case = {"id": "a", "vars": {}, "expected": "y"}
    (tmp_path / "c.jsonl").write_text(json.dumps(case), encoding="utf-8")
    material = prepare(load_project(tmp_path / "evalpin.yaml"))[0].material
    empty = ProviderResponse("", Usage(0, 0), None, None, {})
    size = len(recording_bytes(make_recording(material, empty, Decimal(0))))
    monkeypatch.setattr(recordings, "MAX_REQUEST_BYTES", size - 1)
    for dry_run in (False, True):
        with pytest.raises(UsageError) as info:
            record(tmp_path, dry_run=dry_run)
        assert info.value.exit_code == 2
        assert "qa/a.json: the request is larger than" in str(info.value)
    assert not (tmp_path / ".evalpin/recordings/qa").exists()
    monkeypatch.setattr(recordings, "MAX_REQUEST_BYTES", size)
    record(tmp_path)
    assert (tmp_path / ".evalpin/recordings/qa/a.json").is_file()
