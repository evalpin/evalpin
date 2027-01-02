"""Tests for the colors and the bar. The expected values are written by hand."""

from __future__ import annotations

import pytest
from rich.text import Text

from evalpin.styled import Look, Tone, ruler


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
    assert ruler(score, needs, 20) == expected


def test_the_bar_never_disagrees_with_the_result() -> None:
    for needs in range(0, 10001, 125):
        for score in range(0, 10001, 125):
            done, mark = ruler(score, needs, 20)
            assert mark is not None
            assert (done > mark) == (score >= needs), (score, needs)


def test_a_text_has_the_colors_of_the_theme_and_no_markup() -> None:
    line = Text.assemble(("[b]:smile:", f"bold {Tone.BAD}"), " 12")
    assert Look(color=True).lines([line, Text("end")]) == [
        "\x1b[1;31m[b]:smile:\x1b[0m 12",
        "end",
    ]
    assert Look().lines([line, Text("end")]) == ["[b]:smile: 12", "end"]
