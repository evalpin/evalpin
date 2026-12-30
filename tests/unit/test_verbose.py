"""``--verbose`` prints the traceback of an error (#102). The canary tests search it for keys."""

from __future__ import annotations

import importlib
import pkgutil
from typing import TYPE_CHECKING

import pytest
from pydantic import BaseModel

import evalpin.run_check
from evalpin import cli, errors

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def _no_secret_stays() -> Iterator[None]:
    yield
    errors.clear_secrets()


def run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    exc: BaseException,
    *args: str,
) -> tuple[int, list[str]]:
    def broken(**_kwargs: object) -> None:
        # Each raise adds to the traceback of the object, and the tests use one object many times.
        raise exc.with_traceback(None)

    monkeypatch.setattr(evalpin.run_check, "run_check", broken)
    code = cli.main([*args, "check"])
    captured = capsys.readouterr()
    assert captured.out == ""
    return code, captured.err.splitlines()


@pytest.mark.parametrize("flag", ["--verbose", "-v"])
@pytest.mark.parametrize(
    ("exc", "code", "first"),
    [
        (RuntimeError("boom"), 70, "internal error: RuntimeError: boom."),
        (errors.UsageError("no such file"), 2, "error: no such file."),
        (errors.EvalpinError("x"), 70, "internal error: EvalpinError: x."),
    ],
)
def test_the_flag_adds_only_the_traceback(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    exc: Exception,
    code: int,
    first: str,
    flag: str,
) -> None:
    quiet = run(monkeypatch, capsys, exc)
    assert (quiet[0], len(quiet[1])) == (code, 1)
    assert quiet[1][0].startswith(first)
    again, lines = run(monkeypatch, capsys, exc, flag)
    assert (again, lines[0]) == (code, quiet[1][0])
    assert lines[1] == "  | Traceback (most recent call last):"
    assert type(exc).__name__ in lines[-1]
    assert all(line.startswith("  |") for line in lines[1:])


@pytest.mark.parametrize("flag", ["--verbose", "-v"])
@pytest.mark.parametrize("command", cli._COMMANDS)
def test_the_flag_after_the_command_says_where_to_write_it(
    capsys: pytest.CaptureFixture[str], command: str, flag: str
) -> None:
    assert cli.main([command, flag]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"error: no such option: {flag}. Write it before the command: `evalpin {flag} {command}`.\n"
    )
    assert cli.main([flag, command, "--help"]) == 0  # the text gives a command that works


@pytest.mark.parametrize("args", [["check", "--verbos"], ["-v", "check", "-x"]])
def test_a_different_flag_after_the_command_gets_the_help(
    capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    assert cli.main(args) == 2
    assert "Run `evalpin check --help`." in capsys.readouterr().err


def test_ctrl_c_and_a_wrong_flag_have_no_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, lines = run(monkeypatch, capsys, KeyboardInterrupt(), "-v")
    assert (code, len(lines)) == (130, 1)
    assert cli.main(["-v", "check", "--no-such-flag"]) == 2
    assert "Traceback" not in capsys.readouterr().err


def test_a_secret_with_a_line_break_or_at_the_cut_is_hidden() -> None:
    value = "first\nsecond"
    errors.register_secret(value)
    lines = errors.traceback_lines(RuntimeError(f"{'x' * 480} {value} {value!r}"))
    text = "\n".join(lines)
    assert "first" not in text
    assert "second" not in text


def test_a_long_traceback_keeps_its_end_and_its_lines_are_short() -> None:
    message = "\n".join(f"line {n}" for n in range(1000)) + "\n" + "y" * 10_000
    lines = errors.traceback_lines(RuntimeError(message))
    assert len(lines) == 201
    assert lines[0] == "  | (801 lines are left out)"
    assert lines[-1] == "  | " + "y" * 500


def test_a_broken_exception_gives_no_second_error() -> None:
    class BrokenError(Exception):
        def __str__(self) -> str:
            raise RuntimeError

    assert "BrokenError" in errors.traceback_lines(BrokenError())[-1]


@pytest.mark.parametrize("key", ["ab'cdefghijk", "ab'cd\\efg\"hijk", "ab'cdéfghijk"])
def test_a_key_with_a_quote_is_hidden_in_each_repr(key: str) -> None:
    """Python writes ``\\'`` only if the text around the key has the other quote."""
    errors.register_secret(key)
    for text in (key, f"x {key}", f'"{key}"', f"'{key}'", f"""'"{key}"'"""):
        shown = errors.redact(f"{text} {text!r} {text.encode()!r}")
        assert "ab" not in shown
        assert "hijk" not in shown


def test_no_model_shows_its_input_in_an_error() -> None:
    """The error text of pydantic has the input, and a file can hold a key."""
    for module in pkgutil.walk_packages(evalpin.__path__, "evalpin."):
        # The screen needs the extra `ui`, and it has no model.
        if not module.name.endswith(("__main__", ".ui.screen")):
            importlib.import_module(module.name)
    models: list[type[BaseModel]] = []
    todo = [BaseModel]
    while todo:
        found = todo.pop().__subclasses__()
        todo += found
        models += [model for model in found if model.__module__.startswith("evalpin.")]
    assert len(models) > 15
    assert [m for m in models if not m.model_config.get("hide_input_in_errors")] == []
