"""Render the prompt template for each case in a sandbox and normalize the output (#7).

The rendered messages feed the request key. So the output must be the same on every run
and on every machine: the text is normalized to LF and NFC exactly once, here.
"""

import functools
import math
import unicodedata
from collections.abc import Callable, Iterator
from typing import Any, Final, NoReturn

import jinja2
from jinja2 import StrictUndefined
from jinja2.runtime import Context
from jinja2.sandbox import ImmutableSandboxedEnvironment

from evalpin.config import MIB, SuiteFiles, _quote
from evalpin.errors import ConfigError, ConfigIssue
from evalpin.messages import Message

MAX_MESSAGES_BYTES: Final = MIB  # all messages of one case
_MAX_NAMES: Final = 3  # names of cases in one error


def _check_printable(value: object) -> object:
    """Return a JSON-like value. Raise for any other object (the Jinja ``finalize`` hook).

    An undefined value passes: printing it raises ``UndefinedError`` with the better message.

    The repr of a Python object (a generator, a bound method) holds a memory address. The
    address would change the rendered text, and so the request key, on every run.
    """
    if isinstance(value, float) and not math.isfinite(value):
        message = (
            f"the template prints a number that is not finite ({value}); write a finite number"
        )
        raise ValueError(message)
    if value is None or isinstance(value, bool | int | float | str | jinja2.Undefined):
        return value
    if isinstance(value, list | tuple):
        for item in value:
            _check_printable(item)
        return value
    if isinstance(value, dict):
        for key, item in value.items():
            _check_printable(key)
            _check_printable(item)
        return value
    raise TypeError(_not_printable(value))


def _one_line(text: str) -> str:
    """Put an exception text on one line and remove the final period."""
    return " ".join(text.split()).rstrip(".")


def _reason(exc: Exception) -> str:
    """Return the cause of a failed template on one line. A ``MemoryError`` has no text."""
    if isinstance(exc, MemoryError):
        return "it needs too much memory"
    return _one_line(str(exc))


class _Opaque:
    """Stands in for a Python object that has a memory address in its repr.

    The address changes on every run, and so would the request key. ``finalize`` refuses
    such an object when a template prints it. But ``~``, ``format``, ``string`` and ``join``
    make text before ``finalize`` runs. So every conversion of this object to text raises.
    The slots start with an underscore, so the sandbox hides them from a template.
    """

    __slots__ = ("_value",)

    def __init__(self, value: Any) -> None:
        self._value = value

    def __repr__(self) -> str:
        raise TypeError(_not_printable(self))


class _Method(_Opaque):
    """A callable that a template reads. ``_Environment.call`` calls the real object."""

    __slots__ = ()

    def __call__(self, *_args: object, **_kwargs: object) -> NoReturn:
        # ``is callable`` needs this method. Only the sandbox may call the real object.
        message = "a template method can be called only in a template"
        raise TypeError(message)


class _Iterator(_Opaque):
    """The iterator that a filter such as ``map`` or ``reverse`` returns."""

    __slots__ = ()

    def __iter__(self) -> Iterator[Any]:
        items: Iterator[Any] = iter(self._value)
        return items


def _not_printable(value: object) -> str:
    real = value._value if isinstance(value, _Opaque) else value
    return (
        f"the template prints a Python object of type {type(real).__name__}; "
        "print a value instead, for example with |list or |join"
    )


def _hide_callable(value: Any) -> Any:
    """Wrap a callable. ``StrictUndefined`` is callable too. It must stay, so that it raises."""
    if callable(value) and not isinstance(value, jinja2.Undefined | _Method):
        return _Method(value)
    return value


def _hide_iterator(func: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a filter, so that an iterator it returns cannot become text.

    ``functools.wraps`` copies ``jinja_pass_arg``. Jinja reads it to pass the environment.
    """

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        result = func(*args, **kwargs)
        return _Iterator(result) if isinstance(result, Iterator) else result

    return wrapper


class _Environment(ImmutableSandboxedEnvironment):
    """The sandbox, without a way to put a memory address into the text."""

    def getattr(self, obj: Any, attribute: str) -> Any:
        return _hide_callable(super().getattr(obj, attribute))

    def getitem(self, obj: Any, argument: Any) -> Any:
        return _hide_callable(super().getitem(obj, argument))

    def call(self, context: Context, obj: Any, /, *args: Any, **kwargs: Any) -> Any:
        # The sandbox must check the real object.
        real = obj._value if isinstance(obj, _Method) else obj
        return super().call(context, real, *args, **kwargs)


def make_environment() -> ImmutableSandboxedEnvironment:
    """Return the Jinja environment for all prompt templates (one place to harden it).

    ``newline_sequence`` is set to LF. Jinja turns CR and CRLF in the template text into LF.
    A lone CR survives only through a case var.
    ``finalize`` accepts only JSON-like values, so that the output never holds an object
    address.
    """
    env = _Environment(
        loader=None,
        undefined=StrictUndefined,
        autoescape=False,
        keep_trailing_newline=True,
        trim_blocks=False,
        lstrip_blocks=False,
        newline_sequence="\n",
        finalize=_check_printable,
    )
    # ``random`` gives a different text on each run, so the request key would change.
    # ``lipsum``, ``cycler`` and ``joiner`` are not needed.
    del env.filters["random"]
    for name in ("lipsum", "cycler", "joiner"):
        del env.globals[name]
    # ``range`` is a function of the sandbox, with an address in its repr.
    env.globals = {name: _hide_callable(value) for name, value in env.globals.items()}
    env.filters = {name: _hide_iterator(func) for name, func in env.filters.items()}
    return env


def normalize(text: str) -> str:
    """Convert CRLF to LF, then convert to NFC. The result is stable.

    CR characters right before an LF are removed with it. This makes the function
    idempotent. The request-key acceptance criterion "canonical JSON is idempotent" needs
    this, because a single replace turns ``"\\r\\r\\n"`` into ``"\\r\\n"``. A lone CR (not
    before an LF) stays.

    The step is linear: a split on LF, then ``rstrip`` of CR on each part but the last. A
    regular expression such as ``\\r+\\n`` is quadratic on a long run of CR with no LF.
    """
    parts = text.split("\n")
    stripped = [part.rstrip("\r") for part in parts[:-1]]
    stripped.append(parts[-1])
    return unicodedata.normalize("NFC", "\n".join(stripped))


def _case_problem(ids: list[str], problem: str, hint: str) -> str:
    """Return the text of one problem of these cases. ``hint`` has ``{}`` for the cases."""
    if len(ids) == 1:
        return f"case {_quote(ids[0])}: {problem}. {hint.format('the case')}"
    names = ", ".join(map(_quote, ids[:_MAX_NAMES]))
    more = len(ids) - _MAX_NAMES
    if more > 0:
        names += f" and {more} more"
    return f"{len(ids)} cases ({names}): {problem}. {hint.format('each case')}"


def render_suite(
    env: ImmutableSandboxedEnvironment, files: SuiteFiles
) -> tuple[tuple[Message, ...], ...]:
    """Render every message of the prompt for every case. Raise ``ConfigError`` on any problem."""
    file = files.prompt_display
    templates: list[jinja2.Template] = []
    syntax_issues: list[ConfigIssue] = []
    for i, prompt_message in enumerate(files.prompt.messages):
        path = f"messages[{i}].content"
        try:
            templates.append(env.from_string(prompt_message.content))
        except jinja2.TemplateSyntaxError as exc:
            problem = (
                f"template syntax error: {_one_line(exc.message or '')} "
                f"(line {exc.lineno} of the content). Correct the template."
            )
            syntax_issues.append(ConfigIssue(file=file, path=path, problem=problem))
        except Exception as exc:  # wrap every render call
            problem = f"the template cannot be compiled: {_reason(exc)}. Correct the template."
            syntax_issues.append(ConfigIssue(file=file, path=path, problem=problem))
    if syntax_issues:
        raise ConfigError(syntax_issues)

    # A wrong name in the template is an error in each case, so one cause gives one issue.
    failed: dict[tuple[str, str, str], list[str]] = {}
    rendered: list[tuple[Message, ...]] = []
    for case in files.cases:
        messages: list[Message] = []
        for i, (prompt_message, template) in enumerate(
            zip(files.prompt.messages, templates, strict=True)
        ):
            path = f"messages[{i}].content"
            try:
                text = normalize(template.render(dict(case.vars)))
            except jinja2.UndefinedError as exc:
                detail = _one_line(exc.message or "")
                if detail.endswith(" is undefined"):
                    hint = 'Add the variable to the "vars" of {}, or remove it from the template.'
                else:
                    hint = "Check the vars of {} and the template."
                failed.setdefault((path, detail, hint), []).append(case.id)
                continue
            except Exception as exc:  # wrap every render call
                problem = f"the template failed: {_reason(exc)}"
                failed.setdefault((path, problem, "Correct the template."), []).append(case.id)
                continue
            messages.append(Message(role=prompt_message.role, content=text))
        size = sum(len(message.content.encode("utf-8", "surrogatepass")) for message in messages)
        if size > MAX_MESSAGES_BYTES:
            problem = f"the messages are larger than {MAX_MESSAGES_BYTES // MIB} MiB"
            hint = "Use a shorter prompt or shorter vars."
            failed.setdefault(("messages", problem, hint), []).append(case.id)
        rendered.append(tuple(messages))
    if failed:
        raise ConfigError(
            [
                ConfigIssue(file=file, path=path, problem=_case_problem(ids, problem, hint))
                for (path, problem, hint), ids in failed.items()
            ]
        )
    return tuple(rendered)
