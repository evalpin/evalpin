"""``docs/bad-release.md`` agrees with the release workflow, the Action, and the other pages (#53).

No test runs the commands of the page: they change PyPI and GitHub.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Final

import yaml

ROOT: Final = Path(__file__).resolve().parents[2]
DOCS: Final = ROOT / "docs"
TEXT: Final = (DOCS / "bad-release.md").read_text(encoding="utf-8")
WORDS: Final = " ".join(TEXT.split())


def release_jobs() -> dict[str, Any]:
    workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    assert isinstance(jobs, dict)
    return jobs


def test_the_jobs_have_the_names_and_the_order_of_the_workflow() -> None:
    jobs = release_jobs()
    order = ["prepare", "build", "attest", "publish", "verify", "github-release"]
    assert list(jobs) == order
    assert [jobs[job].get("needs") for job in order] == [None, *order[:-1]]
    assert [name for name, job in jobs.items() if "environment" in job] == ["publish"]
    assert (
        "Approve the job `publish`, after the jobs `prepare`, `build`, and `attest` are green."
        in WORDS
    )
    assert "the jobs `verify` and `github-release` are green" in WORDS
    assert set(re.findall(r"[\w-]+\.yml", TEXT)) == {"release.yml"}


def test_the_action_installs_its_own_code_only_with_no_version() -> None:
    """So a yank has no effect on a user of the Action who does not set ``version``."""
    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    assert action["inputs"]["version"]["default"] == ""
    install = next(step for step in action["runs"]["steps"] if step.get("id") == "install")["run"]
    own, _, package = install.partition("elif ")
    assert '--project "$GITHUB_ACTION_PATH"' in own
    assert "evalpin==" not in own
    assert '"evalpin==$VERSION"' in package


def test_the_commands_for_users_are_those_of_the_other_pages() -> None:
    def without_number(text: str) -> str:
        return re.sub(r"\d+\.\d+\.\d+", "X", text)

    tutorial = without_number((DOCS / "first-pull-request.md").read_text(encoding="utf-8"))
    recipe = without_number((DOCS / "ci-recipe.md").read_text(encoding="utf-8"))
    reference = (DOCS / "reference.md").read_text(encoding="utf-8")
    page = without_number(TEXT)
    for command, other in (
        ("gh api repos/evalpin/evalpin/commits/vX --jq .sha", tutorial),
        ("uv tool install evalpin@latest", tutorial),
        ("uvx evalpin==X", recipe),
        ("uv tool install evalpin==X", recipe),
        ('uv tool install "evalpin[ui]@latest"', reference),
    ):
        assert command in page
        assert command in other


def test_each_step_that_can_publish_a_security_flaw_has_the_exception() -> None:
    """At night, a person reads the steps, and not the text before them."""
    assert "in a private fork of the advisory" in (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    steps = dict(re.findall(r"^### (\d)\. .*?\n(.*?)(?=^### )", TEXT, re.M | re.S))
    assert list(steps) == ["1", "2", "3", "4", "5"]
    assert [n for n, step in steps.items() if "**Security flaw:**" in step] == ["2", "3", "4"]
    for number, first_public_act in (
        ("2", "1. Open"),
        ("3", "gh release edit"),
        ("4", "1. Merge"),
    ):
        step = steps[number]
        assert step.index("**Security flaw:**") < step.index(first_public_act)


def test_the_page_has_no_real_version_as_the_bad_one() -> None:
    """The numbers are examples. Only the first version with the Action is a real one."""
    assert set(re.findall(r"\d+\.\d+\.\d+", TEXT)) == {"1.2.2", "1.2.3", "1.2.4", "0.2.0"}
    assert "The Action is in version 0.2.0 and newer." in WORDS
