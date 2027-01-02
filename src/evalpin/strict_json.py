"""JSON that evalpin does not trust: cases, recordings, the score file, and a judge.

The text can come from a fork or a model, so a value with two meanings is refused.
"""

import json
import math
import re
from collections.abc import Callable
from typing import Final

from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic_core import PydanticCustomError

LONE_SURROGATE: Final = re.compile("[\ud800-\udfff]")


class Model(BaseModel):
    """The base of each model of a file. An error must not show the input: a key can be in it."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)


class DuplicateKeyError(ValueError):
    """An object has the same key two times."""

    def __init__(self, key: str) -> None:
        super().__init__(f"duplicate key {key!r}")
        self.key = key


class BadNumberError(ValueError):
    """A number that is not finite, such as ``NaN`` or ``1e999``."""

    def __init__(self, text: str) -> None:
        super().__init__(f"{text} is not allowed")
        self.text = text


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
            raise DuplicateKeyError(key)
        result[key] = value
    return result


def _bad_number(text: str) -> object:
    raise BadNumberError(text)


def _finite(text: str) -> object:
    return value if math.isfinite(value := float(text)) else _bad_number(text)


def loads(text: str, parse_float: Callable[[str], object] = _finite) -> object:
    """Parse JSON. Each problem is a ``ValueError``, and only a deep text is a ``RecursionError``."""
    return json.loads(
        text, object_pairs_hook=no_duplicates, parse_constant=_bad_number, parse_float=parse_float
    )


def problem_of(exc: ValueError | RecursionError) -> str:
    """Return the text of a failed parse, or the first field of a model that is not valid."""
    if not isinstance(exc, ValidationError):  # UnicodeDecodeError and JSONDecodeError too
        return f"{type(exc).__name__}: {exc}"
    first = exc.errors()[0]
    return f"{'.'.join(map(str, first['loc']))}: {first['msg']}"
