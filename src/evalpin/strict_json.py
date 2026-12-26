"""Rules for the JSON files under ``.evalpin/``: recordings and the score file.

These files can come from a fork, so a value with two meanings is refused.
"""

import re
from typing import Final

from pydantic_core import PydanticCustomError

LONE_SURROGATE: Final = re.compile("[\ud800-\udfff]")


def require_int(value: object) -> object:
    """Reject a bool or a float before a ``Literal[1]`` check. ``True == 1.0 == 1`` in Python."""
    if type(value) is not int:
        raise PydanticCustomError("literal_error", "Input should be 1")
    return value


def no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build an object (the ``object_pairs_hook`` of ``json``). Raise for a key that is there twice."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            message = f"duplicate key {key!r}"
            raise ValueError(message)
        result[key] = value
    return result


def reject_constant(name: str) -> object:
    """Refuse ``NaN`` and ``Infinity`` (the ``parse_constant`` hook of ``json``)."""
    message = f"{name} is not allowed"
    raise ValueError(message)
