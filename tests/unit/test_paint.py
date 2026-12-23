"""Tests for the colors and the picture. The expected values are written by hand."""

from __future__ import annotations

import pytest
from rich.text import Text

from evalpin import paint
from evalpin.paint import BAD, GOOD, OLD, Tone


def _light(color: str) -> float:
    """Return the relative luminance of WCAG 2.2."""
    parts = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    high, low = sorted((_light(a), _light(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_the_contrast_function_agrees_with_wcag() -> None:
    assert contrast("#000000", "#ffffff") == pytest.approx(21)
    assert contrast("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)


@pytest.mark.parametrize("tone", [GOOD, BAD, OLD], ids=["good", "bad", "old"])
def test_each_text_is_legible_on_its_background(tone: Tone) -> None:
    pairs = [
        (tone.text, paint.PANEL),
        (tone.text, tone.back),
        (paint.TEXT, tone.back),
        (paint.SOFT, tone.back),
        (paint.ON_FILL, tone.fill),
        (paint.WHITE, tone.log),
    ]
    assert [pair for pair in pairs if contrast(*pair) < 4.5] == []


def test_the_neutral_colors_are_legible() -> None:
    pairs = [
        (paint.TEXT, paint.PANEL),
        (paint.SOFT, paint.PANEL),
        (paint.ON_FILL, paint.ACCENT),
        (paint.WHITE, paint.LOG_ACCENT),
    ]
    assert [pair for pair in pairs if contrast(*pair) < 4.5] == []


@pytest.mark.parametrize(
    ("score", "needs", "expected"),
    [
        (5000, None, (10, None)),
        (0, None, (0, None)),
        (10000, None, (20, None)),
        (9000, 9000, (19, 18)),  # equal is enough, so the bar passes the mark
        (8999, 9000, (18, 18)),  # one unit less is not enough, so it stops at the mark
        (10000, 10000, (20, 19)),
        (9999, 10000, (19, 19)),
        (0, 0, (1, 0)),
    ],
)
def test_the_bar_passes_the_mark_only_if_the_score_is_high_enough(
    score: int, needs: int | None, expected: tuple[int, int | None]
) -> None:
    assert paint.ruler(score, needs, 20) == expected


def test_the_bar_never_disagrees_with_the_result() -> None:
    for needs in range(0, 10001, 125):
        for score in range(0, 10001, 125):
            done, mark = paint.ruler(score, needs, 20)
            assert mark is not None
            assert (done > mark) == (score >= needs), (score, needs)


@pytest.mark.parametrize("mark", ["check", "cross", "clock"])
def test_the_canvas_keeps_its_size_and_the_text(mark: str) -> None:
    canvas = paint.Canvas(72, 11)
    canvas.fade(GOOD.back)
    canvas.pin(3, 2, 17, GOOD, mark)
    canvas.word(23, 3, "STALE", GOOD.text)
    canvas.write(23, 7, "Every score is high enough.", paint.TEXT, bold=True)
    rows = canvas.rows()
    assert [row.cell_len for row in rows] == [72] * 11
    assert rows[7].plain[23:50] == "Every score is high enough."


def test_each_mark_is_a_different_picture() -> None:
    pictures = set()
    for mark in ("check", "cross", "clock"):
        canvas = paint.Canvas(24, 11)
        canvas.pin(3, 2, 17, GOOD, mark)
        pictures.add("\n".join(paint.to_ansi(canvas.rows())))
    assert len(pictures) == 3


def test_to_ansi_has_24_bit_colors_and_no_markup() -> None:
    line = Text.assemble(("[b]:smile:", paint.style("#010203", "#040506")), " 12")
    assert list(paint.to_ansi([line, Text("end")])) == [
        "\x1b[38;2;1;2;3;48;2;4;5;6m[b]:smile:\x1b[0m 12",
        "end",
    ]
