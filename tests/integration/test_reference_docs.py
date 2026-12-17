"""``docs/reference.md`` agrees with the code (#43).

The page marks each example with ``<!-- example: NAME -->`` and each field table with
``<!-- fields: MODEL ... -->``. The tests load and run the examples, and compare the tables with the
pydantic models. An example or a model with no test is a failure.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Final

import pytest
from pydantic import BaseModel

from evalpin import cli, config, recordings, scorefile
from evalpin.errors import INTERRUPTED_EXIT_CODE, ConfigError, ExitCode
from evalpin.graders import GRADERS, build_grader
from evalpin.keys import build_key_material, canonical_bytes, grader_fingerprint, request_key
from evalpin.render import make_environment, render_suite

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
    }


@pytest.mark.parametrize("name", [name for name in EXAMPLES if name.startswith("config ")])
def test_the_loader_accepts_each_config(tmp_path: Path, name: str) -> None:
    project = config.load_project(write_project(tmp_path, name))
    assert [len(files.cases) for files in project.suites] == [2]


def test_the_full_config_sets_every_key(tmp_path: Path) -> None:
    loaded = config.load_config(write_project(tmp_path, "config full")).config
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
    assert {grader.type for grader in suite.graders} == set(GRADERS)
    for grader in suite.graders:
        parts += [grader, grader.options, grader.gate]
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


def test_the_key_examples(tmp_path: Path) -> None:
    files = config.load_project(write_project(tmp_path)).suites[0]
    provider = config.load_config(tmp_path / "evalpin.yaml").config.providers["demo"]
    messages = render_suite(make_environment(), files)[0]
    material = build_key_material(files.suite, provider, messages)
    recording = json.loads(EXAMPLES["recording"])
    assert canonical_bytes(material).decode() + "\n" == EXAMPLES["canonical"]
    assert request_key(material) == recording["request_key"]
    vectors = json.loads((ROOT / "tests/vectors/request_key_v1.json").read_bytes())["vectors"]
    vector = next(item for item in vectors if item["name"] == "fake-init")
    assert EXAMPLES["canonical"] == vector["canonical_json"] + "\n"
    assert recording["request_key"] == vector["request_key"]
    assert set(table_after("### Key material")) == set(material) | {"object_params"}


def test_the_object_params_example(tmp_path: Path) -> None:
    found = re.search(r"`(metadata: .*)` gives `(.*)`\.", TEXT)
    assert found is not None
    path = write_project(tmp_path)
    text = path.read_text(encoding="utf-8")
    assert text.count("    params:\n") == 1
    text = text.replace("    params:\n", f"    params:\n      {found[1]}\n")
    path.write_text(text, encoding="utf-8")
    loaded = config.load_config(path).config
    material = build_key_material(loaded.suites[0], loaded.providers["demo"], [])
    assert f",{found[2]}," in canonical_bytes(material).decode()


def test_the_fingerprint_example(tmp_path: Path) -> None:
    grader = build_grader(config.load_project(write_project(tmp_path)).suites[0].suite.graders[0])
    data = json.loads(EXAMPLES["fingerprint"])
    metric = json.loads(EXAMPLES["scores"])["suites"]["math"]["metrics"]["exact-answer"]
    fingerprint = grader_fingerprint(grader.type_name, grader.grader_id, grader.fingerprint_data())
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
    section = TEXT.split("\n### Graders\n", 1)[1].split("\n### ", 1)[0]
    assert set(re.findall(r"^\*\*`(\w+)`\*\*", section, re.M)) == set(GRADERS)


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
    with pytest.raises(ConfigError):
        config.load_yaml(f"key: {value}\n", "evalpin.yaml")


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
