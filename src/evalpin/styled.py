"""The style that ``check`` and ``record`` share: which output gets it, the labels, the first line.

A color never holds a fact: each result also has its word.

Text of a pull request goes through ``safe`` before it gets a style. A color code in the middle of a
key, or of a GitHub command, would hide it from the check of the finished line.
"""

import os
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal, TextIO

from rich.cells import cell_len, set_cell_size
from rich.style import Style
from rich.text import Text

from evalpin import paint
from evalpin.config import one_line
from evalpin.errors import escape_commands, redact
from evalpin.paint import BOLD, NEUTRAL, NEXT, SOFT, Tone, style

type Look = Literal["plain", "log"] | int

MIN_WIDTH: Final = 72  # a smaller terminal has no room for the numbers
MAX_WIDTH: Final = 100
MARGIN: Final = 2
COLUMN: Final = 11  # where the text after a label starts
SYMBOLS: Final = "━─█░┃·✓✕◷→…"


@dataclass(frozen=True, slots=True)
class State:
    """A result: its word, and its symbol and color in the styled output."""

    word: str
    symbol: str
    tone: Tone


def pick_look(stream: TextIO | None, environ: Mapping[str, str]) -> Look:
    """Return ``plain``, ``log`` for GitHub Actions, or the width of the output in a terminal.

    In doubt, it is ``plain``. A closed stream is ``None``.
    """
    if stream is None:
        return "plain"
    if environ.get("NO_COLOR") or environ.get("TERM") == "dumb":
        return "plain"
    try:
        SYMBOLS.encode(stream.encoding or "utf-8")
    except (UnicodeEncodeError, LookupError):
        return "plain"
    if environ.get("GITHUB_ACTIONS") == "true":
        return "plain" if _is_file(stream) else "log"
    if not stream.isatty():
        return "plain"
    # Windows Terminal has 24-bit color, but it does not set COLORTERM.
    if environ.get("COLORTERM") not in ("truecolor", "24bit") and "WT_SESSION" not in environ:
        return "plain"
    try:
        width = os.get_terminal_size(stream.fileno()).columns
    except (OSError, ValueError):
        return "plain"
    if width < MIN_WIDTH:
        return "plain"
    return min(width, MAX_WIDTH)


def _is_file(stream: TextIO) -> bool:
    """Tell if the output goes to a file. The log of a job is a pipe, and so is ``| grep``."""
    try:
        return stat.S_ISREG(os.fstat(stream.fileno()).st_mode)
    except (OSError, ValueError):
        return False


def safe(text: str) -> str:
    """Return the text as one line with no key and no GitHub command. Do this before a style."""
    return escape_commands(one_line(redact(text)))


def cut(text: str, width: int) -> str:
    """Make the text fit in ``width`` cells. A cut text ends with ``…``."""
    if cell_len(text) <= width:
        return text
    return set_cell_size(text, max(width - 1, 0)).rstrip() + "…"


def cut_start(text: str, width: int) -> str:
    """Cut the start of a name, because the end is different in each row."""
    return text if len(text) <= width else "…" + text[len(text) - width + 1 :]


def fill(text: str, width: int) -> str:
    return set_cell_size(cut(text, width), width)


def wrap(text: str, width: int) -> list[str]:
    """Break the text into lines of at most ``width`` cells. A long word is broken too.

    Each line keeps the spaces at the start of the text: in a prompt, they can be the only change.
    """
    if text.startswith(" "):
        words = text.lstrip(" ")
        lead = " " * min(len(text) - len(words), width // 2)
        return [lead + line for line in wrap(words, width - len(lead))]
    lines = [""]
    for word in text.split(" "):
        rest = word
        if lines[-1] and cell_len(lines[-1]) + 1 + cell_len(rest) <= width:
            lines[-1] += f" {rest}"
            continue
        if lines[-1]:
            lines.append("")
        while cell_len(rest) > width:
            part = set_cell_size(rest, width)
            # A wide character at the end does not fit: then the last cell is a space.
            size = max(len(part) if rest.startswith(part) else len(part) - 1, 1)
            lines[-1] = rest[:size].rstrip()
            lines.append("")
            rest = rest[size:]
        lines[-1] = rest
    return lines


def first_rows(width: int, mark: str, word: str, tone: Tone, title: str, text: str) -> list[Text]:
    """Return the result and two sentences: one row if they fit."""
    lead = f"{mark} {word}  "
    room = width - len(lead)
    if cell_len(title) + 1 + cell_len(text) <= room:
        lines = [Text.assemble((title, BOLD), f" {text}" if text else "")]
    else:
        lines = [Text(line, BOLD) for line in wrap(title, room)]
        lines += [Text(line) for line in wrap(text, room)] if text else []
    first = Text.assemble((lead, style(tone.front, bold=True)))  # only this part has the color
    return [(Text(" " * len(lead)) if i else first) + line for i, line in enumerate(lines)]


def tagged(word: str, tone: Tone, lines: Sequence[Text]) -> list[Text]:
    """Return the lines with a word before the first one. The text starts in the same column."""
    front = SOFT if tone is NEUTRAL else style(tone.front, bold=True)
    rows: list[Text] = []
    for i, line in enumerate(lines):
        tag = Text(" " * MARGIN) + Text("" if i else word, front)
        tag.append(" " * (COLUMN - tag.cell_len))
        rows.append(tag + line)
    return rows


def next_rows(step: str, width: int) -> list[Text]:
    """Return what to do next, with a label."""
    return tagged("next", NEXT, [Text(line) for line in wrap(step, width - COLUMN)])


def join(parts: Sequence[Sequence[Text]]) -> list[Text]:
    """Return the rows of all parts that are not empty, with one empty row between two parts."""
    return [row for part in parts if part for row in (Text(), *part)][1:]


def log_label(word: str, back: str) -> tuple[str, Style]:
    return f" {word} ", style(paint.WHITE, back, bold=True)
