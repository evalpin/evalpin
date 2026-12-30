"""``docs/how-it-works.md`` agrees with the code, and the links of the docs resolve (#41)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Final

import pytest

ROOT: Final = Path(__file__).resolve().parents[2]
BLOB: Final = "https://github.com/evalpin/evalpin/blob/main/"
# The README of a published version is on PyPI, and nobody can change it. Its links go to ``main``.
# So these files and headings must stay. At a release, add the links of the new README.
PUBLISHED: Final = (
    "CHANGELOG.md",
    "CODE_OF_CONDUCT.md",
    "CONTRIBUTING.md",
    "GOVERNANCE.md",
    "LICENSE",
    "SECURITY.md",
    "docs/ci-recipe.md",
    "docs/demo/quickstart.txt",
    "docs/first-suite.md",
    "docs/gates.md",
    "docs/how-it-works.md",
    "docs/how-it-works.md#changes-of-cases-that-give-no-line",
    "docs/recipes.md",
    "docs/recordings.md",
    "docs/reference.md",
    "docs/reference.md#gate-weakened",
    "docs/reference.md#llm-rubric",
    "docs/spend-cap.md",
    "docs/write-a-rubric.md",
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


def not_released(text: str) -> list[str]:
    """Return each sentence such as "No release has the app yet", also with a line end in it."""
    flat = re.sub(r"[\s*_>]+", " ", text)  # no line end, and no mark for bold text or a quote
    inside = r"(?:[^.!?]|[.!?](?=\S)){0,100}?"  # a dot in "0.2.0" does not end the sentence
    pattern = rf"\bno release\b{inside}\byet\b|\bnot in (?:a|any) release yet\b"
    return re.findall(pattern, flat, re.IGNORECASE)


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (
            "**No release of evalpin has this app yet.** Next.",
            "No release of evalpin has this app yet",
        ),
        (
            "- [App](app.md): see it. No\n  release has the app yet\n- Next",
            "No release has the app yet",
        ),
        ("> There is no release\n> with this flag yet.", "no release with this flag yet"),
        (
            "No release (0.2.0 is the newest) has it yet.",
            "No release (0.2.0 is the newest) has it yet",
        ),
        ("This is not in a release yet.", "not in a release yet"),
        ("There is no release on a Sunday. We did not test it yet.", None),
        ("Version 0.2.0 does not have this command.", None),
    ],
)
def test_the_search_for_a_sentence_about_no_release(text: str, found: str | None) -> None:
    assert not_released(text) == ([found] if found else [])


def test_no_page_says_that_a_released_feature_is_not_released() -> None:
    """A new version in ``pyproject.toml`` is a release, and it makes these sentences false.

    So the pull request of the release is red until they are gone. After the tag, it is too late.
    The records in ``docs/adr/`` stay as they are: they describe the day of the decision.
    """
    pages = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
    old = [
        f'{page.relative_to(ROOT).as_posix()}: "{sentence}"'
        for page in pages
        for sentence in not_released(page.read_text(encoding="utf-8"))
    ]
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    known = f"Version {version} does not know"
    app = " ".join((ROOT / "docs" / "terminal-app.md").read_text(encoding="utf-8").split())
    assert not old or known in app, (
        f'docs/terminal-app.md does not say "{known}". If {version} has the app, '
        f"change these sentences: {'; '.join(old)}"
    )


def evalpin(folder: Path, command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "evalpin", *command.split()],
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


def git(folder: Path, *argv: str) -> None:
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
    subprocess.run(  # noqa: S603
        ["git", *identity, *argv],  # noqa: S607
        cwd=folder,
        check=True,
        capture_output=True,
    )


def test_the_lines_of_the_readme_for_removed_and_added_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))  # no git config of the user
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    block = re.search(r"^  ```text\n(  Gate weakened.*?)^  ```$", readme, re.M | re.S)
    assert block is not None
    section, notice = re.sub(r"^  ", "", block[1], flags=re.M).split("\n\n")
    warning = re.search(r"`(warning: [^`]*: the number of cases changed: [^`]*)`", readme)
    assert warning is not None
    project = Path(shutil.copytree(ROOT / "examples" / "quickstart", tmp_path / "project"))
    git(project, "init", "-q")
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", "base")
    git(project, "update-ref", "refs/remotes/origin/main", "HEAD")
    cases = project / "cases" / "qa.jsonl"
    four = cases.read_text(encoding="utf-8").splitlines(keepends=True)

    def check() -> str:
        assert evalpin(project, "record").returncode == 0
        result = evalpin(project, "check --base-ref origin/main")
        assert result.returncode == 0
        return result.stdout

    cases.write_text("".join(four[:2]), encoding="utf-8")
    removed = check()
    assert f"\n\n{section}\n\n" in removed
    assert f"\n{notice}" in removed
    assert "number of cases changed" not in removed

    cases.write_text("".join([*four, four[0].replace("q-1", "q-5")]), encoding="utf-8")
    added = check()
    assert f"\n{warning[1]}\n" in added
    assert f"\n{notice}" in added
    assert "Gate weakened" not in added

    cases.write_text("".join([*four[:3], four[3].replace("Mercury", "Venus")]), encoding="utf-8")
    changed = check()
    assert f"\n{notice}" in changed
    assert "Gate weakened" not in changed
    assert "number of cases changed" not in changed
