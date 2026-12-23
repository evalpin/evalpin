"""The style that ``check`` and ``record`` share: which output gets it, labels, panels, the picture.

A color never holds a fact: each result also has its word.

Text of a pull request goes through ``safe`` before it gets a style. A color code in the middle of a
key, or of a GitHub command, would hide it from the check of the finished line.
"""

import os
import stat
from collections.abc import Mapping, Sequence
from typing import Final, Literal, TextIO

from rich.cells import cell_len, set_cell_size
from rich.style import Style
from rich.text import Text

from evalpin import paint
from evalpin.config import one_line
from evalpin.errors import escape_commands, redact
from evalpin.paint import PANEL, SOFT, TEXT, Tone, style

type Look = Literal["plain", "log"] | int

MIN_WIDTH: Final = 72  # a picture in a smaller terminal has no room for the numbers
MAX_WIDTH: Final = 100
MARGIN: Final = 3
SYMBOLS: Final = "▀█░┃✓✕◷→…"
_PICTURE_HEIGHT: Final = 11
NEUTRAL: Final = Tone(TEXT, "#2d2a5c", "#2d2a5c", "#2d2a5c", "#5a5687")


def pick_look(stream: TextIO | None, environ: Mapping[str, str]) -> Look:
    """Return ``plain``, ``log`` for GitHub Actions, or the width of the picture in a terminal.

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
    """Break the text into lines of at most ``width`` cells. A long word is broken too."""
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


def label(word: str, tone: Tone) -> tuple[str, Style]:
    front = TEXT if tone is NEUTRAL else paint.ON_FILL
    return f" {word.upper()} ", style(front, tone.fill, bold=True)


def panel(lines: Sequence[Text], width: int) -> list[Text]:
    """Return the lines on a panel, with an empty row above and below."""
    rows: list[Text] = []
    for line in (Text(), *lines, Text()):
        row = Text(" " * MARGIN) + line
        row.append(" " * (width - row.cell_len))
        row.stylize_before(style(TEXT, PANEL))
        rows.append(row)
    return rows


def next_rows(step: str, width: int) -> list[Text]:
    """Return what to do next, with a label."""
    tag = (" NEXT ", style(paint.ON_FILL, paint.ACCENT, bold=True))
    first, *others = wrap(step, width - 2 * MARGIN - 8)
    rows = [Text.assemble(" " * MARGIN, tag, "  ", first)]
    return rows + [Text(" " * (MARGIN + 8) + line) for line in others]


def picture(width: int, tone: Tone, mark: str, word: str, title: str, text: str) -> list[Text]:
    """Return the pin, the word, and two sentences. A long sentence makes the picture higher."""
    left = MARGIN + 20
    lines = [(line, True) for line in wrap(title, width - left - MARGIN)]
    lines += [(line, False) for line in wrap(text, width - left - MARGIN)]
    canvas = paint.Canvas(width, max(_PICTURE_HEIGHT, 8 + len(lines)))
    canvas.fade(tone.back)
    canvas.pin(MARGIN, 2, 17, tone, mark)
    canvas.word(left, 3, word, tone.text)
    for y, (line, bold) in enumerate(lines, start=7):
        canvas.write(left, y, line, TEXT if bold else SOFT, bold=bold)
    return canvas.rows()


def log_label(word: str, back: str) -> tuple[str, Style]:
    return f" {word} ", style(paint.WHITE, back, bold=True)
