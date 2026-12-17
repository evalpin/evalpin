"""Config loader for ``evalpin.yaml`` with minimal validation (contract C1, EG-018).

The loader reads the file, parses the YAML, checks the schema with pydantic, and then
checks a few rules that involve more than one field. Every problem becomes a
``ConfigIssue``. ``load_config`` raises one ``ConfigError`` that holds all the issues.
"""

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Annotated, ClassVar, Final, Literal

import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    ValidationError,
)
from pydantic_core import PydanticCustomError

CONFIG_VERSION: Final = 1
PROVIDER_ID_PATTERN: Final = r"^[a-z][a-z0-9_-]{0,39}$"
SUITE_NAME_PATTERN: Final = r"^[a-z][a-z0-9-]{0,39}$"
GRADER_ID_PATTERN: Final = r"^[a-z][a-z0-9-]{0,39}$"
DEFAULT_FAKE_REPLY: Final = "fake reply"
DEFAULT_MAX_CALLS: Final = 1000
DEFAULT_TIMEOUT_S: Final = 60

_PROVIDER_TAGS: Final = frozenset({"fake", "openai-compatible"})


@dataclass(frozen=True, slots=True)
class ConfigIssue:
    """One problem in a config file."""

    file: str
    path: str
    problem: str

    def render(self) -> str:
        """Return the issue as one line of text for the user."""
        if self.path:
            return f"error: {self.file}: {self.path}: {self.problem}"
        return f"error: {self.file}: {self.problem}"


class ConfigError(Exception):
    """Raised when the config file is not valid. It holds one or more issues."""

    exit_code: ClassVar[int] = 2
    issues: tuple[ConfigIssue, ...]

    def __init__(self, issues: Sequence[ConfigIssue]) -> None:
        if not issues:
            raise ValueError("ConfigError needs at least one issue")
        super().__init__(tuple(issues))
        self.issues = tuple(issues)

    def lines(self) -> list[str]:
        """Return the rendered issues, in order."""
        return [issue.render() for issue in self.issues]

    def __str__(self) -> str:
        return "\n".join(self.lines())


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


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
    timeout_s: float = Field(default=DEFAULT_TIMEOUT_S, gt=0, allow_inf_nan=False)


class Gate(_Model):
    """Pass rules for a metric."""

    min: float | None = Field(default=None, ge=0, le=1)
    max_drop: float | None = Field(default=None, ge=0, le=1)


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


GraderConfig = ExactGraderConfig


class SuiteConfig(_Model):
    """A suite: a prompt, a cases file, a model, and graders."""

    name: str = Field(pattern=SUITE_NAME_PATTERN)
    provider: str
    model: str
    params: dict[str, JsonValue] = {}
    prompt: str
    cases: str
    graders: list[GraderConfig]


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


def read_text(path: Path, display: str) -> str:
    """Read a UTF-8 file (a BOM is accepted). Raise ``ConfigError`` if it cannot be read."""
    try:
        return path.read_bytes().decode("utf-8-sig")
    except IsADirectoryError as exc:
        message = "the path is a directory, not a file. Check the path of the config file."
        raise ConfigError([ConfigIssue(display, "", message)]) from exc
    except (FileNotFoundError, NotADirectoryError) as exc:
        message = "the file does not exist. Check the path of the config file."
        raise ConfigError([ConfigIssue(display, "", message)]) from exc
    except OSError as exc:
        message = f"the file cannot be read ({exc.strerror}). Check the permissions of the file."
        raise ConfigError([ConfigIssue(display, "", message)]) from exc
    except UnicodeDecodeError as exc:
        message = "the file is not valid UTF-8. Save the file as UTF-8."
        raise ConfigError([ConfigIssue(display, "", message)]) from exc


def load_yaml(text: str, display: str) -> object:
    """Parse YAML text. Raise ``ConfigError`` for a syntax error."""
    try:
        return yaml.load(text, Loader=yaml.SafeLoader)  # SafeLoader: no Python objects
    except yaml.YAMLError as exc:
        if isinstance(exc, yaml.MarkedYAMLError) and exc.problem_mark is not None:
            mark = exc.problem_mark
            detail = f"line {mark.line + 1}, column {mark.column + 1}: {exc.problem}"
        else:
            detail = str(exc).splitlines()[0] if str(exc) else "unknown error"
        message = f"the file is not valid YAML: {detail}. Correct the YAML syntax."
        raise ConfigError([ConfigIssue(display, "", message)]) from exc
    except RecursionError as exc:
        message = "the file is nested too deeply. Use fewer nested levels."
        raise ConfigError([ConfigIssue(display, "", message)]) from exc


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
        text = str(element)
        parts.append(text if not parts else f".{text}")
    return "".join(parts)


def _quote(text: str) -> str:
    """Quote user text on one line: control characters become escapes."""
    return json.dumps(text, ensure_ascii=False)


def _check_suites(loaded: LoadedConfig, display: str) -> list[ConfigIssue]:
    config = loaded.config
    issues: list[ConfigIssue] = []
    seen_names: set[str] = set()
    for i, suite in enumerate(config.suites):
        if suite.name in seen_names:
            message = f"duplicate name {_quote(suite.name)}. Use a unique name."
            issues.append(ConfigIssue(display, f"suites[{i}].name", message))
        seen_names.add(suite.name)
        if suite.provider not in config.providers:
            message = f'unknown provider {_quote(suite.provider)}. Use a key of "providers".'
            issues.append(ConfigIssue(display, f"suites[{i}].provider", message))
        seen_ids: set[str] = set()
        for j, grader in enumerate(suite.graders):
            if grader.id in seen_ids:
                message = f"duplicate id {_quote(grader.id)}. Use a unique id."
                issues.append(ConfigIssue(display, f"suites[{i}].graders[{j}].id", message))
            seen_ids.add(grader.id)
        for field, relative in (("prompt", suite.prompt), ("cases", suite.cases)):
            target = loaded.resolve(relative)
            try:
                found = target.exists()
                is_file = found and target.is_file()
            except OSError:
                found = is_file = False
            if is_file:
                continue
            if found:
                message = f"{_quote(relative)} is not a file. Use the path of a file."
            else:
                message = (
                    f"file {_quote(relative)} does not exist. Create the file or correct the path."
                )
            issues.append(ConfigIssue(display, f"suites[{i}].{field}", message))
    return issues


def load_config(path: Path) -> LoadedConfig:
    """Load and check a config file. Raise ``ConfigError`` with all the issues found."""
    display = str(path)
    data = load_yaml(read_text(path, display), display)
    if not isinstance(data, dict):
        message = 'the config must be a YAML mapping with the key "version".'
        raise ConfigError([ConfigIssue(display, "", message)])
    version = data.get("version")
    if type(version) is int and version != CONFIG_VERSION:
        message = (
            f"unsupported config version {version}; this evalpin reads version {CONFIG_VERSION}"
        )
        raise ConfigError([ConfigIssue(display, "version", message)])
    try:
        config = Config.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(
            [ConfigIssue(display, format_loc(err["loc"]), err["msg"]) for err in exc.errors()]
        ) from exc
    loaded = LoadedConfig(file=path, root=path.parent, config=config)
    issues = _check_suites(loaded, display)
    if issues:
        raise ConfigError(issues)
    return loaded


CASE_ID_PATTERN: Final = r"^[a-z0-9][a-z0-9_-]{0,79}$"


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
    data = load_yaml(read_text(path, display), display)
    try:
        return PromptTemplate.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(
            [
                ConfigIssue(file=display, path=format_loc(err["loc"]), problem=err["msg"])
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


def _parse_case_line(line: str, n: int) -> tuple[Case | None, list[ConfigIssue]]:
    """Parse one non-blank line of a cases file. Return the case, or the issues of the line."""
    where = f"line {n}"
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
            issues.append(ConfigIssue(file="", path=path, problem=err["msg"]))
        return None, issues


def load_cases(path: Path, display: str, *, require_expected: bool) -> tuple[Case, ...]:
    """Load a cases file (one JSON object on each line). Raise ``ConfigError`` with all issues."""
    text = read_text(path, display)
    issues: list[ConfigIssue] = []
    cases: list[Case] = []
    seen_ids: set[str] = set()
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
        if case.id.lower() in seen_ids:
            message = f"duplicate id {_quote(case.id)}. Use a unique id."
            issues.append(ConfigIssue(file=display, path=f"line {n}: id", problem=message))
        seen_ids.add(case.id.lower())
        if require_expected and case.expected is None:
            message = f'case {_quote(case.id)} has no "expected". The exact grader needs it.'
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


def load_project(path: Path) -> Project:
    """Load the config, then the prompt and the cases of each suite. Collect all issues."""
    loaded = load_config(path)
    issues: list[ConfigIssue] = []
    suites: list[SuiteFiles] = []
    for suite in loaded.config.suites:
        needs_expected = any(grader.type == "exact" for grader in suite.graders)
        prompt: PromptTemplate | None = None
        cases: tuple[Case, ...] = ()
        try:
            prompt = load_prompt(loaded.resolve(suite.prompt), suite.prompt)
        except ConfigError as exc:
            issues.extend(exc.issues)
        try:
            cases = load_cases(
                loaded.resolve(suite.cases), suite.cases, require_expected=needs_expected
            )
        except ConfigError as exc:
            issues.extend(exc.issues)
        if prompt is not None and cases:
            suites.append(SuiteFiles(suite, prompt, suite.prompt, cases))
    if issues:
        raise ConfigError(issues)
    return Project(loaded=loaded, suites=tuple(suites))
