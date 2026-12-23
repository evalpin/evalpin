"""Colors and a picture for the terminal. Pure code, no I/O.

One cell of a terminal is about two times as high as it is wide. The character ``▀`` has one color for
its upper half and one for its lower half, so one cell holds two square pixels.

Each text has its own background, so the contrast does not depend on the theme of the terminal.
"""

import io
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from rich.console import Console
from rich.style import Style
from rich.text import Text

type _Rgb = tuple[float, float, float]
type _Point = tuple[float, float]

PANEL: Final = "#1b1938"
TEXT: Final = "#efedff"
SOFT: Final = "#b0acdd"
LINE: Final = "#4a4690"
ON_FILL: Final = "#14122b"
ACCENT: Final = "#9aa0ff"
WHITE: Final = "#ffffff"
LOG_ACCENT: Final = "#4338ca"
LOG_REST: Final = "#8289a4"


@dataclass(frozen=True, slots=True)
class Tone:
    """The colors of one result. ``text`` and ``back`` are a pair, and ``ON_FILL`` is on ``fill``.

    ``log`` is the background of a white label in the log of GitHub Actions.
    """

    text: str
    back: str
    fill: str
    deep: str
    log: str


GOOD: Final = Tone("#6ce9ae", "#0f3b34", "#2fcf8f", "#0d7a55", "#12875a")
BAD: Final = Tone("#ff93a2", "#4b1535", "#ff5c7a", "#a3123b", "#c9204d")
OLD: Final = Tone("#ffcb6b", "#4a3212", "#ffb32e", "#b06a00", "#a86400")

_GLYPHS: Final = {
    "A": ".####. ##..## ##..## ###### ##..## ##..## ##..##",
    "D": "#####. ##..## ##..## ##..## ##..## ##..## #####.",
    "E": "###### ##.... ##.... #####. ##.... ##.... ######",
    "F": "###### ##.... ##.... #####. ##.... ##.... ##....",
    "I": "## ## ## ## ## ## ##",
    "L": "##.... ##.... ##.... ##.... ##.... ##.... ######",
    "N": "##..## ###.## ###### ##.### ##..## ##..## ##..##",
    "O": ".####. ##..## ##..## ##..## ##..## ##..## .####.",
    "P": "#####. ##..## ##..## #####. ##.... ##.... ##....",
    "S": ".##### ##.... ##.... .####. ....## ....## #####.",
    "T": "###### ..##.. ..##.. ..##.. ..##.. ..##.. ..##..",
}
# The lines of each mark on the pin, in the units of docs/assets/logo.svg.
_MARKS: Final[dict[str, tuple[tuple[_Point, _Point], ...]]] = {
    "check": (((164, 212), (229, 277)), ((229, 277), (350, 156))),
    "cross": (((186, 140), (326, 280)), ((326, 140), (186, 280))),
    "clock": (((256, 118), (256, 214)), ((256, 214), (322, 252))),
}
_LOGO_HEIGHT: Final = 480
_LOGO_LEFT: Final = 60
_LOGO_TOP: Final = 16
_WIDER: Final = 1.12  # most cells are more than two times as high as they are wide
_SAMPLES: Final = 4  # for each side of a pixel


def style(color: str | None, back: str | None = None, *, bold: bool = False) -> Style:
    """Return a style. ``None`` is the color of the terminal."""
    return Style(color=color, bgcolor=back, bold=bold or None)


def _rgb(color: str) -> _Rgb:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def _hex(color: _Rgb) -> str:
    return "#" + "".join(f"{round(part):02x}" for part in color)


def _mix(a: _Rgb, b: _Rgb, k: float) -> _Rgb:
    return a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k


class Canvas:
    """A block of cells. Paint first, then write. A text keeps the paint as its background."""

    def __init__(self, width: int, height: int) -> None:
        self._width, self._height = width, height
        self._pixels: list[list[_Rgb]] = [[_rgb(PANEL)] * width for _ in range(height * 2)]
        self._text: dict[tuple[int, int], tuple[str, Style]] = {}

    def fade(self, left: str) -> None:
        """Paint from the color ``left`` to the color of a panel."""
        a, b = _rgb(left), _rgb(PANEL)
        for y, row in enumerate(self._pixels):
            for x in range(self._width):
                k = min(1.0, x / self._width + 0.12 * y / len(self._pixels))
                row[x] = _mix(a, b, k * k * (3 - 2 * k))

    def _dot(self, x: int, y: int, color: _Rgb, cover: float) -> None:
        if 0 <= x < self._width and 0 <= y < len(self._pixels):
            self._pixels[y][x] = _mix(self._pixels[y][x], color, cover)

    def word(self, x: int, y: int, word: str, low: str) -> None:
        """Paint a word, 7 pixels high, from white to the color ``low``."""
        for letter in word:
            rows = _GLYPHS[letter].split()
            for j, row in enumerate(rows):
                color = _mix(_rgb(WHITE), _rgb(low), j / (len(rows) - 1))
                for i, bit in enumerate(row):
                    if bit == "#":
                        self._dot(x + i, y + j, color, 1)
            x += len(rows[0]) + 1

    def pin(self, x: int, y: int, size: int, tone: Tone, mark: str) -> None:
        """Paint the pin of the logo, ``size`` pixels high."""
        scale = size / _LOGO_HEIGHT
        offsets = [(i + 0.5) / _SAMPLES for i in range(_SAMPLES)]
        for py in range(size + 1):
            for px in range(size + 1):
                points = [
                    ((px + i) / (scale * _WIDER) + _LOGO_LEFT, (py + j) / scale + _LOGO_TOP)
                    for i in offsets
                    for j in offsets
                ]
                inside = [point for point in points if _in_pin(*point)]
                on_mark = [
                    p for p in inside if any(_distance(p, *line) < 27 for line in _MARKS[mark])
                ]
                body = _mix(_rgb(tone.fill), _rgb(tone.deep), min(py / size, 1))
                self._dot(x + px, y + py, body, len(inside) / len(points))
                self._dot(x + px, y + py, _rgb(WHITE), len(on_mark) / len(points))

    def write(self, x: int, y: int, text: str, color: str, *, bold: bool = False) -> None:
        """Write one line. It must fit, and each character must be one cell wide."""
        for i, char in enumerate(text):
            self._text[x + i, y] = (char, style(color, bold=bold))

    def rows(self) -> list[Text]:
        """Return the rows of cells."""
        rows: list[Text] = []
        for y in range(self._height):
            row = Text()
            for x in range(self._width):
                upper, lower = self._pixels[2 * y][x], self._pixels[2 * y + 1][x]
                if (x, y) in self._text:
                    char, front = self._text[x, y]
                    row.append(char, front + style(None, _hex(_mix(upper, lower, 0.5))))
                elif _hex(upper) == _hex(lower):
                    row.append(" ", style(None, _hex(upper)))
                else:
                    row.append("▀", style(_hex(upper), _hex(lower)))
            rows.append(row)
        return rows


def _in_pin(u: float, v: float) -> bool:
    if (u - 256) ** 2 / 196**2 + (v - 209.6) ** 2 / 193.6**2 <= 1:
        return True
    if not 209.6 < v < 496:
        return False
    k = (v - 209.6) / 286.4  # the lower part closes to the tip
    return bool(abs(u - 256) < 196 * (1 - k**1.65) ** 1.02)


def _distance(point: _Point, start: _Point, end: _Point) -> float:
    """Return the distance from a point to a line."""
    (u, v), (x, y) = point, start
    dx, dy = end[0] - x, end[1] - y
    k = max(0.0, min(1.0, ((u - x) * dx + (v - y) * dy) / (dx * dx + dy * dy)))
    return math.hypot(u - x - k * dx, v - y - k * dy)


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
