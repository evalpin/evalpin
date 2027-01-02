"""``docs/reference.md`` agrees with the code (#43).

The page marks each example with ``<!-- example: NAME -->`` and each field table with
``<!-- fields: MODEL ... -->``. The tests load and run the examples, and compare the tables with the
pydantic models. An example or a model with no test is a failure.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, NoReturn

import pytest
from pydantic import BaseModel

from evalpin import baseref, cli, config, json_report, recordings, render, scorefile, scoring
from evalpin.check_result import (
    CheckResult,
    GradeCause,
    GradeChange,
    GradeReview,
    JudgeGrade,
    WeakerGate,
    WeakerKind,
)
from evalpin.errors import (
    INTERRUPTED_EXIT_CODE,
    BaseRefError,
    ExitCode,
    UsageError,
)
from evalpin.graders.deterministic import (
    ContainsGrader,
    ExactGrader,
    RegexGrader,
    build_grader,
    fingerprint_data,
)
from evalpin.graders.rubric import LlmRubricGrader
from evalpin.keys import build_key_material, canonical_bytes, grader_fingerprint, request_key
from evalpin.render import make_environment, render_suite
from evalpin.run_check import run_check
from evalpin.strict_yaml import YamlError, load_yaml

if TYPE_CHECKING:
    from collections.abc import Callable

ROOT: Final = Path(__file__).resolve().parents[2]
PAGE: Final = ROOT / "docs" / "reference.md"
TEXT: Final = PAGE.read_text(encoding="utf-8")
EXAMPLES: Final[dict[str, str]] = dict(
    re.findall(r"<!-- example: ([a-z ]+) -->\n```[a-z]+\n(.*?)```\n", TEXT, re.S)
)
TABLES: Final[dict[str, str]] = {
    name: table
    for names, table in re.findall(r"<!-- fields: ([\w ]+) -->\n((?:\|.*\n)+)", TEXT)
    for name in names.split()
}


def models(module: Any) -> dict[str, type[BaseModel]]:
    """Return the public models of a module: the parts of the file formats."""
    return {
        name: value
        for name, value in vars(module).items()
        if isinstance(value, type)
        and issubclass(value, BaseModel)
        and value.__module__ == module.__name__
        and value.__name__ == name  # not an alias
        and not name.startswith("_")
    }


GRADER_TYPES: Final = {
    grader.type_name for grader in (ContainsGrader, ExactGrader, RegexGrader, LlmRubricGrader)
}
MODELS: Final = models(config) | models(recordings) | models(scorefile)


def rows(table: str) -> dict[str, list[str]]:
    """Return the cells of each row of a table by the code name in the first cell."""
    result: dict[str, list[str]] = {}
    for line in table.splitlines()[2:]:
        cells = [cell.strip() for cell in line.strip("|").split(" | ")]
        result[cells[0].strip("`")] = cells[1:]
    return result


def table_after(heading: str) -> dict[str, list[str]]:
    """Return the first table below a heading."""
    section = TEXT.split(f"\n{heading}\n", 1)[1]
    found = re.search(r"(?:^\|.*\n)+", section, re.M)
    assert found is not None
    return rows(found.group())


def write_project(root: Path, config_name: str = "config small") -> Path:
    (root / "prompts").mkdir()
    (root / "cases").mkdir()
    (root / "prompts/math.yaml").write_text(EXAMPLES["prompt"], encoding="utf-8")
    (root / "cases/math.jsonl").write_text(EXAMPLES["cases"], encoding="utf-8")
    path = root / "evalpin.yaml"
    path.write_text(EXAMPLES[config_name], encoding="utf-8")
    return path


def test_every_code_block_is_a_tested_example() -> None:
    assert TEXT.count("\n```") == 2 * len(EXAMPLES)
    assert set(EXAMPLES) == {
        "config small",
        "config full",
        "prompt",
        "cases",
        "recording",
        "scores",
        "canonical",
        "fingerprint",
        "annotation",
    }


@pytest.mark.parametrize("name", [name for name in EXAMPLES if name.startswith("config ")])
def test_the_loader_accepts_each_config(tmp_path: Path, name: str) -> None:
    project = config.load_project(write_project(tmp_path, name))
    assert [len(files.cases) for files in project.suites] == [2]


def test_the_full_config_sets_every_key(tmp_path: Path) -> None:
    loaded = config.load_project(write_project(tmp_path, "config full")).loaded.config
    suite = loaded.suites[0]
    openai = loaded.providers["openai"]
    assert isinstance(openai, config.OpenAICompatibleProviderConfig)
    parts: list[BaseModel | None] = [
        loaded,
        loaded.live,
        loaded.providers["demo"],
        openai,
        openai.prices["your-model"],
        suite,
    ]
    assert {grader.type for grader in suite.graders} == GRADER_TYPES
    for grader in suite.graders:
        parts += [grader, grader.options]
    gates = [grader.gate for grader in suite.graders if grader.gate is not None]
    assert set().union(*(gate.model_fields_set for gate in gates)) == set(config.Gate.model_fields)
    for part in parts:
        assert part is not None
        assert part.model_fields_set == set(type(part).model_fields)


def test_the_project_gives_the_files_of_the_page(tmp_path: Path) -> None:
    path = str(write_project(tmp_path))
    assert cli.main(["record", "--config", path]) == 0
    assert cli.main(["check", "--config", path]) == 0
    for name, file in (("recording", "recordings/math/q-1.json"), ("scores", "scores.json")):
        text = (tmp_path / ".evalpin" / file).read_text(encoding="utf-8")
        # The version changes with each release.
        version = re.compile(r'("evalpin_version": )"[^"]*"')
        assert version.sub(r"\1", text) == version.sub(r"\1", EXAMPLES[name]), name


def test_the_annotation_example(tmp_path: Path) -> None:
    path = write_project(tmp_path)
    text = path.read_text(encoding="utf-8")
    assert text.count("min: 0.5") == 1
    path.write_text(text.replace("min: 0.5", "min: 0.7"), encoding="utf-8")
    assert cli.main(["record", "--config", str(path)]) == 0
    done = subprocess.run(
        [sys.executable, "-m", "evalpin", "check"],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_ACTIONS": "true"},
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    assert (done.returncode, done.stderr) == (1, EXAMPLES["annotation"])


def test_the_key_examples(tmp_path: Path) -> None:
    files = config.load_project(write_project(tmp_path)).suites[0]
    provider = config.load_project(tmp_path / "evalpin.yaml").loaded.config.providers["demo"]
    messages = render_suite(make_environment(), files)[0]
    material = build_key_material(files.suite, provider, messages)
    recording = json.loads(EXAMPLES["recording"])
    assert canonical_bytes(material).decode() + "\n" == EXAMPLES["canonical"]
    assert request_key(material) == recording["request_key"]
    vectors = json.loads((ROOT / "tests/vectors/request_key_v1.json").read_bytes())["vectors"]
    vector = next(item for item in vectors if item["name"] == "fake-init")
    assert EXAMPLES["canonical"] == vector["canonical_json"] + "\n"
    assert recording["request_key"] == vector["request_key"]
    assert set(table_after("### Key material")) == set(material) | {"object_params", "grader"}


def test_the_object_params_example(tmp_path: Path) -> None:
    found = re.search(r"`(metadata: .*)` gives `(.*)`\.", TEXT)
    assert found is not None
    path = write_project(tmp_path)
    text = path.read_text(encoding="utf-8")
    assert text.count("    params:\n") == 1
    text = text.replace("    params:\n", f"    params:\n      {found[1]}\n")
    path.write_text(text, encoding="utf-8")
    loaded = config.load_project(path).loaded.config
    material = build_key_material(loaded.suites[0], loaded.providers["demo"], [])
    assert f",{found[2]}," in canonical_bytes(material).decode()


def test_the_fingerprint_example(tmp_path: Path) -> None:
    entry = config.load_project(write_project(tmp_path)).suites[0].suite.graders[0]
    assert isinstance(entry, config.ExactGraderConfig)
    grader = build_grader(entry)
    data = json.loads(EXAMPLES["fingerprint"])
    metric = json.loads(EXAMPLES["scores"])["suites"]["math"]["metrics"]["exact-answer"]
    fingerprint = grader_fingerprint(
        grader.type_name, grader.grader_id, fingerprint_data(grader.options)
    )
    assert request_key(data) == fingerprint == metric["grader_fingerprint"]


def test_every_model_has_a_table() -> None:
    assert set(TABLES) == set(MODELS)


@pytest.mark.parametrize("name", sorted(MODELS))
def test_each_table_has_every_field(name: str) -> None:
    table = rows(TABLES[name])
    fields = MODELS[name].model_fields
    assert set(table) == set(fields)
    for field, cells in table.items():
        info = fields[field]
        if cells[0] in ("Yes", "No"):
            assert cells[0] == ("Yes" if info.is_required() else "No"), field
        if cells[0] in ("`true`", "`false`"):
            assert cells[0] == f"`{json.dumps(info.default)}`", field
        default = re.search(r"Default: `?([\w ]+?)`?\.", cells[-1])
        if default is not None and default[1] not in ("none", "an empty list"):
            assert default[1] == str(info.default), field


def test_every_grader_is_on_the_page() -> None:
    section = TEXT.split("\n### Graders\n", 1)[1].split("\n### Gate\n", 1)[0]
    assert set(re.findall(r"^\*\*`([\w-]+)`\*\*", section, re.M)) == GRADER_TYPES


def test_the_parameters_that_are_not_supported() -> None:
    item = re.search(r"does not support these parameters: (.*?)\.\n", TEXT, re.S)
    assert item is not None
    assert set(re.findall(r"`(\w+)`", item[1])) == config._PARAMS_NOT_SUPPORTED


def test_every_exit_code_has_a_cause() -> None:
    table = table_after("## Exit codes")
    codes = {str(int(code)): code.name for code in ExitCode}
    names = {code: cells[0].strip("`") for code, cells in table.items()}
    assert names == codes | {str(INTERRUPTED_EXIT_CODE): "None"}
    assert all(command and cause for _, command, cause in table.values())


@pytest.mark.parametrize(
    "value",
    ["yes", "Off", "n", "2026-12-17", "010", "0x10", "1_000", "1e-3", ".inf", "!!str x", "&a x"],
)
def test_the_yaml_rules(value: str) -> None:
    with pytest.raises(YamlError):
        load_yaml(f"key: {value}\n")


def test_each_link_has_a_target() -> None:
    headings = re.findall(r"^#+ (.+)$", re.sub(r"```.*?```", "", TEXT, flags=re.S), re.M)
    anchors = {re.sub(r"[^\w\- ]", "", h).lower().replace(" ", "-") for h in headings}
    links = re.findall(r"\]\(([^)]+)\)", TEXT)
    assert links
    for link in links:
        if link.startswith("#"):
            assert link[1:] in anchors, link
        elif not link.startswith("https://"):
            assert (PAGE.parent / link).is_file(), link


# --- command line ---


def marked_table(marker: str) -> list[list[str]]:
    """Return the cells of the rows below a marker."""
    found = re.search(rf"<!-- {marker} -->\n((?:\|.*\n)+)", TEXT)
    assert found is not None
    return [
        [cell.strip() for cell in line.strip("|").split(" | ")]
        for line in found[1].splitlines()[2:]
    ]


def help_rows(section: str, *command: str) -> list[list[str]]:
    """Return the first and second column of a section of the real help."""
    result = subprocess.run(  # noqa: S603  # fixed commands
        [str(Path(sys.executable).parent / "evalpin"), *command, "--help"],
        env={**os.environ, "COLUMNS": "200"},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    lines = result.stdout.split(f"\n{section}:\n", 1)[1].split("\n\n", 1)[0].splitlines()
    return [re.split(r" {2,}", line.strip(), maxsplit=1) for line in lines]


def test_the_page_has_the_size_limits() -> None:
    limits = (
        config.MAX_CONFIG_BYTES,
        config.MAX_PROMPT_BYTES,
        config.MAX_CASES_BYTES,
        render.MAX_MESSAGES_BYTES,
        recordings.MAX_REQUEST_BYTES,
        recordings.MAX_REQUEST_BYTES,  # a call to a judge
        recordings.MAX_BYTES,
    )
    shown = [row[1] for row in marked_table("limits")]
    assert shown == [f"{limit // 1024**2} MiB" for limit in limits]


def test_the_page_has_every_command() -> None:
    assert [row[0] for row in marked_table("commands")] == [
        f"`evalpin {name}`" for name, _ in help_rows("Commands")
    ]


@pytest.mark.parametrize("command", ["evalpin", "check", "record", "init"])
def test_the_page_has_every_flag_of_the_help(command: str) -> None:
    rows = marked_table(f"flags: {command}")
    real = help_rows("Options", *([] if command == "evalpin" else [command]))
    assert [row[0] for row in rows] == [f"`{flag}`" for flag, _ in real]
    for (_, default, _), (_, text) in zip(rows, real, strict=True):
        shown = re.search(r"\[default: (.*?)\]", text)
        assert shown is None or default == f"`{shown[1]}`"


def test_the_json_report_has_the_keys_of_the_page(tmp_path: Path) -> None:
    """Compare the tables with the reports of a stale run and of a run that stops with an error."""

    def keys(*markers: str) -> set[str]:
        cells = [row[0] for marker in markers for row in marked_table(f"json: {marker}")]
        return {name for cell in cells for name in re.findall(r"`(\w+)`", cell)}

    path = write_project(tmp_path)
    out = tmp_path / "out.json"
    argv = ["check", "--config", str(path), "--report-json", str(out)]
    assert cli.main(["record", "--config", str(path)]) == 0
    assert cli.main(argv) == 0
    metric = json.loads(out.read_bytes())["suites"][0]["metrics"][0]
    assert set(metric) == keys("metric")
    prompt = tmp_path / "prompts/math.yaml"
    prompt.write_text(prompt.read_text(encoding="utf-8") + " \n  - {role: user, content: x}\n")
    assert cli.main(argv) == 3
    document = json.loads(out.read_bytes())
    assert set(document) == keys("all", "result")
    case_keys = {"suite", "case_id", "kind", "grader_id"}
    change = GradeChange("qa/a.tone", GradeCause.NEW_REPLY, 1, JudgeGrade(2, 5, None))
    result = CheckResult(
        (),
        "main",
        *((), (), (), (), ()),
        None,
        grades=GradeReview((change,), 1),
        weaker=(WeakerGate(WeakerKind.SUITE, "qa"),),
    )
    report = json.loads(json_report.render(result))
    changed = report["changed_grades"]
    assert set(report["gate_weakened"][0]) == keys("weaker")
    (kinds,) = [row[1] for row in marked_table("json: weaker") if row[0] == "`kind`"]
    assert re.findall(r"`(\w+)`", kinds) == list(WeakerKind)
    assert set(changed) == {"count", "not_compared", "changes"}
    assert set(changed["changes"][0]) == case_keys | keys("grade")
    assert set(document["stale"][0]) == case_keys | keys("stale")
    path.write_text("version: 2\n", encoding="utf-8")
    assert cli.main(argv) == 2
    assert set(json.loads(out.read_bytes())) == keys("all") | {"errors"}
    assert keys("words") == {*json_report.RESULTS.values(), "skipped"}
    assert keys("reasons") == {*json_report.REASONS.values(), json_report.UNREADABLE}


def test_each_notice_is_on_the_page_and_each_row_is_real(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run ``check`` in states that give all the lines. Compare the lines with the table."""
    root = tmp_path / "repo"
    root.mkdir()
    path = write_project(root)
    text = path.read_text(encoding="utf-8")
    suite = text[text.index("  - name: math\n") :]
    lines: list[str] = []

    def git(*argv: str) -> None:
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
        subprocess.run(["git", *identity, *argv], cwd=root, check=True, capture_output=True)  # noqa: S603, S607

    def check(
        *suites: str,
        base: str | None = "HEAD",
        summary: str = "",
        write: bool = False,
        annotate: Callable[[CheckResult], None] | None = None,
    ) -> None:
        environ = {"GITHUB_STEP_SUMMARY": summary}
        run_check(
            config=path,
            suites=suites,
            base_ref=base,
            report_md=None,
            write_scores=write,
            emit=lines.append,
            environ=environ,
            annotate=annotate,
        )

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "empty")
    limit = "        gate:\n          min: 0.5\n"
    assert limit in suite
    old = suite.replace("name: math", "name: old").replace(limit, "")
    path.write_text(text + old, encoding="utf-8")
    assert cli.main(["record", "--config", str(path)]) == 0
    check(base=None, summary=str(tmp_path))  # no base ref, and the summary is a folder
    check()  # no base score file
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    check("math")  # the base is HEAD, and one suite is not checked

    changed = suite.replace("type: exact\n", "type: contains\n", 1)
    assert changed != suite
    new = suite.replace("name: math", "name: new")
    new = new.replace("min: 0.5\n", "min: 0.5\n          max_drop: 0.1\n")
    assert "max_drop" in new
    path.write_text(text.replace(suite, changed) + new, encoding="utf-8")
    cases = root / "cases" / "math.jsonl"
    cases.write_text(cases.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")
    assert cli.main(["record", "--config", str(path)]) == 0
    reply = root / ".evalpin/recordings/math/q-1.json"
    reply.write_text(reply.read_text(encoding="utf-8").replace('"stop"', '"length"'))
    check()

    project, path = path, root / "judge" / "evalpin.yaml"
    path.parent.mkdir()
    judged = (
        "version: 1\nproviders:\n  bot: {type: fake, default_reply: Hello}\n"
        "  judge: {type: fake, default_reply: '{\"score\": 3}'}\nsuites:\n  - name: qa\n"
        "    provider: bot\n    model: m\n    prompt: p.yaml\n    cases: c.jsonl\n    graders:\n"
        "      - {id: tone, type: llm-rubric, provider: judge, model: j-1, options: {rubric: Polite.}}\n"
    )
    path.write_text(judged, encoding="utf-8")
    (path.parent / "p.yaml").write_text("messages: [{role: user, content: '{{ q }}'}]\n", "utf-8")
    rows = [json.dumps({"id": name, "vars": {"q": name}}) + "\n" for name in ("a", "b")]
    (path.parent / "c.jsonl").write_text("".join(rows), encoding="utf-8")
    grades = [path.parent / f".evalpin/recordings/qa/{name}.tone.json" for name in ("a", "b")]

    def set_models(*models: str) -> None:
        for file, model in zip(grades, models, strict=True):
            data = json.loads(file.read_text(encoding="utf-8"))
            data["response"]["model"] = model
            file.write_text(json.dumps(data), encoding="utf-8")

    assert cli.main(["record", "--config", str(path)]) == 0
    set_models("old", "old")
    git("add", "judge")  # the other project keeps its changes
    git("commit", "-q", "-m", "judge")
    set_models("new-1", "new-2")
    check()  # two models, and not the one of the base
    gated = judged.replace("{rubric: Polite.}}", "{rubric: Polite.}, gate: {min: 0.1}}")
    assert gated != judged
    path.write_text(gated, encoding="utf-8")
    check(write=True)  # the file gets the gate
    kept = grades[0].read_bytes()
    grades[0].unlink()
    check(base=None, write=True)  # the suite has no new scores
    grades[0].write_bytes(kept)
    path.write_text(judged, encoding="utf-8")
    path.write_text(judged.replace("Hello", "Hi").replace("j-1", "j-2"), encoding="utf-8")
    assert cli.main(["record", "--config", str(path)]) == 0
    check()  # the judge and the replies changed together
    path = project

    def broken(*_args: object) -> NoReturn:
        raise PermissionError(13, "Permission denied")

    def no_git(*_args: object) -> NoReturn:
        raise BaseRefError("git cat-file failed with exit code 128")

    real = baseref.read_base_files

    def other_replies(*args: Any) -> dict[str, bytes]:
        found = {}
        for name, content in real(*args).items():
            if not name.endswith(".json"):  # the cases file
                continue
            data = json.loads(content)
            data["response"]["text"] += " and more"
            found[name] = json.dumps(data).encode()
        return found

    score_replies = scoring.score_replies

    def too_slow(suite: str, grader: Any, replies: list[Any]) -> Any:
        if any(reply.endswith(" and more") for _, reply in replies):  # of the base
            raise UsageError("the pattern needs more than 2 s of CPU time")
        return score_replies(suite, grader, replies)

    with monkeypatch.context() as patch:
        patch.setattr("evalpin.baseref.read_base_files", other_replies)
        patch.setattr("evalpin.run_check.score_replies", too_slow)
        check()
    monkeypatch.setattr("evalpin.baseref.read_base_files", lambda *_args: {})
    check()
    monkeypatch.setattr("evalpin.baseref.read_base_files", no_git)
    monkeypatch.setattr("evalpin.baseref.read_base_folder", no_git)
    monkeypatch.setattr("evalpin.baseref.list_base_folder", no_git)
    path = root / "judge" / "evalpin.yaml"
    check()  # the grades on the base are not known
    path = project
    monkeypatch.setattr("evalpin.run_check.find_orphans", broken)
    monkeypatch.setattr("evalpin.report.render", broken)
    check(summary="summary.md", annotate=broken)

    other = tmp_path / "other"
    other.mkdir()
    path = write_project(other, "config full")
    text = path.read_text(encoding="utf-8")
    judge = "provider: openai\n        model: your-judge"
    assert text.count(judge) == 1
    path.write_text(text.replace(judge, judge.replace("openai", "demo")), encoding="utf-8")
    check(base=None)  # a live suite with a scripted judge

    printed = {line for line in lines if line.startswith("warning: ")}
    printed |= {
        ": ".join(line.split(maxsplit=1))
        for line in lines
        if line.startswith(("  notice   ", "  warning  "))
    }
    patterns = [
        re.sub(r"<[a-z]+>", ".+", re.escape(row[0].strip("`").strip()))
        + r"(; `max_drop` is not checked)?"
        for row in marked_table("notices")
    ]
    for line in printed:
        assert any(re.fullmatch(pattern, line) for pattern in patterns), line
    for pattern in patterns:
        assert any(re.fullmatch(pattern, line) for line in printed), pattern
