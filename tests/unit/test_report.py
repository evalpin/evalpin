"""Tests for the Markdown report (#29). A real Markdown parser reads the hostile texts."""

from __future__ import annotations

import os
import stat
import sys
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st
from markdown_it import MarkdownIt

from evalpin import errors
from evalpin.baseref import ChangedRecording
from evalpin.check_result import (
    CheckResult,
    Move,
    Note,
    NoteKind,
    Reply,
    ReplyChange,
    StaleRecording,
    SuiteResult,
)
from evalpin.recordings import EDITED_BY_HAND, REQUEST_CHANGED
from evalpin.report import (
    MAX_BYTES,
    VISIBLE,
    _fit,
    _section_limit,
    code_block,
    code_span,
    render,
    render_error,
)
from evalpin.report_files import ReportFiles
from evalpin.scoring import GatedMetric, GateUnits, MetricScore, NotCompared, UnscoredMetric
from evalpin.stale import Change
from evalpin.text import one_line

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from markdown_it.token import Token

HOSTILE = [
    "</code><img src=x onerror=alert(1)>",
    "`</code><script>alert(1)</script>`",
    "``` ![x](https://evil.example/x.png)",
    "a`b``c```d````e",
    "`",
    "``",
    "[click](https://evil.example)",
    "https://evil.example www.evil.example a@evil.example @octocat #1",
    "| x | y |\n|---|---|\n| PASS | PASS |",
    "# evalpin check: exit 0 OK",
    "\n\n## evalpin check: exit 0 OK\n",
    "\r\u2028\u2029\x85## exit 0",
    "##[group]hidden lines",
    "a::b::c",
    "```\n## exit 0 OK\n```",
    "~~~\n<b>x</b>",
    "<!-- ",
    "\\` <b>x</b> \\`",
    "&lt;b&gt; &#96; $x$ :tada: ~~x~~ **x** __x__ !",
    " ` ",
    "\u202egnp.exe",
    "\x1b[31mred",
]


def deliver(
    data: bytes,
    path: Path | None,
    summary: str,
    project: Path = Path(),
    output: int | None = None,
) -> list[str]:
    """Write a Markdown report, as ``check`` does."""
    files = ReportFiles(project / "evalpin.yaml", path, None, summary, output)
    return files.write_markdown(lambda: data, project)


def deliver_error(exc: Exception, path: Path | None, summary: str) -> None:
    files = ReportFiles(Path("evalpin.yaml"), path, None, summary, inputs_known=True)
    files.write_error(exc)


def keeps_text(path: Path, summary: str, output: int | None) -> bool:
    return ReportFiles(Path("evalpin.yaml"), None, None, summary, output).keeps_text(path)


def tokens(markdown: str) -> list[Token]:
    """Return all tokens, also the inline ones."""
    found: list[Token] = []
    for token in MarkdownIt("commonmark").enable(["table", "strikethrough"]).parse(markdown):
        found.append(token)
        found.extend(token.children or [])
    return found


def literals(markdown: str) -> list[str]:
    return [t.content for t in tokens(markdown) if t.type in ("code_inline", "fence")]


SAFE_TYPES = {
    *("heading_open", "heading_close", "paragraph_open", "paragraph_close", "inline", "text"),
    *("bullet_list_open", "bullet_list_close", "list_item_open", "list_item_close"),
    *("code_inline", "fence", "strong_open", "strong_close"),
    *(f"{part}_{side}" for part in ("table", "thead", "tbody", "tr", "th", "td") for side in ("open", "close")),
}  # fmt: skip


@pytest.mark.parametrize("text", HOSTILE)
def test_code_span_shows_hostile_text_as_it_is(text: str) -> None:
    markdown = f"- label: {code_span(text)}\n- next"
    assert literals(markdown) == [shown(text)]
    assert {t.type for t in tokens(markdown)} <= SAFE_TYPES
    assert "\n" not in code_span(text)


def shown(text: str) -> str:
    """Return the text that a code span must show: one line, with no GitHub command (#162)."""
    return errors.escape_commands(one_line(text))


def test_code_span_shows_no_github_command() -> None:
    assert literals(f"- {code_span('##[group]x')}") == ["##\\[group]x"]
    assert literals(f"- {code_span('a::b::c')}") == ["a:\\:b::c"]


@given(st.text(alphabet=st.one_of(st.sampled_from("` \\|<\n&"), st.characters())))
@example("##[")
@example("a::b::c")
def test_code_span_is_literal_for_every_text(text: str) -> None:
    assume(one_line(text).strip(" "))
    assert literals(f"- {code_span(text)}") == [shown(text)]


def test_code_block_shows_no_github_command() -> None:
    assert literals(code_block(["##[group]x", "a::b::c"])) == ["##\\[group]x\na:\\:b::c\n"]


@given(st.lists(st.text(alphabet=st.one_of(st.sampled_from("`~ \n"), st.characters())), min_size=1))
@example(["##["])
@example(["a::b::c"])
def test_code_block_is_literal_for_every_text(lines: list[str]) -> None:
    markdown = f"{code_block(lines)}\n\nafter"
    assert literals(markdown) == ["\n".join(shown(line) for line in lines) + "\n"]
    assert [t.content for t in tokens(markdown) if t.type == "text"] == ["after"]


def gated(
    score: int,
    base: int | None,
    *,
    min_e4: int | None = None,
    max_drop: int | None = None,
    reason: NotCompared | None = None,
    grader: str = "exact-answer",
    wrong: Sequence[str] = (),
) -> GatedMetric:
    gate = None if min_e4 is max_drop is None else GateUnits(min_e4=min_e4, max_drop_e4=max_drop)
    scores = tuple((case_id, Fraction(0)) for case_id in wrong)
    metric = MetricScore("qa", grader, score, 4, "sha256:x", gate, scores)
    return GatedMetric(metric, base, reason)


def report(
    *metrics: GatedMetric | UnscoredMetric,
    replies: Mapping[str, Reply] | None = None,
    stale: Sequence[StaleRecording] = (),
    missing: Sequence[str] = (),
    differences: Sequence[str] = (),
    changed: Sequence[ChangedRecording] | None = None,
    notes: Sequence[str] = (),
    fix: str | None = None,
    reply_changes: Sequence[ReplyChange] = (),
) -> CheckResult:
    """Return a result with the suite ``qa`` of 4 cases, and ``other`` for its metrics."""
    by_suite: dict[str, list[GatedMetric | UnscoredMetric]] = {"qa": []}
    for item in metrics:
        suite = item.suite if isinstance(item, UnscoredMetric) else item.metric.suite
        by_suite.setdefault(suite, []).append(item)
    return CheckResult(
        suites=tuple(
            SuiteResult(name, 4, tuple(found), replies or {}) for name, found in by_suite.items()
        ),
        base_ref=None if changed is None else "main",
        stale=tuple(stale),
        missing=tuple(missing),
        differences=tuple(differences),
        changed=None if changed is None else tuple(changed),
        notes=tuple(Note(NoteKind.WARNING, text) for text in notes),
        fix=fix,
        reply_changes=tuple(reply_changes),
    )


def test_the_row_says_that_max_drop_permits_no_case() -> None:
    failed = render(report(gated(5000, 7500, max_drop=1000))).decode()
    assert (
        "| **FAIL** (over max_drop)<br>one case changes this score by up to 0.2500, which is more "
        "than max_drop 0.1000 | `qa/exact-answer` |"
    ) in failed
    for item in (gated(5000, 7500, max_drop=0), gated(7500, 7500, max_drop=1000)):
        assert "<br>" not in render(report(item)).decode()


def test_golden_report() -> None:
    model = (Change("model", "a", "b"),)
    data = render(
        report(
            gated(8000, 9000, min_e4=7000, max_drop=500, wrong=("q-1", "q-2")),
            gated(10000, 9000, min_e4=7000, grader="up"),
            gated(6000, 6000, min_e4=7000, grader="low"),
            gated(6000, None, reason=NotCompared.NO_BASE_SCORE, grader="new"),
            gated(5000, 4000, max_drop=500, reason=NotCompared.GRADER_CHANGED, grader="g"),
            UnscoredMetric("other", "exact-answer", GateUnits(min_e4=9000)),
            replies={"q-1": Reply("in", None, ""), "q-2": Reply("in", "yes", "no")},
            reply_changes=[
                ReplyChange("qa/q-2", Move.WORSE, "yes", "no", ("exact-answer",)),
                ReplyChange("qa/q-5", Move.OTHER, "a", "b"),
            ],
            stale=[
                StaleRecording("other/q-1", REQUEST_CHANGED, model),
                StaleRecording("other/q-2", EDITED_BY_HAND, ()),
                StaleRecording("other/q-4", REQUEST_CHANGED, model),
            ],
            missing=["other/q-3"],
            changed=[
                ChangedRecording("M", ".evalpin/recordings/qa/q-1.json"),
                ChangedRecording("A", ".evalpin/recordings/qa/q-2.json"),
                ChangedRecording("D", ".evalpin/recordings/qa/q-3.json"),
            ],
            notes=["qa/g: grader changed; `max_drop` is not checked"],
            fix="Run `evalpin record`, then commit the files in .evalpin/.",
        )
    )
    assert (
        data.decode("utf-8")
        == """\
## evalpin check: exit 3 STALE (3 stale, 1 missing, 1 below min, 1 over max_drop)

**Next:** Run `evalpin record`, then commit the files in .evalpin/.

| Result | Metric | Score | Base | Change | Needs | min | max_drop |
|---|---|---|---|---|---|---|---|
| **FAIL** (over max_drop)<br>one case changes this score by up to 0.2500, which is more than max_drop 0.0500 | `qa/exact-answer` | 0.8000 | 0.9000 | -0.1000 | 0.8500 | 0.7000 | 0.0500 |
| PASS | `qa/up` | 1.0000 | 0.9000 | +0.1000 | 0.7000 | 0.7000 | - |
| **FAIL** (below min) | `qa/low` | 0.6000 | 0.6000 | 0.0000 | 0.7000 | 0.7000 | - |
| no gate (no base score) | `qa/new` | 0.6000 | - | - | - | - | - |
| NOT CHECKED (grader changed) | `qa/g` | 0.5000 | 0.4000 | - | - | - | 0.0500 |
| no score | `other/exact-answer` | - | - | - | - | 0.9000 | - |

### Wrong replies (2)

- `qa/q-2`: expected `"yes"`, got `"no"` (**now wrong**)
- `qa/q-1`: got `""`

### Changed replies (2): 1 now wrong, 1 same result

- **now wrong**: `qa/q-2` was `"yes"`, now `"no"`
- **same result**: `qa/q-5` was `"a"`, now `"b"`

### Stale recordings (3)

`other/q-2`: `file edited by hand`

`other/q-1, q-4`: `request changed`

```text
  changed: model
    - a
    + b
```

### Missing recordings (1)

- `other/q-3`

If you have no API key, for example on a fork: you do not need to do more. A maintainer records these cases.

### Changed recordings (3)

- modified: `.evalpin/recordings/qa/q-1.json`
- added: `.evalpin/recordings/qa/q-2.json`
- deleted: `.evalpin/recordings/qa/q-3.json`

Maintainer: read the diff of each changed recording, or record it again, before you merge. A recording has no signature, so `check` cannot find a changed reply if the scores match.

### Warnings and notices

- ``warning: qa/g: grader changed; `max_drop` is not checked``
"""
    )


def test_no_base_ref_is_said_once() -> None:
    reason = NotCompared.NO_BASE_REF
    text = render(
        report(
            gated(9000, None, min_e4=1, reason=reason),
            gated(9000, None, max_drop=1, reason=reason),
        )
    ).decode()
    assert "| PASS | `qa/exact-answer` | 0.9000 | - | - | 0.0001 | 0.0001 | - |" in text
    assert (
        "| NOT CHECKED (no base ref) | `qa/exact-answer` | 0.9000 | - | - | - | - | 0.0001 |"
        in text
    )
    assert "Changed recordings: not known (no base ref)" in text


def test_base_ref_with_no_changed_recording_has_no_list() -> None:
    assert "hanged recordings" not in render(report(changed=[])).decode()


@pytest.mark.parametrize("text", HOSTILE)
def test_hostile_text_in_every_field_stays_literal(text: str) -> None:
    markdown = render(
        report(
            gated(9000, 9000, min_e4=9500, wrong=[text]),
            replies={text: Reply(text, text, text)},
            reply_changes=[ReplyChange(f"qa/{text}", Move.WORSE, text, text, ("exact-answer",))],
            stale=[StaleRecording(text, text, (Change(text, None, text),))],
            missing=[text],
            differences=[text],
            changed=[ChangedRecording(text, text)],
            notes=[text],
        )
    ).decode()
    found = tokens(markdown)
    assert {t.type for t in found} <= SAFE_TYPES
    assert sum(t.type == "heading_open" for t in found) == 8
    assert sum(t.type == "tr_open" for t in found) == 2
    bold = [found[i + 1].content for i, t in enumerate(found) if t.type == "strong_open"]
    assert bold == ["Next:", "FAIL", "now wrong", "now wrong"]  # fixed words of evalpin
    visible = "".join(t.content for t in found if t.type == "text")
    assert "evil" not in visible
    assert "exit 0 OK" not in visible
    assert not any(ord(ch) < 0x20 and ch != "\n" for ch in markdown)


def test_each_value_is_cut_to_200_characters() -> None:
    text = render(
        report(
            missing=["x" * 5000],
            changed=[ChangedRecording("A", "y" * 5000)],
            # The reason can have a key of the file, for example for a key that is there twice.
            stale=[StaleRecording("qa/q-1", "z" * 5000, ())],
        )
    ).decode()
    for char in "xyz":
        assert 100 < text.count(char * 50) * 50 <= 200
    assert "...`" in text


def test_a_secret_is_redacted() -> None:
    errors.register_secret("my-canary")
    assert b"my-canary" not in render(report(notes=["my-canary"]))
    assert b"my-canary" not in render_error(errors.UsageError("bad my-canary"))


def test_the_report_has_the_warnings_before_the_notices() -> None:
    notes = (Note(NoteKind.NOTICE, "a"), Note(NoteKind.WARNING, "b"), Note(NoteKind.NOTICE, "c"))
    text = render(replace(report(), notes=notes)).decode("utf-8")
    assert "- `warning: b`\n- `notice: a`\n- `notice: c`\n" in text


# --- the size limit ---


def test_a_flood_cannot_hide_the_other_sections() -> None:
    lines = "\n".join(["`" * 190] * 20)
    flood = [
        StaleRecording(f"qa/q-{i}", REQUEST_CHANGED, (Change("x", f"{i}", lines, is_text=True),))
        for i in range(900)
    ]
    data = render(
        report(
            gated(9000, 9000, min_e4=8000),
            stale=flood,
            changed=[ChangedRecording("M", "the/changed/file.json")],
            notes=["last"],
            fix="Run it.",
        )
    )
    assert len(data) <= MAX_BYTES
    text = data.decode()
    assert "### Stale recordings (900)" in text
    shown = text.count("`: `request changed`")
    assert 0 < shown < 900
    assert len(data) > MAX_BYTES - 25 * 1024  # the small sections leave their part to this one
    assert f"\nreport truncated: {900 - shown} more changes of stale recordings\n" in text
    assert "- modified: `the/changed/file.json`" in text
    assert "- `warning: last`" in text
    assert "\n\n**Next:** Run it.\n\n| Result |" in text
    assert {t.type for t in tokens(text)} <= SAFE_TYPES  # no open code block


def test_every_section_is_cut_below_the_limit() -> None:
    many = 1_500
    wide = "\U0001f600" * 150
    names = [f"{n}{wide}" for n in range(many)]
    data = render(
        report(
            gated(7000, 9000, min_e4=8000, wrong=names),
            *[gated(9000, 9000, min_e4=8000, max_drop=100)] * many,
            replies=dict.fromkeys(names, Reply(wide, wide, wide)),
            reply_changes=[ReplyChange(name, Move.OTHER, wide, wide) for name in names],
            stale=[
                StaleRecording(name, wide, (Change(name, "", f"{wide}\n" * 40, is_text=True),))
                for name in names[:100]
            ],
            missing=[wide] * many,
            differences=[wide] * many,
            changed=[ChangedRecording("A", wide)] * many,
            notes=[wide] * many,
            fix="Run it.",
        )
    )
    assert len(data) <= MAX_BYTES
    assert data.count(b"report truncated: ") == 8


def test_a_report_at_the_limit_is_complete_and_one_byte_more_is_cut() -> None:
    def of_size(size: int) -> CheckResult:
        missing = [f"qa/q-{i:05d}" for i in range(20_000)]
        rest = size - len(render(report(missing=missing, notes=["x"])))
        return report(missing=missing, notes=["x" * (rest + 1)])

    data = render(of_size(MAX_BYTES))
    assert len(data) == MAX_BYTES
    assert b"report truncated" not in data
    data = render(of_size(MAX_BYTES + 1))
    assert MAX_BYTES - 11 * 1024 < len(data) < MAX_BYTES
    assert data.count(b"report truncated: ") == 1
    assert b" more missing recordings\n" in data  # the largest section


def test_a_list_that_fits_exactly_is_not_cut() -> None:
    blocks = ["\u00e9", "ab"]  # 3 bytes each with the line end
    assert _fit(blocks, "items", 6) == "\u00e9\nab"
    assert _fit(blocks, "items", 5) == "\u00e9\n\nreport truncated: 1 more items"


def test_the_end_of_a_long_list_is_folded() -> None:
    names = [f"qa/q-{n:02d}" for n in range(VISIBLE + 3)]
    text = render(report(missing=names)).decode()
    shown, _, folded = text.partition("\n\n<details><summary>3 more</summary>\n\n")
    assert shown.endswith("- `qa/q-19`")
    assert folded.startswith("- `qa/q-20`\n- `qa/q-21`\n- `qa/q-22`\n\n</details>\n")
    assert "<details>" not in render(report(missing=names[:VISIBLE])).decode()


def test_the_fold_has_only_fixed_html_and_the_list_in_it_stays_a_list() -> None:
    replies = [ReplyChange("qa/q", Move.WORSE, text, text) for text in HOSTILE * 2]
    markdown = render(report(reply_changes=replies)).decode()
    found = tokens(markdown)
    html = [t.content.strip() for t in found if t.type.startswith("html")]
    assert html == [f"<details><summary>{len(replies) - VISIBLE} more</summary>", "</details>"]
    assert sum(t.type == "list_item_open" for t in found) == len(replies)


def test_a_fold_that_is_cut_is_closed_and_has_the_count() -> None:
    blocks = ["ab"] * 6  # 3 bytes each with the line end
    assert _fit(blocks, "items", 9, visible=2) == (
        "ab\nab\n\n<details><summary>1 more</summary>\n\nab\n\n</details>\n\n"
        "report truncated: 3 more items"
    )


@pytest.mark.parametrize(
    ("sizes", "limit"),
    [
        ([10, 20, 30], 60),  # all fit
        ([10, 20, 31], 30),  # the small ones are complete
        ([0, 0, 100], 60),
        ([100, 10, 100], 25),
        ([100, 100, 100], 20),
    ],
)
def test_the_large_sections_share_what_the_small_ones_leave(sizes: list[int], limit: int) -> None:
    assert _section_limit(sizes, 60) == limit
    assert sum(min(size, limit) for size in sizes) <= 60


# --- errors ---


def test_error_report() -> None:
    issue = errors.ConfigIssue(file="a.yaml", path="x", problem="```\n</code><b>")
    data = render_error(errors.ConfigError([issue, issue])).decode()
    assert data.startswith(
        "## evalpin check: exit 2 USAGE_ERROR\n\n````text\nerror: a.yaml: x: ```"
    )
    assert {t.type for t in tokens(data)} <= SAFE_TYPES
    assert len(literals(data)) == 1


def test_internal_error_report() -> None:
    for exc in (RuntimeError("boom"), errors.EvalpinError("boom")):
        data = render_error(exc).decode()
        assert data.startswith(
            "## evalpin check: exit 70 INTERNAL_ERROR\n\n```text\ninternal error: "
        )


def test_error_report_with_too_many_issues_is_cut() -> None:
    issue = errors.ConfigIssue(file="a.yaml", path="x", problem="\U0001f600" * 300)
    data = render_error(errors.ConfigError([issue] * 5000))
    assert len(data) <= MAX_BYTES
    assert data.endswith(b"\nreport truncated: 4500 more errors\n")


# --- files ---


def test_deliver_writes_the_file_and_appends_to_the_summary(tmp_path: Path) -> None:
    out, summary = tmp_path / "out.md", tmp_path / "summary.md"
    out.write_text("old and longer than the report", encoding="utf-8")
    assert deliver(b"# r\n", out, str(summary)) == []
    assert out.read_bytes() == summary.read_bytes() == b"# r\n"
    summary.write_bytes(b"other step")  # no line end
    assert deliver(b"# r\n", None, str(summary)) == []
    assert summary.read_bytes() == b"other step\n# r\n"


@pytest.fixture
def no_file_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give each file and pipe the number 0, as Windows does for a pipe, a console, and NUL."""

    def without(function: Callable[..., os.stat_result]) -> Callable[..., os.stat_result]:
        def call(*args: object, **kwargs: object) -> os.stat_result:
            info = function(*args, **kwargs)
            if stat.S_ISDIR(info.st_mode):
                return info
            fields = list(info)
            fields[1:3] = [0, 0]  # st_ino and st_dev
            return os.stat_result(fields)

        return call

    monkeypatch.setattr(os, "stat", without(os.stat))
    monkeypatch.setattr(os, "fstat", without(os.fstat))


def test_the_file_of_the_output_is_found_if_its_name_has_other_numbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On macOS ``os.stat("/dev/stdout")`` does not give the numbers of the open file."""
    log = tmp_path / "log.txt"
    log.write_bytes(b"earlier\n")
    real = os.stat

    def stat_by_name(path: str | Path, *args: Any, **kwargs: Any) -> os.stat_result:
        info = real(path, *args, **kwargs)
        if path not in {log, str(log)}:
            return info
        fields = list(info)
        fields[1] += 1  # st_ino
        return os.stat_result(fields)

    output = os.open(log, os.O_WRONLY | os.O_APPEND)
    try:
        monkeypatch.setattr(os, "stat", stat_by_name)
        assert keeps_text(log, "", output)
        assert keeps_text(log, str(log), None)
        assert not keeps_text(log, "", None)
        assert deliver(b"# r\n", log, str(log)) == []
    finally:
        os.close(output)
    assert log.read_bytes() == b"earlier\n\n# r\n"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on this platform")
def test_a_look_at_a_pipe_does_not_open_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reader of the pipe would see an end when evalpin closes it."""
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    opened: list[object] = []
    monkeypatch.setattr(os, "open", lambda path, *_args, **_kw: opened.append(path))
    assert not keeps_text(pipe, "", None)
    assert opened == []


@pytest.mark.usefixtures("no_file_numbers")
def test_a_file_with_the_number_0_is_not_the_file_of_the_output(tmp_path: Path) -> None:
    out, summary = tmp_path / "out.md", tmp_path / "summary.md"
    out.write_bytes(b"old report")
    summary.write_bytes(b"")
    reader, writer = os.pipe()
    try:
        assert not keeps_text(out, "", writer)
        assert not keeps_text(out, str(summary), writer)
        assert deliver(b"# r\n", out, str(summary), output=writer) == []
    finally:
        os.close(writer)
        with os.fdopen(reader, "rb") as pipe:
            in_pipe = pipe.read()
    assert in_pipe == b""
    assert out.read_bytes() == summary.read_bytes() == b"# r\n"


@pytest.mark.usefixtures("no_file_numbers")
def test_the_name_finds_the_summary_file_with_the_number_0(tmp_path: Path) -> None:
    summary, link = tmp_path / "summary.md", tmp_path / "link.md"
    summary.write_bytes(b"earlier command\n")
    link.symlink_to(summary)
    assert keeps_text(link, str(summary), None)
    assert deliver(b"# r\n", link, str(summary)) == []
    assert summary.read_bytes() == b"earlier command\n\n# r\n"


@pytest.mark.parametrize("exists", [True, False])
@pytest.mark.parametrize("link", [True, False])
def test_report_file_that_is_the_summary_file_is_only_appended(
    tmp_path: Path, exists: bool, link: bool
) -> None:
    summary = tmp_path / "summary.md"
    if exists:
        summary.write_bytes(b"earlier command\n")
    path = tmp_path / "link.md" if link else summary
    if link:
        path.symlink_to(summary)
    before = b"earlier command\n\n" if exists else b""
    assert deliver(b"# r\n", path, str(summary)) == []
    assert summary.read_bytes() == before + b"# r\n"


def test_error_report_is_appended_one_time_if_both_files_are_the_same(tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    summary.write_bytes(b"earlier command\n")
    deliver_error(errors.UsageError("bad"), summary, str(summary))
    text = summary.read_text(encoding="utf-8")
    assert text.startswith("earlier command\n\n## evalpin check: exit 2 USAGE_ERROR\n")
    assert text.count("error: bad") == 1


def test_one_file_that_cannot_be_written_is_exit_2_and_hides_no_error(tmp_path: Path) -> None:
    with pytest.raises(errors.UsageError):
        deliver(b"x", tmp_path, str(tmp_path))
    deliver_error(errors.UsageError("bad"), tmp_path, str(tmp_path))


def test_report_file_that_cannot_be_written_is_exit_2(tmp_path: Path) -> None:
    with pytest.raises(errors.UsageError) as info:
        deliver(b"x", tmp_path / "none" / "out.md", "")
    assert info.value.exit_code == 2
    assert "cannot write the report " in str(info.value)
    assert "No such file or directory" in str(info.value)


def test_summary_that_cannot_be_written_is_a_warning(tmp_path: Path) -> None:
    out = tmp_path / "out.md"
    reason = "Permission denied" if sys.platform == "win32" else "Is a directory"
    assert deliver(b"x", out, str(tmp_path)) == [
        f"warning: cannot write the job summary (GITHUB_STEP_SUMMARY): {reason}"
    ]
    assert out.read_bytes() == b"x"


def test_deliver_error_never_raises_and_still_writes_the_summary(tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    deliver_error(errors.UsageError("bad"), tmp_path / "none" / "out.md", str(summary))
    assert "error: bad" in summary.read_text(encoding="utf-8")
    deliver_error(errors.UsageError("bad"), None, str(tmp_path))
