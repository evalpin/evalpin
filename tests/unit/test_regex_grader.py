"""The ``regex`` grader (#93): its scores, and a limit for each pattern that is slow or large."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from fractions import Fraction
from typing import TYPE_CHECKING, Any

import pytest

from evalpin import regex_process
from evalpin.config import Case, RegexGraderConfig, RegexOptions, load_project
from evalpin.errors import ConfigError, UsageError
from evalpin.graders.deterministic import DeterministicGrader, build_grader, fingerprint_data
from evalpin.scoring import MetricScore, metric_score, score_replies

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

needs_limits = pytest.mark.skipif(
    not regex_process.HAS_LIMITS, reason="this system has no limit for CPU time"
)

CONFIG = """\
version: 1
providers: {d: {type: fake}}
suites:
  - {name: qa, provider: d, model: m, prompt: p.yaml, cases: c.jsonl, graders: [GRADERS]}
"""
SLOW = [
    (r"(a+)+$", "a" * 40 + "b"),
    (r"(a|ab|a)*c", "a" * 40 + "b"),
    (r"a*a*a*a*a*a*b", "a" * 3000),
    (r".*.*.*=", "x" * 20_000),
    ("a?" * 30 + "a" * 30, "a" * 30),
    (r"(a*)\1*\1*b", "a" * 3000),
    (r"(?=(a+)+b)", "a" * 40),
    (r"(a+?)+?$", "a" * 40 + "b"),
    # The engine looks for signals so rarely here that a limit in the process is much too late.
    (r"(?:a|b)*c", "a" * 2**20),
    ("[" + "".join(chr(0x10000 + 3 * i) for i in range(190)) + "]*c", chr(0x10237) * 2**17),
]


def score_metric(
    suite: str, grader: DeterministicGrader, cases: list[Case], outputs: dict[str, str]
) -> MetricScore:
    """Score each case, in the order of ``cases``."""
    scores = score_replies(suite, grader, [(case, outputs[case.id]) for case in cases])
    return metric_score(
        suite, grader, [(case.id, score) for case, score in zip(cases, scores, strict=True)]
    )


def grader(pattern: str, **options: Any) -> Any:
    chosen = RegexOptions(pattern=pattern, **options)
    return build_grader(RegexGraderConfig(id="g", type="regex", options=chosen))


def case(number: int = 1) -> Case:
    return Case(id=f"q-{number}", vars={})


def score(pattern: str, reply: str, **options: Any) -> int:
    value = grader(pattern, **options).scores([(case(), reply)])[0]
    assert value in (Fraction(0), Fraction(1))
    return int(value)


def write_config(tmp_path: Path, graders: str) -> Path:
    path = tmp_path / "evalpin.yaml"
    path.write_text(CONFIG.replace("GRADERS", graders), encoding="utf-8")
    (tmp_path / "p.yaml").write_text("messages: [{role: user, content: hi}]\n", encoding="utf-8")
    (tmp_path / "c.jsonl").write_text(
        '{"id": "c1", "vars": {}, "expected": "x"}\n', encoding="utf-8"
    )
    return path


def config_lines(tmp_path: Path, graders: str) -> list[str]:
    path = write_config(tmp_path, graders)
    with pytest.raises(ConfigError) as info:
        load_project(path)
    assert info.value.exit_code == 2
    return [line.removeprefix(f"error: {path.as_posix()}: ") for line in info.value.lines()]


@pytest.fixture
def short_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(regex_process, "EACH_S", 0.3)
    monkeypatch.setattr(regex_process, "TOTAL_S", 5)


# --- scores ---


@pytest.mark.parametrize(
    ("pattern", "reply", "options", "expected"),
    [
        ("Paris", "The capital is Paris.", {}, 1),
        ("Paris", "The capital is Paris.", {"mode": "fullmatch"}, 0),
        ("Paris", "Paris", {"mode": "fullmatch"}, 1),
        ("Paris", "Paris\n", {"mode": "fullmatch"}, 0),
        ("paris", "Paris", {}, 0),
        ("paris", "Paris", {"flags": ["ignorecase"]}, 1),
        ("^b$", "a\nb", {}, 0),
        ("^b$", "a\nb", {"flags": ["multiline"]}, 1),
        ("a.b", "a\nb", {}, 0),
        ("a.b", "a\nb", {"flags": ["dotall"]}, 1),
        ("^A.B$", "x\na\nb", {"flags": ["ignorecase", "multiline", "dotall"]}, 1),
        ("^$", "", {}, 1),
        ("\u00e9\U0001f600", "caf\u00e9\U0001f600", {}, 1),
        ("a\x00b", "a\x00b", {}, 1),
    ],
)
def test_scores(pattern: str, reply: str, options: dict[str, Any], expected: int) -> None:
    assert score(pattern, reply, **options) == expected


def test_a_metric_starts_one_process_for_all_replies(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    real = subprocess.run

    def run(*args: Any, **kwargs: Any) -> Any:
        calls.append(kwargs["env"])
        return real(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    cases = [case(n) for n in range(200)]
    outputs = {item.id: "yes" if n % 4 else "no" for n, item in enumerate(cases)}
    metric = score_metric("qa", grader("yes"), cases, outputs)
    assert (metric.score_e4, metric.case_count) == (7500, 200)
    assert len(calls) == 1
    assert set(calls[0]) <= set(regex_process.PASSED_ON)


def test_the_fingerprint_has_all_options_and_ignores_the_order_of_the_flags() -> None:
    first = fingerprint_data(grader("a", flags=["multiline", "dotall", "dotall"]).options)
    assert first == {"flags": ["dotall", "multiline"], "mode": "search", "pattern": "a"}
    assert first == fingerprint_data(grader("a", flags=["dotall", "multiline"]).options)


# --- the config ---


@pytest.mark.parametrize(
    ("pattern", "problem"),
    [
        (
            "(",
            "the pattern is not valid: missing ), unterminated subpattern at position 0. Correct the pattern.",
        ),
        (
            "a{99999999999999999999}",
            "the pattern is not valid: the repetition number is too large. Correct the pattern.",
        ),
        ("", "the pattern is empty, so it is in every reply. Write the pattern to find."),
        ("a" * 201, "the pattern has more than 200 characters. Use a shorter pattern."),
    ],
)
def test_a_bad_pattern_is_exit_2_and_names_the_grader(
    tmp_path: Path, pattern: str, problem: str
) -> None:
    good = "{id: good, type: regex, options: {pattern: 'a'}}"
    bad = f"{{id: bad, type: regex, options: {{pattern: '{pattern}'}}}}"
    assert config_lines(tmp_path, f"{good}, {bad}") == [
        f'suites[0].graders[1].options.pattern: grader "bad": {problem}'
    ]


def test_a_bad_pattern_after_a_different_grader_is_found(tmp_path: Path) -> None:
    graders = "{id: same, type: exact}, {id: bad, type: regex, options: {pattern: '('}}"
    problem = "missing ), unterminated subpattern at position 0"
    assert config_lines(tmp_path, graders) == [
        f'suites[0].graders[1].options.pattern: grader "bad": the pattern is not valid: {problem}. '
        "Correct the pattern."
    ]


@pytest.mark.parametrize(("done", "index", "name"), [(0, 1, "one"), (1, 2, "two"), (2, 2, "two")])
def test_a_stop_of_the_process_names_the_pattern_with_no_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, done: int, index: int, name: str
) -> None:
    """``done`` is the number of answers. If each pattern has one, the last pattern gets the error."""

    def stopped(patterns: list[str]) -> None:
        assert patterns == ["a", "b"]
        raise regex_process.RegexStoppedError("the pattern needs too much", done)

    monkeypatch.setattr(regex_process, "pattern_errors", stopped)
    graders = (
        "{id: same, type: exact}, {id: one, type: regex, options: {pattern: a}}, "
        "{id: two, type: regex, options: {pattern: b}}"
    )
    assert config_lines(tmp_path, graders) == [
        f'suites[0].graders[{index}].options.pattern: grader "{name}": the pattern needs too much. '
        "Use a simpler pattern."
    ]


def test_the_pattern_is_required(tmp_path: Path) -> None:
    (line,) = config_lines(tmp_path, "{id: g, type: regex}")
    assert line == "suites[0].graders[0].options: Field required"


def test_a_pattern_of_200_characters_is_permitted(tmp_path: Path) -> None:
    graders = f"{{id: g, type: regex, options: {{pattern: '{'a' * 200}'}}}}"
    path = write_config(tmp_path, graders)
    assert load_project(path).loaded.config.suites[0].graders[0].type == "regex"


def test_a_config_with_no_regex_grader_starts_no_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("no process is necessary")

    monkeypatch.setattr(subprocess, "run", run)
    load_project(write_config(tmp_path, "{id: g, type: exact}"))


# --- limits ---


@needs_limits
@pytest.mark.usefixtures("short_limit")
@pytest.mark.parametrize(("pattern", "reply"), SLOW, ids=range(len(SLOW)))
def test_a_slow_pattern_stops_at_the_limit_and_names_the_case(pattern: str, reply: str) -> None:
    replies = {"q-1": "c", "q-2": reply, "q-3": "c"}
    start = time.monotonic()
    with pytest.raises(UsageError) as info:
        score_metric("qa", grader(pattern), [case(n) for n in (1, 2, 3)], replies)
    assert time.monotonic() - start < 10  # a limit in the process needs 14 s and more
    assert info.value.lines() == [
        "error: qa/g: the pattern needs more than 0.3 s of CPU time "
        'at case "q-2". Use a simpler pattern.'
    ]


@needs_limits
@pytest.mark.usefixtures("short_limit")
def test_the_limit_works_if_the_parent_ignores_or_blocks_the_signal() -> None:
    signals = {signal.SIGPROF}
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
    try:
        with pytest.raises(UsageError, match=r"more than 0\.3 s"):
            score(*SLOW[0])
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
    old = signal.signal(signal.SIGPROF, signal.SIG_IGN)
    try:
        with pytest.raises(UsageError, match=r"more than 0\.3 s"):
            score(*SLOW[0])
    finally:
        signal.signal(signal.SIGPROF, old)


@needs_limits
def test_all_replies_together_have_a_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(regex_process, "TOTAL_S", 1)
    # Each match needs much less than 2 s.
    replies = [(case(n), "a" * 6000) for n in range(2000)]
    with pytest.raises(UsageError, match="more than 1 s of CPU time for all replies"):
        grader(r"a*a*b").scores(replies)


@needs_limits
def test_a_pattern_that_needs_too_much_memory_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(regex_process, "MEMORY_BYTES", 256 * 1024**2)
    problem = "GiB of memory"
    if sys.platform == "darwin":  # macOS can ignore the limit for memory, so the CPU limit stops it
        problem = "(GiB of memory|s of CPU time)"
    with pytest.raises(UsageError, match=f'{problem} at case "q-1"'):
        score(r"(a)*c", "a" * 2**22)


@pytest.mark.parametrize(
    "pattern",
    [
        r"((a{1000}){1000}){1000}",
        r"(((){60000}){60000}){60000}",
        "((a{1000}b|c){1000}|d){1000}" * 7,
    ],
)
def test_nested_counts_compile_fast(pattern: str) -> None:
    start = time.monotonic()
    assert regex_process.pattern_errors([pattern]) == [None]
    assert time.monotonic() - start < 2


# --- a system with no limit for CPU time (Windows) ---


@pytest.fixture
def clock_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(regex_process, "HAS_LIMITS", False)
    monkeypatch.setattr(regex_process, "CLOCK_ONLY_S", 2)


@pytest.mark.usefixtures("clock_only")
def test_the_clock_stops_a_slow_pattern_and_names_the_case(tmp_path: Path) -> None:
    load_project(write_config(tmp_path, "{id: g, type: regex, options: {pattern: '(a+)+$'}}"))
    replies = {"q-1": "a", "q-2": "a" * 40 + "b", "q-3": "a"}
    with pytest.raises(UsageError) as info:
        score_metric("qa", grader("(a+)+$"), [case(n) for n in (1, 2, 3)], replies)
    assert info.value.lines() == [
        'error: qa/g: the process of the pattern did not end in 2 s at case "q-2". '
        "Use a simpler pattern."
    ]


@pytest.mark.usefixtures("clock_only")
def test_the_process_ends_also_if_the_parent_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ``re`` engine lets no other Python code run. The guard of the child needs none."""
    real = subprocess.run
    monkeypatch.setattr(regex_process, "GRACE_S", 0)

    def no_limit_in_the_parent(*args: Any, **kwargs: Any) -> Any:
        return real(*args, **{**kwargs, "timeout": 30})

    monkeypatch.setattr(subprocess, "run", no_limit_in_the_parent)
    start = time.monotonic()
    with pytest.raises(UsageError, match='stopped with exit code 1 at case "q-1"'):
        score("(a+)+$", "a" * 40 + "b")
    assert time.monotonic() - start < 20


# --- a process that breaks ---

STOPPED = "the process of the pattern "


@pytest.mark.parametrize(
    ("code", "problem"),
    [
        ("sys.exit(3)", STOPPED + "stopped with exit code 3"),
        pytest.param(
            "print('null\\ntrue', flush=True); os.kill(os.getpid(), 11)",
            STOPPED + "stopped with signal 11",
            marks=needs_limits,  # Windows has no signals
        ),
        ("print('null\\nxx')", STOPPED + "gave a bad answer"),
        ("print('null\\n1')", STOPPED + "gave a bad answer"),
        ("print('null\\n\"true\"')", STOPPED + "gave a bad answer"),
        ("print('\"x\"\\ntrue')", STOPPED + "gave a bad answer"),
        ("print('null')", STOPPED + "gave a wrong number of answers"),
        ("print('null\\ntrue\\ntrue')", STOPPED + "gave a wrong number of answers"),
        ("print('null\\ntrue', end='')", STOPPED + "gave a wrong number of answers"),
        ("pass", STOPPED + "gave a wrong number of answers"),
        ("time.sleep(60)", STOPPED + "did not end in 1 s"),
    ],
)
def test_a_process_that_breaks_never_gives_a_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str, problem: str
) -> None:
    child = tmp_path / "child.py"
    child.write_text(f"import os, sys, time\nsys.stdin.read()\n{code}\n", encoding="utf-8")
    monkeypatch.setattr(regex_process, "_CHILD", child)
    for name in ("CLOCK_S", "CLOCK_ONLY_S"):
        monkeypatch.setattr(regex_process, name, 1 if "sleep" in code else 60)
    with pytest.raises(UsageError) as info:
        score("a", "a")
    assert info.value.what.removesuffix(' at case "q-1"') == problem


def test_a_process_that_cannot_start_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "executable", "/no/such/python")
    with pytest.raises(UsageError, match=r"cannot start \("):
        score("a", "a")


def test_the_process_does_not_see_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = tmp_path / "seen"
    child = tmp_path / "child.py"
    child.write_text(
        "import os, sys\nsys.stdin.read()\n"
        f"open({str(seen)!r}, 'w').write(' '.join(os.environ))\nprint('null\\ntrue')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(regex_process, "_CHILD", child)
    monkeypatch.setenv("OPENAI_API_KEY", "a-made-up-value")
    assert score("a", "a") == 1
    names = set(seen.read_text("utf-8").split())
    assert "OPENAI_API_KEY" not in names
    set_by_the_system = {"LC_CTYPE"}  # Python itself can set this one
    if sys.platform == "darwin":
        set_by_the_system.add("__CF_USER_TEXT_ENCODING")
    if sys.platform != "win32":
        assert names <= set_by_the_system | set(regex_process.PASSED_ON)


def test_the_process_gets_the_path_of_the_python_library(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Python with a shared library in a different folder cannot start with no such path."""
    given: list[dict[str, str]] = []
    real = subprocess.run

    def run(*args: Any, **kwargs: Any) -> Any:
        given.append(kwargs["env"])
        return real(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/python/lib")
    monkeypatch.setenv("OPENAI_API_KEY", "a-made-up-value")
    assert score("a", "a") == 1
    assert given[0]["LD_LIBRARY_PATH"] == "/opt/python/lib"
    assert "OPENAI_API_KEY" not in given[0]


@pytest.fixture(autouse=True)
def _no_process_stays() -> Iterator[None]:
    yield
    if sys.platform == "win32":
        return
    with pytest.raises(ChildProcessError):  # there is no child, also no dead one
        os.waitpid(-1, os.WNOHANG)
