"""Tests for the Markdown report (#29). A real Markdown parser reads the hostile texts."""

from __future__ import annotations

from fractions import Fraction
from typing import TYPE_CHECKING

import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st
from markdown_it import MarkdownIt

from evalpin import errors
from evalpin.baseref import ChangedRecording
from evalpin.config import one_line
from evalpin.report import (
    MAX_BYTES,
    Report,
    StaleItem,
    UnscoredMetric,
    _fit,
    _section_limit,
    code_block,
    code_span,
    deliver,
    deliver_error,
    render,
    render_error,
)
from evalpin.scoring import GatedMetric, GateUnits, MetricScore, NotCompared

if TYPE_CHECKING:
    from pathlib import Path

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
    *("code_inline", "fence"),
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
) -> GatedMetric:
    gate = None if min_e4 is max_drop is None else GateUnits(min_e4=min_e4, max_drop_e4=max_drop)
    metric = MetricScore("qa", grader, score, 4, "sha256:x", gate, (("q-1", Fraction(1)),))
    return GatedMetric(metric, base, reason)


def report(
    *,
    result: str = "exit 0 OK",
    metrics: list[GatedMetric | UnscoredMetric] | None = None,
    stale: list[StaleItem] | None = None,
    missing: list[str] | None = None,
    differences: list[str] | None = None,
    changed: list[ChangedRecording] | None = None,
    notes: list[str] | None = None,
    fix: str | None = None,
) -> Report:
    return Report(
        result=result,
        metrics=metrics or [],
        stale=stale or [],
        missing=missing or [],
        differences=differences or [],
        changed=changed,
        notes=notes or [],
        fix=fix,
    )


def test_golden_report() -> None:
    data = render(
        report(
            result="exit 3 STALE (1 stale, 1 missing, 1 over max_drop)",
            metrics=[
                gated(8000, 9000, min_e4=7000, max_drop=500),
                gated(10000, 9000, min_e4=7000, grader="up"),
                gated(6000, 6000, min_e4=7000, grader="low"),
                gated(6000, None, reason=NotCompared.NO_BASE_SCORE, grader="new"),
                gated(5000, 4000, max_drop=500, reason=NotCompared.GRADER_CHANGED, grader="g"),
                UnscoredMetric("other", "exact-answer", GateUnits(min_e4=9000)),
            ],
            stale=[
                StaleItem(
                    "other/q-1", "request changed", ["  changed: model", "    - a", "    + b"]
                ),
                StaleItem("other/q-2", "file edited by hand", []),
            ],
            missing=["other/q-3"],
            changed=[
                ChangedRecording("M", ".evalpin/recordings/qa/q-1.json"),
                ChangedRecording("A", ".evalpin/recordings/qa/q-2.json"),
                ChangedRecording("D", ".evalpin/recordings/qa/q-3.json"),
            ],
            notes=["warning: qa/g: grader changed; `max_drop` is not checked"],
            fix="Run `evalpin record`, then commit the files in .evalpin/.",
        )
    )
    assert (
        data.decode("utf-8")
        == """\
## evalpin check: exit 3 STALE (1 stale, 1 missing, 1 over max_drop)

| Metric | Score | Base | Delta | Gate | Result |
|---|---|---|---|---|---|
| `qa/exact-answer` | 0.8000 | 0.9000 | -0.1000 | min 0.7000, max_drop 0.0500 | FAIL (over max_drop) |
| `qa/up` | 1.0000 | 0.9000 | +0.1000 | min 0.7000 | PASS |
| `qa/low` | 0.6000 | 0.6000 | 0.0000 | min 0.7000 | FAIL (below min) |
| `qa/new` | 0.6000 | - | - | none | no gate (no base score) |
| `qa/g` | 0.5000 | 0.4000 | - | max_drop 0.0500 | NOT CHECKED (grader changed) |
| `other/exact-answer` | - | - | - | min 0.9000 | no score |

### Stale recordings (2)

`other/q-1`: `request changed`

```text
  changed: model
    - a
    + b
```

`other/q-2`: `file edited by hand`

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

Run `evalpin record`, then commit the files in .evalpin/.
"""
    )


def test_no_base_ref_is_said_once() -> None:
    reason = NotCompared.NO_BASE_REF
    text = render(
        report(
            metrics=[
                gated(9000, None, min_e4=1, reason=reason),
                gated(9000, None, max_drop=1, reason=reason),
            ]
        )
    ).decode()
    assert "| min 0.0001 | PASS |" in text
    assert "| max_drop 0.0001 | NOT CHECKED (no base ref) |" in text
    assert "Changed recordings: not known (no base ref)" in text


def test_base_ref_with_no_changed_recording_has_no_list() -> None:
    assert "hanged recordings" not in render(report(changed=[])).decode()


@pytest.mark.parametrize("text", HOSTILE)
def test_hostile_text_in_every_field_stays_literal(text: str) -> None:
    markdown = render(
        report(
            metrics=[gated(9000, 9000)],
            stale=[StaleItem(text, text, [f"    + {text}"])],
            missing=[text],
            differences=[text],
            changed=[ChangedRecording(text, text)],
            notes=[text],
        )
    ).decode()
    found = tokens(markdown)
    assert {t.type for t in found} <= SAFE_TYPES
    assert sum(t.type == "heading_open" for t in found) == 6
    assert sum(t.type == "tr_open" for t in found) == 2
    visible = "".join(t.content for t in found if t.type == "text")
    assert "evil" not in visible
    assert "exit 0 OK" not in visible.replace("evalpin check: exit 0 OK", "", 1)
    assert not any(ord(ch) < 0x20 and ch != "\n" for ch in markdown)


def test_each_value_is_cut_to_200_characters() -> None:
    text = render(
        report(missing=["x" * 5000], changed=[ChangedRecording("A", "y" * 5000)])
    ).decode()
    for char in "xy":
        assert 100 < text.count(char * 50) * 50 <= 200
    assert "...`" in text


def test_a_secret_is_redacted() -> None:
    errors.register_secret("my-canary")
    assert b"my-canary" not in render(report(notes=["warning: my-canary"]))
    assert b"my-canary" not in render_error(errors.UsageError("bad my-canary"))


# --- the size limit ---


def test_a_flood_cannot_hide_the_other_sections() -> None:
    flood = [
        StaleItem(f"qa/q-{i}", "request changed", ["    + " + "`" * 190] * 20) for i in range(900)
    ]
    data = render(
        report(
            metrics=[gated(9000, 9000, min_e4=8000)],
            stale=flood,
            changed=[ChangedRecording("M", "the/changed/file.json")],
            notes=["warning: last"],
            fix="Run it.",
        )
    )
    assert len(data) <= MAX_BYTES
    text = data.decode()
    assert "### Stale recordings (900)" in text
    shown = text.count("`: `request changed`")
    assert 0 < shown < 900
    assert len(data) > MAX_BYTES - 25 * 1024  # the small sections leave their part to this one
    assert f"\nreport truncated: {900 - shown} more stale recordings\n" in text
    assert "- modified: `the/changed/file.json`" in text
    assert "- `warning: last`" in text
    assert text.endswith("\nRun it.\n")
    assert {t.type for t in tokens(text)} <= SAFE_TYPES  # no open code block


def test_every_section_is_cut_below_the_limit() -> None:
    many = 1_500
    wide = "\U0001f600" * 150
    data = render(
        report(
            metrics=[gated(9000, 9000, min_e4=8000, max_drop=100)] * many,
            stale=[StaleItem(wide, wide, [wide] * 40)] * 100,
            missing=[wide] * many,
            differences=[wide] * many,
            changed=[ChangedRecording("A", wide)] * many,
            notes=[wide] * many,
            fix="Run it.",
        )
    )
    assert len(data) <= MAX_BYTES
    assert data.count(b"report truncated: ") == 6


def test_a_report_at_the_limit_is_complete_and_one_byte_more_is_cut() -> None:
    def of_size(size: int) -> Report:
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
    assert deliver(b"x", out, str(tmp_path)) == [
        "warning: cannot write the job summary (GITHUB_STEP_SUMMARY): Is a directory"
    ]
    assert out.read_bytes() == b"x"


def test_deliver_error_never_raises_and_still_writes_the_summary(tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    deliver_error(errors.UsageError("bad"), tmp_path / "none" / "out.md", str(summary))
    assert "error: bad" in summary.read_text(encoding="utf-8")
    deliver_error(errors.UsageError("bad"), None, str(tmp_path))
