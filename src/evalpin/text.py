"""The text helpers of all outputs. This module imports nothing from evalpin."""

import json
import unicodedata
from collections.abc import Sequence
from typing import Final

MIB: Final = 1024 * 1024
MAX_NAMES: Final = 20
_ESCAPES: Final = {"\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b", "\f": "\\f"}
_ESCAPED_CATEGORIES: Final = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


def one_line(text: str) -> str:
    """Escape each control, format, surrogate, and line or paragraph separator character."""
    if text.isascii() and text.isprintable():
        return text
    return "".join(
        _ESCAPES.get(ch, f"\\u{ord(ch):04x}")
        if unicodedata.category(ch) in _ESCAPED_CATEGORIES
        else ch
        for ch in text
    )


def quote(text: str) -> str:
    """Quote a text of the user on one line."""
    return one_line(json.dumps(text, ensure_ascii=False))


def count(n: int, one: str, many: str | None = None) -> str:
    """Return ``1 case`` or ``2 cases``."""
    return f"{n} {one if n == 1 else many or f'{one}s'}"


def first_names(names: Sequence[str], limit: int = MAX_NAMES) -> str:
    """Return the first names, and the number of the others."""
    more = f" and {len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more


def path_list(names: Sequence[str]) -> str:
    """Return the number of names and the first names."""
    return f"({len(names)}): {first_names(names)}"
