"""Tests for the score file (#11). The expected values are written by hand."""

from __future__ import annotations

import json
import os
import re
import socket
from fractions import Fraction
from pathlib import Path

import pytest
from pydantic import ValidationError

import evalpin
from evalpin.config import Case, ExactGraderConfig, Gate
from evalpin.graders.deterministic import DeterministicGrader, build_grader
from evalpin.paths import SCORE_FILE, score_file_path
from evalpin.scorefile import (
    FORMAT_VERSION,
    MISMATCH,
    GateEntry,
    MetricEntry,
    ScoreFile,
    ScoreFileError,
    ScoreFileVersionError,
    SuiteEntry,
    differences,
    from_metrics,
    read_score_file,
    score_file_bytes,
    updated,
    write_if_changed,
)
from evalpin.scoring import GateUnits, MetricScore, gate_units, metric_score, score_replies

# Digest of the default exact grader with id "exact-answer" (printf | sha256sum, see test_keys.py).
FP_A = "sha256:21468f42b541ae9167c3db020e66b704e5da96f646e60e2fba9c7deb902bd710"
FP_B = "sha256:5ed1d31ca3961de156b70e74cb083b80802b7cf3ecbaebf5584e341fa0dc6712"

# With evalpin_version, version 0.1.0, a real fingerprint, only exact-answer.
GOLDEN_BYTES = (
    b"{\n"
    b'  "evalpin_version": "0.1.0",\n'
    b'  "format_version": 1,\n'
    b'  "suites": {\n'
    b'    "support-qa": {\n'
    b'      "metrics": {\n'
    b'        "exact-answer": {\n'
    b'          "case_count": 20,\n'
    b'          "gate": {\n'
    b'            "max_drop_e4": 500,\n'
    b'            "min_e4": 7000\n'
    b"          },\n"
    b'          "grader_fingerprint": "' + FP_A.encode() + b'",\n'
    b'          "score_e4": 8500\n'
    b"        }\n"
    b"      }\n"
    b"    }\n"
    b"  }\n"
    b"}\n"
)


def score_metric(
    suite: str, grader: DeterministicGrader, cases: list[Case], outputs: dict[str, str]
) -> MetricScore:
    """Score each case, in the order of ``cases``."""
    scores = score_replies(suite, grader, [(case, outputs[case.id]) for case in cases])
    return metric_score(
        suite, grader, [(case.id, score) for case, score in zip(cases, scores, strict=True)]
    )


class NetworkBlockedError(RuntimeError):
    """Raised when a test tries to use the network."""


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: object, **_kwargs: object) -> None:
        message = "network access is blocked in unit tests"
        raise NetworkBlockedError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def metric(
    score_e4: int = 8500,
    case_count: int = 20,
    gate: GateEntry | None = None,
    fingerprint: str = FP_A,
) -> MetricEntry:
    return MetricEntry(
        case_count=case_count, gate=gate, grader_fingerprint=fingerprint, score_e4=score_e4
    )


def suite(**metrics: MetricEntry) -> SuiteEntry:
    return SuiteEntry(metrics=dict(metrics))


def file_of(suites: dict[str, SuiteEntry], version: str = "0.1.0") -> ScoreFile:
    return ScoreFile(evalpin_version=version, format_version=1, suites=suites)


def golden_file() -> ScoreFile:
    gate = GateEntry(max_drop_e4=500, min_e4=7000)
    entry = metric(8500, 20, gate)
    return file_of({"support-qa": suite(**{"exact-answer": entry})})


def doc(score_e4: str = "8500", version: str = "1", extra: str = "") -> str:
    return (
        '{"evalpin_version": "0.1.0", "format_version": ' + version + ', "suites": {"qa": '
        '{"metrics": {"g": {"case_count": 4, "grader_fingerprint": "' + FP_A + '", '
        '"score_e4": ' + score_e4 + extra + "}}}}}"
    )


def write_text(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "scores.json"
    path.write_text(text, encoding="utf-8")
    return path


def test_constants() -> None:
    assert FORMAT_VERSION == 1
    assert MISMATCH == "score file does not match the recordings"
    assert SCORE_FILE == "scores.json"


def test_score_file_path(tmp_path: Path) -> None:
    assert score_file_path(tmp_path) == tmp_path / ".evalpin" / "scores.json"


def test_score_file_error_exit_code() -> None:
    assert ScoreFileError.exit_code == 2


def test_golden_bytes() -> None:
    assert score_file_bytes(golden_file()) == GOLDEN_BYTES


def test_bytes_have_no_bom_and_one_final_newline() -> None:
    data = score_file_bytes(golden_file())
    assert not data.startswith(b"\xef\xbb\xbf")
    assert data.endswith(b"}\n")
    assert not data.endswith(b"\n\n")
    assert b"\r" not in data


def test_bytes_leave_out_a_gate_that_is_none() -> None:
    data = score_file_bytes(file_of({"qa": suite(g=metric(gate=None))}))
    assert b"gate" not in data
    assert b"null" not in data


def test_bytes_write_only_the_gate_keys_that_are_set() -> None:
    only_min = score_file_bytes(file_of({"qa": suite(g=metric(gate=GateEntry(min_e4=7000)))}))
    assert b'"gate": {\n            "min_e4": 7000\n          }' in only_min
    assert b"max_drop_e4" not in only_min
    only_drop = score_file_bytes(file_of({"qa": suite(g=metric(gate=GateEntry(max_drop_e4=0)))}))
    assert b'"gate": {\n            "max_drop_e4": 0\n          }' in only_drop
    only_max = score_file_bytes(file_of({"qa": suite(g=metric(gate=GateEntry(max_e4=0)))}))
    assert b'"gate": {\n            "max_e4": 0\n          }' in only_max
    assert b"min_e4" not in only_drop


def test_bytes_sort_keys_at_every_level() -> None:
    unsorted = file_of(
        {
            "zeta": suite(b=metric(), a=metric()),
            "alpha": suite(z=metric(gate=GateEntry(min_e4=1, max_drop_e4=2)), y=metric()),
        }
    )
    parsed_keys = json.loads(score_file_bytes(unsorted))
    assert list(parsed_keys["suites"]) == ["alpha", "zeta"]
    assert list(parsed_keys["suites"]["zeta"]["metrics"]) == ["a", "b"]
    assert list(parsed_keys["suites"]["alpha"]["metrics"]["z"]) == [
        "case_count",
        "gate",
        "grader_fingerprint",
        "score_e4",
    ]
    assert list(parsed_keys["suites"]["alpha"]["metrics"]["z"]["gate"]) == [
        "max_drop_e4",
        "min_e4",
    ]
    assert list(parsed_keys) == ["evalpin_version", "format_version", "suites"]


def test_bytes_do_not_depend_on_insertion_order() -> None:
    one = file_of({"a": suite(x=metric(1), y=metric(2)), "b": suite(z=metric(3))})
    two = file_of({"b": suite(z=metric(3)), "a": suite(y=metric(2), x=metric(1))})
    assert score_file_bytes(one) == score_file_bytes(two)


def test_bytes_are_utf8_and_not_ascii_escaped() -> None:
    data = score_file_bytes(file_of({"qa": suite(g=metric())}, version="café"))
    assert "café".encode() in data
    assert b"\\u" not in data


def test_bytes_integers_are_written_as_integers() -> None:
    data = score_file_bytes(golden_file()).decode("utf-8")
    assert '"score_e4": 8500\n' in data
    assert "8500.0" not in data


def test_read_missing_file_is_none(tmp_path: Path) -> None:
    assert read_score_file(tmp_path / "nope" / "scores.json") is None


def test_read_golden_bytes(tmp_path: Path) -> None:
    path = tmp_path / "scores.json"
    path.write_bytes(GOLDEN_BYTES)
    assert read_score_file(path) == golden_file()


def test_write_then_read_round_trip(tmp_path: Path) -> None:
    path = tmp_path / ".evalpin" / "scores.json"
    original = golden_file()
    assert write_if_changed(path, original) is True
    assert path.read_bytes() == GOLDEN_BYTES
    assert read_score_file(path) == original


def test_read_accepts_a_bom(tmp_path: Path) -> None:
    path = tmp_path / "scores.json"
    path.write_bytes(b"\xef\xbb\xbf" + GOLDEN_BYTES)
    assert read_score_file(path) == golden_file()


@pytest.mark.parametrize(
    "text",
    [
        doc(score_e4="8500.0"),  # a float
        doc(score_e4="8.5e3"),  # a float with an exponent
        doc(score_e4="NaN"),
        doc(score_e4="Infinity"),
        doc(score_e4="-Infinity"),
        doc(score_e4="true"),  # a bool is not an integer
        doc(score_e4="false"),
        doc(score_e4='"8500"'),  # a string
        doc(score_e4="null"),
        doc(score_e4="-1"),
        doc(score_e4="10001"),
        doc(extra=', "score_e4": 7500'),  # a duplicate key
        doc(extra=', "unknown": 1'),  # an extra key
        '{"format_version": 2, "format_version": 1}',  # a duplicate key
        '{"format_version": 2',  # not JSON
        "",
        "not json",
        "[]",
        "null",
        "{",
        '{"evalpin_version": "0.1.0"}',
    ],
)
def test_read_rejects_a_bad_file_with_a_one_line_message(tmp_path: Path, text: str) -> None:
    path = write_text(tmp_path, text)
    with pytest.raises(ScoreFileError) as info:
        read_score_file(path)
    message = str(info.value)
    assert message.startswith(f"error: {path.as_posix()}: the score file cannot be read. ")
    assert "\n" not in message
    assert "\r" not in message
    assert info.value.exit_code == 2


# The files of another version. The last ones have floats and unknown keys, which version 1
# does not permit. So a strict parse before the version check would call them damaged.
OTHER_VERSIONS = [
    pytest.param(doc(version="2"), "2", id="newer"),
    pytest.param(doc(version="0"), "0", id="zero"),
    pytest.param(doc(version="true"), "true", id="bool"),
    pytest.param(doc(version="1.0"), "1.0", id="float"),
    pytest.param(doc(version='"1"'), '"1"', id="text"),
    pytest.param(doc(version="null"), "null", id="null"),
    pytest.param(doc(version='"a\\n\\u001b[31m"'), '"a\\n\\u001b[31m"', id="control"),
    pytest.param(doc(version='"' + "x" * 500 + '"'), '"' + "x" * 39 + "...", id="long"),
    pytest.param(doc(version="[" * 900 + "]" * 900), "of a wrong type", id="deep"),
    pytest.param('{"format_version": 2, "scores": [0.75], "new": NaN}', "2", id="new-shape"),
    pytest.param("\ufeff" + doc(version="2", score_e4="0.85"), "2", id="bom-and-float"),
]


@pytest.mark.parametrize(("text", "shown"), OTHER_VERSIONS)
def test_another_format_version_has_its_own_error(tmp_path: Path, text: str, shown: str) -> None:
    path = write_text(tmp_path, text)
    with pytest.raises(ScoreFileVersionError) as info:
        read_score_file(path)
    assert str(info.value) == (
        f"error: {path.as_posix()}: the score file has format_version {shown}, "
        "and this evalpin reads format_version 1. "
        "Use the evalpin version that wrote the file, or delete the file and record again."
    )
    assert info.value.exit_code == 2


@pytest.mark.parametrize("version", [True, 1.0, 2])
def test_the_model_accepts_only_the_integer_1(version: object) -> None:
    with pytest.raises(ValidationError):
        ScoreFile.model_validate(
            {"evalpin_version": "0.1.0", "format_version": version, "suites": {}}
        )


def test_the_version_error_is_not_a_damaged_file_error() -> None:
    """``record`` catches ``ScoreFileError`` and writes a new file. It must not catch this one."""
    assert not issubclass(ScoreFileVersionError, ScoreFileError)


@pytest.mark.parametrize(("text", "shown"), OTHER_VERSIONS)
def test_write_if_changed_keeps_a_file_of_another_version(
    tmp_path: Path, text: str, shown: str
) -> None:
    path = write_text(tmp_path, text)
    before = path.read_bytes()
    with pytest.raises(ScoreFileVersionError, match=re.escape(f"format_version {shown}")):
        write_if_changed(path, golden_file())
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_read_rejects_a_duplicate_key_at_any_level(tmp_path: Path) -> None:
    text = '{"evalpin_version": "0.1.0", "format_version": 1, "suites": {}, "suites": {}}'
    with pytest.raises(ScoreFileError):
        read_score_file(write_text(tmp_path, text))


def test_read_rejects_a_duplicate_suite_name(tmp_path: Path) -> None:
    text = (
        '{"evalpin_version": "0.1.0", "format_version": 1, "suites": '
        '{"qa": {"metrics": {}}, "qa": {"metrics": {}}}}'
    )
    with pytest.raises(ScoreFileError):
        read_score_file(write_text(tmp_path, text))


@pytest.mark.parametrize(
    "fragment",
    [
        '"case_count": 0',
        '"case_count": -3',
        '"grader_fingerprint": "sha256:ABC"',
        '"grader_fingerprint": "md5:' + "a" * 64 + '"',
        '"grader_fingerprint": "sha256:' + "A" * 64 + '"',
        '"grader_fingerprint": "sha256:' + "a" * 63 + '"',
        '"grader_fingerprint": "sha256:' + "a" * 65 + '"',
    ],
)
def test_read_rejects_a_bad_metric_field(tmp_path: Path, fragment: str) -> None:
    field = fragment.split(":", maxsplit=1)[0]
    text = doc()
    # Replace the field of the document, or add it when the document has no such key.
    entry = json.loads(text)
    entry["suites"]["qa"]["metrics"]["g"].pop(field.strip('"'))
    base = json.dumps(entry)
    base = base.replace('"score_e4"', fragment + ', "score_e4"')
    with pytest.raises(ScoreFileError):
        read_score_file(write_text(tmp_path, base))


@pytest.mark.parametrize(
    "gate",
    [
        '{"min_e4": 7000.0}',
        '{"min_e4": 10001}',
        '{"min_e4": -1}',
        '{"max_drop_e4": true}',
        '{"max_drop_e4": 10001}',
        '{"max_e4": 10001}',
        '{"max_e4": 1.0}',
        '{"max_rise_e4": 0}',  # a key that is not in this format
    ],
)
def test_read_rejects_a_bad_gate(tmp_path: Path, gate: str) -> None:
    text = doc(extra=', "gate": ' + gate)
    with pytest.raises(ScoreFileError):
        read_score_file(write_text(tmp_path, text))


def test_read_accepts_a_gate_with_one_key(tmp_path: Path) -> None:
    text = doc(extra=', "gate": {"min_e4": 0}')
    result = read_score_file(write_text(tmp_path, text))
    assert result is not None
    assert result.suites["qa"].metrics["g"].gate == GateEntry(min_e4=0)


def test_read_rejects_invalid_utf8(tmp_path: Path) -> None:
    path = tmp_path / "scores.json"
    path.write_bytes(b'{"evalpin_version": "\xff\xfe"}')
    with pytest.raises(ScoreFileError) as info:
        read_score_file(path)
    assert "\n" not in str(info.value)
    assert str(info.value).startswith(f"error: {path.as_posix()}: the score file cannot be read. ")


def test_read_a_directory_is_a_score_file_error(tmp_path: Path) -> None:
    with pytest.raises(ScoreFileError) as info:
        read_score_file(tmp_path)
    assert str(info.value).startswith(
        f"error: {tmp_path.as_posix()}: the score file cannot be read. "
    )
    assert "\n" not in str(info.value)


def test_read_deeply_nested_json_is_a_score_file_error(tmp_path: Path) -> None:
    path = write_text(tmp_path, "[" * 200000 + "]" * 200000)
    with pytest.raises(ScoreFileError) as info:
        read_score_file(path)
    assert "\n" not in str(info.value)


@pytest.mark.parametrize(
    "name",
    ["a\\nerror: fake line", "a\\u001b[31m", "A", "a.b", "", "\\u202ea"],
    ids=["newline", "escape-sequence", "upper-case", "dot", "empty", "bidi-override"],
)
@pytest.mark.parametrize("place", ["suite", "metric"])
def test_read_rejects_a_name_that_a_config_cannot_have(
    tmp_path: Path, place: str, name: str
) -> None:
    old = '"qa"' if place == "suite" else '"g"'
    text = doc().replace(old, f'"{name}"')
    assert text != doc()
    with pytest.raises(ScoreFileError) as caught:
        read_score_file(write_text(tmp_path, text))
    assert len(str(caught.value).splitlines()) == 1


def test_read_error_names_the_path_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_text(tmp_path, "not json")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ScoreFileError) as info:
        read_score_file(Path("scores.json"))
    assert str(info.value).startswith("error: scores.json: the score file cannot be read. ")


def test_from_metrics_groups_by_suite() -> None:
    metrics = [
        MetricScore("qa", "g1", 7500, 4, FP_A, None, (("c", Fraction(1)),)),
        MetricScore("qa", "g2", 5000, 4, FP_B, GateUnits(min_e4=7000), ()),
        MetricScore("other", "g1", 10000, 1, FP_A, GateUnits(min_e4=7000, max_drop_e4=500), ()),
    ]
    assert from_metrics(metrics) == {
        "qa": SuiteEntry(
            metrics={
                "g1": MetricEntry(case_count=4, gate=None, grader_fingerprint=FP_A, score_e4=7500),
                "g2": MetricEntry(
                    case_count=4,
                    gate=GateEntry(min_e4=7000),
                    grader_fingerprint=FP_B,
                    score_e4=5000,
                ),
            }
        ),
        "other": SuiteEntry(
            metrics={
                "g1": MetricEntry(
                    case_count=1,
                    gate=GateEntry(min_e4=7000, max_drop_e4=500),
                    grader_fingerprint=FP_A,
                    score_e4=10000,
                )
            }
        ),
    }


def test_from_metrics_empty() -> None:
    assert from_metrics([]) == {}


def test_updated_without_existing_file() -> None:
    calculated = {"qa": suite(g=metric())}
    result = updated(None, calculated, config_suites=["qa"])
    assert result.suites == calculated
    assert result.evalpin_version == evalpin.__version__
    assert result.format_version == 1


def test_updated_replaces_calculated_suites_and_sets_the_version() -> None:
    existing = file_of({"qa": suite(g=metric(1000), old=metric(2000))}, version="0.0.1")
    calculated = {"qa": suite(g=metric(9000))}
    result = updated(existing, calculated, config_suites=["qa"])
    assert result.suites == {"qa": suite(g=metric(9000))}  # "old" is gone: the suite is replaced
    assert result.evalpin_version == evalpin.__version__
    assert result.format_version == 1


def test_updated_keeps_a_suite_that_is_in_the_config_and_not_calculated() -> None:
    existing = file_of({"qa": suite(g=metric(1000)), "other": suite(g=metric(2000))})
    result = updated(existing, {"qa": suite(g=metric(9000))}, config_suites=["qa", "other"])
    assert result.suites == {"qa": suite(g=metric(9000)), "other": suite(g=metric(2000))}


def test_updated_drops_a_suite_that_is_not_in_the_config() -> None:
    existing = file_of({"qa": suite(g=metric(1000)), "gone": suite(g=metric(2000))})
    result = updated(existing, {"qa": suite(g=metric(9000))}, config_suites=["qa"])
    assert result.suites == {"qa": suite(g=metric(9000))}


def test_updated_adds_a_new_suite() -> None:
    existing = file_of({"qa": suite(g=metric(1000))})
    result = updated(existing, {"new": suite(g=metric(3000))}, config_suites=["qa", "new"])
    assert result.suites == {"qa": suite(g=metric(1000)), "new": suite(g=metric(3000))}


def test_compared_fields_ignore_the_version() -> None:
    one = file_of({"qa": suite(g=metric())}, version="0.1.0")
    two = file_of({"qa": suite(g=metric())}, version="9.9.9")
    assert one.suites == two.suites


@pytest.mark.parametrize(
    "other",
    [
        file_of({"qa": suite(g=metric(score_e4=1))}),
        file_of({"qa": suite(g=metric(case_count=1))}),
        file_of({"qa": suite(g=metric(fingerprint=FP_B))}),
        file_of({"qa": suite(g=metric(gate=GateEntry(min_e4=1)))}),
        file_of({"qa": suite(g=metric(), h=metric())}),
        file_of({"other": suite(g=metric())}),
        file_of({}),
    ],
)
def test_compared_fields_see_every_other_field(other: ScoreFile) -> None:
    base = file_of({"qa": suite(g=metric())})
    assert base.suites != other.suites


def test_compared_fields_tell_a_missing_gate_from_gate_zero() -> None:
    none_gate = file_of({"qa": suite(g=metric(gate=None))})
    zero_gate = file_of({"qa": suite(g=metric(gate=GateEntry(min_e4=0)))})
    assert none_gate.suites != zero_gate.suites


def test_differences_equal_is_empty() -> None:
    committed = file_of({"qa": suite(g=metric())}, version="0.0.1")
    assert differences(committed, {"qa": suite(g=metric())}, suites=["qa"]) == ()


def test_differences_ignore_the_version() -> None:
    committed = file_of({"qa": suite(g=metric())}, version="0.0.1")
    calculated = updated(committed, {"qa": suite(g=metric())}, config_suites=["qa"])
    assert calculated.evalpin_version == evalpin.__version__
    assert differences(committed, calculated.suites, suites=["qa"]) == ()


def test_differences_no_file() -> None:
    assert differences(None, {"qa": suite(g=metric())}, suites=["qa"]) == (
        "the score file does not exist",
    )


def test_differences_score() -> None:
    committed = file_of({"qa": suite(**{"exact-answer": metric(9000)})})
    calculated = {"qa": suite(**{"exact-answer": metric(7500)})}
    assert differences(committed, calculated, suites=["qa"]) == (
        "qa/exact-answer: score is 0.9000 in the file, 0.7500 from the recordings",
    )


def test_differences_case_count() -> None:
    committed = file_of({"qa": suite(g=metric(case_count=3))})
    calculated = {"qa": suite(g=metric(case_count=4))}
    assert differences(committed, calculated, suites=["qa"]) == (
        "qa/g: case_count is 3 in the file, 4 from the recordings",
    )


def test_differences_fingerprint() -> None:
    committed = file_of({"qa": suite(g=metric(fingerprint=FP_A))})
    calculated = {"qa": suite(g=metric(fingerprint=FP_B))}
    assert differences(committed, calculated, suites=["qa"]) == (
        "qa/g: the file has the scores of a different grader config",
    )


def test_differences_gate_names_the_metric_and_the_field() -> None:
    committed = file_of({"qa": suite(g=metric(gate=GateEntry(min_e4=7000)))})
    calculated = {"qa": suite(g=metric(gate=GateEntry(min_e4=7500)))}
    (line,) = differences(committed, calculated, suites=["qa"])
    assert line.startswith("qa/g: gate")


def test_differences_gate_added_or_removed() -> None:
    with_gate = file_of({"qa": suite(g=metric(gate=GateEntry(min_e4=7000)))})
    no_gate = {"qa": suite(g=metric())}
    assert len(differences(with_gate, no_gate, suites=["qa"])) == 1
    assert len(differences(file_of(no_gate), with_gate.suites, suites=["qa"])) == 1


def test_differences_gate_zero_is_not_no_gate() -> None:
    committed = file_of({"qa": suite(g=metric(gate=None))})
    calculated = {"qa": suite(g=metric(gate=GateEntry(max_drop_e4=0)))}
    assert len(differences(committed, calculated, suites=["qa"])) == 1


def test_differences_metric_missing_in_the_file() -> None:
    committed = file_of({"qa": suite(g=metric())})
    calculated = {"qa": suite(**{"exact-answer": metric(), "g": metric()})}
    assert differences(committed, calculated, suites=["qa"]) == (
        "qa/exact-answer: missing in the file",
    )


def test_differences_metric_in_the_file_not_in_the_config() -> None:
    committed = file_of({"qa": suite(g=metric(), **{"old-grader": metric()})})
    calculated = {"qa": suite(g=metric())}
    assert differences(committed, calculated, suites=["qa"]) == (
        "qa/old-grader: in the file, not in the config",
    )


def test_differences_suite_missing_in_the_file() -> None:
    committed = file_of({"other": suite(g=metric())})
    calculated = {"qa": suite(g=metric())}
    assert differences(committed, calculated, suites=["qa"]) == ("qa: missing in the file",)


def test_differences_suite_in_the_file_and_not_calculated() -> None:
    committed = file_of({"qa": suite(g=metric()), "old": suite(g=metric())})
    calculated = {"qa": suite(g=metric())}
    assert differences(committed, calculated, suites=["qa", "old", "none"]) == (
        "old: in the file, not in the config",
    )


@pytest.mark.parametrize(
    ("calculated", "lines"),
    [
        ({}, []),  # a suite with no score, for example with a stale recording
        ({"first": suite(g=metric())}, ["first: missing in the file"]),
    ],
)
def test_differences_of_a_later_suite_are_not_hidden(
    calculated: dict[str, SuiteEntry], lines: list[str]
) -> None:
    committed = file_of({"last": suite(g=metric(1))})
    result = differences(
        committed, {**calculated, "last": suite(g=metric(2))}, suites=["first", "last"]
    )
    assert result == (*lines, "last/g: score is 0.0001 in the file, 0.0002 from the recordings")


def test_differences_compare_only_the_given_suites() -> None:
    committed = file_of({"qa": suite(g=metric()), "other": suite(g=metric(1))})
    calculated = {"qa": suite(g=metric()), "other": suite(g=metric(2)), "third": suite(g=metric())}
    assert differences(committed, calculated, suites=["qa"]) == ()
    assert differences(committed, calculated, suites=["qa", "other"]) == (
        "other/g: score is 0.0001 in the file, 0.0002 from the recordings",
    )


def test_differences_ignore_a_file_suite_that_is_not_asked_for() -> None:
    committed = file_of({"qa": suite(g=metric()), "stale": suite(g=metric())})
    assert differences(committed, {"qa": suite(g=metric())}, suites=["qa"]) == ()


def test_differences_are_sorted_one_line_each() -> None:
    committed = file_of(
        {"b": suite(z=metric(1), a=metric(1)), "a": suite(g=metric(1, case_count=2))}
    )
    calculated = {
        "b": suite(z=metric(2), a=metric(3)),
        "a": suite(g=metric(5, case_count=7)),
    }
    result = differences(committed, calculated, suites=["b", "a"])
    assert result == (
        "a/g: case_count is 2 in the file, 7 from the recordings",
        "a/g: score is 0.0001 in the file, 0.0005 from the recordings",
        "b/a: score is 0.0001 in the file, 0.0003 from the recordings",
        "b/z: score is 0.0001 in the file, 0.0002 from the recordings",
    )
    assert list(result) == sorted(result)


def test_acceptance_hand_edited_score_file_does_not_match_the_recordings(tmp_path: Path) -> None:
    """Criterion 2 of #11: a score edited by hand on disk is a difference named by field."""
    grader = build_grader(ExactGraderConfig(id="exact-answer", type="exact"))
    cases = [Case(id=f"q-{i}", vars={}, expected="x") for i in range(4)]
    outputs = {"q-0": "x", "q-1": "x", "q-2": "x", "q-3": "wrong"}
    calculated = from_metrics([score_metric("qa", grader, cases, outputs)])
    path = score_file_path(tmp_path)
    assert write_if_changed(path, updated(None, calculated, config_suites=["qa"])) is True
    on_disk = read_score_file(path)
    assert differences(on_disk, calculated, suites=["qa"]) == ()

    text = path.read_text(encoding="utf-8")
    assert text.count('"score_e4": 7500') == 1
    path.write_text(text.replace('"score_e4": 7500', '"score_e4": 9000'), encoding="utf-8")

    edited = read_score_file(path)
    result = differences(edited, calculated, suites=["qa"])
    assert result == ("qa/exact-answer: score is 0.9000 in the file, 0.7500 from the recordings",)
    assert MISMATCH == "score file does not match the recordings"


def test_acceptance_gate_change_is_a_difference() -> None:
    """A changed gate shows in the score file even if the scores are equal."""
    grader = build_grader(ExactGraderConfig(id="g", type="exact"))
    cases = [Case(id="q", vars={}, expected="x")]
    plain = score_metric("qa", grader, cases, {"q": "x"})
    gated = MetricScore(
        plain.suite,
        plain.grader_id,
        plain.score_e4,
        plain.case_count,
        plain.grader_fingerprint,
        gate_units(Gate(min=0.7, max_drop=0.05)),
        plain.case_scores,
    )
    committed = file_of(from_metrics([plain]))
    (line,) = differences(committed, from_metrics([gated]), suites=["qa"])
    assert line.startswith("qa/g: gate")


def test_write_if_changed_creates_the_file_and_the_folder(tmp_path: Path) -> None:
    path = score_file_path(tmp_path)
    assert write_if_changed(path, golden_file()) is True
    assert path.read_bytes() == GOLDEN_BYTES


def test_write_if_changed_false_and_no_write_when_only_the_version_differs(
    tmp_path: Path,
) -> None:
    path = tmp_path / ".evalpin" / "scores.json"
    assert write_if_changed(path, golden_file()) is True
    old_ns = 1_000_000_000 * 1_000_000_000  # an old, fixed time
    os.utime(path, ns=(old_ns, old_ns))
    before_bytes = path.read_bytes()
    before = path.stat()

    newer = golden_file().model_copy(update={"evalpin_version": "9.9.9"})
    assert write_if_changed(path, newer) is False

    assert path.read_bytes() == before_bytes
    assert b"0.1.0" in path.read_bytes()
    assert b"9.9.9" not in path.read_bytes()
    after = path.stat()
    assert after.st_mtime_ns == before.st_mtime_ns == old_ns
    assert after.st_ino == before.st_ino


def test_write_if_changed_true_and_new_bytes_when_a_score_differs(tmp_path: Path) -> None:
    path = tmp_path / ".evalpin" / "scores.json"
    write_if_changed(path, golden_file())
    changed = file_of(
        {
            "support-qa": suite(
                **{
                    "exact-answer": metric(
                        score_e4=8000, case_count=20, gate=GateEntry(max_drop_e4=500, min_e4=7000)
                    )
                }
            )
        }
    )
    assert write_if_changed(path, changed) is True
    assert path.read_bytes() == score_file_bytes(changed)
    assert path.read_bytes() == GOLDEN_BYTES.replace(b'"score_e4": 8500', b'"score_e4": 8000')


def test_write_if_changed_same_content_twice(tmp_path: Path) -> None:
    path = tmp_path / ".evalpin" / "scores.json"
    assert write_if_changed(path, golden_file()) is True
    assert write_if_changed(path, golden_file()) is False
    assert path.read_bytes() == GOLDEN_BYTES


def test_write_if_changed_gate_difference_writes(tmp_path: Path) -> None:
    path = tmp_path / ".evalpin" / "scores.json"
    write_if_changed(path, file_of({"qa": suite(g=metric())}))
    with_gate = file_of({"qa": suite(g=metric(gate=GateEntry(min_e4=7000)))})
    assert write_if_changed(path, with_gate) is True
    assert b"min_e4" in path.read_bytes()


def test_write_if_changed_replaces_a_file_that_cannot_be_read(tmp_path: Path) -> None:
    path = tmp_path / ".evalpin" / "scores.json"
    path.parent.mkdir()
    path.write_text("not json", encoding="utf-8")
    assert write_if_changed(path, golden_file()) is True
    assert path.read_bytes() == GOLDEN_BYTES


def test_write_if_changed_replaces_a_file_with_a_float(tmp_path: Path) -> None:
    path = tmp_path / ".evalpin" / "scores.json"
    path.parent.mkdir()
    path.write_text(doc(score_e4="8500.0"), encoding="utf-8")
    assert write_if_changed(path, file_of({"qa": suite(g=metric(case_count=4))})) is True
    assert read_score_file(path) is not None


def test_gate_units_feed_the_score_file_gate() -> None:
    """The gate of the config (0.70, 0.05) is written as 7000 and 500."""
    grader = build_grader(ExactGraderConfig(id="g", type="exact"))
    plain = score_metric("qa", grader, [Case(id="q", vars={}, expected="x")], {"q": "x"})
    units = gate_units(Gate(min=0.70, max_drop=0.05))
    assert units == GateUnits(min_e4=7000, max_drop_e4=500)
    assert plain.gate is None
