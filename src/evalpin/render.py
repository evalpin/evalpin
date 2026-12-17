"""Render the prompt template for each case in a sandbox and normalize the output (#7).

The rendered messages feed the request key. So the output must be the same on every run
and on every machine: the text is normalized to LF and NFC exactly once, here.
"""

import math
import unicodedata

import jinja2
from jinja2 import StrictUndefined
from jinja2.sandbox import ImmutableSandboxedEnvironment

from evalpin.config import SuiteFiles, _quote
from evalpin.errors import ConfigError, ConfigIssue
from evalpin.messages import Message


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
    message = (
        f"the template prints a Python object of type {type(value).__name__}; "
        "print a value instead, for example with |list or |join"
    )
    raise TypeError(message)


def _one_line(text: str) -> str:
    """Put an exception text on one line and remove the final period."""
    return " ".join(text.split()).rstrip(".")


def make_environment() -> ImmutableSandboxedEnvironment:
    """Return the Jinja environment for all prompt templates (one place to harden it).

    ``newline_sequence`` is set to LF. Jinja turns CR and CRLF in the template text into LF.
    A lone CR survives only through a case var.
    ``finalize`` accepts only JSON-like values, so that the output never holds an object
    address.
    """
    return ImmutableSandboxedEnvironment(
        loader=None,
        undefined=StrictUndefined,
        autoescape=False,
        keep_trailing_newline=True,
        trim_blocks=False,
        lstrip_blocks=False,
        newline_sequence="\n",
        finalize=_check_printable,
    )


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
        except Exception as exc:  # 03 section 9.4: wrap every render call
            problem = (
                f"the template cannot be compiled: {_one_line(str(exc))}. Correct the template."
            )
            syntax_issues.append(ConfigIssue(file=file, path=path, problem=problem))
    if syntax_issues:
        raise ConfigError(syntax_issues)

    issues: list[ConfigIssue] = []
    rendered: list[tuple[Message, ...]] = []
    for case in files.cases:
        who = f"case {_quote(case.id)}"
        messages: list[Message] = []
        for i, (prompt_message, template) in enumerate(
            zip(files.prompt.messages, templates, strict=True)
        ):
            path = f"messages[{i}].content"
            try:
                text = template.render(dict(case.vars))
            except jinja2.UndefinedError as exc:
                detail = _one_line(exc.message or "")
                if detail.endswith(" is undefined"):
                    hint = 'Add the variable to the "vars" of the case, or remove it from the template.'
                else:
                    hint = "Check the vars of the case and the template."
                issues.append(ConfigIssue(file=file, path=path, problem=f"{who}: {detail}. {hint}"))
                continue
            except Exception as exc:  # 03 section 9.4: wrap every render call
                detail = _one_line(str(exc))
                problem = f"{who}: the template failed: {detail}. Correct the template."
                issues.append(ConfigIssue(file=file, path=path, problem=problem))
                continue
            messages.append(Message(role=prompt_message.role, content=normalize(text)))
        rendered.append(tuple(messages))
    if issues:
        raise ConfigError(issues)
    return tuple(rendered)
