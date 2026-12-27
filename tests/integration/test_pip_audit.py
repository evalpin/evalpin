"""``scripts/pip_audit.sh`` with a false ``uv`` and a false ``pip-audit``."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the script needs bash")

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "pip_audit.sh"
# Two versions of one package, as uv.lock has them for different Python versions.
PACKAGES = ["alpha==1.0", "beta==2.0", "beta==2.1", "gamma==3.0"]
# As pip-audit: exit 1 for a file with a package two times, and for a package with a known problem.
UVX = """\
#!/bin/bash
while [[ "$1" != --requirement ]]; do shift; done
cat "$2" >> "$HOME/audited.txt"
[[ -z "$(cut -d= -f1 "$2" | sort | uniq -d)" ]] || { echo "duplicate requirements"; exit 1; }
! grep -qxF "$BAD" "$2"
"""


def run(cwd: Path, *argv: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603  # fixed commands
        argv,
        cwd=cwd,
        env={
            "PATH": f"{cwd.parent / 'bin'}:{os.environ['PATH']}",
            "HOME": str(cwd.parent),
            "GIT_CONFIG_NOSYSTEM": "1",
            "BAD": "none",
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def audited(project: Path) -> list[str]:
    file = project.parent / "audited.txt"
    return sorted(file.read_text(encoding="utf-8").splitlines()) if file.exists() else []


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "bin").mkdir()
    for name, text in (("uv", '#!/bin/bash\ncat "$HOME/export.txt"\n'), ("uvx", UVX)):
        (tmp_path / "bin" / name).write_text(text, encoding="utf-8")
        (tmp_path / "bin" / name).chmod(0o755)
    export = "\n    # via evalpin\n".join(f"{p} ; python_full_version > '3'" for p in PACKAGES)
    (tmp_path / "export.txt").write_text(f"{export}\n", encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    lock = 'version = 1\nrequires-python = ">=3.12"\n'
    for package in [*PACKAGES, "evalpin==0.1.0"]:
        name, version = package.split("==")
        lock += f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n'
        lock += 'dependencies = [\n    { name = "other", version = "9" },\n]\n'
    (root / "uv.lock").write_text(lock, encoding="utf-8")
    script = """
    git config --global user.name test && git config --global user.email test@example.invalid
    git init -q && git add -A && git commit -q -m base && git tag base
    """
    assert run(root, "bash", "-ec", script).returncode == 0
    return root


@pytest.mark.parametrize("bad", ["none", *PACKAGES])
def test_full_audits_each_version_of_the_lock(project: Path, bad: str) -> None:
    result = run(project, "bash", str(SCRIPT), "full", BAD=bad)
    assert result.returncode == (0 if bad == "none" else 1), result.stdout + result.stderr
    assert audited(project) == PACKAGES
    assert result.stdout.endswith("pip-audit: audited 4 of 4 packages in uv.lock.\n")


def test_a_version_that_is_not_in_the_export_is_an_error(project: Path) -> None:
    export = project.parent / "export.txt"
    text = export.read_text(encoding="utf-8")
    export.write_text(text.replace("beta==2.0", "# beta==2.0"), encoding="utf-8")
    result = run(project, "bash", str(SCRIPT), "full")
    assert result.returncode == 1
    assert "< beta==2.0\n" in result.stdout
    assert "does not have the same packages as uv.lock" in result.stdout


@pytest.mark.parametrize(
    ("changed", "packages"),
    [
        ("README.md", []),
        ("uv.lock", PACKAGES),
        ("pyproject.toml", PACKAGES),
        ("scripts/pip_audit.sh", PACKAGES),
        (".github/workflows/security.yml", PACKAGES),
    ],
)
def test_diff_audits_all_if_the_dependencies_changed(
    project: Path, changed: str, packages: list[str]
) -> None:
    (project / changed).parent.mkdir(parents=True, exist_ok=True)
    with (project / changed).open("a", encoding="utf-8") as file:
        file.write("# changed\n")
    assert run(project, "bash", "-ec", "git add -A && git commit -q -m change").returncode == 0
    result = run(project, "bash", str(SCRIPT), "diff", "base")
    assert result.returncode == 0, result.stdout + result.stderr
    assert audited(project) == packages


def test_diff_with_a_wrong_base_audits_all(project: Path) -> None:
    run(project, "bash", str(SCRIPT), "diff", "0" * 40)
    assert audited(project) == PACKAGES
