"""Config loader for ``evalpin.yaml`` with minimal validation (#6, #21).

The loader reads the file, parses the YAML, checks the schema with pydantic, and then
checks a few rules that involve more than one field. Every problem becomes a
``ConfigIssue``. ``load_config`` raises one ``ConfigError`` that holds all the issues.
"""

import difflib
import json
import math
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Final, Literal, get_args, get_origin

import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    field_validator,
)
from pydantic_core import ErrorDetails, PydanticCustomError

from evalpin import regex_process
from evalpin.errors import CliUsageError, ConfigError, ConfigIssue
from evalpin.paths import leaves_checkout
from evalpin.urls import base_url_problem, is_loopback_host, scheme_and_host

CONFIG_VERSION: Final = 1
PROVIDER_ID_PATTERN: Final = r"^[a-z][a-z0-9_-]{0,39}$"
SUITE_NAME_PATTERN: Final = r"^[a-z][a-z0-9-]{0,39}$"
GRADER_ID_PATTERN: Final = r"^[a-z][a-z0-9-]{0,39}$"
CASE_ID_PATTERN: Final = r"^[a-z0-9][a-z0-9_-]{0,79}$"
NOT_EMPTY_PATTERN: Final = r"\S"
DEFAULT_FAKE_REPLY: Final = "fake reply"
DEFAULT_MAX_CALLS: Final = 1000
DEFAULT_RETRIES: Final = 3
DEFAULT_TIMEOUT_S: Final = 60
# A socket counts its timeout in milliseconds in 32 bits. A larger value is an OverflowError.
MAX_TIMEOUT_S: Final = 2_147_483

_PROVIDER_TAGS: Final = frozenset({"fake", "openai-compatible"})
_GRADER_TAGS: Final = frozenset({"exact", "contains", "regex", "llm-rubric"})
MAX_PATTERN_LENGTH: Final = 200
_NEED_EXPECTED: Final = frozenset({"exact", "contains"})


class _Model(BaseModel):
    # An error must not show the input: a user can paste a key into a file.
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)


class FakeRule(_Model):
    """A rule of the fake provider: a prompt that contains ``match`` gets ``reply``."""

    match: str
    reply: str


class FakeProviderConfig(_Model):
    """The fake provider. It makes no network calls."""

    type: Literal["fake"]
    rules: list[FakeRule] = []
    default_reply: str = DEFAULT_FAKE_REPLY


def _to_decimal(value: object) -> Decimal:
    """Convert a number from the file to ``Decimal`` with ``Decimal(str(value))``."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise PydanticCustomError("decimal_type", "Input should be a valid number")
    return Decimal(str(value))


Money = Annotated[Decimal, BeforeValidator(_to_decimal)]


def _require_int(value: object) -> object:
    """Reject a bool or a float before a ``Literal[1]`` check. ``True == 1.0 == 1`` in Python."""
    if type(value) is not int:
        raise PydanticCustomError("literal_error", "Input should be 1")
    return value


class ModelPrice(_Model):
    """Price of a model in USD per 1M tokens."""

    input_per_mtok: Money = Field(ge=0, allow_inf_nan=False)
    output_per_mtok: Money = Field(ge=0, allow_inf_nan=False)


class OpenAICompatibleProviderConfig(_Model):
    """A provider with an OpenAI-compatible HTTP API."""

    type: Literal["openai-compatible"]
    base_url: str
    api_key_env: str
    prices: dict[str, ModelPrice] = {}


ProviderConfig = Annotated[
    FakeProviderConfig | OpenAICompatibleProviderConfig, Field(discriminator="type")
]


class LiveConfig(_Model):
    """Limits for live runs."""

    max_cost_usd: Money | None = Field(default=None, gt=0, allow_inf_nan=False)
    max_calls: int = Field(default=DEFAULT_MAX_CALLS, ge=1)
    retries: int = Field(default=DEFAULT_RETRIES, ge=0, le=10)
    timeout_s: float = Field(default=DEFAULT_TIMEOUT_S, gt=0, le=MAX_TIMEOUT_S, allow_inf_nan=False)


def _too_many_decimals(value: float | None) -> bool:
    if not isinstance(value, float):
        return False
    exponent = Decimal(repr(value)).as_tuple().exponent
    return isinstance(exponent, int) and exponent < -4


_GATE_DECIMALS: Final = "use at most 4 decimal places."
# A schema error stops the load before the other config rules run. So the loader passes this
# context and reports the gate decimals itself, together with all the other issues.
_LOADER_REPORTS: Final = {"loader_reports_gate_decimals": True}


class Gate(_Model):
    """Pass rules for a metric. A value is a multiple of 0.0001, the unit of a score."""

    min: float | None = Field(default=None, ge=0, le=1)
    max_drop: float | None = Field(default=None, ge=0, le=1)
    max: float | None = Field(default=None, ge=0, le=1)

    @field_validator("min", "max_drop", "max")
    @classmethod
    def _at_most_four_decimals(cls, value: float | None, info: ValidationInfo) -> float | None:
        if _too_many_decimals(value) and info.context != _LOADER_REPORTS:
            raise PydanticCustomError("gate_decimals", _GATE_DECIMALS)
        return value


class ExactOptions(_Model):
    """Options of the ``exact`` grader."""

    strip: bool = True
    casefold: bool = False
    collapse_whitespace: bool = False


class ExactGraderConfig(_Model):
    """The ``exact`` grader."""

    id: str = Field(pattern=GRADER_ID_PATTERN)
    type: Literal["exact"]
    options: ExactOptions = ExactOptions()
    gate: Gate | None = None


class ContainsOptions(_Model):
    """Options of the ``contains`` grader."""

    casefold: bool = False


class ContainsGraderConfig(_Model):
    """The ``contains`` grader."""

    id: str = Field(pattern=GRADER_ID_PATTERN)
    type: Literal["contains"]
    options: ContainsOptions = ContainsOptions()
    gate: Gate | None = None


class RegexOptions(_Model):
    """Options of the ``regex`` grader."""

    pattern: str
    mode: Literal["search", "fullmatch"] = "search"
    flags: list[Literal["ignorecase", "multiline", "dotall"]] = []


class RegexGraderConfig(_Model):
    """The ``regex`` grader."""

    id: str = Field(pattern=GRADER_ID_PATTERN)
    type: Literal["regex"]
    options: RegexOptions
    gate: Gate | None = None


class LlmRubricOptions(_Model):
    """Options of the ``llm-rubric`` grader."""

    rubric: str = Field(pattern=NOT_EMPTY_PATTERN)
    scale: int = Field(default=5, ge=2, le=10)
    pass_at: int | None = Field(default=None, ge=2, le=10)


class LlmRubricGraderConfig(_Model):
    """The ``llm-rubric`` grader. A second model, the judge, grades each reply.

    The judge has no default. With the model of the suite as default, a new model of the suite would
    also be a new judge.
    """

    id: str = Field(pattern=GRADER_ID_PATTERN)
    type: Literal["llm-rubric"]
    provider: str
    model: str = Field(pattern=NOT_EMPTY_PATTERN)
    params: dict[str, JsonValue] = {}
    options: LlmRubricOptions
    gate: Gate | None = None


type DeterministicGraderConfig = ExactGraderConfig | ContainsGraderConfig | RegexGraderConfig
GraderConfig = Annotated[
    ExactGraderConfig | ContainsGraderConfig | RegexGraderConfig | LlmRubricGraderConfig,
    Field(discriminator="type"),
]


class SuiteConfig(_Model):
    """A suite: a prompt, a cases file, a model, and graders."""

    name: str = Field(pattern=SUITE_NAME_PATTERN)
    provider: str
    model: str
    params: dict[str, JsonValue] = {}
    prompt: str
    cases: str
    graders: list[GraderConfig]

    @property
    def judges(self) -> tuple[LlmRubricGraderConfig, ...]:
        """Return the graders that need a model call for each case."""
        return tuple(g for g in self.graders if isinstance(g, LlmRubricGraderConfig))


class Config(_Model):
    """The full content of ``evalpin.yaml``."""

    version: Annotated[Literal[1], BeforeValidator(_require_int)]
    providers: dict[Annotated[str, StringConstraints(pattern=PROVIDER_ID_PATTERN)], ProviderConfig]
    live: LiveConfig = LiveConfig()
    suites: list[SuiteConfig]


@dataclass(frozen=True, slots=True)
class LoadedConfig:
    """A valid config and the place it came from."""

    file: Path
    root: Path
    config: Config

    def resolve(self, relative: str) -> Path:
        """Return a path from the config, relative to the config directory."""
        return self.root / relative

    def inside(self, relative: str) -> bool:
        """Return True if the real path of ``relative`` is inside the config directory."""
        try:
            target = (self.root / relative).resolve()
            return target.is_relative_to(self.root.resolve())
        except (OSError, ValueError, RuntimeError):
            return False


MIB: Final = 1024 * 1024
MAX_CONFIG_BYTES: Final = MIB
MAX_PROMPT_BYTES: Final = MIB
MAX_CASES_BYTES: Final = 16 * MIB
MAX_DEPTH: Final = 64  # nested levels of a YAML file, and of one line of a cases file


_MISSING_CONFIG: Final = (
    "Check the path of the config file, or make an example project with `evalpin init`."
)


def read_text(
    path: Path, display: str, limit: int, missing: str = "Check the path in the config file."
) -> str:
    """Read a UTF-8 file (a BOM is accepted). Raise ``ConfigError`` if it cannot be read.

    ``limit`` is the largest permitted size in bytes. No more than this and one byte is read.
    ``missing`` says what to do if there is no file.
    """
    try:
        with path.open("rb") as file:
            data = file.read(limit + 1)
        if len(data) > limit:
            message = f"the file is larger than {limit // MIB} MiB. Use a smaller file."
            raise ConfigError([ConfigIssue(display, "", message)])
        return data.decode("utf-8-sig")
    except IsADirectoryError as exc:
        message = "the path is a directory, not a file. Check the path of the config file."
        raise ConfigError([ConfigIssue(display, "", message)]) from exc
    except (FileNotFoundError, NotADirectoryError) as exc:
        message = f"the file does not exist. {missing}"
        raise ConfigError([ConfigIssue(display, "", message)]) from exc
    except OSError as exc:
        message = f"the file cannot be read ({exc.strerror}). Check the permissions of the file."
        raise ConfigError([ConfigIssue(display, "", message)]) from exc
    except UnicodeDecodeError as exc:
        message = "the file is not valid UTF-8. Save the file as UTF-8."
        raise ConfigError([ConfigIssue(display, "", message)]) from exc


_ESCAPES: Final = {"\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b", "\f": "\\f"}


_ESCAPED_CATEGORIES: Final = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


def one_line(text: str) -> str:
    """Escape each control, format, surrogate, and line or paragraph separator character."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if ch in _ESCAPES:
            out.append(_ESCAPES[ch])
        elif unicodedata.category(ch) in _ESCAPED_CATEGORIES:
            out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    return "".join(out)


def _quote(text: str) -> str:
    """Quote user text on one line: control characters become escapes."""
    return one_line(json.dumps(text, ensure_ascii=False))


def _issue(file: str, path: str, problem: str) -> ConfigIssue:
    """Build an issue whose path and problem are on one line."""
    return ConfigIssue(file=file, path=one_line(path), problem=one_line(problem))


# Strict YAML loader (#21). Parser gaps are a security risk: the config can come from a fork.

_YAML = "tag:yaml.org,2002:"
_BOOL_WORDS: Final = frozenset({"yes", "no", "on", "off", "y", "n"})
_PLAIN_INT: Final = re.compile(r"^[-+]?(0|[1-9][0-9]*)$")
_NUMBER_AS_TEXT: Final = re.compile(r"^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$")
_LONE_SURROGATE: Final = re.compile("[\ud800-\udfff]")
_OCTAL_O: Final = re.compile(r"^[-+]?0[oO][0-7_]+$")
_INF_NAN: Final = frozenset({".inf", ".nan"})


class _StrictError(yaml.MarkedYAMLError):
    """A YAML rule of evalpin is broken. ``problem`` holds the text with the fix."""


def _strict(mark: Any, problem: str) -> _StrictError:
    return _StrictError(problem=problem, problem_mark=mark)


def _tag_text(tag: str) -> str:
    return "!!" + tag.removeprefix(_YAML) if tag.startswith(_YAML) else tag


def _check_plain_scalar(node: yaml.ScalarNode) -> None:
    """Reject a plain (unquoted) scalar that YAML 1.1 reads in a surprising way (A5 to A8)."""
    text = node.value
    lower = text.lower()
    if lower in _BOOL_WORDS:
        raise _strict(
            node.start_mark,
            f'the unquoted word "{text}" is not allowed (YAML 1.1 reads it as a boolean). '
            "Write true or false, or quote the word.",
        )
    number = (
        f'the number "{text}" is not allowed. '
        "Write a plain decimal number such as 10 or 0.5, or quote the text."
    )
    if (node.tag == _YAML + "int" and not _PLAIN_INT.match(text)) or _OCTAL_O.match(text):
        raise _strict(node.start_mark, number)
    if node.tag == _YAML + "float" and ("_" in text or ":" in text):
        raise _strict(node.start_mark, number)
    if lower.lstrip("+-") in _INF_NAN:
        raise _strict(node.start_mark, number)
    if node.tag == _YAML + "str" and _NUMBER_AS_TEXT.match(text):
        raise _strict(
            node.start_mark,
            f'the number "{text}" is read as text by YAML 1.1. '
            f"Write {_decimal_form(text)}, or quote the text.",
        )
    if node.tag in (_YAML + "value", _YAML + "merge"):
        raise _strict(node.start_mark, f'the unquoted "{text}" is not allowed. Quote the text.')
    if node.tag == _YAML + "timestamp":
        raise _strict(
            node.start_mark,
            f'the unquoted date "{text}" is not allowed (YAML 1.1 reads it as a date). '
            "Quote the text.",
        )


def _decimal_form(text: str) -> str:
    """Return the number of ``text`` in plain decimal form, or ``a plain decimal number``."""
    try:
        value = Decimal(text)
        exponent = int(value.as_tuple().exponent)
        if abs(exponent) > 30 or value.adjusted() > 30:
            return "a plain decimal number"
        return format(value, "f")
    except (ArithmeticError, ValueError):
        return "a plain decimal number"


class _StrictLoader(yaml.SafeLoader):
    """``SafeLoader`` with strict rules: no duplicate key, anchor, alias, merge key, or tag.

    It also has a limit for nested levels. Without it, the limit is that of the Python stack, which
    is not the same in each run.
    """

    _depth = 0

    def compose_node(self, parent: yaml.Node | None, index: object) -> yaml.Node | None:
        event: Any = self.peek_event()  # type: ignore[no-untyped-call]
        anchor = getattr(event, "anchor", None)
        if isinstance(event, yaml.AliasEvent) or anchor is not None:
            raise _strict(event.start_mark, _anchor_text(str(anchor)))
        tag = getattr(event, "tag", None)
        if tag is not None and tag != "!":
            raise _strict(
                event.start_mark, f'the tag "{_tag_text(tag)}" is not allowed. Remove the tag.'
            )
        if isinstance(event, yaml.CollectionStartEvent) and self._depth == MAX_DEPTH:
            raise _strict(
                event.start_mark,
                f"the file is nested too deeply. Use at most {MAX_DEPTH} nested levels.",
            )
        self._depth += 1
        try:
            return super().compose_node(parent, index)  # type: ignore[arg-type]
        finally:
            self._depth -= 1

    def construct_object(self, node: yaml.Node, deep: bool = False) -> object:
        plain = isinstance(node, yaml.ScalarNode) and node.style is None
        if plain:
            _check_plain_scalar(node)  # type: ignore[arg-type]
        try:
            result: object = super().construct_object(node, deep=deep)
        except ValueError as exc:
            if isinstance(node, yaml.ScalarNode) and node.tag == _YAML + "int":
                raise _strict(node.start_mark, "the number is too large.") from exc
            raise
        if isinstance(result, float) and not math.isfinite(result):
            raise _strict(node.start_mark, "the number is too large.")
        if isinstance(result, str) and _LONE_SURROGATE.search(result):
            raise _strict(
                node.start_mark,
                "the text has a lone surrogate (an escape such as \\ud800). "
                "Write valid Unicode text.",
            )
        return result

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[object, object]:
        result: dict[object, object] = {}
        for key_node, value_node in node.value:
            if key_node.tag == _YAML + "merge":
                raise _strict(
                    key_node.start_mark,
                    'the merge key "<<" is not allowed. Write the keys in full.',
                )
            key = self.construct_object(key_node, deep=True)
            if not isinstance(key, str):
                raise _strict(
                    key_node.start_mark,
                    f'the key "{_key_text(key_node)}" is not text. Quote the key.',
                )
            if key in result:
                raise _strict(
                    key_node.start_mark,
                    f"duplicate key {_quote(key)}. Remove one of the two keys.",
                )
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def _anchor_text(name: str) -> str:
    return f'an anchor or alias ("&{name}", "*{name}") is not allowed. Write the value in full.'


def _key_text(node: yaml.Node) -> str:
    if isinstance(node, yaml.ScalarNode):
        return str(node.value)
    return "[...]" if isinstance(node, yaml.SequenceNode) else "{...}"


def load_yaml(text: str, display: str) -> object:
    """Parse YAML text with the strict rules. Raise ``ConfigError`` for a bad file.

    The errors of PyYAML show a part of the line, and a key can be in it. So they are not the cause.
    """
    try:
        return yaml.load(text, Loader=_StrictLoader)  # noqa: S506  # SafeLoader subclass
    except _StrictError as exc:
        mark = exc.problem_mark
        where = f"line {mark.line + 1}, column {mark.column + 1}: " if mark is not None else ""
        raise ConfigError([_issue(display, "", f"{where}{exc.problem}")]) from None
    except yaml.YAMLError as exc:
        if isinstance(exc, yaml.MarkedYAMLError) and exc.problem_mark is not None:
            mark = exc.problem_mark
            detail = f"line {mark.line + 1}, column {mark.column + 1}: {exc.problem}"
        else:
            detail = str(exc).splitlines()[0] if str(exc) else "unknown error"
        message = f"the file is not valid YAML: {detail}. Correct the YAML syntax."
        raise ConfigError([_issue(display, "", message)]) from None
    except (ValueError, OverflowError) as exc:
        first = str(exc).splitlines()[0] if str(exc) else "unknown error"
        message = f"the file is not valid YAML: {first}. Correct the YAML syntax."
        raise ConfigError([_issue(display, "", message)]) from None


def format_loc(loc: tuple[int | str, ...]) -> str:
    """Convert a pydantic error location to a field path such as ``suites[0].name``."""
    parts: list[str] = []
    for k, element in enumerate(loc):
        if type(element) is int:
            parts.append(f"[{element}]")
            continue
        if element == "[key]":
            continue
        if k >= 2 and loc[k - 2] == "providers" and element in _PROVIDER_TAGS:
            continue
        if (
            k >= 2
            and loc[k - 2] == "graders"
            and type(loc[k - 1]) is int
            and element in _GRADER_TAGS
        ):
            continue
        text = str(element)
        parts.append(text if not parts else f".{text}")
    return "".join(parts)


def _keys_at(kind: Any, loc: Sequence[int | str]) -> list[str]:
    """Return the valid keys at a pydantic error location. ``kind`` is a type of the models above."""
    origin, args = get_origin(kind), get_args(kind)
    if origin is Annotated:
        return _keys_at(args[0], loc)
    if origin in (list, dict):  # this part of the location is an index or a key
        return _keys_at(args[-1], loc[1:])
    if args and args[-1] is type(None):
        return _keys_at(args[0], loc)
    if args:  # a union of models: this part of the location is the value of ``type``
        members = [m for m in args if loc[0] in get_args(m.model_fields["type"].annotation)]
        return _keys_at(members[0], loc[1:])
    if loc:
        return _keys_at(kind.model_fields[loc[0]].annotation, loc[1:])
    return list(kind.model_fields)


_NAME_RULE: Final = "Use only a to z, 0 to 9, {} (no capital letters), {} characters at most. {}"
_PATTERN_RULES: Final = {
    PROVIDER_ID_PATTERN: _NAME_RULE.format('"_", and "-"', 40, "Start with a letter."),
    SUITE_NAME_PATTERN: _NAME_RULE.format('and "-"', 40, "Start with a letter."),
    GRADER_ID_PATTERN: _NAME_RULE.format('and "-"', 40, "Start with a letter."),
    CASE_ID_PATTERN: _NAME_RULE.format('"_", and "-"', 80, "Start with a letter or a digit."),
    NOT_EMPTY_PATTERN: "the text is empty. Write a text.",
}


def _problem(model: type[BaseModel], err: ErrorDetails) -> str:
    """Return the text of a schema error.

    An unknown key gets the nearest valid key as a hint. A pattern gets its rule in words.
    """
    if err["type"] == "string_pattern_mismatch":
        return _PATTERN_RULES.get(err["ctx"]["pattern"], err["msg"])
    if err["type"] != "extra_forbidden":
        return err["msg"]
    *parent, key = err["loc"]
    near = difflib.get_close_matches(str(key).lower(), _keys_at(model, parent), n=1)
    return f"{err['msg']}; did you mean `{near[0]}`?" if near else err["msg"]


_RESERVED_NAME: Final = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])$", re.IGNORECASE)
_WINDOWS_DRIVE: Final = re.compile(r"^[A-Za-z]:")
_MAX_SAFE_INT: Final = 2**53 - 1
_PARAMS_SET_BY_EVALPIN: Final = frozenset({"model", "messages"})
# A provider can bill the last five at another rate or as extra units. The worst-case cost of a
# call does not cover that, so the spend cap would not hold.
_PARAMS_NOT_SUPPORTED: Final = frozenset(
    {
        "stream",
        "n",
        "tools",
        "tool_choice",
        "functions",
        "service_tier",
        "web_search_options",
        "prediction",
        "audio",
        "modalities",
    }
)
_PARAMS_NUMBER: Final = frozenset({"temperature", "top_p"})
_PARAMS_INTEGER: Final = frozenset({"max_tokens", "max_completion_tokens", "seed"})


def _reserved_problem(name: str) -> str:
    return f"{_quote(name)} is a reserved device name on Windows. Use another name."


def _is_absolute(relative: str) -> bool:
    return relative.startswith(("/", "\\")) or bool(_WINDOWS_DRIVE.match(relative))


def _int_out_of_range(value: object) -> bool:
    """Return True if an int of ``value`` (list or dict, any depth) is out of range."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            if abs(item) > _MAX_SAFE_INT:
                return True
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            stack.extend(item.values())
    return False


def _param_problem(key: str, value: object) -> str | None:
    if key in _PARAMS_SET_BY_EVALPIN:
        return f"the key {_quote(key)} is not allowed in params. evalpin sets it."
    if key in _PARAMS_NOT_SUPPORTED:
        return f"the key {_quote(key)} is not allowed in params. evalpin does not support it."
    is_bool = isinstance(value, bool)
    if key in _PARAMS_NUMBER and (is_bool or not isinstance(value, int | float)):
        return f"{_quote(key)} must be a number."
    if key in _PARAMS_INTEGER and (is_bool or not isinstance(value, int)):
        return f"{_quote(key)} must be an integer."
    if _int_out_of_range(value):
        return f"the integer is out of range (at most {_MAX_SAFE_INT} in absolute value)."
    return None


@dataclass(frozen=True, slots=True)
class _SuiteCheck:
    issues: list[ConfigIssue]
    files_ok: bool


def _check_providers(config: Config, display: str) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    for pid, provider in config.providers.items():
        if not isinstance(provider, OpenAICompatibleProviderConfig):
            continue
        path = f"providers.{pid}.base_url"
        problem = base_url_problem(provider.base_url)
        if problem is not None:
            issues.append(_issue(display, path, problem))
            continue
        scheme, host = scheme_and_host(provider.base_url)
        if scheme == "http" and not is_loopback_host(host):
            message = (
                f'an "http" URL sends the API key in clear text to {_quote(host)}. '
                "Use https, or a loopback host."
            )
            issues.append(_issue(display, path, message))
    return issues


def _check_path(loaded: LoadedConfig, display: str, path: str, relative: str) -> ConfigIssue | None:
    """Check a prompt or cases path of the config. Return the issue, or ``None``."""
    if _is_absolute(relative):
        message = (
            f"{_quote(relative)} is an absolute path. Use a path relative to the config directory."
        )
        return _issue(display, path, message)
    if "\\" in relative:
        return _issue(
            display, path, f"{_quote(relative)} uses a backslash. Use / as the separator."
        )
    if "\0" in relative:
        message = f"{_quote(relative)} is not a valid path. Use a path inside the config directory."
        return _issue(display, path, message)
    if not loaded.inside(relative):
        message = f"{_quote(relative)} leaves the config directory. Use a path inside it."
        return _issue(display, path, message)
    target = loaded.resolve(relative)
    try:
        found = target.exists()
        is_file = found and target.is_file()
    except OSError:
        found = is_file = False
    if is_file:
        return None
    if found:
        message = f"{_quote(relative)} is not a file. Use the path of a file."
    else:
        message = f"file {_quote(relative)} does not exist. Create the file or correct the path."
    return _issue(display, path, message)


def _check_model(
    config: Config, display: str, path: str, caller: SuiteConfig | LlmRubricGraderConfig
) -> list[ConfigIssue]:
    """Check the provider and the params of a model call: of a suite, or of a judge."""
    issues: list[ConfigIssue] = []
    if caller.provider not in config.providers:
        message = f'unknown provider {_quote(caller.provider)}. Use a key of "providers".'
        issues.append(_issue(display, f"{path}.provider", message))
    for key, value in caller.params.items():
        problem = _param_problem(key, value)
        if problem is not None:
            issues.append(_issue(display, f"{path}.params.{key}", problem))
    return issues


def _check_suite(
    loaded: LoadedConfig, display: str, i: int, suite: SuiteConfig, seen_names: set[str]
) -> _SuiteCheck:
    config = loaded.config
    issues: list[ConfigIssue] = []
    if suite.name in seen_names:
        message = f"duplicate name {_quote(suite.name)}. Use a unique name."
        issues.append(_issue(display, f"suites[{i}].name", message))
    seen_names.add(suite.name)
    if _RESERVED_NAME.match(suite.name):
        issues.append(_issue(display, f"suites[{i}].name", _reserved_problem(suite.name)))
    issues.extend(_check_model(config, display, f"suites[{i}]", suite))
    seen_ids: set[str] = set()
    for j, grader in enumerate(suite.graders):
        base = f"suites[{i}].graders[{j}]"
        if grader.id in seen_ids:
            message = f"duplicate id {_quote(grader.id)}. Use a unique id."
            issues.append(_issue(display, f"{base}.id", message))
        seen_ids.add(grader.id)
        if _RESERVED_NAME.match(grader.id):
            issues.append(_issue(display, f"{base}.id", _reserved_problem(grader.id)))
        if isinstance(grader, LlmRubricGraderConfig):
            issues.extend(_check_model(config, display, base, grader))
            if (grader.options.pass_at or 0) > grader.options.scale:
                message = "`pass_at` is above `scale`, so no grade can pass. Correct one of them."
                issues.append(_issue(display, f"{base}.options.pass_at", message))
        if grader.gate is not None:
            issues.extend(
                _issue(display, f"{base}.gate.{field}", _GATE_DECIMALS)
                for field in ("min", "max_drop", "max")
                if _too_many_decimals(getattr(grader.gate, field))
            )
            low, high = grader.gate.min, grader.gate.max
            if low is not None and high is not None and low > high:
                message = "`min` is above `max`, so no score can pass. Correct one of them."
                issues.append(_issue(display, f"{base}.gate", message))
    if not suite.graders:
        # With no grader there is no score, and check could pass with the gate removed.
        message = "the list is empty. Add at least one grader."
        issues.append(_issue(display, f"suites[{i}].graders", message))
    files_ok = True
    for field, relative in (("prompt", suite.prompt), ("cases", suite.cases)):
        path_issue = _check_path(loaded, display, f"suites[{i}].{field}", relative)
        if path_issue is not None:
            issues.append(path_issue)
            files_ok = False
    return _SuiteCheck(issues, files_ok)


def _pattern_problem(pattern: str) -> str | None:
    """Return the problem of a pattern that is clear before the compile."""
    if not pattern:
        return "the pattern is empty, so it is in every reply. Write the pattern to find."
    if len(pattern) > MAX_PATTERN_LENGTH:
        return f"the pattern has more than {MAX_PATTERN_LENGTH} characters. Use a shorter pattern."
    return None


def _check_patterns(display: str, config: Config, checks: Sequence[_SuiteCheck]) -> None:
    """Add an issue for each ``regex`` pattern that is not valid. One process compiles all."""
    found: list[tuple[list[ConfigIssue], str, str, str]] = []
    for i, (suite, check) in enumerate(zip(config.suites, checks, strict=True)):
        for j, grader in enumerate(suite.graders):
            if not isinstance(grader, RegexGraderConfig):
                continue
            path, who = f"suites[{i}].graders[{j}].options.pattern", f"grader {_quote(grader.id)}"
            problem = _pattern_problem(grader.options.pattern)
            if problem is None:
                found.append((check.issues, path, who, grader.options.pattern))
            else:
                check.issues.append(_issue(display, path, f"{who}: {problem}"))
    if not found:
        return
    try:
        errors = regex_process.pattern_errors([pattern for *_, pattern in found])
    except regex_process.RegexStoppedError as exc:
        issues, path, who, _ = found[min(exc.done, len(found) - 1)]
        issues.append(_issue(display, path, f"{who}: {exc.problem}. Use a simpler pattern."))
        return
    for (issues, path, who, _), error in zip(found, errors, strict=True):
        if error is not None:
            problem = f"the pattern is not valid: {one_line(error)}. Correct the pattern."
            issues.append(_issue(display, path, f"{who}: {problem}"))


def _schema_issue(display: str, err: ErrorDetails) -> ConfigIssue:
    """Build the issue of one schema error. A bad grader type is an error of its ``type`` field."""
    path, problem = format_loc(err["loc"]), _problem(Config, err)
    if err["loc"][-2:-1] == ("graders",):
        if err["type"] == "union_tag_invalid":
            path = f"{path}.type"
            problem = "Input should be 'exact', 'contains', 'regex' or 'llm-rubric'"
        elif err["type"] == "union_tag_not_found":
            path, problem = f"{path}.type", "Field required"
    return _issue(display, path, problem)


def _load_checked(path: Path) -> tuple[LoadedConfig, list[ConfigIssue], list[_SuiteCheck]]:
    """Parse the config and run every rule. YAML and schema errors raise at once."""
    display = one_line(path.as_posix())  # with "/" on Windows too, as in all messages
    if leaves_checkout(path):
        # Before the read: an error for a wrong file can show a part of it.
        message = (
            "the path has a symbolic link that leaves the git checkout. Use a file in the checkout."
        )
        raise ConfigError([_issue(display, "", message)])
    data = load_yaml(read_text(path, display, MAX_CONFIG_BYTES, _MISSING_CONFIG), display)
    if not isinstance(data, dict):
        message = 'the config must be a YAML mapping with the key "version".'
        raise ConfigError([_issue(display, "", message)])
    version = data.get("version")
    if type(version) is int and version != CONFIG_VERSION:
        message = (
            f"unsupported config version {version}; this evalpin reads version {CONFIG_VERSION}"
        )
        raise ConfigError([_issue(display, "version", message)])
    try:
        config = Config.model_validate(data, context=_LOADER_REPORTS)
    except ValidationError as exc:
        raise ConfigError([_schema_issue(display, err) for err in exc.errors()]) from exc
    loaded = LoadedConfig(file=path, root=path.parent, config=config)
    seen_names: set[str] = set()
    checks = [
        _check_suite(loaded, display, i, suite, seen_names) for i, suite in enumerate(config.suites)
    ]
    _check_patterns(display, config, checks)
    issues = _check_providers(config, display)
    if not config.suites:
        issues.append(_issue(display, "suites", "the list is empty. Add at least one suite."))
    return loaded, issues, checks


def load_config(path: Path) -> LoadedConfig:
    """Load and check a config file. Raise ``ConfigError`` with all the issues found."""
    loaded, provider_issues, checks = _load_checked(path)
    issues = provider_issues + [issue for check in checks for issue in check.issues]
    if issues:
        raise ConfigError(issues)
    return loaded


class Case(_Model):
    """One case of a cases file."""

    id: str = Field(pattern=CASE_ID_PATTERN)
    vars: dict[str, JsonValue]
    expected: str | None = None


class PromptMessage(_Model):
    """One message of a prompt template. ``content`` is a Jinja template."""

    role: Literal["system", "user", "assistant"]
    content: str


class PromptTemplate(_Model):
    """The content of a prompt template file."""

    messages: list[PromptMessage] = Field(min_length=1)


def load_prompt(path: Path, display: str) -> PromptTemplate:
    """Load a prompt template file. Raise ``ConfigError`` with all the issues found."""
    data = load_yaml(read_text(path, display, MAX_PROMPT_BYTES), display)
    try:
        return PromptTemplate.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(
            [
                _issue(display, format_loc(err["loc"]), _problem(PromptTemplate, err))
                for err in exc.errors()
            ]
        ) from exc


class _DuplicateKeyError(Exception):
    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


class _BadConstantError(Exception):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKeyError(key)
        result[key] = value
    return result


def _reject_constant(name: str) -> object:
    raise _BadConstantError(name)


def _parse_finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise _BadConstantError(text)
    return value


def _has_lone_surrogate(value: object) -> bool:
    """Return True when a string of the parsed JSON (key or value) holds U+D800..U+DFFF."""
    if isinstance(value, str):
        return any("\ud800" <= ch <= "\udfff" for ch in value)
    if isinstance(value, list):
        return any(_has_lone_surrogate(item) for item in value)
    if isinstance(value, dict):
        return any(_has_lone_surrogate(k) or _has_lone_surrogate(v) for k, v in value.items())
    return False


# A JSON string (also one with no end), or one bracket. Each character is read one time.
_STRING_OR_BRACKET: Final = re.compile(r'"(?:[^"\\]++|\\.)*+"?|[\[\]{}]', re.DOTALL)


def _is_too_deep(line: str) -> bool:
    """Return True if the line has more than ``MAX_DEPTH`` nested objects and arrays.

    The limit of the JSON parser differs between Python versions. This check runs before the
    parser, so the same file gives the same result in each version.
    """
    if line.count("[") + line.count("{") <= MAX_DEPTH:
        return False
    depth = 0
    for match in _STRING_OR_BRACKET.finditer(line):
        token = match.group()
        if token in ("[", "{"):
            depth += 1
            if depth > MAX_DEPTH:
                return True
        elif token in ("]", "}"):
            depth -= 1
    return False


def _parse_case_line(line: str, n: int) -> tuple[Case | None, list[ConfigIssue]]:
    """Parse one non-blank line of a cases file. Return the case, or the issues of the line."""
    where = f"line {n}"
    if _is_too_deep(line):
        message = f"the line is nested too deeply. Use at most {MAX_DEPTH} nested levels."
        return None, [ConfigIssue(file="", path=where, problem=message)]
    try:
        obj = json.loads(
            line,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
            parse_float=_parse_finite_float,
        )
    except json.JSONDecodeError as exc:
        message = (
            f"not valid JSON: {exc.msg} (column {exc.colno}). Write one JSON object on each line."
        )
        return None, [ConfigIssue(file="", path=where, problem=message)]
    except _DuplicateKeyError as exc:
        message = f"duplicate key {_quote(exc.key)}. Use each key once."
        return None, [ConfigIssue(file="", path=where, problem=message)]
    except _BadConstantError as exc:
        message = f"{_quote(exc.name)} is not valid JSON. Write a finite number."
        return None, [ConfigIssue(file="", path=where, problem=message)]
    except RecursionError:
        message = "the line is nested too deeply. Use fewer nested levels."
        return None, [ConfigIssue(file="", path=where, problem=message)]
    except ValueError:
        message = "the line has a number that is too large. Write a smaller number."
        return None, [ConfigIssue(file="", path=where, problem=message)]
    if _has_lone_surrogate(obj):
        message = (
            "the line has a lone surrogate (an escape such as \\ud800). Write valid Unicode text."
        )
        return None, [ConfigIssue(file="", path=where, problem=message)]
    if not isinstance(obj, dict):
        message = "a case must be a JSON object."
        return None, [ConfigIssue(file="", path=where, problem=message)]
    try:
        return Case.model_validate(obj), []
    except ValidationError as exc:
        issues = []
        for err in exc.errors():
            loc = format_loc(err["loc"])
            path = f"{where}: {loc}" if loc else where
            issues.append(_issue("", path, _problem(Case, err)))
        return None, issues


def load_cases(
    path: Path,
    display: str,
    *,
    require_expected: bool,
    grader_type: str = "exact",
    refuse_empty_expected: bool = False,
) -> tuple[Case, ...]:
    """Load a cases file (one JSON object on each line). Raise ``ConfigError`` with all issues.

    ``grader_type`` is the grader that needs ``expected``. Only the error text uses it.
    ``refuse_empty_expected`` is for a suite with a ``contains`` grader: an empty text is in
    every output, so the case could never fail.
    """
    text = read_text(path, display, MAX_CASES_BYTES)
    issues: list[ConfigIssue] = []
    cases: list[Case] = []
    first_id_lines: dict[str, int] = {}
    for n, raw in enumerate(text.split("\n"), start=1):
        line = raw.removesuffix("\r")
        if not line.strip(" \t\r"):
            continue
        case, line_issues = _parse_case_line(line, n)
        issues.extend(
            ConfigIssue(file=display, path=issue.path, problem=issue.problem)
            for issue in line_issues
        )
        if case is None:
            continue
        if _RESERVED_NAME.match(case.id):
            issues.append(_issue(display, f"line {n}", _reserved_problem(case.id)))
        id_key = case.id.lower()
        first_line = first_id_lines.get(id_key)
        if first_line is not None:
            message = (
                f"duplicate id {_quote(case.id)}, first used in line {first_line}. Use a unique id."
            )
            issues.append(ConfigIssue(file=display, path=f"line {n}: id", problem=message))
        else:
            first_id_lines[id_key] = n
        if require_expected and case.expected is None:
            message = (
                f'case {_quote(case.id)} has no "expected". The {grader_type} grader needs it.'
            )
            issues.append(ConfigIssue(file=display, path=f"line {n}: expected", problem=message))
        if refuse_empty_expected and case.expected == "":
            message = (
                f'case {_quote(case.id)} has an empty "expected". Every output contains an empty '
                "text, so the contains grader always gives 1. Write the text to find."
            )
            issues.append(ConfigIssue(file=display, path=f"line {n}: expected", problem=message))
        cases.append(case)
    if not issues and not cases:
        message = "the file has no cases. Add at least one case."
        issues.append(ConfigIssue(file=display, path="", problem=message))
    if issues:
        raise ConfigError(issues)
    return tuple(cases)


@dataclass(frozen=True, slots=True)
class SuiteFiles:
    """A suite with its prompt template and its cases."""

    suite: SuiteConfig
    prompt: PromptTemplate
    prompt_display: str
    cases: tuple[Case, ...]


@dataclass(frozen=True, slots=True)
class Project:
    """A valid config and the files of all its suites."""

    loaded: LoadedConfig
    suites: tuple[SuiteFiles, ...]


def _select_suites(config: Config, wanted: Sequence[str]) -> frozenset[str]:
    """Return the names to load: all suites if ``wanted`` is empty."""
    names = [suite.name for suite in config.suites]
    if not names:  # the empty list is a config issue, and that message is the useful one
        return frozenset()
    for name in wanted:
        if name not in names:
            raise CliUsageError(
                f"unknown suite {_quote(name)}", fix=f"Use one of: {', '.join(names)}."
            )
    return frozenset(wanted or names)


def load_project(
    path: Path,
    *,
    suites: Sequence[str] = (),
    on_config: Callable[[LoadedConfig], None] | None = None,
) -> Project:
    """Load the config, then the prompt and the cases of each suite. Collect all issues.

    The rules of the config file apply to every suite. ``suites`` selects the suites whose
    files are read. Empty means all. The result is always in config order. ``on_config`` gets the
    config as soon as its paths are known, before evalpin reads another file.
    """
    loaded, issues, checks = _load_checked(path)
    if on_config is not None:
        on_config(loaded)
    selected = _select_suites(loaded.config, suites)
    files: list[SuiteFiles] = []
    for suite, check in zip(loaded.config.suites, checks, strict=True):
        issues.extend(check.issues)
        if not check.files_ok or suite.name not in selected:
            continue
        need_expected = [g.type for g in suite.graders if g.type in _NEED_EXPECTED]
        prompt_display = one_line(suite.prompt)
        prompt: PromptTemplate | None = None
        cases: tuple[Case, ...] = ()
        try:
            prompt = load_prompt(loaded.resolve(suite.prompt), prompt_display)
        except ConfigError as exc:
            issues.extend(exc.issues)
        try:
            cases = load_cases(
                loaded.resolve(suite.cases),
                one_line(suite.cases),
                require_expected=bool(need_expected),
                grader_type=need_expected[0] if need_expected else "",
                refuse_empty_expected="contains" in need_expected,
            )
        except ConfigError as exc:
            issues.extend(exc.issues)
        if prompt is not None and cases:
            files.append(SuiteFiles(suite, prompt, prompt_display, cases))
    if issues:
        raise ConfigError(issues)
    return Project(loaded=loaded, suites=tuple(files))
