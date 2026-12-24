"""Colors for the terminal and the log. Pure code, no I/O.

In a terminal, a text has one of the 16 colors of the theme and no background. So it is legible in a
light and in a dark theme.
"""

import io
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from rich.console import Console
from rich.style import Style
from rich.text import Text

WHITE: Final = "#ffffff"
LOG_ACCENT: Final = "#4338ca"
LOG_REST: Final = "#8289a4"


@dataclass(frozen=True, slots=True)
class Tone:
    """The colors of one result: a color of the theme, and the background of a label in the log.

    The text of a label in the log of GitHub Actions is white.
    """

    front: str | None
    log: str


GOOD: Final = Tone("green", "#12875a")
BAD: Final = Tone("red", "#c9204d")
OLD: Final = Tone("yellow", "#a86400")
NEXT: Final = Tone("blue", LOG_ACCENT)
NEUTRAL: Final = Tone(None, "#5a5687")

BOLD: Final = Style(bold=True)
SOFT: Final = Style(dim=True)


def style(color: str | None, back: str | None = None, *, bold: bool = False) -> Style:
    """Return a style. ``None`` is the color of the terminal."""
    return Style(color=color, bgcolor=back, bold=bold or None)


def ruler(score_e4: int, needs_e4: int | None, width: int) -> tuple[int, int | None]:
    """Return the length of the bar and the cell of the mark for the needed score.

    One cell is many scores. The bar passes the mark only if the score is high enough, so the
    picture never disagrees with the result.
    """
    done = round(score_e4 / 10000 * width)
    if needs_e4 is None:
        return done, None
    mark = min(round(needs_e4 / 10000 * width), width - 1)
    if score_e4 >= needs_e4:
        return max(done, mark + 1), mark
    return min(done, mark), mark


def to_ansi(rows: Iterable[Text]) -> Sequence[str]:
    """Return each row as a string with color codes."""
    console = Console(
        file=io.StringIO(), force_terminal=True, color_system="truecolor", legacy_windows=False
    )
    with console.capture() as capture:
        for row in rows:
            console.print(row, soft_wrap=True, markup=False, highlight=False, emoji=False)
    return capture.get().split("\n")[:-1]
