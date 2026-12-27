"""The ``record`` pipeline: call the provider for each stale or missing case, then score.

Only this module imports ``evalpin.providers``, and only inside a function body.
"""

import errno
import itertools
import os
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from evalpin import record_prune, scorefile
from evalpin.config import (
    ModelPrice,
    OpenAICompatibleProviderConfig,
    Project,
    ProviderConfig,
    load_project,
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
from evalpin.keys import _prepare_str, sent_params
from evalpin.ledger import (
    Ledger,
    StopReason,
    output_token_bound,
    usage_cost,
    usd,
    worst_case_cost,
)
from evalpin.messages import JsonValue, ProviderRequest, ProviderResponse, Usage
from evalpin.paths import link_in_checkout, score_file_path
from evalpin.record_events import (
    CallDone,
    CallFailed,
    CallRetried,
    CallsEnded,
    CallStarted,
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
    make_recording,
    recording_bytes,
    write_recording,
)
from evalpin.run_check import evaluate, prepare
from evalpin.scoring import MetricScore

if TYPE_CHECKING:
    from evalpin.providers import Provider

type _Emit = Callable[[RecordEvent], None]

# The provider refused the request, so it bills nothing.
_FREE_STATUSES = frozenset({400, 401, 403, 404, 429})
_MAX_WAIT_S = 30
# A test replaces it, so that no test waits.
_sleep = time.sleep
_ZERO_PRICE = ModelPrice.model_construct(input_per_mtok=Decimal(0), output_per_mtok=Decimal(0))


@dataclass(frozen=True, slots=True)
class RecordResult:
    """What one record run did."""

    calls: int
    cost_usd: Decimal
    recordings_written: int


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


@dataclass(frozen=True, slots=True)
class _Plan:
    project: Project  # only the selected suites
    calls: list[_PlannedCall]
    replace_all: bool

    @property
    def again(self) -> str:
        """Return what to do after a run that stopped."""
        return again_text(self.replace_all)


def _failed_attempt_cost(exc: Exception, worst: Decimal, price: ModelPrice) -> Decimal:
    """Cost of one failed attempt: what the provider can have charged."""
    import evalpin.providers as providers  # lazy import

    if isinstance(exc, providers.MalformedResponse):
        return usage_cost(exc.usage, price) if exc.usage is not None else worst
    if isinstance(exc, providers.ProviderError) and exc.status_code in _FREE_STATUSES:
        return Decimal(0)
    return worst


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


def _refuse_keys_in_requests(planned: Sequence[_PlannedCall]) -> None:
    """Raise if a recording would hold an API key with every reply, so that no call is paid.

    The check uses the bytes of the recording with an empty reply, and its path. They hold the
    key material and the names of the fields. The check before each write covers the reply.
    """
    empty = ProviderResponse(text="", usage=Usage(0, 0), finish_reason=None, model=None, raw={})
    for call in planned:
        recording = make_recording(call.material, empty, Decimal(0))
        text = recording_bytes(recording).decode("utf-8")
        ensure_no_secret(f"{call.display}\n{text}", where=call.display)


def _cannot_write(what: str, exc: OSError) -> UsageError:
    return UsageError(
        f"cannot write the {what}",
        why=exc.strerror or type(exc).__name__,
        fix="Check the permissions and the free space of the folder.",
    )


def _probe_write(path: Path, what: str) -> None:
    """Raise if the file cannot be written. Create its folder, and leave no file."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=path.parent):
            pass
        if path.is_dir():
            raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR))
    except OSError as exc:
        raise _cannot_write(what, exc) from None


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
        where = f'suite "{call.suite}"'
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
                fix="Set max_tokens or max_completion_tokens in params of the suite.",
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
    if isinstance(call.provider_config, OpenAICompatibleProviderConfig):
        return worst_case_cost(call.request, _price_of(call))
    return Decimal(0)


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


def _refuse_link_to_config(config: Path) -> None:
    """Raise if a pull request can decide in which folder ``record`` writes."""
    link = link_in_checkout(config.parent)
    if link is not None:
        raise UsageError(
            f"cannot record with the config {config}",
            why=f"{link} is a symbolic link, and a pull request can add such a link",
            fix="Use a path with no link.",
        )


def _plan(
    config: Path, suites: Sequence[str], environ: Mapping[str, str], *, replace_all: bool
) -> _Plan:
    project = load_project(config, suites=suites)
    config_data = project.loaded.config
    # Before any prompt is rendered, because an error can show the text of a prompt.
    _register_keys(
        (config_data.providers[files.suite.provider] for files in project.suites), environ
    )
    planned: list[_PlannedCall] = []
    for case in prepare(project):  # as in check, so both have the same request key
        # Also with --all: this read refuses a symbolic link before the first call.
        status = classify(case.path, case.request_key)
        if isinstance(status, Fresh) and not replace_all:
            continue
        planned.append(
            _PlannedCall(
                suite=case.suite.name,
                case_id=case.case.id,
                provider_id=case.suite.provider,
                provider_config=case.provider,
                model=case.suite.model,
                # Send the values that the key hashes (the messages are normalized already). So
                # two configs with the same key send the same text.
                request=ProviderRequest(
                    model=_prepare_str(case.suite.model),
                    messages=case.messages,
                    params=sent_params(case.suite.params),
                    timeout_s=config_data.live.timeout_s,
                ),
                material=case.material,
                path=case.path,
                display=case.path.relative_to(project.loaded.root).as_posix(),
            )
        )
    return _Plan(project=project, calls=planned, replace_all=replace_all)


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
    for item in evaluation.cases:
        if not isinstance(item.status, Fresh):
            name = item.prepared.path.relative_to(plan.project.loaded.root).as_posix()
            raise UsageError(
                f"the recording {name} changed during the run", fix="Run record again."
            )
    return evaluation.metrics


def _score_file_name(plan: _Plan) -> str:
    root = plan.project.loaded.root
    return f"score file {score_file_path(root).relative_to(root).as_posix()}"


def _finish(plan: _Plan, old: scorefile.ScoreFile | None, emit: _Emit) -> None:
    """Write the score file if a compared field changed, then emit the scores."""
    metrics = _score(plan)
    new = scorefile.updated(
        old,
        scorefile.from_metrics(metrics),
        config_suites=[suite.name for suite in plan.project.loaded.config.suites],
    )
    try:
        changed = scorefile.write_if_changed(score_file_path(plan.project.loaded.root), new)
    except OSError as exc:
        raise _cannot_write(_score_file_name(plan), exc) from None
    emit(Scored(metrics, changed))


def _stop_error(
    ledger: Ledger, worst: Decimal, again: str, reason: str = ""
) -> BudgetExceeded | None:
    """Return the error if a cap does not permit the next call.

    ``again`` says what to do next. ``reason`` is the text of the failed attempt before a retry.
    """
    stop = ledger.stop_reason(worst)
    if stop is StopReason.CALL_CAP:
        return BudgetExceeded(
            "the call cap is reached",
            why=f"{reason}the run made {ledger.attempts} of {ledger.max_calls} calls",
            fix=f"{again} Use --max-calls to raise the cap.",
        )
    if stop is StopReason.SPEND_CAP:
        cap = ledger.max_cost_usd
        return BudgetExceeded(
            "the spend cap is reached",
            why=(
                f"{reason}spent {usd(ledger.spent_usd)} of {'no cap' if cap is None else usd(cap)}; "
                f"the next call can cost up to {usd(worst)}"
            ),
            fix=f"{again} Use --max-cost to raise the cap.",
        )
    return None


def _call(
    call: _PlannedCall, worst: Decimal, provider: "Provider", ledger: Ledger, again: str
) -> tuple[Usage | None, Decimal]:
    """Make one call and write its recording. The ledger gets the cost, also after an error."""
    import evalpin.providers as providers  # lazy import

    where = f"{call.suite}/{call.case_id}"
    price = _price_of(call)
    try:
        response = provider.complete(call.request)
    except providers.ProviderError as exc:
        ledger.add_cost(_failed_attempt_cost(exc, worst, price))
        raise ProviderFailure(
            f"{where}: the provider call failed",
            cause=exc,
            why=str(exc),
            fix=again,
        ) from None
    except BaseException:
        # Ctrl-C or a bug: the request can have gone out, so the ledger
        # adds the worst case and never shows less than the possible bill.
        ledger.add_cost(worst)
        raise
    usage = response.usage
    cost = usage_cost(usage, price) if usage is not None else worst
    ledger.add_cost(cost)
    try:
        recording = make_recording(call.material, response, cost)
    except RecordingDataError as exc:
        raise ProviderFailure(
            f"{where}: the provider response cannot be stored",
            cause=exc,
            why=str(exc),
            fix="Raise max_tokens or change the prompt. A new run calls the provider for this case "
            "again, and you pay for the call again.",
        ) from None
    # A reply can hold the key. Then the file is not written (exit 2).
    ensure_no_secret(recording_bytes(recording).decode("utf-8"), where=call.display)
    try:
        write_recording(call.path, recording)
    except OSError as exc:
        raise _cannot_write(f"recording {call.display}", exc) from None
    return usage, cost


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
) -> None:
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
            usage, cost = _call(call, worst, provider, ledger, plan.again)
        except ProviderFailure as exc:
            spent = ledger.spent_usd
            status = _retry_status(exc) if retry <= retries else None
            stop = (
                None if status is None else _stop_error(ledger, worst, plan.again, f"{exc.why}; ")
            )
            if status is None or stop is not None:
                emit(CallFailed(*name, spent - before, spent))
                if stop is not None:
                    raise stop from None
                raise
        except BaseException:
            spent = ledger.spent_usd
            emit(CallFailed(*name, spent - before, spent))
            raise
        else:
            emit(CallDone(*name, usage, cost, ledger.spent_usd))
            return
        wait_s = min(2**retry, _MAX_WAIT_S)
        emit(CallRetried(*name, status, retry, retries, wait_s, spent - before, spent))
        _sleep(wait_s)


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
) -> RecordResult:
    """Record each case whose recording is stale or missing, then write the score file.

    ``replace_all`` also records the cases with a fresh recording.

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
    _refuse_link_to_config(config)
    plan = _plan(config, suites, environ, replace_all=replace_all)
    planned = plan.calls
    live = plan.project.loaded.config.live
    cap = max_cost if max_cost is not None else live.max_cost_usd
    _live_rules(planned, cap, environ, dry_run=dry_run)
    _refuse_keys_in_requests(planned)
    old_scores = _read_old_scores(plan)
    orphans = record_prune.find(plan.project, all_suites=not suites) if prune else None
    ledger = Ledger(
        max_calls=max_calls if max_calls is not None else live.max_calls, max_cost_usd=cap
    )
    worst_cases = [_worst_case(call) for call in planned]
    estimate = sum(worst_cases, Decimal(0))
    event = Planned(
        cases=[(call.suite, call.case_id) for call in planned],
        fresh=sum(len(files.cases) for files in plan.project.suites) - len(planned),
        providers=_live_providers(planned),
        worst_case_usd=estimate,
        cap_usd=cap,
        replace_all=replace_all,
        dry_run=dry_run,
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
            why=f"the run needs {len(planned)} calls, and the cap is {ledger.max_calls}",
            fix="Raise --max-calls, or use --suite to record fewer suites.",
        )
    if cap is not None and estimate > cap:
        if not dry_run:
            emit(event)
        raise BudgetExceeded(
            "the worst-case estimate is above the spend cap",
            why=f"the planned calls can cost up to {usd(estimate)}; the cap is {usd(cap)}",
            fix="Raise --max-cost or record fewer suites.",
        )
    if dry_run:
        return RecordResult(calls=0, cost_usd=Decimal(0), recordings_written=0)
    if planned:
        for call in planned:
            _probe_write(call.path, f"recording {call.display}")
        _probe_write(score_file_path(plan.project.loaded.root), _score_file_name(plan))
    emit(event)
    written = _call_all(plan, worst_cases, ledger, environ, emit) if planned else 0
    _finish(plan, old_scores, emit)
    if orphans is not None:
        # The cases can be different after a long run. An error in them now deletes nothing.
        project = load_project(config, suites=suites)
        orphans.delete(record_prune.find(project, all_suites=not suites), emit)
    return RecordResult(
        calls=ledger.attempts, cost_usd=ledger.spent_usd, recordings_written=written
    )


def _call_all(
    plan: _Plan,
    worst_cases: Sequence[Decimal],
    ledger: Ledger,
    environ: Mapping[str, str],
    emit: _Emit,
) -> int:
    """Make the calls one after the other. Return the number of recordings."""
    import evalpin.providers as providers  # lazy import

    built: dict[str, providers.Provider] = {}
    written = 0
    try:
        try:
            for call in plan.calls:
                if call.provider_id not in built:
                    built[call.provider_id] = providers.build_provider(
                        call.provider_config, environ=environ
                    )
            for call, worst in zip(plan.calls, worst_cases, strict=True):
                stop = _stop_error(ledger, worst, plan.again)
                if stop is not None:
                    raise stop
                _call_with_retries(call, worst, built[call.provider_id], ledger, plan, emit)
                written += 1
        finally:
            _close_all(built, emit)
    finally:
        emit(CallsEnded())
    return written
