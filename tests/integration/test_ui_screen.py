"""The screen of ``evalpin ui``: with no terminal, and as a real process in a terminal."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import replace as replace_fields
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

pytest.importorskip("textual", reason="needs the extra `ui`")

from textual.events import MouseScrollDown, Paste

from evalpin import cli
from evalpin.check_result import (
    CaseFacts,
    CaseState,
    CheckResult,
    Note,
    NoteKind,
    Reply,
    SuiteResult,
)
from evalpin.config import load_project
from evalpin.errors import register_secret
from evalpin.messages import Message
from evalpin.run_check import collect
from evalpin.scoring import GatedMetric, GateUnits, MetricScore
from evalpin.ui import screen
from evalpin.ui.screen import ResultApp
from evalpin.ui.view import Row, View

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

QUICKSTART = Path(__file__).parents[2] / "examples" / "quickstart"
LOCAL = "value-of-a-local-variable"


@pytest.fixture
def allow_loopback() -> bool:
    """Windows has no socket pair, so each loop of asyncio connects to its own computer there."""
    return sys.platform == "win32"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Return the example with a higher limit, so that its score 0.7500 fails."""
    root = Path(shutil.copytree(QUICKSTART, tmp_path / "quickstart"))
    replace(root, "min: 0.7", "min: 0.9")
    assert cli.main(["check", "--config", str(root / "evalpin.yaml"), "--write-scores"]) == 1
    return root


def replace(root: Path, old: str, new: str) -> None:
    path = root / "evalpin.yaml"
    text = path.read_text("utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), "utf-8")


def result_of(root: Path) -> CheckResult:
    return collect(load_project(root / "evalpin.yaml", suites=()), (), None)


def made_up(cases: int, *, notes: int = 0, suites: int = 1, prompt: str = "Do it.") -> CheckResult:
    """Return a result where each reply is wrong. The reply of ``c-7`` is ``reply 7``."""
    found = []
    for name in [f"s{n}" for n in range(1, suites + 1)]:
        facts = tuple(
            CaseFacts(
                f"c-{n}",
                CaseState.FRESH,
                (Message("system", prompt), Message("user", f"input {n}")),
                f"text {n}",
                f"reply {n}",
            )
            for n in range(1, cases + 1)
        )
        scores = tuple((item.id, Fraction(0)) for item in facts)
        score = MetricScore(name, "exact", 0, cases, "sha256:0", GateUnits(min_e4=9000), scores)
        replies = {x.id: Reply(x.input, x.expected, x.reply or "") for x in facts}
        found.append(
            SuiteResult(name, cases, (GatedMetric(score, None, None),), replies, cases=facts)
        )
    warnings = tuple(Note(NoteKind.WARNING, f"warning {n}") for n in range(1, notes + 1))
    return CheckResult(
        suites=tuple(found),
        base_ref=None,
        stale=(),
        missing=(),
        differences=(),
        changed=(),
        notes=warnings,
        fix=None,
    )


def lines_of(app: ResultApp) -> list[str]:
    """Return the rows that are on the screen now."""
    return [strip.text.rstrip() for strip in app.screen._compositor.render_strips()]


def text_of(app: ResultApp) -> str:
    return "\n".join(lines_of(app))


def after_keys(app: ResultApp, *steps: str, size: tuple[int, int] = (100, 30)) -> list[str]:
    """Return the screen at the start and after each step. A step is keys with spaces."""

    async def use(pilot: Any) -> list[str]:
        shown = [text_of(app)]
        for step in steps:
            await pilot.press(*step.split())
            await pilot.pause()
            shown.append(text_of(app))
        return shown

    found: list[str] = with_pilot(app, use, size)
    return found


def selected(shown: str) -> str:
    """Return the name of the one row with the mark."""
    rows = [line for line in shown.split("\n") if "›" in line]  # noqa: RUF001
    assert len(rows) == 1, shown
    return rows[0].split()[2]


def with_pilot(app: ResultApp, use: Callable[[Any], Any], size: tuple[int, int] = (100, 30)) -> Any:
    async def run() -> Any:
        async with app.run_test(size=size, notifications=True) as pilot:
            await pilot.pause()
            return await use(pilot)

    return asyncio.run(run())


# ------------------------------------------------------------------ with no terminal


@pytest.mark.parametrize("size", [(60, 16), (80, 24), (89, 30), (90, 30), (120, 30), (200, 60)])
def test_each_part_is_on_the_screen(project: Path, size: tuple[int, int]) -> None:
    app = ResultApp(result_of(project))
    [shown] = after_keys(app, size=size)
    lines = shown.split("\n")
    assert len(lines) == size[1]
    assert max(map(len, lines)) <= size[0] - 2
    assert lines[1].strip().startswith("✕ FAIL  qa has the score 0.7500.")
    row = {
        name: next(n for n, line in enumerate(lines) if text in line)
        for name, text in {
            "score": "needs 0.9000",
            "title": "1 wrong reply",
            "case": "› ✕ qa/q-4",  # noqa: RUF001
            "expected": "expected  Mercury",
            "reply": "reply     Venus",
            "keys": "q quit",
        }.items()
    }
    assert row["score"] < row["title"] < row["case"] < row["keys"]
    assert row["title"] <= row["expected"] < row["reply"] < row["keys"]
    # The details are at the right side of the list, or below it.
    beside = lines[row["title"]].strip() != "1 wrong reply"
    assert beside == (size[0] >= 90)
    if not beside:
        assert row["case"] < row["expected"]


@pytest.mark.parametrize("width", [89, 90, 120])
def test_a_thin_line_is_between_the_list_and_the_details(width: int) -> None:
    rows = after_keys(ResultApp(made_up(3)), "n", size=(width, 30))
    lines = rows[0].split("\n")
    first = next(n for n, line in enumerate(lines) if "3 wrong replies" in line)
    last = next(n for n, line in enumerate(lines) if "q quit" in line) - 1
    if width < 90:
        assert "│" not in rows[0]
    else:  # 2 cells at the edge, the list, one cell, the line, one cell, the details
        assert {line[36:39] for line in lines[first:last]} == {" │ ", " │"}
        assert rows[0].count("│") == last - first
        assert lines[first][39:] == "s1/c-1"
    assert "│" not in rows[1]


def test_the_last_row_names_the_next_step_if_there_is_one(project: Path) -> None:
    assert "n next step" in after_keys(ResultApp(result_of(project)))[0]
    replace(project, "min: 0.9", "min: 0.7")
    assert cli.main(["check", "--config", str(project / "evalpin.yaml"), "--write-scores"]) == 0
    assert "n notes" in after_keys(ResultApp(result_of(project)))[0]
    for width in (60, 100):
        last = after_keys(ResultApp(made_up(120)), size=(width, 30))[0].split("\n")[-1]
        assert "n next step  ? help  q quit" in last
        assert last.endswith("1 of 120")
        assert ("space scroll" in last) == (width == 100)


def test_a_very_low_window_has_no_scroll_bar() -> None:
    for size in ((58, 5), (135, 5), (80, 3)):
        [shown] = after_keys(ResultApp(made_up(3)), size=size)
        assert not re.search("[▁-█▔-▟]", shown), shown


def test_a_small_window_shows_two_scores_and_the_first_note() -> None:
    result = made_up(3, notes=4, suites=4)
    small, large = (after_keys(ResultApp(result), size=(60, rows))[0] for rows in (16, 40))
    assert small.count("/exact  0.0000") == 1
    assert "and 3 more, 3 FAIL (n)" in small
    assert "warning 1" in small
    assert "warning 2" not in small
    for shown in (small, large):
        starts = [
            line.index(word)
            for line in shown.split("\n")
            for word in ("✕ s1/exact", "warning   ")
            if word in line
        ]
        assert set(starts) == {4}
    assert large.count("/exact  0.0000") == 4
    assert "warning 2" in large
    assert "and 2 more (n)" in large


@pytest.mark.parametrize("size", [(59, 16), (60, 15), (10, 3), (1, 1)])
def test_a_window_that_is_too_small_says_so(size: tuple[int, int]) -> None:
    app = ResultApp(made_up(3))

    async def use(pilot: Any) -> tuple[str, str]:
        await pilot.press("down", "space", "n", "escape", "question_mark", "escape", "home")
        before = text_of(app)
        await pilot.resize_terminal(60, 16)
        await pilot.pause()
        return before, text_of(app)

    before, after = with_pilot(app, use, size)
    assert "s1/c-" not in before
    if size[0] > 50:
        assert "The window is too small. The app needs 60 columns" in before
    assert selected(after) == "s1/c-1"
    assert "too small" not in after


def test_the_keys_move_the_selection_and_the_details_follow() -> None:
    steps = ["down", "j", "down", "up", "k", "k", "end", "home"]
    shown = after_keys(ResultApp(made_up(3)), *steps)
    places = [1, 2, 3, 3, 2, 1, 1, 3, 1]
    assert [selected(text) for text in shown] == [f"s1/c-{n}" for n in places]
    for text, place in zip(shown, places, strict=True):
        assert f"{place} of 3" in text
        assert f"expected  text {place}" in text
        assert text.count("expected  ") == 1


def test_a_long_list_draws_only_the_rows_that_a_person_sees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drawn: list[object] = []
    real = View.line

    def count(self: View, row: Row, width: int, *, selected: bool = False) -> Any:
        drawn.append(row)
        return real(self, row, width, selected=selected)

    monkeypatch.setattr(View, "line", count)
    steps = [" ".join(["down"] * 40), "end", "up", "home"]
    shown = after_keys(ResultApp(made_up(3000)), *steps)
    assert [selected(text) for text in shown] == [f"s1/c-{n}" for n in (1, 41, 3000, 2999, 1)]
    assert "3000 wrong replies" in shown[0]
    assert "3000 wrong replies" in shown[-1]  # the title is above the first case again
    assert len(drawn) < 60 * 30


def test_a_long_text_says_how_much_is_below_and_a_key_scrolls_it() -> None:
    prompt = "\n".join(f"line {n} of the prompt" for n in range(1, 101))
    app = ResultApp(made_up(3, prompt=prompt))
    first, second, *_, last, back, top, other = after_keys(
        app, "space", *["pagedown"] * 9, "b", " ".join(["pageup"] * 9), "space down"
    )
    seen = [int(n) for n in re.findall(r"line (\d+) of", first)]
    below = re.search(r"↓ (\d+) more rows", first)
    assert seen[0] == 1
    assert below is not None
    assert int(below[1]) == 100 - seen[-1]
    then = [int(n) for n in re.findall(r"line (\d+) of", second)]
    assert seen[0] < then[0] <= seen[-1] + 1  # no row is lost between two pages
    assert "line 100 of" in last
    assert "more rows" not in last
    assert "line 100 of" not in back
    assert top == first
    assert "expected  text 2" in other  # a new case starts at its first row
    assert "line 1 of" in other


def test_the_help_and_the_notes_open_and_close() -> None:
    app = ResultApp(made_up(2, notes=9, suites=9))
    first, text, back, notes, again, other, last = after_keys(
        app, "question_mark", "escape", "n", "n", "n question_mark", "question_mark", size=(100, 40)
    )
    for part in ("Keys", "Marks", "✕", "◷", "┃", "esc", "›", "The selected item."):  # noqa: RUF001
        assert part in text
    assert "s1/c-" not in text
    assert back == again == last == first
    assert "warning 9" not in first
    assert notes.count("/exact  0.0000") == 9
    for n in range(1, 10):
        assert f"warning {n}" in notes
    assert "next" in notes
    assert "Keys" in other


def test_the_help_names_each_key() -> None:
    """A key that is in the help or in the last row must do something, and the other way round."""
    names = {"question_mark": "?", "escape": "esc", "pagedown": "pgdn", "pageup": "pgup"}
    names |= {"up": "↑", "down": "↓", "slash": "/"}
    keys = {key for item in ResultApp.BINDINGS if type(item) is tuple for key in item[0].split(",")}
    assert len(keys) > 10
    app = ResultApp(made_up(2))
    text = after_keys(app, "question_mark", size=(100, 40))[1]
    rows = text[text.index("Keys") : text.index("Marks")].split("\n")[1:]
    found = {word for row in rows for word in re.split(r"\s{2,}", row.strip())[0].split()}
    assert found == {names.get(key, key) for key in keys}


def test_the_arrows_scroll_the_help_and_do_not_move_the_selection() -> None:
    shown = after_keys(ResultApp(made_up(3)), "question_mark", "down", "escape", size=(60, 16))
    assert shown[1] != shown[2]
    assert "more rows" in shown[1]
    assert shown[3] == shown[0]


def test_a_page_and_the_details_start_at_their_first_row() -> None:
    prompt = "\n".join(f"line {n} of the prompt" for n in range(1, 101))
    first, down, text, below, back = after_keys(
        ResultApp(made_up(3, prompt=prompt)),
        "end space",
        "question_mark",
        "space",
        "escape",
        size=(60, 16),
    )
    assert "Keys" in text
    assert "Keys" not in below
    assert "input 3" not in down
    assert "input 1" in first
    assert "input 3" in back


def test_the_mouse_selects_a_case_and_scrolls() -> None:
    prompt = "\n".join(f"line {n} of the prompt" for n in range(1, 101))
    app = ResultApp(made_up(200, prompt=prompt))

    async def use(pilot: Any) -> list[str]:
        shown = []
        for offset in ((5, 3), (5, 0)):  # the third case, and then the title
            await pilot.click("#list", offset=offset)
            await pilot.pause()
            shown.append(text_of(app))
        for name in ("#list", "#text"):
            place = app.query_one(name).region.offset
            await pilot._post_mouse_events([MouseScrollDown], name, offset=(2, 2), button=0)
            await pilot.pause()
            assert place == app.query_one(name).region.offset
            shown.append(text_of(app))
        await pilot.press("end")
        await pilot.click("#list", offset=(5, 0))
        await pilot.pause()
        return [*shown, text_of(app), str(app.query_one("#list").size.height)]

    third, title, wheel, text, far, height = with_pilot(app, use)
    assert selected(third) == "s1/c-3"
    assert title == third
    assert selected(wheel) == selected(text) == "s1/c-4"
    first = next(line for line in wheel.split("\n") if "4 of 200" not in line and "input 4" in line)
    assert first not in text
    assert selected(far) == f"s1/c-{200 - int(height) + 1}"


def test_a_new_size_keeps_the_selection_and_the_page() -> None:
    app = ResultApp(made_up(50))

    async def use(pilot: Any) -> list[str]:
        shown = []
        await pilot.press(*["down"] * 30)
        for size in ((60, 16), (120, 30), (80, 24)):
            await pilot.resize_terminal(*size)
            await pilot.pause()
            shown.append(text_of(app))
        await pilot.press("question_mark")
        await pilot.resize_terminal(100, 40)
        await pilot.pause()
        return [*shown, text_of(app)]

    *shown, text = with_pilot(app, use)
    for part in shown:
        assert selected(part) == "s1/c-31"
        assert "31 of 50" in part
        assert "expected  text 31" in part
    assert "Marks" in text


def test_an_empty_list_says_why() -> None:
    app = ResultApp(replace_fields(made_up(1), suites=(), notes=(Note(NoteKind.NOTICE, "a note"),)))
    shown, moved, *_ = after_keys(app, "down up home end space b", "n", "escape")
    assert "There is no base branch, so no reply is compared." in shown
    assert shown == moved
    assert shown.count("a note") == 1
    assert "1 of" not in shown


def lines_with_a_case(shown: str) -> list[str]:
    return re.findall(r"[✓✕] (\S+/\S+) ", shown)


def test_a_shows_all_cases_and_goes_back(project: Path) -> None:
    replace(project, "min: 0.9", "min: 0.7")
    assert cli.main(["check", "--config", str(project / "evalpin.yaml"), "--write-scores"]) == 0
    app = ResultApp(result_of(project))
    first, every, third, back, again, closed = after_keys(app, "a", "end up", "a", "a", "escape")
    assert "so no reply is compared. Press a to see" in " ".join(first.split())
    assert "all 4 cases" in every
    assert lines_with_a_case(every)[-4:] == ["qa/q-1", "qa/q-2", "qa/q-3", "qa/q-4"]
    assert selected(every) == "qa/q-1"
    assert selected(third) == "qa/q-3"
    assert back == closed == first
    assert again == every


def test_the_selection_stays_on_the_same_case() -> None:
    app = ResultApp(made_up(50))
    *_, every, back = after_keys(app, " ".join(["down"] * 30), "a", "a")
    assert "esc back" in every
    assert selected(every) == selected(back) == "s1/c-31"
    assert "expected  text 31" in every


def test_esc_goes_back_to_the_item_from_before_the_search() -> None:
    shown = after_keys(
        ResultApp(made_up(30)),
        "end slash",
        "x x x",
        "escape",
        "slash 1 2 escape",
        "slash 1 2 enter up home escape",
    )
    assert selected(shown[1]) == "s1/c-30"
    assert "0 of 30 cases" in shown[2]
    assert selected(shown[3]) == selected(shown[4]) == "s1/c-30"
    assert selected(shown[5]) == "s1/c-12"  # the person selected this one after the search


def test_the_search_keeps_the_selected_change(project: Path) -> None:
    prompt = project / "prompts" / "qa.yaml"
    prompt.write_text(prompt.read_text("utf-8").replace("briefly", "in one word"), "utf-8")
    result = result_of(project)
    stale = [
        replace_fields(item, changes=(replace_fields(item.changes[0], new=f"new {n}"),))
        for n, item in enumerate(result.stale[:3])  # more would be one group
    ]
    app = ResultApp(replace_fields(result, stale=tuple(stale)))
    first, second, search = after_keys(app, "down", "slash")
    assert "2 of 3" in second
    rows = [[x for x in shown.split("\n") if "›" in x] for shown in (first, second, search)]  # noqa: RUF001
    assert rows[0] != rows[1]
    assert rows[1] == rows[2]


def test_the_search_filters_while_a_person_types() -> None:
    app = ResultApp(made_up(120))
    first, opened, one, two, moved, kept, detail, back = after_keys(
        app, "slash", "7", "7", "backspace down", "enter", "j", "escape"
    )
    assert "Search in names, inputs, and replies" in opened
    assert "21 of 120 cases" in one  # 7, 17, ... 67, 70 to 79, 87, 97, 107, 117
    assert "1 of 120 cases" in two
    assert selected(two) == "s1/c-77"
    assert selected(moved) == "s1/c-78"  # after 77
    assert "esc back" in kept
    assert "16 of 21" in kept  # 7 to 67 are 7 cases, and 78 is the ninth of 70 to 79
    assert selected(kept) == "s1/c-78"
    assert selected(detail) == "s1/c-79"  # now `j` is a key again
    assert selected(back) == "s1/c-79"
    assert "79 of 120" in back
    assert "Search" not in back
    assert "Search" not in first


def test_the_keys_of_the_app_are_letters_in_the_search() -> None:
    app = ResultApp(made_up(3))
    text, gone = after_keys(app, "slash q j a n b question_mark slash", "escape")[1:]
    assert "qjanb?/" in text
    assert "No case has this text." in text
    assert "0 of 3 cases" in text
    assert "3 wrong replies" in gone


def test_a_second_search_starts_with_the_old_text() -> None:
    app = ResultApp(made_up(30))
    *_, kept, again, new, empty = after_keys(
        app, "slash 1 2 enter", "slash", "ctrl+u 3 0", "backspace backspace space space enter"
    )
    assert "1 of 30 cases" in kept
    assert "/ 12" in again
    assert selected(new) == "s1/c-30"
    assert "30 of 30" in empty  # only spaces: this is no search
    assert "a all" in empty


def test_all_cases_also_ends_a_search() -> None:
    _, kept, every = after_keys(ResultApp(made_up(30)), "slash 1 2 enter", "a home")
    assert "1 of 30 cases" in kept
    assert "all 30 cases" in every


def test_a_page_closes_for_the_search_and_for_all_cases() -> None:
    for key, text in (("slash", "Search in"), ("a", "all 3 cases")):
        _, page, shown = after_keys(ResultApp(made_up(3)), "question_mark", key)
        assert "Marks" in page
        assert text in shown
        assert "Marks" not in shown


@pytest.mark.parametrize(
    "text", ["\x1b[31mred\x07", "[red]x[/]", "\u202eabc", "\n", "x\ny", "x\ry", "x\r\ny"]
)
def test_a_pasted_text_is_only_text(text: str) -> None:
    app = ResultApp(made_up(3))

    async def use(pilot: Any) -> str:
        await pilot.press("slash")
        app.post_message(Paste(text))
        await pilot.pause()
        return text_of(app)

    shown = with_pilot(app, use)
    assert "\x1b" not in shown
    assert "\u202e" not in shown
    assert ("[red]x[/]" in shown) == (text == "[red]x[/]")
    assert app.bug is None
    if text.startswith("x"):
        assert shown.split("\n")[-1].strip() == "/ x"  # only the first line


def test_the_search_does_not_find_a_part_of_a_key() -> None:
    register_secret("reply 7")
    found = after_keys(ResultApp(made_up(9)), "slash r e p l y space 7")[1]
    assert "0 of 9 cases" in found


def test_the_last_row_fits_and_names_the_keys_of_now() -> None:
    for width in (60, 80, 100):
        app = ResultApp(made_up(120))
        shown = after_keys(app, "a", "a", "slash", "7 enter", "escape", size=(width, 30))
        rows = [text.split("\n")[-1].strip() for text in shown]
        for row in (rows[0], rows[2], rows[5]):
            assert "/ search  a all  n next step  ? help  q quit" in row
            assert row.endswith(" of 120")
        for row in (rows[1], rows[4]):
            assert "/ search  esc back  n next step  ? help  q quit" in row
        assert ("space scroll" in rows[0]) == (width == 100)


def test_ctrl_c_opens_no_message_and_the_mouse_marks_no_text(project: Path) -> None:
    app = ResultApp(result_of(project))

    async def use(pilot: Any) -> tuple[str, str, str | None]:
        before = text_of(app)
        await pilot.press("ctrl+c")
        await pilot.mouse_down("#text", offset=(0, 0))
        await pilot.hover("#text", offset=(12, 2))
        await pilot.mouse_up("#text", offset=(12, 2))
        await pilot.pause(0.5)  # Textual opens a message later
        return before, text_of(app), app.screen.get_selected_text()

    before, after, chosen = with_pilot(app, use)
    assert before == after
    assert chosen is None


@pytest.mark.parametrize("size", [(60, 16), (80, 24), (89, 30), (90, 30), (110, 30), (160, 50)])
def test_the_last_cell_of_each_part(size: tuple[int, int]) -> None:
    """Each part ends 2 cells before the edge. There is no scroll bar, also with more rows."""
    width = size[0]
    end = width - 2
    prompt = "Z" * 9999
    shown = after_keys(ResultApp(made_up(200, prompt=prompt)), "space", size=size)[1]
    lines = shown.split("\n")
    assert next(line for line in lines if "q quit" in line).endswith("1 of 200")
    assert max(map(len, lines)) == end
    assert "more rows" in shown
    left = 2 if width < 90 else 39  # the list has 34 cells and a gap of 3
    rows = [line for line in lines if "ZZ" in line]
    assert rows
    assert {len(line) for line in rows} == {min(end, left + 100)}
    [page] = after_keys(ResultApp(made_up(1)), "n", size=size)[1:]
    assert max(map(len, page.split("\n"))) <= end


@pytest.mark.parametrize("size", [(60, 16), (80, 24), (89, 30), (90, 30), (110, 30), (160, 50)])
def test_the_number_of_a_change_is_in_the_last_cell_of_the_list(
    project: Path, size: tuple[int, int]
) -> None:
    path = project / "prompts/qa.yaml"
    path.write_text(path.read_text("utf-8").replace("Answer briefly.", "Be brief."), "utf-8")
    [shown] = after_keys(ResultApp(result_of(project)), size=size)
    row = next(line for line in shown.split("\n") if "› qa: prompt" in line)  # noqa: RUF001
    assert row[size[0] - 3 if size[0] < 90 else 35] == "4"


def commit(root: Path) -> None:
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "base"]):
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
        subprocess.run(["git", *identity, *args], cwd=root, check=True)  # noqa: S603, S607


def test_a_reply_that_changed_from_the_base_shows_both_replies(project: Path) -> None:
    commit(project)
    config = str(project / "evalpin.yaml")
    same = collect(load_project(project / "evalpin.yaml", suites=()), (), "main")
    replace(project, 'reply: "7"', "reply: Seven days")
    replace(project, "reply: Venus", "reply: Mercury")
    path = project / "prompts/qa.yaml"
    path.write_text(path.read_text("utf-8").replace("Answer briefly.", "Be brief."), "utf-8")
    assert cli.main(["record", "--config", config]) == 0
    assert cli.main(["check", "--config", config, "--write-scores"]) == 1
    result = collect(load_project(project / "evalpin.yaml", suites=()), (), "main")
    first = after_keys(ResultApp(same))[0]
    assert "changed from main" not in first
    assert "no base" not in first
    alone = after_keys(ResultApp(result_of(project)), size=(60, 16))[0]
    assert "no base ref" in alone
    for size in ((80, 24), (110, 30)):
        [shown] = after_keys(ResultApp(result), size=size)
        assert "1 now wrong" in shown
        lines = [line[:36].strip() for line in shown.split("\n")]
        assert lines[lines.index("1 changed") - 1] == ""  # an empty row before the next title
        assert "changed from main: now wrong" in shown
        assert re.search(r"was +7\n", shown)
        assert re.search(r"now +Seven days\n", shown)


@pytest.mark.parametrize("width", [60, 80, 89, 90, 110, 160])
def test_no_row_loses_its_end(width: int) -> None:
    """The parts of the window have the width that the rows are made for."""
    for prompt in ("Z" * 700, " ".join(f"word-{n}" for n in range(100, 200))):
        [shown] = after_keys(ResultApp(made_up(2, prompt=prompt)), size=(width, 60))
        assert shown.count("Z") == prompt.count("Z")
        assert re.findall(r"word-(\d+)", shown) == re.findall(r"word-(\d+)", prompt)


@pytest.mark.parametrize("key", ["q", "ctrl+q"])
def test_both_keys_use_our_own_action(
    project: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    assert "action_quit" in vars(ResultApp)  # not the one of Textual
    calls: list[str] = []

    async def own(self: ResultApp) -> None:
        calls.append(key)
        self.exit()

    monkeypatch.setattr(ResultApp, "action_quit", own)
    with_pilot(ResultApp(result_of(project)), lambda pilot: pilot.press(key))
    assert calls == [key]


def test_the_command_palette_is_off(project: Path) -> None:
    app = ResultApp(result_of(project))

    async def use(pilot: Any) -> int:
        await pilot.press("ctrl+p")
        await pilot.pause()
        return len(app.screen_stack)

    assert with_pilot(app, use) == 1
    assert app.bug is None


def test_a_text_of_the_project_is_not_markup_and_has_no_control_character(project: Path) -> None:
    hostile = "[@click=app.quit]x[/] [red]y[/red] \x1b]0;title\x07"
    path = project / "cases/qa.jsonl"
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    rows[-1]["expected"] = hostile
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), "utf-8")
    shown = with_pilot(app := ResultApp(result_of(project)), lambda _pilot: _text(app), (140, 30))
    assert "[@click=app.quit]x[/] [red]y[/red] \\u001b]0;title\\u0007" in shown
    assert "\x1b" not in shown


async def _text(app: ResultApp) -> str:
    return text_of(app)


def test_a_registered_key_is_hidden(project: Path) -> None:
    register_secret("Venus")
    shown = with_pilot(app := ResultApp(result_of(project)), lambda _pilot: _text(app))
    assert "reply     ***" in shown
    assert "Venus" not in shown


# ------------------------------------------------------------------ in a terminal

posix = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no pty")

# Put a bug into one method, and then start the real command.
WITH_A_BUG = f"""
import sys
from evalpin import cli
from evalpin.ui import screen

def broken(self, *args):
    local = "{LOCAL}"
    raise RuntimeError("broken part")

def in_a_worker(self):
    self.run_worker(lambda: broken(self), thread=True)

def in_the_thread_for_the_keys(self):
    from textual.drivers.linux_driver import LinuxDriver
    LinuxDriver.run_input_thread = broken

def hang(self):
    import time
    print("the app hangs", file=sys.__stderr__, flush=True)
    time.sleep(60)

def with_an_error_of_evalpin(self):
    from evalpin.errors import UsageError
    raise UsageError("broken part")

where = sys.argv[1]
if where == "keys":
    in_the_thread_for_the_keys(None)
functions = {{"hang": hang, "worker": in_a_worker, "usage": with_an_error_of_evalpin}}
name = where if where not in functions else "on_mount"
if where != "keys":
    setattr(screen.ResultApp, name, functions.get(where, broken))
sys.exit(cli.main(sys.argv[2:]))
"""


class Terminal:
    """A real process in a terminal of 30 x 100. ``text`` is all output until now."""

    def __init__(self, project: Path, *command: str, **more: str) -> None:
        import pty
        import termios

        self.parent, self.child = pty.openpty()
        self.resize(100, 30)
        self.before = termios.tcgetattr(self.child)
        keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "PYTHONPATH")}
        env = keep | {"PYTHONUTF8": "1", "TERM": "xterm-256color"} | more
        self.process = subprocess.Popen(  # noqa: S603 - fixed commands
            [sys.executable, *command],
            cwd=project,
            env=env,
            stdin=self.child,
            stdout=self.child,
            stderr=self.child,
        )
        os.set_blocking(self.parent, False)
        self.text = ""

    def resize(self, columns: int, rows: int) -> None:
        import fcntl
        import struct
        import termios

        fcntl.ioctl(self.child, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))

    def read(self) -> str:
        with_more = True
        while with_more:
            try:
                part = os.read(self.parent, 65536)
            except BlockingIOError:
                part = b""
            self.text += part.decode("utf-8", "replace")
            with_more = bool(part)
        return self.text

    def until(self, found: Callable[[], bool], seconds: float = 12) -> None:
        end = time.monotonic() + seconds
        while not found():
            self.read()
            assert time.monotonic() < end, self.text[-3000:]
            time.sleep(0.02)

    def shows(self, text: str) -> None:
        self.until(lambda: text in re.sub(r"\x1b\[[0-9;]*m", "", self.text))

    def press(self, key: str) -> None:
        os.write(self.parent, key.encode())

    def end(self) -> int:
        """Return the exit code. The terminal must be as before the start."""
        import termios

        self.until(lambda: self.process.poll() is not None)
        self.read()
        assert termios.tcgetattr(self.child) == self.before
        if "\x1b[?1049h" in self.text:
            assert self.text.rindex("\x1b[?1049l") > self.text.rindex("\x1b[?1049h")
            assert self.text.rindex("\x1b[?25h") > self.text.rindex("\x1b[?25l")
        return self.process.wait()

    @property
    def after(self) -> str:
        """Return the plain text after the app."""
        last = self.text.rpartition("\x1b[?1049l")[2]
        last = re.sub(r"\x1b\][^\x07]*\x07", "", last)  # the shape of the mouse pointer
        return re.sub(r"\x1b\[[<>=?0-9;]*[a-zA-Z]", "", last).replace("\r", "").strip("\n")

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        os.close(self.parent)
        os.close(self.child)


@pytest.fixture
def terminal(project: Path) -> Iterator[Callable[..., Terminal]]:
    opened: list[Terminal] = []

    def start(*command: str, **more: str) -> Terminal:
        opened.append(Terminal(project, *command, **more))
        return opened[-1]

    yield start
    for item in opened:
        item.close()


@posix
@pytest.mark.parametrize("key", ["q", "\x11"])
def test_a_key_closes_the_app_with_exit_0_for_a_result_that_fails(
    terminal: Callable[..., Terminal], project: Path, key: str
) -> None:
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    assert cli.main(["check", "--config", str(project / "evalpin.yaml")]) == 1
    app = terminal("-m", "evalpin", "ui")
    app.shows("✕ FAIL")
    app.press(key)
    assert app.end() == 0
    assert app.after == ""
    assert {path: path.read_bytes() for path in project.rglob("*") if path.is_file()} == before


@posix
def test_the_keys_and_a_new_size_work_in_a_terminal(terminal: Callable[..., Terminal]) -> None:
    import signal

    app = terminal("-m", "evalpin", "ui")
    app.shows("reply     Venus")
    steps = (("?", "Show this help."), ("\x1b", "1 of 1"), ("n", "esc back"), ("n", "1 of 1"))
    for keys, text in steps:
        app.text = ""
        app.press(keys)
        app.shows(text)
    for size, text in (((50, 10), "too small"), ((60, 16), "reply     Venus")):
        app.text = ""
        app.resize(*size)
        app.process.send_signal(signal.SIGWINCH)
        app.shows(text)
    app.press("q")
    assert app.end() == 0


@posix
@pytest.mark.parametrize(
    ("keys", "row"),
    [
        ("/Mars", "/ Mars"),  # `a` is no key here
        ("/qan?/", "/ qan?/"),
        (
            "/\u00e9\u6f22e\u0301",
            "/ \u00e9\u6f22e\u0301",
        ),  # an accent, a wide letter, two characters
        ("/\x1b[200~qan\rMarks\x1b[201~", "/ qan"),  # a terminal sends only `\r` between two lines
        ("/x\x1b[200~ay\x1b[201~z", "/ xayz"),
        ("/Venus\ra", "all 4 cases"),  # after enter, `a` is a key again
        ("/x\x1b", "1 of 1"),
        ("a\x1b[200~qn?/\x1b[201~", "all 4 cases"),  # a paste outside of the search does nothing
    ],
)
def test_all_keys_in_one_write(terminal: Callable[..., Terminal], keys: str, row: str) -> None:
    """A person types fast, or pastes. No letter is lost, and none becomes a key of the app."""
    app = terminal("-m", "evalpin", "ui")
    app.shows("reply     Venus")
    time.sleep(0.3)
    app.text = ""
    app.press(keys)
    app.shows(row)
    time.sleep(0.3)
    assert app.process.poll() is None
    assert "Marks" not in app.read()
    app.press("\x11")
    assert app.end() == 0


@posix
def test_no_variable_presses_a_key_or_writes_a_file(
    terminal: Callable[..., Terminal], project: Path
) -> None:
    app = terminal(
        "-m",
        "evalpin",
        "ui",
        TEXTUAL_PRESS="q",
        TEXTUAL_LOG=str(project / "log.txt"),
        TEXTUAL_DRIVER="no.such:Driver",
        TEXTUAL_SCREENSHOT="0",
    )
    app.shows("✕ FAIL")
    time.sleep(1)  # Textual presses the keys directly after the start
    assert app.process.poll() is None
    app.press("q")
    assert app.end() == 0
    assert not (project / "log.txt").exists()
    assert not list(project.glob("*.svg"))


@posix
@pytest.mark.parametrize(
    "where", ["__init__", "compose", "on_mount", "draw", "action_quit", "worker", "usage", "keys"]
)
def test_a_bug_gives_exit_70_and_our_message(terminal: Callable[..., Terminal], where: str) -> None:
    app = terminal("-c", WITH_A_BUG, where, "ui")
    if where == "action_quit":
        app.shows("✕ FAIL")
        app.press("q")
    assert app.end() == 70
    lines = app.after.split("\n")
    assert len(lines) == 1, app.after
    kinds = {"usage": "UsageError", "keys": "TerminalReadError: RuntimeError"}
    kind = kinds.get(where, "RuntimeError")
    assert lines[0].startswith(f"internal error: {kind}: broken part. This is a bug in evalpin.")
    assert LOCAL not in app.text
    assert "Traceback" not in app.text


@posix
def test_verbose_adds_our_traceback_with_no_values(terminal: Callable[..., Terminal]) -> None:
    app = terminal("-c", WITH_A_BUG, "on_mount", "--verbose", "ui")
    assert app.end() == 70
    first, *lines = app.after.split("\n")
    assert first.startswith("internal error: RuntimeError: broken part.")
    assert lines[0] == "  | Traceback (most recent call last):"
    assert lines[-1] == "  | RuntimeError: broken part"
    assert all(line.startswith("  |") for line in lines)
    assert LOCAL not in app.text


@posix
def test_verbose_says_where_the_thread_for_the_keys_stopped(
    terminal: Callable[..., Terminal],
) -> None:
    app = terminal("-c", WITH_A_BUG, "keys", "--verbose", "ui")
    assert app.end() == 70
    _, *lines = app.after.split("\n")
    assert all(line.startswith("  |") for line in lines)
    assert any(line.endswith("in broken") for line in lines), lines
    assert LOCAL not in app.text


@posix
def test_the_app_uses_the_colors_of_the_theme_and_no_color_with_no_color(
    terminal: Callable[..., Terminal],
) -> None:
    """The codes 30 to 37 and 90 to 97 are the 16 colors. 38 and 48 start all other colors."""
    found = {}
    for value in ("", "1"):
        more = {"NO_COLOR": value} if value else {}
        app = terminal("-m", "evalpin", "ui", COLORTERM="truecolor", **more)
        app.shows("✕ FAIL")
        app.press("q")
        assert app.end() == 0
        codes = re.findall(r"\x1b\[([0-9;]*)m", app.text)
        found[value] = {int(code) for part in codes for code in part.split(";") if code}
    front = {*range(30, 38), *range(90, 98)}
    assert found[""] & front
    assert not found["1"] & front
    for used in found.values():
        assert not used & {38, 48, *range(40, 48), *range(100, 108)}


@posix
def test_ctrl_c_as_a_key_does_not_stop_the_app(terminal: Callable[..., Terminal]) -> None:
    app = terminal("-m", "evalpin", "ui")
    app.shows("✕ FAIL")
    app.press("\x03")
    time.sleep(1)
    assert app.process.poll() is None
    app.press("q")
    assert app.end() == 0


@posix
def test_ctrl_c_from_outside_ends_with_130_and_a_normal_terminal(
    terminal: Callable[..., Terminal],
) -> None:
    import signal

    app = terminal("-m", "evalpin", "ui")
    app.shows("✕ FAIL")
    app.process.send_signal(signal.SIGINT)
    assert app.end() == 130
    assert app.after == "interrupted"


@posix
def test_a_second_signal_stops_an_app_that_does_not_answer(
    terminal: Callable[..., Terminal],
) -> None:
    import signal

    app = terminal("-c", WITH_A_BUG, "hang", "ui")
    app.shows("the app hangs")
    app.process.send_signal(signal.SIGINT)
    time.sleep(0.2)
    app.process.send_signal(signal.SIGINT)  # too early: an app that answers is not broken off
    time.sleep(2)
    assert app.process.poll() is None
    app.process.send_signal(signal.SIGINT)
    assert app.end() == 130


# Send signals to the own process at an exact place.
SIGNALS = """
import functools, os, signal, sys
from evalpin import cli
from evalpin.ui.screen import ResultApp

where, number = sys.argv[1], int(sys.argv[2])
real = getattr(ResultApp, where)

@functools.wraps(real)  # Textual looks at the parameters
def with_signals(self, *args):
    for _ in range(number):
        os.kill(os.getpid(), signal.SIGINT)
    return real(self, *args)

setattr(ResultApp, where, with_signals)
sys.exit(cli.main(sys.argv[3:]))
"""


@posix
@pytest.mark.parametrize("number", ["1", "3"])
@pytest.mark.parametrize("where", ["compose", "on_mount", "draw", "exit", "_close_all"])
def test_a_signal_at_each_time_ends_with_130(
    terminal: Callable[..., Terminal], where: str, number: str
) -> None:
    """Before the screen is open, while it opens, and while it closes."""
    app = terminal("-c", SIGNALS, where, number, "ui")
    if where in ("exit", "_close_all"):
        app.shows("✕ FAIL")
        app.press("q")
    assert app.end() == 130
    assert app.after == "interrupted"


@posix
@pytest.mark.parametrize("problem", ["config", "base", "CI", "dumb"])
def test_a_problem_is_exit_2_before_any_screen(
    terminal: Callable[..., Terminal], project: Path, problem: str
) -> None:
    args, more = ["-m", "evalpin", "ui"], {}
    if problem == "config":
        replace(project, "version: 1", "version: 7")
    elif problem == "base":
        args += ["--base-ref", "origin/not-there"]
    elif problem == "dumb":
        more["TERM"] = "dumb"
    else:
        more["CI"] = "true"
    app = terminal(*args, **more)
    assert app.end() == 2
    assert app.text.startswith("error: ")
    assert "\x1b" not in app.text


LONG_KEY = "".join(f"{n * n:x}" for n in range(90, 104))
KEYS = """\
  local:
    type: openai-compatible
    base_url: http://localhost:9/v1
    api_key_env: LOCAL_KEY
"""


@posix
def test_the_keys_of_the_config_are_hidden_from_the_start(
    terminal: Callable[..., Terminal], project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``check`` loads no key, so it shows the text. A short key hides letters of a reply too."""
    replace(project, "\nsuites:\n", f"{KEYS}\nsuites:\n")
    assert cli.main(["check", "--config", str(project / "evalpin.yaml")]) == 1
    assert 'got "Venus"' in capsys.readouterr().out
    # A long line is cut near the change, and a part of the key must not stay.
    path = project / "prompts/qa.yaml"
    long = f"{'Answer briefly. ' * 9}{LONG_KEY}"
    path.write_text(path.read_text("utf-8").replace("Answer briefly.", f"{long} Now.{long * 2}"))
    app = terminal("-m", "evalpin", "ui", LOCAL_KEY=LONG_KEY)
    app.shows("STALE")
    app.press("q")
    assert app.end() == 0
    assert "***" in app.text
    assert not [i for i in range(len(LONG_KEY) - 5) if LONG_KEY[i : i + 6] in app.text]
    path.write_text(path.read_text("utf-8").replace(f"{long} Now.{long * 2}", "Answer briefly."))
    for key, shown in (("Venus", "reply     ***"), ("n", "Ve***us")):
        app = terminal("-m", "evalpin", "ui", LOCAL_KEY=key)
        app.shows(shown)
        app.press("q")
        assert app.end() == 0
        plain = re.sub(r"\x1b\[[0-9;]*m", "", app.text)
        assert "Venus" not in plain
        for number in ("0.7500", "0.9000", "1 wrong reply"):
            assert number in plain


def test_the_bug_of_a_test_is_visible(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``run_test`` raises the bug, so a test of the screen cannot pass with one."""

    def broken(_self: ResultApp, _window: int) -> None:
        raise ZeroDivisionError

    monkeypatch.setattr(screen.ResultApp, "draw", broken)
    with pytest.raises(ZeroDivisionError):
        with_pilot(ResultApp(result_of(project)), lambda _pilot: asyncio.sleep(0))
