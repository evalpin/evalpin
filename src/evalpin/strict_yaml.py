"""A strict YAML reader. A config can come from a fork, so a text with two meanings is refused."""

import contextlib
import math
import re
from decimal import Decimal
from typing import Any, Final

import yaml

from evalpin.strict_json import LONE_SURROGATE
from evalpin.text import quote

MAX_DEPTH: Final = 64  # nested levels of a YAML file, and of one line of a cases file

_YAML: Final = "tag:yaml.org,2002:"
_BOOL_WORDS: Final = frozenset({"yes", "no", "on", "off", "y", "n"})
_PLAIN_INT: Final = re.compile(r"^[-+]?(0|[1-9][0-9]*)$")
_NUMBER_AS_TEXT: Final = re.compile(r"^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$")
_ODD_NUMBER: Final = re.compile(r"^[-+]?(0o[0-7_]+|[-+]*\.(inf|nan))$", re.IGNORECASE)


class YamlError(ValueError):
    """The file is refused. The message is for the user."""


class _RuleError(yaml.MarkedYAMLError):
    """A rule of evalpin is broken, and not one of YAML."""


def _decimal_form(text: str) -> str:
    with contextlib.suppress(ArithmeticError):  # the exponent is outside the limits of Decimal
        value = Decimal(text)
        if abs(int(value.as_tuple().exponent)) <= 30 and value.adjusted() <= 30:
            return format(value, "f")
    return "a plain decimal number"


def _plain_problem(text: str, tag: str) -> str | None:
    """Return the problem of an unquoted text that YAML 1.1 reads in a surprising way."""
    if text.lower() in _BOOL_WORDS:
        return (
            f'the unquoted word "{text}" is not allowed (YAML 1.1 reads it as a boolean). '
            "Write true or false, or quote the word."
        )
    odd = (tag == "int" and not _PLAIN_INT.match(text)) or (tag == "float" and {*"_:"} & {*text})
    if odd or _ODD_NUMBER.match(text):
        return (
            f'the number "{text}" is not allowed. '
            "Write a plain decimal number such as 10 or 0.5, or quote the text."
        )
    if tag == "str" and _NUMBER_AS_TEXT.match(text):
        form = _decimal_form(text)
        return f'the number "{text}" is read as text by YAML 1.1. Write {form}, or quote the text.'
    if tag in ("value", "merge"):
        return f'the unquoted "{text}" is not allowed. Quote the text.'
    if tag == "timestamp":
        return (
            f'the unquoted date "{text}" is not allowed (YAML 1.1 reads it as a date). '
            "Quote the text."
        )
    return None


def _refuse(mark: Any, problem: str | None) -> None:  # noqa: ANN401 - PyYAML has two types
    if problem is not None:
        raise _RuleError(problem=problem, problem_mark=mark)


class _StrictLoader(yaml.SafeLoader):
    """No duplicate key, anchor, alias, merge key, or tag, and a limit for the nested levels.

    Without the limit, it is that of the Python stack, which is not the same in each run.
    """

    _depth = 0

    def compose_node(self, parent: yaml.Node | None, index: object) -> yaml.Node | None:
        event: Any = self.peek_event()  # type: ignore[no-untyped-call]
        name, tag = getattr(event, "anchor", None), getattr(event, "tag", None)
        if name is not None:  # an alias has an anchor too
            text = f'an anchor or alias ("&{name}", "*{name}") is not allowed.'
            _refuse(event.start_mark, f"{text} Write the value in full.")
        if tag not in (None, "!"):
            shown = f"!!{tag.removeprefix(_YAML)}" if tag.startswith(_YAML) else tag
            _refuse(event.start_mark, f'the tag "{shown}" is not allowed. Remove the tag.')
        if isinstance(event, yaml.CollectionStartEvent) and self._depth == MAX_DEPTH:
            text = f"the file is nested too deeply. Use at most {MAX_DEPTH} nested levels."
            _refuse(event.start_mark, text)
        self._depth += 1
        try:
            return super().compose_node(parent, index)  # type: ignore[arg-type]
        finally:
            self._depth -= 1

    def construct_object(self, node: yaml.Node, deep: bool = False) -> object:  # noqa: FBT001, FBT002
        tag = node.tag.removeprefix(_YAML)
        if isinstance(node, yaml.ScalarNode) and node.style is None:
            _refuse(node.start_mark, _plain_problem(node.value, tag))
        try:
            result: object = super().construct_object(node, deep=deep)
        except ValueError:  # more digits than Python converts
            if tag != "int":
                raise
            result = math.inf
        if isinstance(result, float) and not math.isfinite(result):
            _refuse(node.start_mark, "the number is too large.")
        if isinstance(result, str) and LONE_SURROGATE.search(result):
            text = "the text has a lone surrogate (an escape such as \\ud800)."
            _refuse(node.start_mark, f"{text} Write valid Unicode text.")
        return result

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[object, object]:  # noqa: FBT001, FBT002
        result: dict[object, object] = {}
        for key_node, value_node in node.value:
            mark = key_node.start_mark
            if key_node.tag == f"{_YAML}merge":
                _refuse(mark, 'the merge key "<<" is not allowed. Write the keys in full.')
            key = self.construct_object(key_node, deep=True)
            if not isinstance(key, str):
                shown = {"sequence": "[...]", "mapping": "{...}"}.get(key_node.id, key_node.value)
                _refuse(mark, f'the key "{shown}" is not text. Quote the key.')
            elif key in result:
                _refuse(mark, f"duplicate key {quote(key)}. Remove one of the two keys.")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def load_yaml(text: str) -> object:
    """Parse YAML with the strict rules. Raise ``YamlError`` for a bad file.

    The errors of PyYAML show a part of the line, and a key can be in it. So they are not the cause.
    """
    try:
        return yaml.load(text, Loader=_StrictLoader)  # noqa: S506  # SafeLoader subclass
    except (yaml.YAMLError, ValueError, OverflowError) as exc:
        mark = getattr(exc, "problem_mark", None)
        if mark is not None:
            problem = getattr(exc, "problem", None)
            detail = f"line {mark.line + 1}, column {mark.column + 1}: {problem}"
        else:
            detail = (str(exc).splitlines() or ["unknown error"])[0]
        if not isinstance(exc, _RuleError):
            detail = f"the file is not valid YAML: {detail}. Correct the YAML syntax."
        raise YamlError(detail) from None
