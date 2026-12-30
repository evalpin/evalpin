"""The ``record`` pipeline: call the provider for each stale or missing case, then score.

Only this module imports ``evalpin.providers``, and only inside a function body.
"""

import errno
import itertools
import os
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from evalpin import record_prune, scorefile
from evalpin.check_text import count, path_list
from evalpin.config import (
    FakeProviderConfig,
    ModelPrice,
    OpenAICompatibleProviderConfig,
    Project,
    ProviderConfig,
    load_project,
    one_line,
)
from evalpin.errors import (
    BudgetExceeded,
    CliUsageError,
    LiveRulesError,
    ProviderFailure,
    UsageError,
    ensure_no_secret,
    register_secret,
)
from evalpin.graders.rubric import OUTPUT_LIMIT, InvalidGradeError, grade_fix
from evalpin.keys import _prepare_str, sent_params
from evalpin.ledger import (
    Ledger,
    StopReason,
    cost_usd,
    output_token_bound,
    usage_cost,
    usd,
    worst_case_cost,
)
from evalpin.messages import JsonValue, Message, ProviderRequest, ProviderResponse, Usage
from evalpin.paths import cannot_write, refuse_link_to_config, refuse_symlinks, score_file_path
from evalpin.record_events import (
    CallDone,
    CallFailed,
    CallRetried,
    CallsEnded,
    CallStarted,
    GradesPlanned,
    LiveProvider,
    Planned,
    RecordEvent,
    Scored,
    Warned,
    again_text,
)
from evalpin.recordings import (
    Fresh,
    RecordingDataError,
    classify,
    empty_recording_text,
    make_recording,
    recording_bytes,
    write_recording,
)
from evalpin.run_check import (
    PreparedCase,
    PreparedGrade,
    evaluate,
    evaluate_grade,
    prepare,
    prepare_grades,
    score_file_name,
    write_scores,
)
from evalpin.scoring import MetricScore

if TYPE_CHECKING:
    from evalpin.providers import Provider

type _Emit = Callable[[RecordEvent], None]

# The provider refused the request, so it bills nothing.
_FREE_STATUSES = frozenset({400, 401, 403, 404, 429})
_MAX_WAIT_S = 30
# So many answers of one judge with no valid score, one after the other, stop the run.
_MAX_INVALID: Final = 3
# UTF-8 bytes for one token of a reply that is not known yet. Real text has fewer bytes.
_BYTES_PER_TOKEN: Final = 4
_GRADE_SIZE_FIX: Final = "Use a shorter rubric or case, smaller params of the grader, or a smaller output limit of the suite."
# The provider refused each request with HTTP 400, for example because of a param or a filter.
_REFUSED_FIX: Final = (
    "If the message names a param, correct the params of the grader. "
    "If not, remove the case, or change the rubric."
)
# A test replaces it, so that no test waits.
_sleep = time.sleep
_ZERO_PRICE = ModelPrice.model_construct(input_per_mtok=Decimal(0), output_per_mtok=Decimal(0))


@dataclass(frozen=True, slots=True)
class _PlannedCall:
    suite: str
    case_id: str
    provider_id: str
    provider_config: ProviderConfig
    model: str  # as in the config: the name in prices
    request: ProviderRequest
    material: dict[str, JsonValue]
    path: Path
    display: str

    @property
    def owner(self) -> str:
        """Return the part of the config that has the model and the params of the call."""
        return "suite"

    @property
    def where(self) -> str:
        """Return the name of that part."""
        return f'suite "{self.suite}"'


@dataclass(frozen=True, slots=True)
class _GradeCall(_PlannedCall):
    """A call to a judge. ``waits_for`` is the call that gives the reply, if it is not known yet."""

    grade: PreparedGrade
    waits_for: _PlannedCall | None

    @property
    def owner(self) -> str:
        """Return the part of the config that has the model and the params of the call."""
        return "grader"

    @property
    def where(self) -> str:
        """Return the name of that part."""
        return f'suite "{self.suite}", grader "{self.grade.config.id}"'


@dataclass(frozen=True, slots=True)
class _Plan:
    """``calls`` get the replies. The other two lists are calls to a judge.

    The reply of ``grades`` is known. ``waiting`` has each possible grade of a reply that comes
    from ``calls``, with an empty reply in its request.
    """

    project: Project  # only the selected suites
    calls: list[_PlannedCall]
    grades: list[_GradeCall]
    waiting: list[_GradeCall]
    replace_all: bool

    @property
    def all(self) -> list[_PlannedCall]:
        """Return all calls that the run can make."""
        return [*self.calls, *self.grades, *self.waiting]

    @property
    def again(self) -> str:
        """Return what to do after a run that stopped."""
        return again_text(self.replace_all)


def _is_free(exc: Exception) -> bool:
    """Return True if the provider refused the request, so that it bills nothing."""
    import evalpin.providers as providers  # lazy import

    return isinstance(exc, providers.ProviderError) and exc.status_code in _FREE_STATUSES


def _failed_attempt_cost(exc: Exception, worst: Decimal, price: ModelPrice) -> Decimal:
    """Cost of one failed attempt: what the provider can have charged."""
    import evalpin.providers as providers  # lazy import

    if isinstance(exc, providers.MalformedResponse):
        return usage_cost(exc.usage, price) if exc.usage is not None else worst
    return Decimal(0) if _is_free(exc) else worst


def _key_field(provider_id: str) -> str:
    """Return the config field that names the variable of the key.

    Messages show the field and not its value, because a user can paste the key into it.
    """
    return f"providers.{provider_id}.api_key_env"


def _key_problem(
    provider_id: str, config: OpenAICompatibleProviderConfig, environ: Mapping[str, str]
) -> str | None:
    """Return why the API key cannot be used, with the config field but never a value."""
    from evalpin.providers.openai_compat import key_host_problem  # lazy import

    host_problem = key_host_problem(config.base_url, environ)
    if host_problem is not None:
        return host_problem
    variable = f"The environment variable that {_key_field(provider_id)} names"
    value = environ.get(config.api_key_env)
    if not value:
        return f"{variable} is not set or is empty."
    if not all(0x21 <= ord(char) <= 0x7E for char in value):
        return f"{variable} must hold printable ASCII characters only."
    return None


def _register_keys(configs: Iterable[ProviderConfig], environ: Mapping[str, str]) -> None:
    """Register the key of each live provider, so that no output of the run shows it."""
    for config in configs:
        if isinstance(config, OpenAICompatibleProviderConfig):
            register_secret(environ.get(config.api_key_env, ""))


def _close_all(built: Mapping[str, "Provider"], emit: _Emit) -> None:
    """Close each provider. A failure gives a warning: it has no effect on the recordings.

    An exception from here would replace the error that stopped the run. The warning has only the
    type of the exception, because its text can hold private data.
    """
    failed: list[str] = []
    for name, provider in built.items():
        try:
            provider.close()
        except Exception as exc:
            failed.append(f"provider {name} did not close ({type(exc).__name__})")
    for text in failed:
        emit(Warned(text))


def _check_requests(planned: Sequence[_PlannedCall]) -> None:
    """Raise if a recording would be too large, or would hold an API key, with every reply.

    So no call is paid for a recording that ``check`` cannot read or that cannot be written.

    The check uses the bytes of the recording with an empty reply, and its path. They hold the
    key material and the names of the fields. The check before each write covers the reply.
    """
    for call in planned:
        if isinstance(call, _GradeCall):
            text = empty_recording_text(call.material, where=call.display, fix=_GRADE_SIZE_FIX)
        else:
            text = empty_recording_text(call.material, where=call.display)
        ensure_no_secret(f"{call.display}\n{text}", where=call.display)


def _probe_write(path: Path, what: str) -> None:
    """Raise if the file cannot be written. Create its folder, and leave no file."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=path.parent):
            pass
        if path.is_dir():
            raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR))
    except OSError as exc:
        raise cannot_write(what, exc) from None


def _live_rules(
    planned: Sequence[_PlannedCall],
    cap: Decimal | None,
    environ: Mapping[str, str],
    *,
    dry_run: bool,
) -> None:
    """Check the live rules for every planned live call. The first problem raises.

    A dry run sends nothing, so it needs no cap and no key.
    """
    for call in planned:
        config = call.provider_config
        if not isinstance(config, OpenAICompatibleProviderConfig):
            continue
        where = call.where
        if cap is None and not dry_run:
            raise LiveRulesError(
                "a live run needs a spend cap",
                where=where,
                fix="Use --max-cost or set live.max_cost_usd.",
            )
        if output_token_bound(call.request.params) is None:
            raise LiveRulesError(
                "a live call needs max_tokens or max_completion_tokens in params",
                where=where,
                why="evalpin cannot bound the cost of a call with no output limit",
                fix=f"Set max_tokens or max_completion_tokens in params of the {call.owner}.",
            )
        if call.model not in config.prices:
            raise LiveRulesError(
                f'the provider "{call.provider_id}" has no price for the model "{call.model}"',
                where=where,
                fix=f'Add the model to prices of the provider "{call.provider_id}".',
            )
        problem = None if dry_run else _key_problem(call.provider_id, config, environ)
        if problem is not None:
            raise LiveRulesError(
                f'the API key of the provider "{call.provider_id}" cannot be used',
                where=where,
                why=problem,
                fix="Fix the provider settings or the environment.",
            )


def _price_of(call: _PlannedCall) -> ModelPrice:
    config = call.provider_config
    if isinstance(config, OpenAICompatibleProviderConfig):
        return config.prices[call.model]
    return _ZERO_PRICE


def _worst_case(call: _PlannedCall) -> Decimal:
    """Return the upper limit of the cost. For a grade of a reply that is not known, estimate it."""
    if not isinstance(call.provider_config, OpenAICompatibleProviderConfig):
        return Decimal(0)
    price = _price_of(call)
    worst = worst_case_cost(call.request, price)
    if isinstance(call, _GradeCall) and call.waits_for is not None:
        worst += cost_usd(_reply_tokens(call.waits_for), 0, price)
    return worst


def _reply_tokens(call: _PlannedCall) -> int:
    """Estimate the input tokens of a judge for the longest reply of ``call``."""
    config = call.provider_config
    if isinstance(config, FakeProviderConfig):
        replies = [config.default_reply, *(rule.reply for rule in config.rules)]
        return max(len(reply.encode("utf-8", "replace")) for reply in replies)
    return _BYTES_PER_TOKEN * (output_token_bound(call.request.params) or 0)


def _live_providers(planned: Sequence[_PlannedCall]) -> list[LiveProvider]:
    """Return each provider that gets a key, one time."""
    found: dict[str, LiveProvider] = {}
    for call in planned:
        config = call.provider_config
        if isinstance(config, OpenAICompatibleProviderConfig):
            host = (urlsplit(config.base_url).hostname or "").lower()
            name = call.provider_id
            found.setdefault(name, LiveProvider(name, host, _key_field(name)))
    return list(found.values())


def _request(
    project: Project, model: str, params: Mapping[str, JsonValue], messages: tuple[Message, ...]
) -> ProviderRequest:
    """Return the request with the values that the key hashes (the messages are normalized already).

    So two configs with the same key send the same text.
    """
    return ProviderRequest(
        model=_prepare_str(model),
        messages=messages,
        params=sent_params(params),
        timeout_s=project.loaded.config.live.timeout_s,
    )


def _model_call(project: Project, case: PreparedCase) -> _PlannedCall:
    suite = case.suite
    return _PlannedCall(
        suite=suite.name,
        case_id=case.case.id,
        provider_id=suite.provider,
        provider_config=case.provider,
        model=suite.model,
        request=_request(project, suite.model, suite.params, case.messages),
        material=case.material,
        path=case.path,
        display=case.path.relative_to(project.loaded.root).as_posix(),
    )


def _grade_call(
    project: Project, grade: PreparedGrade, waits_for: _PlannedCall | None = None
) -> _GradeCall:
    judge = grade.config
    return _GradeCall(
        suite=grade.case.suite.name,
        case_id=grade.name,
        provider_id=judge.provider,
        provider_config=grade.provider,
        model=judge.model,
        request=_request(project, judge.model, judge.params, grade.messages),
        material=grade.material,
        path=grade.path,
        display=grade.path.relative_to(project.loaded.root).as_posix(),
        grade=grade,
        waits_for=waits_for,
    )


def _grades_to_make(
    project: Project, replies: Iterable[tuple[PreparedCase, str]], *, replace_all: bool
) -> list[_GradeCall]:
    """Return a call for each grade that is stale or missing, or for each grade.

    A grade with no valid score comes last if its request is the same. It can fail again, and it
    must not stop each new run before the grades that nobody asked for yet.
    """
    first: list[_GradeCall] = []
    last: list[_GradeCall] = []
    for case, reply in replies:
        for prepared in prepare_grades(project, case, reply):
            found = evaluate_grade(prepared)
            if found.grade is None or replace_all:
                group = first if found.problem is None else last
                group.append(_grade_call(project, prepared))
    return first + last


def _plan(
    config: Path, suites: Sequence[str], environ: Mapping[str, str], *, replace_all: bool
) -> _Plan:
    project = load_project(config, suites=suites)
    config_data = project.loaded.config
    # Before any prompt is rendered, because an error can show the text of a prompt.
    names = [
        name
        for files in project.suites
        for name in (files.suite.provider, *(judge.provider for judge in files.suite.judges))
    ]
    _register_keys((config_data.providers[name] for name in names), environ)
    calls: list[_PlannedCall] = []
    waiting: list[_GradeCall] = []
    replies: list[tuple[PreparedCase, str]] = []
    for case in prepare(project):  # as in check, so both have the same request key
        # Also with --all: this read refuses a symbolic link before the first call.
        status = classify(case.path, case.request_key)
        if isinstance(status, Fresh) and not replace_all:
            replies.append((case, status.recording.response.text))
            continue
        call = _model_call(project, case)
        calls.append(call)
        for grade in prepare_grades(project, case, ""):
            grade_call = _grade_call(project, grade, call)
            try:
                refuse_symlinks(grade.path)
            except OSError as exc:  # the folder is a file, or nobody can open it
                raise cannot_write(f"recording {grade_call.display}", exc) from None
            waiting.append(grade_call)
    grades = _grades_to_make(project, replies, replace_all=replace_all)
    return _Plan(project, calls, grades, waiting, replace_all)


def _read_old_scores(plan: _Plan) -> scorefile.ScoreFile | None:
    """Read the score file before the first call, so that a bad file costs no call.

    A run of all suites replaces every entry, so it can write a bad file again. A run of
    some suites keeps the other entries, so it needs a file that it can read. No run replaces
    a file with another format version: ``ScoreFileVersionError`` goes to the caller.
    """
    try:
        return scorefile.read_score_file(score_file_path(plan.project.loaded.root))
    except scorefile.ScoreFileError as exc:
        if len(plan.project.suites) == len(plan.project.loaded.config.suites):
            return None
        raise UsageError(
            "cannot read the score file, and --suite keeps its other entries",
            why=exc.why or exc.what,
            fix="Run record with no --suite to write the file again.",
        ) from None


def _score(plan: _Plan) -> tuple[MetricScore, ...]:
    """Score the suites of the plan from the recordings on disk, with the code of ``check``."""
    evaluation = evaluate(plan.project)
    # A grade with no valid score stops the run before this.
    for item in evaluation.recordings:
        if not isinstance(item.status, Fresh):
            raise _changed(plan, item.prepared.path)
    return evaluation.metrics


def _changed(plan: _Plan, path: Path) -> UsageError:
    name = path.relative_to(plan.project.loaded.root).as_posix()
    return UsageError(f"the recording {name} changed during the run", fix="Run record again.")


def _finish(plan: _Plan, old: scorefile.ScoreFile | None, emit: _Emit) -> None:
    """Write the score file if a compared field changed, then emit the scores."""
    metrics = _score(plan)
    new = scorefile.updated(
        old,
        scorefile.from_metrics(metrics),
        config_suites=[suite.name for suite in plan.project.loaded.config.suites],
    )
    emit(Scored(metrics, write_scores(plan.project.loaded.root, new)))


def _stop_error(
    ledger: Ledger, worst: Decimal, again: str, reason: str = ""
) -> BudgetExceeded | None:
    """Return the error if a cap does not permit the next call.

    ``again`` says what to do next. ``reason`` is the text of the failed attempt before a retry.
    """
    stop = ledger.stop_reason(worst)
    the = "the" if reason else "The"
    if stop is StopReason.CALL_CAP:
        return BudgetExceeded(
            "the call cap is reached",
            why=f"{reason}{the} run made {ledger.attempts} of {ledger.max_calls} calls",
            fix=f"{again} Use --max-calls to raise the cap.",
        )
    if stop is StopReason.SPEND_CAP:
        cap = ledger.max_cost_usd
        return BudgetExceeded(
            "the spend cap is reached",
            why=(
                f"{reason}{the} run spent {usd(ledger.spent_usd)} of {'no cap' if cap is None else usd(cap)}; "
                f"the next call can cost up to {usd(worst)}"
            ),
            fix=f"{again} Use --max-cost to raise the cap.",
        )
    return None


@dataclass(frozen=True, slots=True)
class _Answer:
    """The result of one call. ``problem`` says why an answer of a judge has no text."""

    text: str
    usage: Usage | None
    cost_usd: Decimal
    problem: str | None = None
    finish_reason: str | None = None


def _gives_no_text(call: _PlannedCall, exc: Exception) -> bool:
    """Return True if a judge gave a paid answer with no usable text, for example a refusal.

    Such a call gets a recording with an empty text. With no recording, each new run would start
    with the same call, pay for it, and never come to the grades after it.
    """
    import evalpin.providers as providers  # lazy import

    return isinstance(call, _GradeCall) and isinstance(
        exc, providers.MalformedResponse | RecordingDataError
    )


def _next_step(call: _PlannedCall, exc: Exception, again: str) -> str:
    """Return what the user can do after a failed call, and what this costs.

    ``again`` is the text about a new run. The parts of ``changed`` are in the request key, so a
    change of one of them makes more recordings stale than the one of this call.
    """
    import evalpin.providers as providers  # lazy import

    text, each = ("rubric", "grade") if isinstance(call, _GradeCall) else ("prompt", "case")
    each_call = f"{each} of the {call.owner}"
    step = changed = ""
    match exc:
        case providers.AuthError():
            variable = f"the environment variable that {_key_field(call.provider_id)} names"
            step = f"Check the API key in {variable}."
        case RecordingDataError():
            step = f"Remove the case, change the prompt, or raise {OUTPUT_LIMIT} of the suite."
            changed = "prompt or param"
        case providers.MalformedResponse(is_error=True):
            pass  # for example, the model is overloaded: only a new run can help
        case providers.MalformedResponse(no_text=True, cut=True):
            step, changed = f"Raise {OUTPUT_LIMIT} of the suite.", "param"
        case providers.MalformedResponse(no_text=True):
            step, changed = "Remove the case, or change the prompt.", "prompt"
        case providers.MalformedResponse():
            step, changed = "Check base_url in the config.", "base_url"
        case providers.UnexpectedRedirect():
            step, changed = "Correct base_url in the config.", "base_url"
        case providers.ConnectionFailed(bad_certificate=True):
            step, changed = "Correct base_url, or the certificate of the host.", "base_url"
        case providers.BadRequest(status_code=404 | 405 | 501):
            step = "Correct the model or base_url in the config."
            changed = "model or base_url"
        case providers.BadRequest(status_code=400 | 413 | 422):
            step = f"Correct or remove the case, or correct the model, the params, or the {text}."
            changed = f"{text}, model, or param"
        case providers.BadRequest():
            step = "Look for this status in the docs of the provider."
    if "base_url" in changed:  # more than one suite can have it
        each_call = "recording that uses it"
    not_sent = isinstance(exc, providers.ConnectionFailed) and exc.bad_certificate
    cost = "" if not_sent or _is_free(exc) else "You can pay for this call again"
    if changed:
        new = f"changed {changed} makes a new call necessary for each {each_call}"
        cost = f"{cost}, and a {new}" if cost else f"A {new}"
    return " ".join(filter(None, [step, again, cost and f"{cost}."]))


def _is_refused(call: _PlannedCall, exc: ProviderFailure) -> bool:
    """Return True if the provider did not accept this one request to a judge: HTTP 400.

    For example, a filter can refuse the text of one case. This costs nothing.
    """
    import evalpin.providers as providers  # lazy import

    cause = exc.cause
    return (
        isinstance(call, _GradeCall)
        and isinstance(cause, providers.BadRequest)
        and cause.status_code == 400
    )


def _call(
    call: _PlannedCall, worst: Decimal, provider: "Provider", ledger: Ledger, again: str
) -> _Answer:
    """Make one call and write its recording. The ledger gets the cost, also after an error."""
    import evalpin.providers as providers  # lazy import

    where = f"{call.suite}/{call.case_id}"
    price = _price_of(call)
    problem: str | None = None
    try:
        response = provider.complete(call.request)
    except providers.ProviderError as exc:
        cost = _failed_attempt_cost(exc, worst, price)
        ledger.add_cost(cost)
        if not _gives_no_text(call, exc):
            raise ProviderFailure(
                f"{where}: the provider call failed",
                cause=exc,
                why=str(exc),
                fix=_next_step(call, exc, again),
            ) from exc
        problem = str(exc)
        response = _no_text(exc.usage if isinstance(exc, providers.MalformedResponse) else None)
    except BaseException:
        # Ctrl-C or a bug: the request can have gone out, so the ledger
        # adds the worst case and never shows less than the possible bill.
        ledger.add_cost(worst)
        raise
    else:
        cost = usage_cost(response.usage, price) if response.usage is not None else worst
        ledger.add_cost(cost)
    try:
        recording = make_recording(call.material, response, cost)
    except RecordingDataError as exc:
        if not _gives_no_text(call, exc):
            raise ProviderFailure(
                f"{where}: the provider response cannot be stored",
                cause=exc,
                why=str(exc),
                fix=_next_step(call, exc, again),
            ) from exc
        problem = str(exc)
        response = _no_text(response.usage)
        recording = make_recording(call.material, response, cost)
    # A reply can hold the key. Then the file is not written (exit 2).
    ensure_no_secret(recording_bytes(recording).decode("utf-8"), where=call.display)
    try:
        write_recording(call.path, recording)
    except OSError as exc:
        raise cannot_write(f"recording {call.display}", exc) from None
    return _Answer(response.text, response.usage, cost, problem, response.finish_reason)


def _no_text(usage: Usage | None) -> ProviderResponse:
    return ProviderResponse(text="", usage=usage, finish_reason=None, model=None, raw={})


def _retry_status(exc: ProviderFailure) -> int | None:
    """Return the HTTP status if a new attempt can succeed: 429, or 5xx without 501."""
    import evalpin.providers as providers  # lazy import

    cause = exc.cause
    if isinstance(cause, providers.RateLimited | providers.ServerError):
        return cause.status_code
    return None


def _call_with_retries(
    call: _PlannedCall,
    worst: Decimal,
    provider: "Provider",
    ledger: Ledger,
    plan: _Plan,
    emit: _Emit,
) -> _Answer:
    """Make one call, and again after HTTP 429 or 5xx.

    The caps apply to each attempt. The check comes before the wait, so a run does not wait and
    then stop. An attempt that got no answer (a timeout, no connection) is not made again.
    """
    name = (call.suite, call.case_id)
    retries = plan.project.loaded.config.live.retries
    for retry in itertools.count(1):  # the number of the retry after this attempt
        emit(CallStarted(*name))
        ledger.count_attempt()
        before = ledger.spent_usd
        try:
            answer = _call(call, worst, provider, ledger, plan.again)
        except ProviderFailure as exc:
            spent = ledger.spent_usd
            status = _retry_status(exc) if retry <= retries else None
            stop = (
                None if status is None else _stop_error(ledger, worst, plan.again, f"{exc.why}; ")
            )
            if status is None or stop is not None:
                emit(CallFailed(*name, spent - before, spent, _is_refused(call, exc)))
                if stop is not None:
                    raise stop from None
                raise
        except BaseException:
            spent = ledger.spent_usd
            emit(CallFailed(*name, spent - before, spent))
            raise
        else:
            emit(CallDone(*name, answer.usage, answer.cost_usd, ledger.spent_usd))
            break
        wait_s = min(2**retry, _MAX_WAIT_S)
        emit(CallRetried(*name, status, retry, retries, wait_s, spent - before, spent))
        _sleep(wait_s)
    return answer


def run_record(
    *,
    config: Path,
    suites: Sequence[str],
    max_cost: Decimal | None,
    max_calls: int | None,
    environ: Mapping[str, str],
    emit: _Emit,
    replace_all: bool = False,
    dry_run: bool = False,
    prune: bool = False,
) -> None:
    """Record each case and each grade that is stale or missing, then write the score file.

    ``replace_all`` also records the cases and the grades with a fresh recording.

    ``dry_run`` stops after the estimate: no call, no file, and no folder.

    ``prune`` deletes the orphan recordings at the end, so a run that stops deletes nothing. It
    loads the project again before that, and deletes only the files that are orphans both times.

    A run that stops (exit 4 or 5) does not write the score file. It keeps its recordings, and
    ``emit`` gets ``CallsEnded`` for each run that starts to call.
    """
    if max_cost is not None and not (max_cost.is_finite() and max_cost > 0):
        raise CliUsageError("--max-cost must be more than 0", fix="Use a number above 0.")
    if max_calls is not None and max_calls < 1:
        raise CliUsageError("--max-calls must be at least 1", fix="Use a number of 1 or more.")
    refuse_link_to_config(config, "record")
    plan = _plan(config, suites, environ, replace_all=replace_all)
    planned = plan.all
    live = plan.project.loaded.config.live
    cap = max_cost if max_cost is not None else live.max_cost_usd
    _live_rules(planned, cap, environ, dry_run=dry_run)
    _check_requests(planned)
    old_scores = _read_old_scores(plan)
    orphans = record_prune.find(plan.project, all_suites=not suites) if prune else None
    ledger = Ledger(
        max_calls=max_calls if max_calls is not None else live.max_calls, max_cost_usd=cap
    )
    estimate = sum(map(_worst_case, planned), Decimal(0))
    event = Planned(
        cases=[(call.suite, call.case_id) for call in planned],
        fresh=sum(len(f.cases) * (1 + len(f.suite.judges)) for f in plan.project.suites)
        - len(planned),
        providers=_live_providers(planned),
        worst_case_usd=estimate,
        cap_usd=cap,
        replace_all=replace_all,
        dry_run=dry_run,
        waiting=len(plan.waiting),
        max_calls=ledger.max_calls,
    )
    if dry_run:
        emit(event)
        if orphans is not None:
            orphans.show(emit)
    elif replace_all and len(planned) > ledger.max_calls:
        # Each new run starts from the first case, so it can never replace all recordings.
        emit(event)
        raise BudgetExceeded(
            "the call cap is too low for --all",
            why=f"The run needs {len(planned)} calls, and the cap is {ledger.max_calls}",
            fix="Raise --max-calls, or use --suite to record fewer suites.",
        )
    if cap is not None and estimate > cap:
        if not dry_run:
            emit(event)
        raise BudgetExceeded(
            "the worst-case estimate is above the spend cap",
            why=(
                f"The estimated cost of the planned calls is {usd(estimate)}; the cap is {usd(cap)}"
                if plan.waiting
                else f"The planned calls can cost up to {usd(estimate)}; the cap is {usd(cap)}"
            ),
            fix="Raise --max-cost or record fewer suites.",
        )
    if dry_run:
        return
    if planned:
        for call in planned:
            _probe_write(call.path, f"recording {call.display}")
        _probe_write(
            score_file_path(plan.project.loaded.root), score_file_name(plan.project.loaded.root)
        )
    emit(event)
    if planned:
        _call_all(plan, ledger, environ, emit)
    _finish(plan, old_scores, emit)
    if orphans is not None:
        # The cases can be different after a long run. An error in them now deletes nothing.
        project = load_project(config, suites=suites)
        orphans.delete(record_prune.find(project, all_suites=not suites), emit)


def _call_all(plan: _Plan, ledger: Ledger, environ: Mapping[str, str], emit: _Emit) -> None:
    """Make the calls one after the other.

    All replies come first. Then each request to a judge is known, and its cost has a real limit.
    """
    import evalpin.providers as providers  # lazy import

    built: dict[str, providers.Provider] = {}
    try:
        try:
            for call in plan.all:
                if call.provider_id not in built:
                    built[call.provider_id] = providers.build_provider(
                        call.provider_config, environ=environ
                    )
            for call in plan.calls:
                _next_call(call, built, ledger, plan, emit)
            grades = _known_grades(plan, ledger, emit) if plan.waiting else plan.grades
            _grade_all(grades, built, ledger, plan, emit)
        finally:
            _close_all(built, emit)
    finally:
        emit(CallsEnded())


def _next_call(
    call: _PlannedCall,
    built: Mapping[str, "Provider"],
    ledger: Ledger,
    plan: _Plan,
    emit: _Emit,
) -> _Answer:
    worst = _worst_case(call)
    stop = _stop_error(ledger, worst, plan.again)
    if stop is not None:
        raise stop
    return _call_with_retries(call, worst, built[call.provider_id], ledger, plan, emit)


def _known_grades(plan: _Plan, ledger: Ledger, emit: _Emit) -> list[_GradeCall]:
    """Return the grades to make now that each reply is there. Check them before the first call."""
    replies: list[tuple[PreparedCase, str]] = []
    for case in prepare(plan.project):
        status = classify(case.path, case.request_key)
        if not isinstance(status, Fresh):
            raise _changed(plan, case.path)
        replies.append((case, status.recording.response.text))
    grades = _grades_to_make(plan.project, replies, replace_all=plan.replace_all)
    worst = sum(map(_worst_case, grades), Decimal(0))
    emit(GradesPlanned([(call.suite, call.case_id) for call in grades], worst))
    _check_requests(grades)
    cap = ledger.max_cost_usd
    if cap is not None and ledger.spent_usd + worst > cap:
        raise BudgetExceeded(
            "the grades do not fit in the spend cap",
            why=(
                f"The run spent {usd(ledger.spent_usd)} of {usd(cap)}; "
                f"{count(len(grades), 'grade')} can cost up to {usd(worst)}"
            ),
            fix=(
                f"Run record {'without --all and ' if plan.replace_all else 'again '}"
                "with a higher --max-cost. "
                "The new replies are in their recordings, so you do not pay for them again."
            ),
        )
    return grades


def _grade_all(
    grades: Sequence[_GradeCall],
    built: Mapping[str, "Provider"],
    ledger: Ledger,
    plan: _Plan,
    emit: _Emit,
) -> None:
    """Make the calls to the judges. Raise at the end if an answer has no valid score."""
    invalid: list[str] = []
    fixes: list[str] = []
    in_a_row: Counter[tuple[str, str]] = Counter()
    cause = InvalidGradeError("")
    for call in grades:
        try:
            answer = _next_call(call, built, ledger, plan, emit)
        except ProviderFailure as exc:
            if not _is_refused(call, exc):
                raise
            # Not counted: it is free, and three such cases must not block all later ones.
            cause = InvalidGradeError(one_line(str(exc.cause)))
            invalid.append(call.grade.label)
            emit(Warned(f"{call.grade.label}: no grade: {cause.problem}"))
            continue
        judge = (call.suite, call.grade.config.id)
        try:
            call.grade.grader.grade(answer.text, call.grade.reply, answer.finish_reason)
        except InvalidGradeError as exc:
            cause = InvalidGradeError(one_line(answer.problem or exc.problem))
            fixes.append(exc.fix)
        else:
            in_a_row[judge] = 0
            continue
        invalid.append(call.grade.label)
        in_a_row[judge] += 1
        emit(Warned(f"{call.grade.label}: no valid grade: {cause.problem}"))
        if in_a_row[judge] == _MAX_INVALID:
            raise _no_valid_grades(
                f"{_MAX_INVALID} answers in a row of the judge {'/'.join(judge)} have no valid score",
                invalid,
                fixes,
                cause,
                plan,
            )
    if invalid:
        grades_text = count(len(invalid), "grade has", "grades have")
        raise _no_valid_grades(f"{grades_text} no valid score", invalid, fixes, cause, plan)


def _no_valid_grades(
    what: str,
    invalid: Sequence[str],
    fixes: Sequence[str],
    cause: InvalidGradeError,
    plan: _Plan,
) -> ProviderFailure:
    """Return the error. ``fixes`` has one text for each paid answer, and none for a refused request."""
    first = grade_fix(fixes) if fixes else _REFUSED_FIX
    changed = "a changed rubric, model, or param"
    each = "for each grade of the grader"
    if fixes:
        cost = f"you pay for these grades again, and {each} after {changed}"
    else:
        cost = f"{changed} makes a new call necessary {each}"
    return ProviderFailure(
        what,
        cause=cause,
        why=f"Grades {path_list(invalid)}; the last problem: {cause.problem}",
        fix=f"{first} Then run record again{' without --all' if plan.replace_all else ''}: {cost}.",
    )
