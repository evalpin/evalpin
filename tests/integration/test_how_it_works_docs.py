"""``docs/how-it-works.md`` agrees with the code, and the links of the docs resolve (#41)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from typing import Final

import pytest
import yaml

from evalpin.config import Gate
from evalpin.scoring import MetricScore, apply_gate, format_units, gate_units, to_units

ROOT: Final = Path(__file__).resolve().parents[2]
PAGE: Final = ROOT / "docs" / "how-it-works.md"
TEXT: Final = PAGE.read_text(encoding="utf-8")
BLOB: Final = "https://github.com/evalpin/evalpin/blob/main/"
# The README of a published version is on PyPI, and nobody can change it. Its links go to ``main``.
# So these files and headings must stay. At a release, add the links of the new README.
PUBLISHED: Final = (
    "CHANGELOG.md",
    "LICENSE",
    "SECURITY.md",
    "docs/ci-recipe.md",
    "docs/how-it-works.md",
    "docs/how-it-works.md#changes-of-cases-that-give-no-line",
    "docs/reference.md",
)


def prose(text: str) -> str:
    """Remove the code blocks: a ``#`` in them is not a heading."""
    return re.sub(r"^```.*?^```$", "", text, flags=re.M | re.S)


def anchors(path: Path) -> set[str]:
    """Return the anchors that GitHub makes from the headings."""
    headings = re.findall(r"^#+ (.+)$", prose(path.read_text(encoding="utf-8")), re.M)
    return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}


@pytest.mark.parametrize("page", [*sorted((ROOT / "docs").glob("*.md"))], ids=lambda p: p.name)
def test_links_to_files_and_headings_resolve(page: Path) -> None:
    targets = re.findall(r"\]\(([^)\s]+)\)", prose(page.read_text(encoding="utf-8")))
    local = [target for target in targets if not target.startswith("https://")]
    assert local
    for target in local:
        name, _, anchor = target.partition("#")
        file = (page.parent / name).resolve() if name else page
        assert file.is_file(), target
        if anchor:
            assert anchor in anchors(file), target


def test_readme_links_are_absolute_and_resolve() -> None:
    """PyPI shows the README too, and a relative link does not work there."""
    targets = re.findall(
        r"\]\(([^)\s]+)\)", prose((ROOT / "README.md").read_text(encoding="utf-8"))
    )
    assert [t for t in targets if not t.startswith(("https://", "#"))] == []
    local = [t.removeprefix(BLOB) for t in targets if t.startswith(BLOB)]
    pages = {f"docs/{page.name}" for page in (ROOT / "docs").glob("*.md")}
    pages.remove("docs/index.md")  # the home page of the docs site, a list of the other pages
    # The README describes the published version, and version 0.1.0 has no ``llm-rubric``.
    pages.remove("docs/write-a-rubric.md")
    assert pages <= {target.partition("#")[0] for target in local}
    for target in [*local, *(f"README.md{t}" for t in targets if t.startswith("#"))]:
        name, _, anchor = target.partition("#")
        assert (ROOT / name).is_file(), target
        if anchor:
            assert anchor in anchors(ROOT / name), target


@pytest.mark.parametrize("target", PUBLISHED)
def test_a_link_of_a_published_readme_still_works(target: str) -> None:
    name, _, anchor = target.partition("#")
    assert (ROOT / name).is_file()
    assert not anchor or anchor in anchors(ROOT / name)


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


def evalpin(folder: Path, command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "evalpin", command],
        cwd=folder,
        env=dict(os.environ),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_record_keeps_a_changed_reply_until_the_file_is_deleted(tmp_path: Path) -> None:
    """The trust model says this, and step 3 for pull requests from forks depends on it."""
    project = tmp_path / "project"
    shutil.copytree(ROOT / "examples" / "quickstart", project)
    recording = project / ".evalpin" / "recordings" / "qa" / "q-4.json"
    original = recording.read_bytes()
    data = json.loads(original)
    data["response"]["text"] = "Mercury"  # the expected text; the recorded reply is wrong
    recording.write_text(json.dumps(data), encoding="utf-8")

    assert evalpin(project, "check").returncode == 3
    assert evalpin(project, "record").returncode == 0
    passed = evalpin(project, "check")
    assert (passed.returncode, "qa/exact-answer  1.0000  " in passed.stdout) == (0, True)

    recording.unlink()
    assert evalpin(project, "record").returncode == 0
    assert json.loads(recording.read_bytes())["response"] == json.loads(original)["response"]
    assert "qa/exact-answer  0.7500  " in evalpin(project, "check").stdout
