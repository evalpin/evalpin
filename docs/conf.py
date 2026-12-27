"""Sphinx configuration (#38). CI builds the site and does not publish it.

uv run --only-group docs sphinx-build -W --keep-going -b html docs docs/_build/html
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from sphinx.application import Sphinx

project = "evalpin"
copyright = "the evalpin contributors"  # noqa: A001  # the name is from Sphinx
extensions = ["myst_parser", "sphinx_copybutton", "sphinxcontrib.mermaid"]
exclude_patterns = ["_build", "demo"]
html_theme = "furo"
html_title = "evalpin"
html_logo = "assets/logo.svg"
myst_heading_anchors = 4  # the same links to a heading as on GitHub
myst_fence_as_directive = ["mermaid"]

DOCS: Final = Path(__file__).resolve().parent
REPOSITORY: Final = "https://github.com/evalpin/evalpin/blob/main"


def link_to_github(_app: Sphinx, docname: str, source: list[str]) -> None:
    """Change each link to a file of the repository that is not a page of the site.

    A link to a file that does not exist stays as it is. Then Sphinx gives a warning.
    """
    folder = (DOCS / docname).parent

    def change(match: re.Match[str]) -> str:
        target = (folder / match["path"]).resolve()
        if target.is_relative_to(DOCS) or not target.is_file():
            return match[0]
        path = target.relative_to(DOCS.parent).as_posix()
        return f"]({REPOSITORY}/{path}{match['anchor'] or ''})"

    source[0] = re.sub(r"\]\((?P<path>\.\./[^)#\s]+)(?P<anchor>#[^)\s]*)?\)", change, source[0])


def setup(app: Sphinx) -> dict[str, Any]:
    app.connect("source-read", link_to_github)
    return {"parallel_read_safe": True}
