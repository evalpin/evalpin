"""The examples of ``docs/gates.md`` run, and their output is correct (#76)."""

from __future__ import annotations

import re
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Final

import pytest
import yaml

from evalpin import cli
from evalpin.config import Gate
from evalpin.scoring import MetricScore, apply_gate, format_units, gate_units, to_units

ROOT: Final = Path(__file__).resolve().parents[2]
TEXT: Final = (ROOT / "docs" / "gates.md").read_text(encoding="utf-8")
BLOCKS: Final[dict[str, str]] = dict(
    re.findall(r"<!-- ([a-z]+: \S+) -->\n```[a-z]+\n(.*?)```\n", TEXT, re.S)
)
CONFIG: Final = Path("evalpin.yaml")
OLD_GATE: Final = "        gate:\n          min: 0.7\n"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make the current folder the project of ``evalpin init``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    assert cli.main(["init"]) == 0
    return tmp_path


def git(*arguments: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    subprocess.run(["git", *identity, *arguments], check=True, capture_output=True)  # noqa: S603, S607


def commit() -> None:
    git("add", ".")
    git("commit", "-q", "-m", "text")


def replace(old: str, new: str) -> None:
    text = CONFIG.read_text(encoding="utf-8")
    assert text.count(old) == 1
    CONFIG.write_text(text.replace(old, new), encoding="utf-8")


def test_worked_example_of_the_gate() -> None:
    block = re.search(r"```yaml\n(gate:\n.*?)```", TEXT, re.S)
    table = re.search(r"<!-- example: gate -->\n((?:\|.*\n)+)", TEXT)
    assert block is not None
    assert table is not None
    gate = gate_units(Gate(**yaml.safe_load(block[1])["gate"]))
    rows = [[c.strip() for c in row.strip("|").split("|")] for row in table[1].splitlines()[2:]]
    assert len(rows) == 4
    base = to_units(Fraction(18, 20))
    for replies, score_text, drop_text, max_drop, minimum, code in rows:
        score = to_units(Fraction(int(replies.removesuffix(" of 20")), 20))
        metric = MetricScore("qa", "g", score, 20, "same", gate, ())
        item = apply_gate(metric, base_e4=base, base_fingerprint="same")
        assert (format_units(score), format_units(base - score)) == (score_text, drop_text)
        assert (max_drop == "Fail", minimum == "Fail") == (item.over_max_drop, item.below_min)
        assert (code == "1") == (item.result == "FAIL")


def run(name: str) -> None:
    """Run the commands of a block, and compare each exit code."""
    commands = re.findall(r"^evalpin (.+?) +# exit (\d)$", BLOCKS[f"commands: {name}"], re.M)
    assert len(commands) == BLOCKS[f"commands: {name}"].count("\n")
    assert [cli.main(command.split()) for command, _ in commands] == [int(c) for _, c in commands]


def test_each_block_has_a_marker() -> None:
    assert TEXT.count("\n```") == 2 * len(BLOCKS) + 2  # and the gate of the example with 20 cases


@pytest.mark.usefixtures("project")
def test_max_fails_if_one_reply_has_the_text(capsys: pytest.CaptureFixture[str]) -> None:
    with CONFIG.open("a", encoding="utf-8") as file:
        file.write(BLOCKS["lines: max"])
    assert cli.main(["check", "--write-scores"]) == 0
    replace("reply: green", "reply: Sorry, I do not know.")
    assert cli.main(["record"]) == 0
    replace("min: 0.7", "min: 0.1")  # only the new gate can fail
    capsys.readouterr()
    assert cli.main(["check", "--write-scores"]) == 1
    assert "FAIL   qa/no-apology    0.2500" in capsys.readouterr().out


@pytest.mark.usefixtures("project")
def test_the_example_of_the_gate(capsys: pytest.CaptureFixture[str]) -> None:
    """Change the limit, lose one more reply, and then accept the lower score."""
    git("init", "-q", "-b", "main")
    replace(OLD_GATE, BLOCKS["lines: gate"])
    run("gate")
    commit()

    git("switch", "-q", "-c", "change")
    assert '`reply: "7"` to `reply: seven`' in TEXT
    replace('reply: "7"', "reply: seven")
    run("drop")
    assert BLOCKS["output: drop"] in capsys.readouterr().out
    assert cli.main(["check"]) == 0  # without a base branch, ``max_drop`` does not apply
    commit()

    replace("max_drop: 0.1", "max_drop: 0.25")
    assert cli.main(["check", "--write-scores"]) == 0
    capsys.readouterr()
    assert cli.main(["check", "--base-ref", "main"]) == 0
    assert BLOCKS["output: weaker"] in capsys.readouterr().out


@pytest.mark.usefixtures("project")
def test_a_new_or_changed_grader_has_no_base_score(capsys: pytest.CaptureFixture[str]) -> None:
    """``max_drop`` does not apply, and ``min`` still does."""
    git("init", "-q", "-b", "main")
    commit()
    git("switch", "-q", "-c", "change")
    replace(OLD_GATE, OLD_GATE + "          max_drop: 0.1\n")
    replace("type: exact", "type: contains")
    assert cli.main(["check", "--write-scores"]) == 0
    commit()
    capsys.readouterr()
    assert cli.main(["check", "--base-ref", "main"]) == 0
    output = capsys.readouterr().out
    assert "`max_drop` is not checked" in output
    replace("min: 0.7", "min: 0.8")
    assert cli.main(["check", "--write-scores", "--base-ref", "main"]) == 1


def test_the_numbers_in_the_text() -> None:
    drop = re.search(
        r"With 7 cases, 1/7 is ([\d.]+)\. Round it up, and set `max_drop: ([\d.]+)`", TEXT
    )
    assert drop is not None
    assert drop[1] == f"{1 / 7:.6f}"
    limit = to_units(Fraction(drop[2]))
    assert limit - 1 < Fraction(10_000, 7) <= limit
    many = re.search(
        r"With ([\d,]+) cases or more, one wrong reply can\s+give the score 1\.0000", TEXT
    )
    assert many is not None
    cases = int(many[1].replace(",", ""))
    assert to_units(Fraction(cases - 1, cases)) == 10_000
    assert to_units(Fraction(cases - 2, cases - 1)) == 9_999
    assert "If they are different from the file, the exit code is 3." in " ".join(TEXT.split())


@pytest.mark.usefixtures("project")
@pytest.mark.parametrize(
    ("old", "new"),
    [("model: judge-1", "model: judge-2"), ("temperature: 0", "temperature: 1")],
)
def test_a_changed_judge_has_no_base_score(
    capsys: pytest.CaptureFixture[str], old: str, new: str
) -> None:
    git("init", "-q", "-b", "main")
    replace(
        "providers:\n",
        "providers:\n"
        "  judge:\n"
        "    type: fake\n"
        '    default_reply: \'{"score": 2, "reason": "x"}\'\n',
    )
    with CONFIG.open("a", encoding="utf-8") as file:
        file.write(
            "      - id: tone\n"
            "        type: llm-rubric\n"
            "        provider: judge\n"
            "        model: judge-1\n"
            "        params: {temperature: 0}\n"
            "        options: {rubric: '2 is polite, 1 is not.', scale: 2}\n"
            "        gate: {min: 0.5, max_drop: 0}\n"
        )
    assert cli.main(["record"]) == 0
    commit()
    replace(old, new)
    assert cli.main(["record"]) == 0
    capsys.readouterr()
    assert cli.main(["check", "--base-ref", "main"]) == 0
    assert "warning: qa/tone: grader changed (" in capsys.readouterr().out


@pytest.mark.usefixtures("project")
@pytest.mark.parametrize(("option", "score"), [("", "0.8750"), (", pass_at: 4", "0.7500")])
def test_the_step_of_a_judge(capsys: pytest.CaptureFixture[str], option: str, score: str) -> None:
    """One of 4 cases has the grade 3 of 5. With ``pass_at``, it moves the score by 1/4."""
    assert "With a `scale` above 2 and no `pass_at`, a judge has more than two" in TEXT
    assert "With `pass_at`, a judge gives 0 or 1 for each case" in TEXT
    replace(
        "providers:\n",
        "providers:\n"
        "  judge:\n"
        "    type: fake\n"
        "    rules:\n"
        "      - match: Venus\n"
        '        reply: \'{"score": 3, "reason": "x"}\'\n'
        '    default_reply: \'{"score": 5, "reason": "x"}\'\n',
    )
    with CONFIG.open("a", encoding="utf-8") as file:
        file.write(
            "      - id: tone\n"
            "        type: llm-rubric\n"
            "        provider: judge\n"
            "        model: judge-1\n"
            f"        options: {{rubric: '5 is polite, 1 is not.', scale: 5{option}}}\n"
        )
    assert cli.main(["record"]) == 0
    capsys.readouterr()
    assert cli.main(["check"]) == 0
    assert re.search(rf"qa/tone +{score} ", capsys.readouterr().out)
