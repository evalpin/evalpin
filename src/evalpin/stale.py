"""Explain a stale recording: which fields of the request changed (#17). Pure code, no I/O.

The old side comes from a recording, and a pull request from a fork can control it. So every
printed text is escaped, and the number and the length of the lines have a limit.

A text can also hold an API key. If a key is registered, it is hidden in the raw text, before an
escape changes it and before a cut leaves a part of it.
"""

import json
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import StrEnum
from typing import Any, Final

from evalpin.config import one_line
from evalpin.errors import redact
from evalpin.keys import canonical_bytes
from evalpin.messages import JsonValue

MAX_DIFF_LINES: Final = 20
MAX_CHANGES: Final = 20
MAX_TEXT: Final = 200

# Text that stays visible before the first difference of a long line.
_LEAD: Final = 40
# SequenceMatcher can need cubic time. A longer range is one block: all old, then all new.
_MATCH_LIMIT: Final = 100
_FIELDS: Final = (
    "provider_type",
    "base_url",
    "model",
    "params",
    "object_params",
    "messages",
    "fake",
)
_MISSING: Final = object()


class DiffMark(StrEnum):
    """What one line of a diff is. A line that is cut out must not look like an added line."""

    FIELD = "changed"
    OLD = "-"
    NEW = "+"
    CUT = "..."
    MORE = "more"


type _Block = tuple[Sequence[str | None], Sequence[str | None]]


@dataclass(frozen=True, slots=True)
class Change:
    """One changed field of the key material.

    ``old`` and ``new`` are the text of a message if ``is_text`` is true, else JSON. ``None``
    means that the field is not set on that side.
    """

    path: str
    old: str | None
    new: str | None
    is_text: bool = False


@dataclass(frozen=True, slots=True)
class DiffLine:
    """One line of the diff of a recording. ``text`` is one escaped line with a limit."""

    mark: DiffMark
    text: str


def find_changes(
    stored: Mapping[str, JsonValue], current: Mapping[str, JsonValue]
) -> tuple[Change, ...]:
    """Return the changed fields. Empty if, and only if, both sides have the same request key.

    Both sides are compared in the canonical form that the key uses, so ``0`` and ``0.0`` are
    equal. The one exception is a value that is nested too deeply: the result is then empty.
    """
    try:
        old = json.loads(canonical_bytes(dict(stored)))
        new = json.loads(canonical_bytes(dict(current)))
        return tuple(_material_changes(old, new))
    except RecursionError:
        return ()


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _hidden(value: object) -> object:
    """Hide the keys in each text of a JSON value. A text can hold JSON too, as for a judge.

    ``crop`` hides a key in a name.
    """
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [_hidden(item) for item in value]
    if isinstance(value, dict):
        return {name: _hidden(item) for name, item in value.items()}
    return value


def _value_change(path: str, old: object, new: object) -> Iterator[Change]:
    """Yield one change if the values differ. JSON text is compared: ``True == 1`` in Python."""
    old_text = None if old is _MISSING else _json(old)
    new_text = None if new is _MISSING else _json(new)
    if old_text != new_text:
        yield Change(
            path,
            None if old is _MISSING else _json(_hidden(old)),
            None if new is _MISSING else _json(_hidden(new)),
        )


def _material_changes(old: dict[str, Any], new: dict[str, Any]) -> Iterator[Change]:
    other = sorted((old.keys() | new.keys()) - set(_FIELDS))
    for name in (*_FIELDS, *other):
        a, b = old.get(name, _MISSING), new.get(name, _MISSING)
        if name in ("params", "fake") and isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(a.keys() | b.keys()):
                yield from _value_change(
                    f"{name}.{key}", a.get(key, _MISSING), b.get(key, _MISSING)
                )
        elif name == "object_params":
            yield from _order_changes(old, new)
        elif name == "messages" and isinstance(a, list) and isinstance(b, list):
            for i in range(max(len(a), len(b))):
                yield from _message_changes(
                    f"messages[{i}]",
                    a[i] if i < len(a) else _MISSING,
                    b[i] if i < len(b) else _MISSING,
                )
        else:
            yield from _value_change(name, a, b)


def _params_of(material: dict[str, Any]) -> dict[str, Any]:
    params = material.get("params")
    return params if isinstance(params, dict) else {}


def _order_changes(old: dict[str, Any], new: dict[str, Any]) -> Iterator[Change]:
    """Yield the changes of ``object_params``: the same param with another order of keys.

    A param with a changed value is skipped, because the changes of ``params`` show it.
    """
    a, b = old.get("object_params", _MISSING), new.get("object_params", _MISSING)
    sides: list[Any] = [{} if side is _MISSING else side for side in (a, b)]
    if not any(sides) or not all(isinstance(side, dict) for side in sides):
        yield from _value_change("object_params", a, b)
        return
    a, b = sides
    a_params, b_params = _params_of(old), _params_of(new)
    for key in sorted(a.keys() | b.keys()):
        if any(_value_change("", a_params.get(key, _MISSING), b_params.get(key, _MISSING))):
            continue
        texts = [side.get(key, _MISSING) for side in (a, b)]
        if all(text is _MISSING or isinstance(text, str) for text in texts):
            if texts[0] != texts[1]:
                yield Change(f"params.{key} (order of keys)", a.get(key), b.get(key))
        else:
            yield from _value_change(f"object_params.{key}", *texts)


def _message_changes(path: str, old: object, new: object) -> Iterator[Change]:
    if not isinstance(old, dict) or not isinstance(new, dict):
        yield from _value_change(path, old, new)
        return
    for key in sorted(old.keys() | new.keys(), reverse=True):  # role before content
        a, b = old.get(key, _MISSING), new.get(key, _MISSING)
        if key == "content" and isinstance(a, str) and isinstance(b, str):
            if a != b:
                yield Change(f"{path}.content", a, b, is_text=True)
        else:
            yield from _value_change(f"{path}.{key}", a, b)


def _line_blocks(old: list[str], new: list[str]) -> list[tuple[list[str], list[str]]]:
    """Return the changed ranges of lines. The time is linear, except for a small range."""
    start, end = 0, 0
    shortest = min(len(old), len(new))
    while start < shortest and old[start] == new[start]:
        start += 1
    while end < shortest - start and old[-1 - end] == new[-1 - end]:
        end += 1
    old, new = old[start : len(old) - end], new[start : len(new) - end]
    if max(len(old), len(new)) > _MATCH_LIMIT:
        return [(old, new)]
    matcher = SequenceMatcher(None, old, new, autojunk=False)
    return [
        (old[i1:i2], new[j1:j2]) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal"
    ]


def _shown(line: str) -> str:
    """Hide the keys. Double a backslash, as in JSON: else ``\\t`` and a tab print the same text."""
    return redact(line).replace("\\", "\\\\")


def _blocks(change: Change) -> list[_Block]:
    if change.is_text and change.old is not None and change.new is not None:
        # The raw lines are compared, so a key that replaces a key is a change too.
        blocks = _line_blocks(change.old.split("\n"), change.new.split("\n"))
        return [([_shown(x) for x in old], [_shown(x) for x in new]) for old, new in blocks]
    return [([change.old], [change.new])]


def escape(text: str, *, at_end: bool) -> str:
    """Escape what is not visible. ``at_end``: the text ends the line, so a last space counts."""
    body = text.rstrip(" ") if at_end else text
    shown = "".join(
        f"\\u{ord(ch):04x}" if ch != " " and unicodedata.category(ch) == "Zs" else ch
        for ch in one_line(body)
    )
    return shown + "\\u0020" * (len(text) - len(body))


def _first_difference(a: str, b: str) -> int:
    for i, (x, y) in enumerate(zip(a, b, strict=False)):
        if x != y:
            return i
    return min(len(a), len(b))


def crop(text: str | None, other: str | None = None) -> str:
    """Return the text as one escaped line of at most ``MAX_TEXT`` characters.

    A long line is cropped around the first difference from ``other``, the line on the other
    side. Without this, a change after the limit prints two equal lines.
    """
    if text is None:
        return "(not set)"
    if text == "":
        return "(empty line)"
    text = redact(text)  # before the cut, because a part of a key is not found
    other = None if other is None else redact(other)
    if len(text) <= MAX_TEXT:
        whole = escape(text, at_end=True)
        if len(whole) <= MAX_TEXT:
            return whole
    start = 0 if other is None else _first_difference(text, other)
    before = escape(text[max(0, start - _LEAD) : start], at_end=start == len(text))
    after = escape(text[start : start + MAX_TEXT], at_end=start + MAX_TEXT >= len(text))
    room = MAX_TEXT - _LEAD - 6  # 6 for the two marks
    left = "..." if start > _LEAD or len(before) > _LEAD else ""
    right = "..." if start + MAX_TEXT < len(text) or len(after) > room else ""
    return f"{left}{before[-_LEAD:]}{after[:room]}{right}"


def _block_lines(block: _Block, room: int) -> list[DiffLine]:
    """Return the lines of a block, at most ``room``. A cut block keeps lines of both sides."""
    old, new = block
    keep_old = len(old)
    if len(old) + len(new) > room:
        keep_old = min(len(old), max(room // 2, room - len(new)))
    keep_new = min(len(new), room - keep_old)
    lines = [
        DiffLine(DiffMark.OLD, crop(old[i], new[i] if i < len(new) else None))
        for i in range(keep_old)
    ]
    lines.extend(
        DiffLine(DiffMark.NEW, crop(new[i], old[i] if i < len(old) else None))
        for i in range(keep_new)
    )
    return lines


def _render(changes: Sequence[Change], room: int) -> tuple[list[DiffLine], bool]:
    """Return the lines, and True if the diff lines do not fit in ``room``."""
    lines: list[DiffLine] = []
    cut = False
    for change in changes:
        lines.append(DiffLine(DiffMark.FIELD, crop(change.path)))
        for block in _blocks(change):
            if room == 0:
                cut = True
                break
            shown = _block_lines(block, room)
            cut = cut or len(shown) < len(block[0]) + len(block[1])
            room -= len(shown)
            lines.extend(shown)
    return lines, cut


def diff_lines(changes: Sequence[Change]) -> list[DiffLine]:
    """Return the diff of one recording: the path of each change, then its old and new lines.

    There are at most ``MAX_DIFF_LINES`` diff lines for all changes together. The line that
    says that the diff is cut is one of them.
    """
    shown = changes[:MAX_CHANGES]
    lines, cut = _render(shown, MAX_DIFF_LINES)
    if cut:
        lines, _ = _render(shown, MAX_DIFF_LINES - 1)
        lines.append(DiffLine(DiffMark.CUT, f"the diff is cut at {MAX_DIFF_LINES} lines"))
    if len(changes) > len(shown):
        lines.append(DiffLine(DiffMark.MORE, f"{len(changes) - len(shown)} more changed fields"))
    return lines


def change_lines(changes: Sequence[Change]) -> list[str]:
    """Return ``diff_lines`` as text: ``changed: <path>``, then lines with ``-`` and ``+``."""
    starts = {DiffMark.FIELD: "  changed: ", DiffMark.MORE: "  ... "}
    return [
        f"{starts.get(line.mark, f'    {line.mark} ')}{line.text}" for line in diff_lines(changes)
    ]
