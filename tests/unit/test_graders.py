"""Tests for the exact grader (#11). Expected values come from 02 section 9.1, written by hand."""

from __future__ import annotations

import dataclasses
import socket
import textwrap
from fractions import Fraction
from typing import TYPE_CHECKING

import pytest

from evalpin.config import Case, ExactGraderConfig, ExactOptions, load_project
from evalpin.errors import ConfigError
from evalpin.graders import GRADERS, CaseResult, build_grader
from evalpin.graders.deterministic import ExactGrader

if TYPE_CHECKING:
    from pathlib import Path


class NetworkBlockedError(RuntimeError):
    """Raised when a test tries to use the network."""


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise NetworkBlockedError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def case(expected: str | None, case_id: str = "q-001") -> Case:
    return Case(id=case_id, vars={}, expected=expected)


def grade(
    output: str,
    expected: str,
    *,
    strip: bool = True,
    casefold: bool = False,
    collapse_whitespace: bool = False,
) -> Fraction:
    options = ExactOptions(strip=strip, casefold=casefold, collapse_whitespace=collapse_whitespace)
    return ExactGrader("exact-answer", options).score(case(expected), output).score


def test_golden_9_1_default_options_give_0() -> None:
    assert grade(" Paris ", "paris") == Fraction(0)


def test_golden_9_1_casefold_gives_1() -> None:
    assert grade(" Paris ", "paris", casefold=True) == Fraction(1)


def test_score_is_a_fraction_of_the_exact_value() -> None:
    result = ExactGrader("g", ExactOptions()).score(case("a"), "a")
    assert isinstance(result, CaseResult)
    assert isinstance(result.score, Fraction)
    assert result.score == Fraction(1)
    assert result.warning is None


def test_equal_text_gives_1_and_different_text_gives_0() -> None:
    assert grade("Paris", "Paris") == Fraction(1)
    assert grade("Paris", "Rome") == Fraction(0)


def test_strip_is_on_by_default_and_applies_to_both_sides() -> None:
    assert grade("  \tParis\n", "Paris") == Fraction(1)
    assert grade("Paris", " Paris ") == Fraction(1)


def test_strip_off_keeps_the_edges() -> None:
    assert grade(" Paris", "Paris", strip=False) == Fraction(0)
    assert grade(" Paris ", " Paris ", strip=False) == Fraction(1)


def test_casefold_off_is_case_sensitive() -> None:
    assert grade("PARIS", "paris") == Fraction(0)


def test_casefold_is_str_casefold_not_lower() -> None:
    # "ß".casefold() == "ss" but "ß".lower() == "ß".
    assert grade("Straße", "STRASSE", casefold=True) == Fraction(1)
    assert grade("Straße", "STRASSE") == Fraction(0)


def test_collapse_whitespace_makes_each_run_one_space() -> None:
    assert grade("a  b", "a b", collapse_whitespace=True) == Fraction(1)
    assert grade("a\t\n \r\n b", "a b", collapse_whitespace=True) == Fraction(1)
    assert grade("a  b", "a b") == Fraction(0)


def test_collapse_whitespace_applies_to_the_expected_text_too() -> None:
    assert grade("a b", "a \n\n b", collapse_whitespace=True) == Fraction(1)


def test_collapse_whitespace_uses_unicode_whitespace() -> None:
    # re "\s" matches U+00A0 and U+2003 in a str pattern.
    assert grade("a\u00a0\u2003b", "a b", collapse_whitespace=True) == Fraction(1)


def test_collapse_does_not_remove_the_space_between_words() -> None:
    assert grade("ab", "a b", collapse_whitespace=True) == Fraction(0)


def test_strip_and_collapse_together() -> None:
    assert grade("  a \n b  ", "a b", collapse_whitespace=True) == Fraction(1)


def test_collapse_without_strip_keeps_one_edge_space() -> None:
    # Strip is off: the edge whitespace becomes one space and stays.
    assert grade("  a  ", "a", strip=False, collapse_whitespace=True) == Fraction(0)
    assert grade("  a  ", " a ", strip=False, collapse_whitespace=True) == Fraction(1)


def test_all_options_together() -> None:
    result = grade(
        "  The   CAPITAL\n is   PARIS ",
        "the capital is paris",
        casefold=True,
        collapse_whitespace=True,
    )
    assert result == Fraction(1)


def test_no_unicode_normalization() -> None:
    composed = "é"
    decomposed = "é"
    assert grade(composed, decomposed, casefold=True, collapse_whitespace=True) == Fraction(0)
    assert grade(composed, composed, casefold=True, collapse_whitespace=True) == Fraction(1)


def test_empty_output_and_empty_expected_are_equal() -> None:
    assert grade("   ", "") == Fraction(1)
    assert grade("", "x") == Fraction(0)


def test_missing_expected_is_a_value_error() -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - the spec gives no message text
        ExactGrader("exact-answer", ExactOptions()).score(case(None), "x")


def test_class_attributes() -> None:
    grader = ExactGrader("exact-answer", ExactOptions())
    assert grader.kind == "deterministic"
    assert grader.type_name == "exact"
    assert grader.grader_id == "exact-answer"


def test_fingerprint_data_default_has_all_three_options() -> None:
    data = ExactGrader("exact-answer", ExactOptions()).fingerprint_data()
    assert data == {"casefold": False, "collapse_whitespace": False, "strip": True}


def test_fingerprint_data_carries_the_values() -> None:
    options = ExactOptions(strip=False, casefold=True, collapse_whitespace=True)
    data = ExactGrader("g", options).fingerprint_data()
    assert data == {"casefold": True, "collapse_whitespace": True, "strip": False}


def test_case_result_is_frozen() -> None:
    result = CaseResult(score=Fraction(1))
    assert result.warning is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.score = Fraction(0)  # type: ignore[misc]


def test_graders_registry_has_exact() -> None:
    assert dict(GRADERS) == {"exact": ExactGrader}


def test_build_grader_from_config() -> None:
    config = ExactGraderConfig(id="exact-answer", type="exact", options=ExactOptions(casefold=True))
    grader = build_grader(config)
    assert isinstance(grader, ExactGrader)
    assert grader.grader_id == "exact-answer"
    assert grader.fingerprint_data() == {
        "casefold": True,
        "collapse_whitespace": False,
        "strip": True,
    }
    assert grader.score(case("paris"), " Paris ").score == Fraction(1)


def test_acceptance_case_without_expected_and_exact_grader_names_the_case_id(
    tmp_path: Path,
) -> None:
    config_text = textwrap.dedent(
        """\
        version: 1
        providers:
          demo:
            type: fake
        suites:
          - name: qa
            provider: demo
            model: m1
            prompt: prompts/p.yaml
            cases: cases/c.jsonl
            graders:
              - id: exact-answer
                type: exact
        """
    )
    (tmp_path / "evalpin.yaml").write_text(config_text, encoding="utf-8")
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "p.yaml").write_text(
        "messages:\n  - role: user\n    content: hello\n", encoding="utf-8"
    )
    (tmp_path / "cases").mkdir()
    (tmp_path / "cases" / "c.jsonl").write_text('{"id": "q-007", "vars": {}}\n', encoding="utf-8")
    with pytest.raises(ConfigError) as info:
        load_project(tmp_path / "evalpin.yaml")
    assert info.value.lines() == [
        'error: cases/c.jsonl: line 1: expected: case "q-007" has no "expected". '
        "The exact grader needs it."
    ]
