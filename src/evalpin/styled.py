"""The look of ``check`` and ``record``. Each place gets the same layout.

``Look`` has what is different: a terminal has a width, and not each place has colors. A color never
holds a fact: each result also has its word or its mark. A text has one of the 16 colors of the
theme and no background, so it is legible in a light and in a dark theme.

Text of a pull request goes through ``safe`` before it gets a style. A color code in the middle of a
key, or of a GitHub command, would hide it from the check of the finished line.
"""

import io
import os
import stat
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, TextIO

from rich.cells import cell_len, set_cell_size
from rich.console import Console
from rich.text import Text

from evalpin.errors import escape_commands, redact
from evalpin.text import one_line

MIN_WIDTH: Final = 72  # a smaller terminal has no room for the numbers
MAX_WIDTH: Final = 100
NO_LIMIT: Final = 1_000_000
MARGIN: Final = 2
COLUMN: Final = 11  # where the text after a label starts
BOLD: Final = "bold"
SOFT: Final = "dim"
_ASCII: Final = str.maketrans("━─┃·✓✕◷", "=-|.+x~")
_SYMBOLS: Final = "━─┃·✓✕◷→…"
_WINDOWS: Final = os.name == "nt"


class Tone(StrEnum):
    """What a color means. The value is a color of the theme."""

    GOOD = "green"
    BAD = "red"
    OLD = "yellow"
    NEXT = "blue"
    NEUTRAL = "default"


@dataclass(frozen=True, slots=True)
class State:
    """A result: its word, its symbol, and its color."""

    word: str
    symbol: str
    tone: Tone


@dataclass(frozen=True, slots=True)
class Look:
    """What a place can show. In a terminal, a long text is cut or gets more rows.

    With ``NO_LIMIT``, each text is complete, and the lists are longer. People search a log.
    """

    width: int = NO_LIMIT
    color: bool = False
    symbols: bool = True  # the encoding has them

    @property
    def full(self) -> bool:
        """Tell if there is room for all facts."""
        return self.width == NO_LIMIT

    def draw(self, text: str) -> str:
        """Return a symbol or a bar that the encoding of the place has."""
        return text if self.symbols else text.translate(_ASCII)

    def lines(self, rows: Iterable[Text]) -> list[str]:
        """Return each row as a string, with color codes if the place has colors."""
        if not self.color:
            return [row.plain for row in rows]
        console = Console(
            file=io.StringIO(), force_terminal=True, color_system="standard", legacy_windows=False
        )
        with console.capture() as capture:
            for row in rows:
                console.print(row, soft_wrap=True, markup=False, highlight=False, emoji=False)
        return capture.get().split("\n")[:-1]


PLAIN: Final = Look()


def pick_look(stream: TextIO | None, environ: Mapping[str, str]) -> Look:
    """Return the look for a stream. A closed stream is ``None``. In doubt, it has no color."""
    if stream is None:
        return PLAIN
    symbols = _has_symbols(stream)
    terminal = terminal_size(stream)
    color = not environ.get("NO_COLOR") and environ.get("TERM") != "dumb"
    if environ.get("GITHUB_ACTIONS") == "true":
        return Look(color=color and not is_file(stream), symbols=symbols)
    if terminal is None:
        return Look(symbols=symbols)
    # An old console of Windows prints the codes as text. Windows Terminal sets WT_SESSION.
    color &= not _WINDOWS or not environ.keys().isdisjoint({"WT_SESSION", "COLORTERM", "TERM"})
    fits = symbols and terminal.columns >= MIN_WIDTH
    return Look(min(terminal.columns, MAX_WIDTH) if fits else NO_LIMIT, color, symbols)


def _has_symbols(stream: TextIO) -> bool:
    try:
        _SYMBOLS.encode(stream.encoding or "utf-8")
    except (LookupError, ValueError):
        return False
    return True


def terminal_size(stream: TextIO) -> os.terminal_size | None:
    """Return the size of the terminal, or ``None`` if the stream is not one."""
    try:
        return os.get_terminal_size(stream.fileno()) if stream.isatty() else None
    except (OSError, ValueError):
        return None


def is_file(stream: TextIO) -> bool:
    """Tell if the output goes to a file. The log of a job is a pipe, and so is ``| grep``."""
    try:
        return stat.S_ISREG(os.fstat(stream.fileno()).st_mode)
    except (OSError, ValueError):
        return False


def ruler(score_e4: int, needs_e4: int | None, width: int) -> tuple[int, int | None]:
    """Return the length of the bar and the cell of the mark for the needed score.

    One cell is many scores. The bar passes the mark only if the score is high enough, so the
    picture never disagrees with the result.
    """
    done = round(score_e4 / 10000 * width)
    if needs_e4 is None:
        return done, None
    mark = min(round(needs_e4 / 10000 * width), width - 1)
    return (max(done, mark + 1) if score_e4 >= needs_e4 else min(done, mark)), mark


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
    """Make the text exactly ``width`` cells wide."""
    return set_cell_size(cut(text, width), width)


def wrap(text: str, width: int) -> list[str]:
    """Break the text into lines of at most ``width`` cells. A long word is broken too.

    Each line keeps the spaces at the start of the text: in a prompt, they can be the only change.
    """
    if cell_len(text) <= width:
        return [text]
    words = text.lstrip(" ")
    lead = " " * min(len(text) - len(words), width // 2)
    width -= len(lead)
    lines = [""]
    for word in words.split(" "):
        if lines[-1] and cell_len(lines[-1]) + 1 + cell_len(word) <= width:
            lines[-1] += f" {word}"
            continue
        if lines[-1]:
            lines.append("")
        rest = word
        while cell_len(rest) > width:
            part = set_cell_size(rest, width)
            # A wide character at the end does not fit: then the last cell is a space.
            size = max(len(part) if rest.startswith(part) else len(part) - 1, 1)
            lines[-1:] = [rest[:size].rstrip(), ""]
            rest = rest[size:]
        lines[-1] = rest
    return [lead + line for line in lines]


def wrapped(text: str, width: int, front: str = "", indent: int = 0) -> list[Text]:
    """Return the rows of a safe text. Each row starts with ``indent`` spaces."""
    return [Text(" " * indent + line, front) for line in wrap(safe(text), width - indent)]


def first_rows(look: Look, state: State, title: str, text: str) -> list[Text]:
    """Return the result and two sentences: one row if they fit."""
    lead = f"{look.draw(state.symbol)} {state.word}  "
    room = look.width - len(lead)
    if cell_len(title) + 1 + cell_len(text) <= room:
        lines = [Text.assemble((title, BOLD), f" {text}" if text else "")]
    else:
        lines = [Text(line, BOLD) for line in wrap(title, room)]
        lines += [Text(line) for line in wrap(text, room)] if text else []
    first = Text(lead, f"{BOLD} {state.tone}")  # only this part has the color
    return [Text.assemble(" " * len(lead) if i else first, line) for i, line in enumerate(lines)]


def tagged(word: str, tone: Tone, lines: Sequence[Text]) -> list[Text]:
    """Return the lines with a word before the first one. The text starts in the same column."""
    front = SOFT if tone is Tone.NEUTRAL else f"{BOLD} {tone}"
    gap = " " * max(COLUMN - MARGIN - len(word), 0)
    return [
        Text.assemble(*([" " * COLUMN] if i else [" " * MARGIN, (word, front), gap]), line)
        for i, line in enumerate(lines)
    ]


def next_rows(step: str | None, width: int) -> list[Text]:
    """Return what to do next, with a label."""
    return [] if step is None else tagged("next", Tone.NEXT, wrapped(step, width - COLUMN))


def join(parts: Iterable[Sequence[Text]]) -> list[Text]:
    """Return the rows of all parts that are not empty, with one empty row between two parts."""
    return [row for part in parts if part for row in (Text(), *part)][1:]
