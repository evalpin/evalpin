"""The config, the prompts, and the cases: the typed models, and the rules that no type can state.

A rule is a generator of ``Problem``: the field, and a text with the fix. ``load_project`` runs all
rules, and raises one ``ConfigError`` with all problems.
"""

import difflib
import json
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Final, Literal, get_args, get_origin

from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    JsonValue,
    StringConstraints,
    ValidationError,
)
from pydantic_core import ErrorDetails, PydanticCustomError

from evalpin import regex_process
from evalpin.errors import CliUsageError, ConfigError, ConfigIssue
from evalpin.paths import leaves_checkout
from evalpin.strict_json import (
    LONE_SURROGATE,
    BadNumberError,
    DuplicateKeyError,
    Model,
    loads,
    require_int,
)
from evalpin.strict_yaml import MAX_DEPTH, YamlError, load_yaml
from evalpin.text import MIB, one_line, quote
from evalpin.urls import base_url_problem, is_loopback_host, scheme_and_host

CONFIG_VERSION: Final = 1
PROVIDER_ID_PATTERN: Final = r"^[a-z][a-z0-9_-]{0,39}$"
SUITE_NAME_PATTERN: Final = r"^[a-z][a-z0-9-]{0,39}$"
GRADER_ID_PATTERN: Final = SUITE_NAME_PATTERN
CASE_ID_PATTERN: Final = r"^[a-z0-9][a-z0-9_-]{0,79}$"
NOT_EMPTY_PATTERN: Final = r"\S"
DEFAULT_FAKE_REPLY: Final = "fake reply"
DEFAULT_MAX_CALLS: Final = 1000
DEFAULT_RETRIES: Final = 3
DEFAULT_TIMEOUT_S: Final = 60
# A socket counts its timeout in milliseconds in 32 bits. A larger value is an OverflowError.
MAX_TIMEOUT_S: Final = 2_147_483
MAX_PATTERN_LENGTH: Final = 200
MAX_CONFIG_BYTES: Final = MIB
MAX_PROMPT_BYTES: Final = MIB
MAX_CASES_BYTES: Final = 16 * MIB

type Problem = tuple[str, str]
type Problems = Iterator[Problem]

# ---------------------------------------------------------------- the config


def _to_decimal(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise PydanticCustomError("decimal_type", "Input should be a valid number")
    return Decimal(str(value))


Money = Annotated[Decimal, BeforeValidator(_to_decimal), Field(allow_inf_nan=False)]
NotEmpty = Annotated[str, StringConstraints(pattern=NOT_EMPTY_PATTERN)]
ProviderId = Annotated[str, StringConstraints(pattern=PROVIDER_ID_PATTERN)]
SuiteName = Annotated[str, StringConstraints(pattern=SUITE_NAME_PATTERN)]
GraderId = Annotated[str, StringConstraints(pattern=GRADER_ID_PATTERN)]
Share = Annotated[float, Field(ge=0, le=1)]


class FakeRule(Model):
    """A prompt that contains ``match`` gets ``reply``."""

    match: str
    reply: str


class FakeProviderConfig(Model):
    """A provider that makes no network calls."""

    type: Literal["fake"]
    rules: list[FakeRule] = Field(default_factory=list)
    default_reply: str = DEFAULT_FAKE_REPLY


class ModelPrice(Model):
    """USD per 1M tokens."""

    input_per_mtok: Money = Field(ge=0)
    output_per_mtok: Money = Field(ge=0)


class OpenAICompatibleProviderConfig(Model):
    """A provider with an OpenAI-compatible HTTP API."""

    type: Literal["openai-compatible"]
    base_url: str
    api_key_env: str
    prices: dict[str, ModelPrice] = Field(default_factory=dict)


ProviderConfig = Annotated[
    FakeProviderConfig | OpenAICompatibleProviderConfig, Field(discriminator="type")
]


class LiveConfig(Model):
    """Limits for live runs."""

    max_cost_usd: Money | None = Field(default=None, gt=0)
    max_calls: int = Field(default=DEFAULT_MAX_CALLS, ge=1)
    retries: int = Field(default=DEFAULT_RETRIES, ge=0, le=10)
    timeout_s: float = Field(default=DEFAULT_TIMEOUT_S, gt=0, le=MAX_TIMEOUT_S, allow_inf_nan=False)


class Gate(Model):
    """Pass rules for a metric. Each value is a multiple of 0.0001, the unit of a score."""

    min: Share | None = None
    max_drop: Share | None = None
    max: Share | None = None


class _Grader(Model):
    id: GraderId
    gate: Gate | None = None


class ExactOptions(Model):
    """Options of the ``exact`` grader."""

    strip: bool = True
    casefold: bool = False
    collapse_whitespace: bool = False


class ExactGraderConfig(_Grader):
    """The reply is equal to ``expected``."""

    type: Literal["exact"]
    options: ExactOptions = ExactOptions()


class ContainsOptions(Model):
    """Options of the ``contains`` grader."""

    casefold: bool = False


class ContainsGraderConfig(_Grader):
    """The reply contains ``expected``."""

    type: Literal["contains"]
    options: ContainsOptions = ContainsOptions()


class RegexOptions(Model):
    """Options of the ``regex`` grader."""

    pattern: str
    mode: Literal["search", "fullmatch"] = "search"
    flags: list[Literal["ignorecase", "multiline", "dotall"]] = Field(default_factory=list)


class RegexGraderConfig(_Grader):
    """The reply matches a pattern."""

    type: Literal["regex"]
    options: RegexOptions


class LlmRubricOptions(Model):
    """Options of the ``llm-rubric`` grader."""

    rubric: NotEmpty
    scale: int = Field(default=5, ge=2, le=10)
    pass_at: int | None = Field(default=None, ge=2, le=10)


class LlmRubricGraderConfig(_Grader):
    """A second model, the judge, grades each reply.

    The judge has no default. With the model of the suite as default, a new model of the suite would
    also be a new judge.
    """

    type: Literal["llm-rubric"]
    provider: str
    model: NotEmpty
    params: dict[str, JsonValue] = Field(default_factory=dict)
    options: LlmRubricOptions


type DeterministicGraderConfig = ExactGraderConfig | ContainsGraderConfig | RegexGraderConfig
GraderConfig = Annotated[
    ExactGraderConfig | ContainsGraderConfig | RegexGraderConfig | LlmRubricGraderConfig,
    Field(discriminator="type"),
]


class SuiteConfig(Model):
    """A prompt, a cases file, a model, and graders."""

    name: SuiteName
    provider: str
    model: str
    params: dict[str, JsonValue] = Field(default_factory=dict)
    prompt: str
    cases: str
    graders: list[GraderConfig]

    @property
    def judges(self) -> tuple[LlmRubricGraderConfig, ...]:
        """Return the graders that need a model call for each case."""
        return tuple(g for g in self.graders if isinstance(g, LlmRubricGraderConfig))


class Config(Model):
    """The full content of ``evalpin.yaml``."""

    version: Annotated[Literal[1], BeforeValidator(require_int)]
    providers: dict[ProviderId, ProviderConfig]
    live: LiveConfig = LiveConfig()
    suites: list[SuiteConfig]


class Case(Model):
    """One case of a cases file."""

    id: str = Field(pattern=CASE_ID_PATTERN)
    vars: dict[str, JsonValue]
    expected: str | None = None


class PromptMessage(Model):
    """One message of a prompt template. ``content`` is a Jinja template."""

    role: Literal["system", "user", "assistant"]
    content: str


class PromptTemplate(Model):
    """The content of a prompt template file."""

    messages: list[PromptMessage] = Field(min_length=1)


@dataclass(frozen=True, slots=True)
class LoadedConfig:
    """A valid config and the place it came from."""

    file: Path
    root: Path
    config: Config

    def resolve(self, relative: str) -> Path:
        """Return a path from the config, relative to the config directory."""
        return self.root / relative


@dataclass(frozen=True, slots=True)
class SuiteFiles:
    """A suite with its prompt template and its cases."""

    suite: SuiteConfig
    prompt: PromptTemplate
    prompt_display: str
    cases: tuple[Case, ...]


@dataclass(frozen=True, slots=True)
class Project:
    """A valid config and the files of the selected suites."""

    loaded: LoadedConfig
    suites: tuple[SuiteFiles, ...]


# ---------------------------------------------------------------- schema errors in words

_TAGS: Final = frozenset({"fake", "openai-compatible", "exact", "contains", "regex", "llm-rubric"})
_NAME_RULE: Final = "Use only a to z, 0 to 9, {} (no capital letters), {} characters at most. {}"
_PATTERN_RULES: Final = {
    PROVIDER_ID_PATTERN: _NAME_RULE.format('"_", and "-"', 40, "Start with a letter."),
    SUITE_NAME_PATTERN: _NAME_RULE.format('and "-"', 40, "Start with a letter."),
    CASE_ID_PATTERN: _NAME_RULE.format('"_", and "-"', 80, "Start with a letter or a digit."),
    NOT_EMPTY_PATTERN: "the text is empty. Write a text.",
}


def format_loc(loc: Sequence[int | str]) -> str:
    """Convert a pydantic error location to a field path such as ``suites[0].name``."""
    return "".join(
        f"[{part}]" if isinstance(part, int) else f".{part}"
        for k, part in enumerate(loc)
        # The value of ``type`` is in the location of a union.
        if part != "[key]"
        and not (k >= 2 and loc[k - 2] in ("providers", "graders") and part in _TAGS)
    ).removeprefix(".")


def _keys_at(kind: Any, loc: Sequence[int | str]) -> list[str]:  # noqa: ANN401 - a type
    """Return the valid keys at a pydantic error location. ``kind`` is a type of the models above."""
    origin, args = get_origin(kind), get_args(kind)
    if origin in (list, dict):  # this part of the location is an index or a key
        return _keys_at(args[-1], loc[1:])
    if origin is Annotated or type(None) in args:
        return _keys_at(args[0], loc)
    if args:  # a union of models: this part of the location is the value of ``type``
        members = [m for m in args if loc[0] in get_args(m.model_fields["type"].annotation)]
        return _keys_at(members[0], loc[1:])
    fields = kind.model_fields
    return _keys_at(fields[loc[0]].annotation, loc[1:]) if loc else list(fields)


def _schema_problem(model: type[BaseModel], err: ErrorDetails) -> Problem:
    path, problem = format_loc(err["loc"]), err["msg"]
    match err["type"]:
        case "string_pattern_mismatch":
            problem = _PATTERN_RULES.get(err["ctx"]["pattern"], problem)
        case "extra_forbidden":
            *parent, key = err["loc"]
            near = difflib.get_close_matches(str(key).lower(), _keys_at(model, parent), n=1)
            problem += f"; did you mean `{near[0]}`?" if near else ""
        case "union_tag_invalid" if err["loc"][-2:-1] == ("graders",):
            path += ".type"
            problem = "Input should be 'exact', 'contains', 'regex' or 'llm-rubric'"
        case "union_tag_not_found" if err["loc"][-2:-1] == ("graders",):
            path, problem = f"{path}.type", "Field required"
        case _:
            pass
    return path, problem


def _config_error(file: str, problems: Sequence[Problem]) -> ConfigError:
    return ConfigError(
        [ConfigIssue(file, one_line(path), one_line(text)) for path, text in problems]
    )


def _validated[M: BaseModel](model: type[M], data: object, file: str) -> M:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        problems = [_schema_problem(model, err) for err in exc.errors()]
        raise _config_error(file, problems) from exc


# ---------------------------------------------------------------- the files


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
        if len(data) <= limit:
            return data.decode("utf-8-sig")
        cause, problem = None, f"the file is larger than {limit // MIB} MiB. Use a smaller file."
    except (OSError, UnicodeDecodeError) as exc:
        cause = exc
        match exc:
            case IsADirectoryError():
                problem = "the path is a directory, not a file. Check the path of the config file."
            case FileNotFoundError() | NotADirectoryError():
                problem = f"the file does not exist. {missing}"
            case OSError():
                problem = (
                    f"the file cannot be read ({exc.strerror}). Check the permissions of the file."
                )
            case _:
                problem = "the file is not valid UTF-8. Save the file as UTF-8."
    raise ConfigError([ConfigIssue(display, "", problem)]) from cause


def _read_yaml(path: Path, display: str, limit: int, missing: str | None = None) -> object:
    text = read_text(path, display, limit, *([missing] if missing else []))
    try:
        return load_yaml(text)
    except YamlError as exc:
        raise _config_error(display, [("", str(exc))]) from None


def load_prompt(path: Path, display: str) -> PromptTemplate:
    """Load a prompt template file. Raise ``ConfigError`` with all the problems found."""
    return _validated(PromptTemplate, _read_yaml(path, display, MAX_PROMPT_BYTES), display)


# A JSON string (also one with no end), or one bracket. Each character is read one time.
_STRING_OR_BRACKET: Final = re.compile(r'"(?:[^"\\]++|\\.)*+"?|[\[\]{}]', re.DOTALL)
_TOO_DEEP: Final = f"the line is nested too deeply. Use at most {MAX_DEPTH} nested levels."


def _is_too_deep(line: str) -> bool:
    """Look before the parse: the limit of the JSON parser differs between Python versions."""
    if line.count("[") + line.count("{") <= MAX_DEPTH:
        return False
    depth = 0
    for token in _STRING_OR_BRACKET.findall(line):
        depth += {"[": 1, "{": 1, "]": -1, "}": -1}.get(token, 0)
        if depth > MAX_DEPTH:
            return True
    return False


def _parse_case(line: str) -> dict[str, object] | str:
    """Return the object of a line of a cases file, or its problem."""
    if _is_too_deep(line):
        return _TOO_DEEP
    try:
        found = loads(line)
        if LONE_SURROGATE.search(json.dumps(found, ensure_ascii=False)):
            text = "the line has a lone surrogate (an escape such as \\ud800)."
            return f"{text} Write valid Unicode text."
    except json.JSONDecodeError as exc:
        text = f"not valid JSON: {exc.msg} (column {exc.colno})."
        return f"{text} Write one JSON object on each line."
    except DuplicateKeyError as exc:
        return f"duplicate key {quote(exc.key)}. Use each key once."
    except BadNumberError as exc:
        return f"{quote(exc.text)} is not valid JSON. Write a finite number."
    except RecursionError:
        return _TOO_DEEP
    except ValueError:  # more digits than Python converts
        return "the line has a number that is too large. Write a smaller number."
    return found if isinstance(found, dict) else "a case must be a JSON object."


def _case_rules(case: Case, needs: Sequence[str], first_line: int | None) -> Problems:
    if _RESERVED_NAME.match(case.id):
        yield "", _reserved(case.id)
    if first_line is not None:
        text = f"duplicate id {quote(case.id)}, first used in line {first_line}."
        yield ": id", f"{text} Use a unique id."
    if needs and case.expected is None:
        yield (
            ": expected",
            f'case {quote(case.id)} has no "expected". The {needs[0]} grader needs it.',
        )
    if "contains" in needs and case.expected == "":
        text = (
            f'case {quote(case.id)} has an empty "expected". Every output contains an empty text, '
            "so the contains grader always gives 1. Write the text to find."
        )
        yield ": expected", text


def load_cases(path: Path, display: str, needs: Sequence[str] = ()) -> tuple[Case, ...]:
    """Load a cases file (one JSON object on each line). Raise ``ConfigError`` with all problems.

    ``needs`` has the types of the graders that compare a reply with ``expected``.
    """
    problems: list[Problem] = []
    cases: list[Case] = []
    first_lines: dict[str, int] = {}
    for n, line in enumerate(read_text(path, display, MAX_CASES_BYTES).split("\n"), start=1):
        if not line.strip(" \t\r"):
            continue
        found = _parse_case(line.removesuffix("\r"))
        if isinstance(found, str):
            problems.append((f"line {n}", found))
            continue
        try:
            case = Case.model_validate(found)
        except ValidationError as exc:
            for loc, text in (_schema_problem(Case, err) for err in exc.errors()):
                problems.append((f"line {n}: {loc}", text))
            continue
        rules = _case_rules(case, needs, first_lines.get(case.id.lower()))
        problems += [(f"line {n}{field}", text) for field, text in rules]
        first_lines.setdefault(case.id.lower(), n)
        cases.append(case)
    if not problems and not cases:
        problems = [("", "the file has no cases. Add at least one case.")]
    if problems:
        raise _config_error(display, problems)
    return tuple(cases)


# ---------------------------------------------------------------- rules of the config

_RESERVED_NAME: Final = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])$", re.IGNORECASE)
_ABSOLUTE: Final = re.compile(r"^([/\\]|[A-Za-z]:)")
_MAX_SAFE_INT: Final = 2**53 - 1
_PARAMS_SET_BY_EVALPIN: Final = frozenset({"model", "messages"})
# A provider can bill the last five at another rate or as extra units. The worst-case cost of a
# call does not cover that, so the spend cap would not hold.
_PARAMS_NOT_SUPPORTED: Final = frozenset(
    [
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
    ]
)
_PARAMS_NUMBER: Final = frozenset({"temperature", "top_p"})
_PARAMS_INTEGER: Final = frozenset({"max_tokens", "max_completion_tokens", "seed"})


def _reserved(name: str) -> str:
    return f"{quote(name)} is a reserved device name on Windows. Use another name."


def _ints(value: JsonValue) -> Iterator[int]:
    match value:
        case bool():
            return
        case int():
            yield value
        case list():
            for item in value:
                yield from _ints(item)
        case dict():
            yield from _ints(list(value.values()))
        case _:
            return


def _param_rules(params: Mapping[str, JsonValue]) -> Problems:
    for key, value in params.items():
        name = quote(key)
        number = not isinstance(value, bool) and isinstance(value, int | float)
        if key in _PARAMS_SET_BY_EVALPIN:
            yield key, f"the key {name} is not allowed in params. evalpin sets it."
        elif key in _PARAMS_NOT_SUPPORTED:
            yield key, f"the key {name} is not allowed in params. evalpin does not support it."
        elif key in _PARAMS_NUMBER and not number:
            yield key, f"{name} must be a number."
        elif key in _PARAMS_INTEGER and not (number and isinstance(value, int)):
            yield key, f"{name} must be an integer."
        elif any(abs(item) > _MAX_SAFE_INT for item in _ints(value)):
            limit = f"at most {_MAX_SAFE_INT} in absolute value"
            yield key, f"the integer is out of range ({limit})."


def _model_rules(
    config: Config, path: str, caller: SuiteConfig | LlmRubricGraderConfig
) -> Problems:
    """Check the provider and the params of a model call: of a suite, or of a judge."""
    if caller.provider not in config.providers:
        text = f'unknown provider {quote(caller.provider)}. Use a key of "providers".'
        yield f"{path}.provider", text
    for key, text in _param_rules(caller.params):
        yield f"{path}.params.{key}", text


def _gate_rules(gate: Gate) -> Problems:
    for name, value in gate:
        if isinstance(value, float) and (Decimal(repr(value)) * 10000) % 1:
            yield f".{name}", "use at most 4 decimal places."
    if gate.min is not None and gate.max is not None and gate.min > gate.max:
        yield "", "`min` is above `max`, so no score can pass. Correct one of them."


def _name_rules(names: Sequence[str], what: str) -> Problems:
    """Check the names of a list. The path is the index."""
    for i, name in enumerate(names):
        if name in names[:i]:
            yield f"[{i}].{what}", f"duplicate {what} {quote(name)}. Use a unique {what}."
        if _RESERVED_NAME.match(name):
            yield f"[{i}].{what}", _reserved(name)


def _provider_rules(config: Config) -> Problems:
    for name, provider in config.providers.items():
        if isinstance(provider, FakeProviderConfig):
            continue
        path = f"providers.{name}.base_url"
        if (problem := base_url_problem(provider.base_url)) is not None:
            yield path, problem
            continue
        scheme, host = scheme_and_host(provider.base_url)
        if scheme == "http" and not is_loopback_host(host):
            text = f'an "http" URL sends the API key in clear text to {quote(host)}.'
            yield path, f"{text} Use https, or a loopback host."


def _suite_rules(config: Config, i: int) -> Problems:
    suite, path = config.suites[i], f"suites[{i}]"
    yield from _model_rules(config, path, suite)
    for where, text in _name_rules([grader.id for grader in suite.graders], "id"):
        yield f"{path}.graders{where}", text
    for j, grader in enumerate(suite.graders):
        at = f"{path}.graders[{j}]"
        if isinstance(grader, LlmRubricGraderConfig):
            yield from _model_rules(config, at, grader)
            if (grader.options.pass_at or 0) > grader.options.scale:
                text = "`pass_at` is above `scale`, so no grade can pass. Correct one of them."
                yield f"{at}.options.pass_at", text
        if grader.gate is not None:
            for where, text in _gate_rules(grader.gate):
                yield f"{at}.gate{where}", text
    if not suite.graders:  # no score, so check could pass with the gate removed
        yield f"{path}.graders", "the list is empty. Add at least one grader."


def _path_problem(root: Path, relative: str) -> str | None:
    """Return the problem of a prompt or cases path of the config."""
    name = quote(relative)
    if _ABSOLUTE.match(relative):
        return f"{name} is an absolute path. Use a path relative to the config directory."
    if "\\" in relative:
        return f"{name} uses a backslash. Use / as the separator."
    if "\0" in relative:
        return f"{name} is not a valid path. Use a path inside the config directory."
    target = root / relative
    try:
        if not target.resolve().is_relative_to(root.resolve()):
            return f"{name} leaves the config directory. Use a path inside it."
    except (OSError, ValueError, RuntimeError):  # a loop of links, or a name with a bad character
        return f"{name} leaves the config directory. Use a path inside it."
    try:
        if target.is_file():
            return None
        if target.exists():
            return f"{name} is not a file. Use the path of a file."
    except OSError:  # for example, the name is too long
        pass
    return f"file {name} does not exist. Create the file or correct the path."


def _pattern_rules(config: Config) -> Problems:
    """Check each ``regex`` pattern. One process compiles all."""
    found: list[tuple[str, str, str]] = []
    for i, suite in enumerate(config.suites):
        for j, grader in enumerate(suite.graders):
            if not isinstance(grader, RegexGraderConfig):
                continue
            path, who = f"suites[{i}].graders[{j}].options.pattern", f"grader {quote(grader.id)}"
            pattern = grader.options.pattern
            if not pattern:
                text = "the pattern is empty, so it is in every reply. Write the pattern to find."
                yield path, f"{who}: {text}"
            elif len(pattern) > MAX_PATTERN_LENGTH:
                text = f"the pattern has more than {MAX_PATTERN_LENGTH} characters."
                yield path, f"{who}: {text} Use a shorter pattern."
            else:
                found.append((path, who, pattern))
    try:
        errors = regex_process.pattern_errors([pattern for *_, pattern in found]) if found else []
    except regex_process.RegexStoppedError as exc:
        path, who, _ = found[min(exc.done, len(found) - 1)]
        yield path, f"{who}: {exc.problem}. Use a simpler pattern."
        return
    for (path, who, _), error in zip(found, errors, strict=True):
        if error is not None:
            yield path, f"{who}: the pattern is not valid: {one_line(error)}. Correct the pattern."


# ---------------------------------------------------------------- the project


def _load_config(path: Path, display: str) -> LoadedConfig:
    if leaves_checkout(path):  # before the read: an error for a wrong file can show a part of it
        text = "the path has a symbolic link that leaves the git checkout."
        raise _config_error(display, [("", f"{text} Use a file in the checkout.")])
    missing = "Check the path of the config file, or make an example project with `evalpin init`."
    data = _read_yaml(path, display, MAX_CONFIG_BYTES, missing)
    if not isinstance(data, dict):
        text = 'the config must be a YAML mapping with the key "version".'
        raise _config_error(display, [("", text)])
    version = data.get("version")
    if type(version) is int and version != CONFIG_VERSION:
        text = f"unsupported config version {version}; this evalpin reads version {CONFIG_VERSION}"
        raise _config_error(display, [("version", text)])
    return LoadedConfig(path, path.parent, _validated(Config, data, display))


def _select_suites(config: Config, wanted: Sequence[str]) -> Sequence[str]:
    """Return the names to load: all suites if ``wanted`` is empty."""
    names = [suite.name for suite in config.suites]
    for name in wanted if names else ():  # the empty list is a problem of the config
        if name not in names:
            fix = f"Use one of: {', '.join(names)}."
            raise CliUsageError(f"unknown suite {quote(name)}", fix=fix)
    return wanted or names


def load_project(
    path: Path,
    *,
    suites: Sequence[str] = (),
    on_config: Callable[[LoadedConfig], None] | None = None,
) -> Project:
    """Load the config, then the prompt and the cases of each suite. Collect all problems.

    The rules of the config file apply to every suite. ``suites`` selects the suites whose
    files are read. Empty means all. The result is always in config order. ``on_config`` gets the
    config as soon as its paths are known, before evalpin reads another file.
    """
    display = one_line(path.as_posix())  # with "/" on Windows too, as in all messages
    loaded = _load_config(path, display)
    config = loaded.config
    if on_config is not None:
        on_config(loaded)
    selected = _select_suites(config, suites)
    problems = [*_provider_rules(config)]
    if not config.suites:
        problems.append(("suites", "the list is empty. Add at least one suite."))
    names = _name_rules([suite.name for suite in config.suites], "name")
    problems += [(f"suites{where}", text) for where, text in names]
    problems += _pattern_rules(config)
    issues: list[ConfigIssue] = []
    files: list[SuiteFiles] = []
    for i, suite in enumerate(config.suites):
        problems += _suite_rules(config, i)
        bad = [
            (f"suites[{i}].{field}", problem)
            for field, relative in (("prompt", suite.prompt), ("cases", suite.cases))
            if (problem := _path_problem(loaded.root, relative)) is not None
        ]
        problems += bad
        if bad or suite.name not in selected:
            continue
        needs = [g.type for g in suite.graders if g.type in ("exact", "contains")]
        prompt, display_prompt = None, one_line(suite.prompt)
        try:
            prompt = load_prompt(loaded.resolve(suite.prompt), display_prompt)
        except ConfigError as exc:
            issues += exc.issues
        try:
            cases = load_cases(loaded.resolve(suite.cases), one_line(suite.cases), needs)
        except ConfigError as exc:
            issues += exc.issues
            continue
        if prompt is not None:
            files.append(SuiteFiles(suite, prompt, display_prompt, cases))
    if problems:
        issues = [*_config_error(display, problems).issues, *issues]
    if issues:
        raise ConfigError(issues)
    return Project(loaded, tuple(files))
