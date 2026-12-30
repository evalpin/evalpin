"""The screen of ``evalpin ui``: with no terminal, and as a real process in a terminal."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import replace as replace_fields
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest
from rich.text import Text

pytest.importorskip("textual", reason="needs the extra `ui`")

from textual.events import Key, MouseScrollDown, Paste
from textual.message import Message as ScreenMessage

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
from evalpin.errors import UsageError, register_secret
from evalpin.messages import Message
from evalpin.record_events import CallDone, Planned
from evalpin.record_text import Progress
from evalpin.run_check import collect
from evalpin.scoring import GatedMetric, GateUnits, MetricScore
from evalpin.ui import screen
from evalpin.ui.live import Confirm, Question, RunState, Status
from evalpin.ui.screen import Details, ResultApp, RunError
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
    # `s` is a key only while a run is open, so it is no binding.
    assert found == {names.get(key, key) for key in keys} | {"s"}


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


# ------------------------------------------------------------------ a run, made up
#
# These tests prove what the screen does with a key and with a status. The run is made up: it reads
# no project and makes no call. So they do not prove that no call goes out, or which files change.


class MadeUpRun:
    """A run that does nothing. The test sets each status, in a thread as the real one."""

    def __init__(self, changed: Callable[[], None], question: Question | None) -> None:
        self.changed, self.question = changed, question
        self.status = Status(RunState.PLANS, Progress())
        self.did: list[str] = []

    def start(self) -> None:
        self.did.append("start")
        if self.question is not None:
            self.status = Status(RunState.ASKS, planned(), question=self.question)
            threading.Thread(target=self.changed).start()

    def answer(self, *, yes: bool) -> None:
        self.did.append("yes" if yes else "no")
        if yes:
            self.status = replace_fields(self.status, state=RunState.RUNS, question=None)

    def stop(self) -> None:
        self.did.append("stop")
        self.status = replace_fields(self.status, stopping=True)

    def close(self) -> None:
        if "close" not in self.did:
            self.did.append("close")

    def becomes(self, state: RunState, **more: Any) -> None:
        self.status = replace_fields(self.status, state=state, **more)
        thread = threading.Thread(target=self.changed)
        thread.start()
        thread.join()


class MadeUpRuns:
    """Each run asks ``question`` at once, if there is one."""

    def __init__(self, result: CheckResult, question: Question | None = None) -> None:
        self.result, self.question = result, question
        self.made: list[MadeUpRun] = []
        self.checks = 0

    def check(self) -> CheckResult:
        self.checks += 1
        return self.result

    def new(self, changed: Callable[[], None]) -> MadeUpRun:
        self.made.append(MadeUpRun(changed, self.question))
        return self.made[-1]


def planned(calls: int = 3) -> Progress:
    progress = Progress()
    cases = [("qa", f"q-{n}") for n in range(1, calls + 1)]
    progress.add(Planned(cases, 0, (), Decimal("12.50"), Decimal(20)))
    return progress


ASKED: Final = Question(
    "Record now? This makes 3 calls.",
    (
        "highest possible cost $12.50 with no retry, spend cap $20.00",
        "provider llm: host llm.example.invalid, key from providers.llm.api_key_env",
    ),
)


class Player:
    """An app with a made-up run, and keys with a time that the test says."""

    def __init__(self, pilot: Any, app: ResultApp, runs: MadeUpRuns) -> None:
        self.pilot, self.app, self.runs = pilot, app, runs

    @property
    def run(self) -> MadeUpRun:
        return self.runs.made[-1]

    @property
    def shown(self) -> str:
        return text_of(self.app)

    async def press(self, *keys: str) -> None:
        await self.pilot.press(*keys)
        await self.pilot.pause()

    async def becomes(self, state: RunState, **more: Any) -> None:
        self.run.becomes(state, **more)
        await self.pilot.pause()
        await self.pilot.pause()

    async def ask(self, question: Question = ASKED) -> float:
        """Open the question, and return the time when a person can see it."""
        await self.press("r")
        await self.becomes(RunState.ASKS, question=question, progress=planned())
        return await self.since()

    async def since(self) -> float:
        await self.until(lambda: self.app.confirm is not None)
        assert self.app.confirm is not None
        return self.app.confirm._last

    async def until(self, found: Callable[[], bool]) -> None:
        end = time.monotonic() + 5
        while not found():
            assert time.monotonic() < end, self.shown
            await self.pilot.pause(0.01)

    async def key_at(self, key: str, moment: float) -> None:
        self.send(key, moment)
        await self.pilot.pause()

    def send(self, key: str, moment: float) -> None:
        """Put the key into the queue of the app, and do not wait."""
        event = Key(key, key if len(key) == 1 else None)
        event.time = moment
        self.app.post_message(event)


def play(
    use: Callable[[Player], Any],
    size: tuple[int, int] = (100, 30),
    result: CheckResult | None = None,
) -> MadeUpRuns:
    runs = MadeUpRuns(result or made_up(3))
    app = ResultApp(runs.result, runs)
    with_pilot(app, lambda pilot: use(Player(pilot, app, runs)), size)
    return runs


def test_a_y_after_one_quiet_second_is_the_only_yes() -> None:
    async def use(player: Player) -> None:
        since = await player.ask()
        for text in (*ASKED.facts, ASKED.title, "Press y to start.", "y start  esc cancel  q quit"):
            assert text in player.shown
        assert "3 wrong replies" not in player.shown
        await player.key_at("y", since + 0.9)
        assert player.run.did == ["start"]
        assert "Too early. Wait one second" in player.shown
        await player.key_at("y", since + 1.8)
        assert player.run.did == ["start"]
        await player.key_at("y", since + 2.8)
        assert player.run.did == ["start", "yes"]
        await player.key_at("y", since + 9)  # nobody needs a second one
        assert player.run.did == ["start", "yes"]

    play(use)


@pytest.mark.parametrize(
    ("key", "stops"),
    [("escape", True), ("s", True), ("enter", False), ("n", False), ("down", False), ("y", False)],
)
def test_a_key_directly_after_the_yes_does_not_hide_the_run(key: str, stops: bool) -> None:
    async def use(player: Player) -> None:
        since = await player.ask()
        player.send("y", since + 1.5)
        player.send(key, since + 1.6)
        await player.pilot.pause()  # the run sent no message yet
        assert player.run.did == ["start", "yes", *(["stop"] if stops else [])]
        assert "Recording." in player.shown
        assert ("Stops now. No new call starts." in player.shown) == stops
        assert ("s esc stop  q stop and quit" in player.shown) == (not stops)
        assert "3 wrong replies" not in player.shown

    play(use)


def test_after_the_yes_the_question_does_not_come_back() -> None:
    async def use(player: Player) -> None:
        since = await player.ask()
        await player.key_at("y", since + 1.5)
        await player.pilot.resize_terminal(90, 28)
        await player.pilot.pause()
        await player.pilot.pause(0.1)
        assert "Recording." in player.shown
        assert player.app.confirm is None
        await player.key_at("s", since + 9)
        assert player.run.did == ["start", "yes", "stop"]

    play(use)


def test_a_window_that_is_too_small_says_that_a_run_is_open() -> None:
    async def use(player: Player) -> None:
        since = await player.ask()
        await player.key_at("y", since + 1.5)
        await player.pilot.resize_terminal(50, 12)
        await player.until(lambda: "The window is too small" in player.shown)
        assert "A run is open. s: stop" in player.shown
        assert "0 of 3 recordings written, 0 calls, $0.00" in " ".join(player.shown.split())
        assert "s esc stop  q stop and quit" in player.shown
        await player.press("s")
        assert "The run stops." in player.shown
        assert player.run.did == ["start", "yes", "stop"]

    play(use)


def test_an_error_after_esc_in_the_plan_is_visible() -> None:
    async def use(player: Player) -> None:
        await player.press("r", "escape")
        assert "3 wrong replies" in player.shown
        error = UsageError("the key is missing", why="LLM_KEY is not set", fix="Set it.")
        await player.becomes(RunState.FAILED, error=error)
        assert "LLM_KEY is not set" in player.shown
        assert "The run changed no file." in player.shown

    play(use)


def test_late_news_of_an_old_run_does_not_block_the_new_one() -> None:
    async def use(player: Player) -> None:
        await player.press("r")
        old = player.run
        await player.becomes(RunState.STOPPED)
        await player.press("r")
        assert len(player.runs.made) == 2
        thread = threading.Thread(target=old.changed)
        thread.start()
        thread.join()
        player.run.becomes(RunState.ASKS, question=ASKED, progress=planned())
        await player.pilot.pause()
        await player.until(lambda: ASKED.title in player.shown)

    play(use)


@pytest.mark.parametrize(
    "key", ["n", "enter", "escape", "space", "Y", "r", "a", "slash", "down", "s", "ctrl+c", "tab"]
)
def test_each_other_key_closes_the_question(key: str) -> None:
    async def use(player: Player) -> None:
        since = await player.ask()
        await player.key_at(key, since + 5)
        assert player.run.did == ["start", "no"]
        assert "3 wrong replies" in player.shown
        await player.press("r")  # this run is not over, so there is no second one
        assert len(player.runs.made) == 1
        await player.becomes(RunState.DECLINED, question=None)
        await player.key_at("y", since + 9)
        assert player.run.did == ["start", "no"]
        assert player.runs.checks == 0
        await player.press("r")
        assert len(player.runs.made) == 2

    play(use)


def test_a_click_or_a_paste_is_no_answer() -> None:
    async def use(player: Player) -> None:
        await player.ask()
        for row in range(1, 28):
            await player.pilot.click(offset=(5, row))
        for text in ("y", "r\ry\r", "y\n"):
            player.app.post_message(Paste(text))
        await player.pilot.pause()
        assert player.run.did == ["start"]
        assert ASKED.title in player.shown

    play(use)


@pytest.mark.parametrize("keys", [("q",), ("ctrl+q",)])
def test_quit_in_the_question_and_in_a_run_permits_nothing(keys: tuple[str]) -> None:
    async def in_question(player: Player) -> None:
        await player.ask()
        await player.pilot.press(*keys)

    async def in_run(player: Player) -> None:
        await player.press("r")
        await player.becomes(RunState.RUNS, progress=planned())
        assert "s esc stop  q stop and quit" in player.shown
        await player.pilot.press(*keys)

    for use in (in_question, in_run):
        did = play(use).made[0].did
        assert did[:2] == ["start", "close"]
        assert "yes" not in did


def test_a_y_before_the_question_does_not_wait_for_it() -> None:
    async def use(player: Player) -> None:
        await player.press("r", "y", "y")
        assert "Making the plan." in player.shown
        await player.becomes(RunState.ASKS, question=ASKED, progress=planned())
        assert player.run.did == ["start"]
        assert ASKED.title in player.shown

    play(use)


def test_a_key_that_waits_for_the_app_has_the_time_when_somebody_pressed_it() -> None:
    async def use(player: Player) -> None:
        await player.ask()
        player.app.post_message(Key("y", "y"))
        time.sleep(1.3)  # the app does nothing for so long
        await player.pilot.pause()
        assert player.run.did == ["start"]
        assert "Too early. Wait one second" in player.shown

    play(use)


def test_the_quiet_second_starts_after_the_drawing(monkeypatch: pytest.MonkeyPatch) -> None:
    drawn: list[float] = []
    render = Details.render

    def slow(self: Details) -> Any:
        found = render(self)
        if ASKED.title in found.plain:
            time.sleep(0.4)
            drawn.append(ScreenMessage().time)
        return found

    monkeypatch.setattr(Details, "render", slow)

    async def use(player: Player) -> None:
        await player.press("r")
        player.run.becomes(RunState.ASKS, question=ASKED, progress=planned())
        early = Key("y", "y")
        assert await player.since() >= drawn[0]
        await player.key_at("y", early.time)  # from the time of the drawing
        await player.key_at("y", drawn[0] + 0.8)
        assert player.run.did == ["start"]

    play(use)


def test_a_question_that_does_not_fit_takes_no_yes() -> None:
    long = Question(
        "Record now? This makes 3 calls.",
        (*ASKED.facts, *(f"provider p{n}: host" for n in range(20))),
    )

    async def use(player: Player) -> None:
        await player.press("r")
        await player.becomes(RunState.ASKS, question=long, progress=planned())
        for size in ((60, 16), (30, 8), (100, 24)):
            await player.pilot.resize_terminal(*size)
            await player.until(lambda: "The window is too small" in player.shown)
            assert "y start" not in player.shown
            assert "$12" not in player.shown
            await player.key_at("y", ScreenMessage().time + 60)
            assert player.run.did == ["start"]
        await player.pilot.resize_terminal(100, 40)
        await player.until(lambda: "too small" not in player.shown)
        since = await player.since()  # the second starts again
        for fact in long.facts:
            assert fact in player.shown
        assert abs(ScreenMessage().time - since) < 1
        await player.key_at("y", since + 0.9)
        assert player.run.did == ["start"]
        await player.pilot.resize_terminal(100, 24)  # and now it is too small again
        await player.pilot.pause()
        await player.key_at("y", since + 60)
        assert player.run.did == ["start"]
        await player.key_at("n", since + 61)
        assert player.run.did == ["start", "no"]

    play(use, size=(60, 16))


def test_a_yes_needs_the_complete_question_also_at_the_time_of_the_key() -> None:
    """The size can change between the look at the question and the key."""

    async def use(player: Player) -> None:
        await player.press("r")
        long = Question(
            "Record now? This makes 3 calls.", tuple(f"provider p{n}: host" for n in range(40))
        )
        await player.becomes(RunState.ASKS, question=long, progress=planned())
        await player.until(lambda: "The window is too small" in player.shown)
        text = player.app.query_one(Details)
        text.show(40, lambda _number: Text("a row of the question"))
        player.app.confirm = Confirm(0.0)
        await player.key_at("y", ScreenMessage().time)
        assert player.run.did == ["start"]

    play(use)


@pytest.mark.parametrize("size", [(60, 16), (80, 24), (120, 30)])
def test_the_cost_is_complete_in_each_window(size: tuple[int, int]) -> None:
    facts = (*ASKED.facts, "provider judge: host judge.example.invalid, key from a.b")

    async def use(player: Player) -> None:
        await player.ask(Question(ASKED.title, facts))
        shown = " ".join(player.shown.split())
        for text in (ASKED.title, *facts, "y start"):
            assert text in shown
        assert "…" not in player.shown
        assert "more rows" not in player.shown

    play(use, size=size)


def test_a_run_shows_its_calls_and_stops_after_the_current_one() -> None:
    async def use(player: Player) -> None:
        await player.press("r")
        progress = planned()
        progress.add(CallDone("qa", "q-1", None, Decimal("0.50"), Decimal("0.50")))
        await player.becomes(RunState.RUNS, progress=progress, calling=True, current="qa/q-2")
        assert "1 of 3 recordings written, 1 call, $0.50" in player.shown
        assert "Waiting for the reply to qa/q-2." in player.shown
        await player.press("a", "slash", "n", "question_mark", "r", "y", "enter")
        assert player.run.did == ["start"]
        assert "Recording." in player.shown
        await player.press("s")
        assert player.run.did == ["start", "stop"]
        assert "Stops after this call." in player.shown  # the run sends no message for this
        assert "esc stop" not in player.shown
        await player.becomes(RunState.STOPPED, calling=False, current="")
        assert "You stopped the run." in player.shown
        assert "record: 1 of 3 recordings written, 1 call, $0.50" in player.shown
        assert player.runs.checks == 1
        await player.press("r")
        assert len(player.runs.made) == 2
        assert player.run.did == ["start"]

    play(use)


def test_after_a_run_the_app_has_the_new_result(project: Path) -> None:
    good = made_up(1)

    async def use(player: Player) -> None:
        player.runs.result = good
        await player.press("r")
        await player.becomes(RunState.DONE, progress=planned())
        assert "The run is complete." in player.shown
        await player.press("escape")
        assert "1 wrong reply" in player.shown
        assert "s1/c-1" in player.shown

    play(use, result=result_of(project))


def test_an_error_of_the_run_and_of_the_new_files_are_both_visible() -> None:
    async def use(player: Player) -> None:
        def broken() -> CheckResult:
            raise UsageError("the file is \x1b[31mbroken", why="reasons", fix="Correct it.")

        player.runs.check = broken  # type: ignore[method-assign]
        await player.press("r")
        error = UsageError("the key is missing", why="LLM_KEY is not set", fix="Set it.")
        await player.becomes(RunState.FAILED, error=error, warnings=("one [red]warning[/]",))
        for text in ("the key is missing", "LLM_KEY is not set", "Set it.", "Correct it."):
            assert text in player.shown
        assert "one [red]warning[/]" in player.shown
        assert "The result above is old" in player.shown
        assert "\x1b" not in player.shown
        assert "record again" not in player.shown
        await player.press("escape")
        assert "3 wrong replies" in player.shown

    play(use)


@pytest.mark.parametrize("bug", [ValueError("made up"), SystemExit(3)])
def test_a_bug_in_the_run_is_a_bug_of_the_app(bug: BaseException) -> None:
    runs = MadeUpRuns(made_up(3))
    app = ResultApp(runs.result, runs)

    async def use(pilot: Any) -> None:
        await Player(pilot, app, runs).press("r")
        runs.made[0].becomes(RunState.BUG, bug=bug)
        await pilot.pause()

    with pytest.raises((ValueError, RunError)):
        with_pilot(app, use)
    assert app.bug is bug or "SystemExit" in str(app.bug)


def test_a_bug_in_the_screen_permits_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    runs = MadeUpRuns(made_up(3))
    app = ResultApp(runs.result, runs)

    def broken(*_args: object, **_more: object) -> list[Any]:
        raise ValueError("made up")

    async def use(pilot: Any) -> None:
        player = Player(pilot, app, runs)
        await player.press("r")
        monkeypatch.setattr("evalpin.ui.screen.rows_of_run", broken)
        player.run.becomes(RunState.RUNS, progress=planned())
        await pilot.pause()

    with pytest.raises(ValueError, match="made up"):
        with_pilot(app, use)
    assert runs.made[0].did[:2] == ["start", "close"]


def test_a_signal_permits_nothing_also_if_the_app_hangs(monkeypatch: pytest.MonkeyPatch) -> None:
    run = MadeUpRun(lambda: None, None)
    before: list[str] = []

    def hangs(app: ResultApp) -> None:
        app.live = run
        signal.raise_signal(signal.SIGINT)
        before.extend(run.did)

    monkeypatch.setattr(ResultApp, "run", hangs)
    with pytest.raises(KeyboardInterrupt):
        screen.show(made_up(1))
    assert before == ["close"]


def test_news_after_the_end_of_the_app_is_an_error_for_the_run() -> None:
    kept: list[MadeUpRun] = []

    async def use(player: Player) -> None:
        await player.press("r")
        kept.append(player.run)

    play(use)
    with pytest.raises(RuntimeError):
        kept[0].changed()


MADE_UP: Final = """
import test_ui_screen as t
runs = t.MadeUpRuns(t.made_up(3), t.ASKED)
t.screen.show(runs.result, runs)
print("did", [" ".join(run.did) for run in runs.made])
"""


@posix
@pytest.mark.parametrize(
    ("first", "then", "did"),
    [
        ("r", "y", "['start yes close']"),  # the control: a real yes
        ("ry", "", "['start close']"),
        ("ryyyyyyyyyyyyyyyyyyyyyyyyyyy", "", "['start close']"),
        ("r\ry", "", None),  # `enter` can come before the question or after it
        ("/ry", "", "[]"),
        ("/try\ry", "", "[]"),
        ("\x1b[200~r\ry\r\x1b[201~", "", "[]"),
        ("/\x1b[200~r\ry\r\x1b[201~", "", "[]"),
        ("r", "\x1b[200~y\ry\x1b[201~", "['start close']"),
        ("r", "library", "['start no close']"),
    ],
)
def test_only_a_real_yes_in_a_terminal_answers(
    terminal: Callable[..., Terminal], first: str, then: str, did: str | None
) -> None:
    """The run is made up. The test proves the answer, and not that no call goes out."""
    here = str(Path(__file__).parent)
    app = terminal("-c", MADE_UP, PYTHONPATH=here)
    app.shows("3 wrong replies")
    time.sleep(0.3)
    app.press(first)
    if then:
        app.shows(ASKED.title)
        time.sleep(1.3)
        app.press(then)
    time.sleep(1.6)  # longer than the quiet second
    app.press("\x11")
    assert app.end() == 0
    found = app.text.split("did ")[-1].strip()
    if did is None:
        assert "yes" not in found
    else:
        assert found == did


def test_the_key_r_is_in_the_last_row_only_if_it_has_work(project: Path) -> None:
    async def use(player: Player) -> None:
        shown.append(player.shown.split("\n")[-1])

    shown: list[str] = []
    play(use, result=result_of(project))
    prompt = project / "prompts" / "qa.yaml"
    prompt.write_text(prompt.read_text("utf-8").replace("briefly", "in one word"), "utf-8")
    for size in ((60, 20), (80, 24), (100, 30)):
        play(use, result=result_of(project), size=size)
    assert ["r record" in row for row in shown] == [False, True, True, True]
    assert all("? help  q quit" in row for row in shown)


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
