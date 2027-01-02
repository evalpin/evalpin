"""The ``record`` pipeline: call the provider for each stale or missing case, then score.

Only this module imports ``evalpin.providers``, and ``check`` never imports this module.
"""

import errno
import os
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

from evalpin import providers, record_prune, scorefile
from evalpin.config import (
    FakeProviderConfig,
    LlmRubricGraderConfig,
    ModelPrice,
    OpenAICompatibleProviderConfig,
    Project,
    ProviderConfig,
    SuiteConfig,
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
from evalpin.graders.rubric import OUTPUT_LIMIT, InvalidGradeError, grade_fix
from evalpin.keys import sent_params
from evalpin.ledger import (
    Ledger,
    StopReason,
    cost_usd,
    output_token_bound,
    usage_cost,
    usd,
    worst_case_cost,
)
from evalpin.messages import ProviderRequest, ProviderResponse, Usage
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
from evalpin.render import normalize
from evalpin.run_check import (
    PreparedCase,
    PreparedGrade,
    evaluate,
    evaluate_grade,
    new_score_file,
    prepare,
    prepare_grades,
    score_file_name,
    write_scores,
)
from evalpin.text import count, one_line, path_list

type _Emit = Callable[[RecordEvent], None]

# The provider refused the request, so it bills nothing.
_FREE_STATUSES: Final = frozenset({400, 401, 403, 404, 429})
_MAX_WAIT_S: Final = 30
# So many answers of one judge with no valid score, one after the other, stop the run.
_MAX_INVALID: Final = 3
# UTF-8 bytes for one token of a reply that is not known yet. Real text has fewer bytes.
_BYTES_PER_TOKEN: Final = 4
_GRADE_SIZE_FIX: Final = (
    "Use a shorter rubric or case, smaller params of the grader, "
    "or a smaller output limit of the suite."
)
# The provider refused each request with HTTP 400, for example because of a param or a filter.
_REFUSED_FIX: Final = (
    "If the message names a param, correct the params of the grader. "
    "If not, remove the case, or change the rubric."
)
# A test replaces it, so that no test waits.
_sleep = time.sleep


# ---------------------------------------------------------------- the plan


@dataclass(frozen=True, slots=True)
class _Call:
    """A call for a reply, or to a judge. ``how`` is the suite or the grader: it has the model.

    ``waits_for`` is the call that gives the reply to grade, if the reply is not known yet.
    """

    of: PreparedCase | PreparedGrade
    how: SuiteConfig | LlmRubricGraderConfig
    provider: ProviderConfig
    owner: str  # "suite" or "grader", as in the config
    where: str
    request: ProviderRequest
    display: str
    waits_for: "_Call | None" = None

    @property
    def is_grade(self) -> bool:
        """Tell if the call goes to a judge."""
        return isinstance(self.of, PreparedGrade)

    @property
    def name(self) -> tuple[str, str]:
        """Return the suite, and the id of the case or ``<case id>.<grader id>``."""
        suite, _, case_id = self.of.label.partition("/")
        return suite, case_id

    @property
    def price(self) -> ModelPrice | None:
        """Return the price of the model. A provider that is not live is free."""
        if isinstance(self.provider, FakeProviderConfig):
            return None
        return self.provider.prices[self.how.model]

    @property
    def worst_usd(self) -> Decimal:
        """Return the upper limit of the cost. It is an estimate if the reply is not known yet."""
        if self.price is None:
            return Decimal(0)
        tokens = 0 if self.waits_for is None else self.waits_for.reply_tokens
        return worst_case_cost(self.request, self.price) + cost_usd(tokens, 0, self.price)

    @property
    def reply_tokens(self) -> int:
        """Estimate the input tokens of a judge for the longest reply of this call."""
        if isinstance(self.provider, FakeProviderConfig):
            replies = [self.provider.default_reply, *(rule.reply for rule in self.provider.rules)]
            return max(len(reply.encode("utf-8", "replace")) for reply in replies)
        return _BYTES_PER_TOKEN * (output_token_bound(self.request.params) or 0)


def _call_of(
    project: Project, of: PreparedCase | PreparedGrade, waits_for: _Call | None = None
) -> _Call:
    """Return the call. Its request has the values that the key hashes.

    So two configs with the same key send the same text.
    """
    how: SuiteConfig | LlmRubricGraderConfig
    if isinstance(of, PreparedCase):
        how, provider, owner, where = of.suite, of.provider, "suite", f'suite "{of.suite.name}"'
    else:
        how, provider, owner = of.grader.config, of.grader.provider, "grader"
        where = f'suite "{of.case.suite.name}", grader "{how.id}"'
    request = ProviderRequest(
        model=normalize(how.model),
        messages=of.messages,
        params=sent_params(how.params),
        timeout_s=project.loaded.config.live.timeout_s,
    )
    display = of.path.relative_to(project.loaded.root).as_posix()
    return _Call(of, how, provider, owner, where, request, display, waits_for)


@dataclass(frozen=True, slots=True)
class _Plan:
    """``calls`` get the replies. The other two lists are calls to a judge.

    The reply of ``grades`` is known. ``waiting`` has each possible grade of a reply that comes
    from ``calls``, with an empty reply in its request.
    """

    project: Project  # only the selected suites
    calls: list[_Call]
    grades: list[_Call]
    waiting: list[_Call]
    replace_all: bool

    @property
    def all(self) -> list[_Call]:
        """Return all calls that the run can make."""
        return [*self.calls, *self.grades, *self.waiting]

    @property
    def root(self) -> Path:
        """Return the folder of the config."""
        return self.project.loaded.root


def _grades_to_make(
    project: Project, replies: Iterable[tuple[PreparedCase, str]], *, replace_all: bool
) -> list[_Call]:
    """Return a call for each grade that is stale or missing, or for each grade.

    A grade with no valid score comes last if its request is the same. It can fail again, and it
    must not stop each new run before the grades that nobody asked for yet.
    """
    found = [
        evaluate_grade(grade)
        for case, reply in replies
        for grade in prepare_grades(project, case, reply)
    ]
    wanted = [item for item in found if item.grade is None or replace_all]
    wanted.sort(key=lambda item: item.invalid is not None)
    return [_call_of(project, item.prepared) for item in wanted]


def _plan(
    config: Path, suites: Sequence[str], environ: Mapping[str, str], *, replace_all: bool
) -> _Plan:
    project = load_project(config, suites=suites)
    # Before any prompt is rendered, because an error can show the text of a prompt.
    for suite in (files.suite for files in project.suites):
        for name in (suite.provider, *(judge.provider for judge in suite.judges)):
            provider = project.loaded.config.providers[name]
            if isinstance(provider, OpenAICompatibleProviderConfig):
                register_secret(environ.get(provider.api_key_env, ""))
    calls: list[_Call] = []
    waiting: list[_Call] = []
    replies: list[tuple[PreparedCase, str]] = []
    for case in prepare(project):  # as in check, so both have the same request key
        # Also with --all: this read refuses a symbolic link before the first call.
        status = classify(case.path, case.request_key)
        if isinstance(status, Fresh) and not replace_all:
            replies.append((case, status.recording.response.text))
            continue
        calls.append(call := _call_of(project, case))
        for grade in prepare_grades(project, case, ""):
            waiting.append(waits := _call_of(project, grade, call))
            try:
                refuse_symlinks(grade.path)
            except OSError as exc:  # the folder is a file, or nobody can open it
                raise cannot_write(f"recording {waits.display}", exc) from None
    grades = _grades_to_make(project, replies, replace_all=replace_all)
    return _Plan(project, calls, grades, waiting, replace_all)


# ---------------------------------------------------------------- the checks before the first call


def _key_field(provider_id: str) -> str:
    """Return the config field that names the variable of the key.

    Messages show the field and not its value, because a user can paste the key into it.
    """
    return f"providers.{provider_id}.api_key_env"


def _key_problem(
    provider_id: str, config: OpenAICompatibleProviderConfig, environ: Mapping[str, str]
) -> str | None:
    """Return why the API key cannot be used, with the config field but never a value."""
    from evalpin.providers.openai_compat import key_host_problem  # it imports httpx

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


def _check_requests(calls: Sequence[_Call]) -> None:
    """Raise if a recording would be too large, or would hold an API key, with every reply.

    So no call is paid for a recording that ``check`` cannot read or that cannot be written.
    The check uses the bytes of the recording with an empty reply, and its path. They hold the
    key material and the names of the fields. The check before each write covers the reply.
    """
    for call in calls:
        fix = _GRADE_SIZE_FIX if call.is_grade else None
        text = empty_recording_text(call.of.material, where=call.display, fix=fix)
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
    calls: Sequence[_Call], cap: Decimal | None, environ: Mapping[str, str], *, dry_run: bool
) -> list[LiveProvider]:
    """Check the live rules for every planned live call. The first problem raises.

    A dry run sends nothing, so it needs no cap and no key. Return each provider that gets a key.
    """
    found: dict[str, LiveProvider] = {}
    for call in calls:
        config, name, model = call.provider, call.how.provider, call.how.model
        if not isinstance(config, OpenAICompatibleProviderConfig):
            continue
        if cap is None and not dry_run:
            raise LiveRulesError(
                "a live run needs a spend cap",
                where=call.where,
                fix="Use --max-cost or set live.max_cost_usd.",
            )
        if output_token_bound(call.request.params) is None:
            raise LiveRulesError(
                "a live call needs max_tokens or max_completion_tokens in params",
                where=call.where,
                why="evalpin cannot bound the cost of a call with no output limit",
                fix=f"Set max_tokens or max_completion_tokens in params of the {call.owner}.",
            )
        if model not in config.prices:
            raise LiveRulesError(
                f'the provider "{name}" has no price for the model "{model}"',
                where=call.where,
                fix=f'Add the model to prices of the provider "{name}".',
            )
        problem = None if dry_run else _key_problem(name, config, environ)
        if problem is not None:
            raise LiveRulesError(
                f'the API key of the provider "{name}" cannot be used',
                where=call.where,
                why=problem,
                fix="Fix the provider settings or the environment.",
            )
        host = (urlsplit(config.base_url).hostname or "").lower()
        found.setdefault(name, LiveProvider(name, host, _key_field(name)))
    return list(found.values())


def _read_old_scores(plan: _Plan) -> scorefile.ScoreFile | None:
    """Read the score file before the first call, so that a bad file costs no call.

    A run of all suites replaces every entry, so it can write a bad file again. A run of
    some suites keeps the other entries, so it needs a file that it can read. No run replaces
    a file with another format version: ``ScoreFileVersionError`` goes to the caller.
    """
    try:
        return scorefile.read_score_file(score_file_path(plan.root))
    except scorefile.ScoreFileError as exc:
        if len(plan.project.suites) == len(plan.project.loaded.config.suites):
            return None
        raise UsageError(
            "cannot read the score file, and --suite keeps its other entries",
            why=exc.why or exc.what,
            fix="Run record with no --suite to write the file again.",
        ) from None


def _check_caps(event: Planned, max_calls: int, emit: _Emit) -> None:
    """Raise if the plan does not fit in a cap."""
    calls, estimate, cap = len(event.cases), event.worst_case_usd, event.cap_usd
    if event.replace_all and not event.dry_run and calls > max_calls:
        # Each new run starts from the first case, so it can never replace all recordings.
        emit(event)
        raise BudgetExceeded(
            "the call cap is too low for --all",
            why=f"The run needs {calls} calls, and the cap is {max_calls}",
            fix="Raise --max-calls, or use --suite to record fewer suites.",
        )
    if cap is not None and estimate > cap:
        if not event.dry_run:
            emit(event)
        if event.waiting:
            text = f"The estimated cost of the planned calls is {usd(estimate)}"
        else:
            text = f"The planned calls can cost up to {usd(estimate)}"
        raise BudgetExceeded(
            "the worst-case estimate is above the spend cap",
            why=f"{text}; the cap is {usd(cap)}",
            fix="Raise --max-cost or record fewer suites.",
        )


# ---------------------------------------------------------------- the run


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
    planned, live = plan.all, plan.project.loaded.config.live
    cap = live.max_cost_usd if max_cost is None else max_cost
    live_providers = _live_rules(planned, cap, environ, dry_run=dry_run)
    _check_requests(planned)
    old_scores = _read_old_scores(plan)
    orphans = record_prune.find(plan.project, all_suites=not suites) if prune else None
    ledger = Ledger(max_calls=live.max_calls if max_calls is None else max_calls, max_cost_usd=cap)
    needed = sum(len(x.cases) * (1 + len(x.suite.judges)) for x in plan.project.suites)
    event = Planned(
        cases=[call.name for call in planned],
        fresh=needed - len(planned),
        providers=live_providers,
        worst_case_usd=sum((call.worst_usd for call in planned), Decimal(0)),
        cap_usd=cap,
        replace_all=replace_all,
        dry_run=dry_run,
        waiting=len(plan.waiting),
    )
    if dry_run:
        emit(event)
        if orphans is not None:
            orphans.show(emit)
    _check_caps(event, ledger.max_calls, emit)
    if dry_run:
        return
    for call in planned:
        _probe_write(call.of.path, f"recording {call.display}")
    if planned:
        _probe_write(score_file_path(plan.root), score_file_name(plan.root))
    emit(event)
    if planned:
        _Run(plan, ledger, environ, emit).call_all()
    _finish(plan, old_scores, emit)
    if orphans is not None:
        # The cases can be different after a long run. An error in them now deletes nothing.
        project = load_project(config, suites=suites)
        orphans.delete(record_prune.find(project, all_suites=not suites), emit)


def _finish(plan: _Plan, old: scorefile.ScoreFile | None, emit: _Emit) -> None:
    """Score the recordings on disk with the code of ``check``. Write the file if it changed."""
    evaluation = evaluate(plan.project)
    # A grade with no valid score stops the run before this.
    for item in evaluation.recordings:
        if not isinstance(item.status, Fresh):
            raise _changed(plan, item.prepared.path)
    new = new_score_file(plan.project, evaluation.metrics, old)
    emit(Scored(evaluation.metrics, write_scores(plan.root, new)))


def _changed(plan: _Plan, path: Path) -> UsageError:
    name = path.relative_to(plan.root).as_posix()
    return UsageError(f"the recording {name} changed during the run", fix="Run record again.")


@dataclass(frozen=True, slots=True)
class _Answer:
    """The result of one call. ``problem`` says why an answer of a judge has no text."""

    text: str
    usage: Usage | None
    cost_usd: Decimal
    problem: str | None
    finish_reason: str | None


@dataclass(frozen=True, slots=True)
class _Run:
    """The calls of one plan, one after the other."""

    plan: _Plan
    ledger: Ledger
    environ: Mapping[str, str]
    emit: _Emit
    built: dict[str, providers.Provider] = field(default_factory=dict)

    @property
    def again(self) -> str:
        """Return what to do after a run that stopped."""
        return again_text(replace_all=self.plan.replace_all)

    def call_all(self) -> None:
        """Make the calls. All replies come first.

        Then each request to a judge is known, and its cost has a real limit.
        """
        try:
            try:
                for call in self.plan.all:
                    if call.how.provider not in self.built:
                        provider = providers.build_provider(call.provider, environ=self.environ)
                        self.built[call.how.provider] = provider
                for call in self.plan.calls:
                    self._next_call(call)
                self._grade_all(self._known_grades() if self.plan.waiting else self.plan.grades)
            finally:
                self._close_all()
        finally:
            self.emit(CallsEnded())

    def _close_all(self) -> None:
        """Close each provider. A failure gives a warning: it has no effect on the recordings.

        An exception from here would replace the error that stopped the run. The warning has only
        the type of the exception, because its text can hold private data.
        """
        failed: list[str] = []
        for name, provider in self.built.items():
            try:
                provider.close()
            except Exception as exc:  # noqa: BLE001 - see above
                failed.append(f"provider {name} did not close ({type(exc).__name__})")
        for text in failed:
            self.emit(Warned(text))

    def _stop_error(self, worst: Decimal, reason: str = "") -> BudgetExceeded | None:
        """Return the error if a cap does not permit the next call.

        ``reason`` is the text of the failed attempt before a retry.
        """
        ledger, the = self.ledger, "the" if reason else "The"
        match ledger.stop_reason(worst):
            case StopReason.CALL_CAP:
                return BudgetExceeded(
                    "the call cap is reached",
                    why=f"{reason}{the} run made {ledger.attempts} of {ledger.max_calls} calls",
                    fix=f"{self.again} Use --max-calls to raise the cap.",
                )
            case StopReason.SPEND_CAP:
                cap = "no cap" if ledger.max_cost_usd is None else usd(ledger.max_cost_usd)
                return BudgetExceeded(
                    "the spend cap is reached",
                    why=f"{reason}{the} run spent {usd(ledger.spent_usd)} of {cap}; "
                    f"the next call can cost up to {usd(worst)}",
                    fix=f"{self.again} Use --max-cost to raise the cap.",
                )
            case None:
                return None

    def _next_call(self, call: _Call) -> _Answer:
        """Make one call, and again after HTTP 429 or 5xx.

        The caps apply to each attempt. The check comes before the wait, so a run does not wait and
        then stop. An attempt that got no answer (a timeout, no connection) is not made again.
        """
        worst, retries = call.worst_usd, self.plan.project.loaded.config.live.retries
        if (stop := self._stop_error(worst)) is not None:
            raise stop
        retry = 0
        while True:
            retry += 1  # the number of the retry after this attempt
            self.emit(CallStarted(*call.name))
            self.ledger.count_attempt()
            before = self.ledger.spent_usd
            try:
                answer = self._attempt(call, worst)
            except BaseException as exc:
                spent = self.ledger.spent_usd
                status = _retry_status(exc) if retry <= retries else None
                if status is not None and isinstance(exc, ProviderFailure):
                    stop = self._stop_error(worst, f"{exc.why}; ")
                if status is None or stop is not None:
                    goes_on = _is_refused(call, exc)
                    self.emit(CallFailed(*call.name, spent - before, spent, goes_on))
                    if stop is not None:
                        raise stop from None
                    raise
            else:
                spent = self.ledger.spent_usd
                self.emit(CallDone(*call.name, answer.usage, answer.cost_usd, spent))
                return answer
            wait_s = min(2**retry, _MAX_WAIT_S)
            self.emit(
                CallRetried(*call.name, status, retry, retries, wait_s, spent - before, spent)
            )
            _sleep(wait_s)

    def _attempt(self, call: _Call, worst: Decimal) -> _Answer:
        """Make one call and write its recording. The ledger gets the cost, also after an error."""
        problem: str | None = None
        try:
            response = self.built[call.how.provider].complete(call.request)
        except providers.ProviderError as exc:
            cost = _failed_attempt_cost(exc, worst, call.price)
            self.ledger.add_cost(cost)
            usage = exc.usage if isinstance(exc, providers.MalformedResponse) else None
            response = self._no_text(call, exc, "the provider call failed", usage)
            problem = str(exc)
        except BaseException:
            # Ctrl-C or a bug: the request can have gone out, so the ledger
            # adds the worst case and never shows less than the possible bill.
            self.ledger.add_cost(worst)
            raise
        else:
            cost = _cost(response.usage, worst, call.price)
            self.ledger.add_cost(cost)
        try:
            recording = make_recording(call.of.material, response, cost)
        except RecordingDataError as exc:
            what = "the provider response cannot be stored"
            response = self._no_text(call, exc, what, response.usage)
            problem = str(exc)
            recording = make_recording(call.of.material, response, cost)
        # A reply can hold the key. Then the file is not written (exit 2).
        ensure_no_secret(recording_bytes(recording).decode("utf-8"), where=call.display)
        try:
            write_recording(call.of.path, recording)
        except OSError as exc:
            raise cannot_write(f"recording {call.display}", exc) from None
        return _Answer(response.text, response.usage, cost, problem, response.finish_reason)

    def _no_text(
        self, call: _Call, exc: Exception, what: str, usage: Usage | None
    ) -> ProviderResponse:
        """Return an empty response if a judge gave a paid answer with no usable text.

        For example, it is a refusal. Such a call gets a recording with an empty text. With no
        recording, each new run would start with the same call, pay for it, and never come to the
        grades after it. Each other failure stops the run.
        """
        if call.is_grade and isinstance(exc, providers.MalformedResponse | RecordingDataError):
            return ProviderResponse(text="", usage=usage, finish_reason=None, model=None, raw={})
        raise ProviderFailure(
            f"{call.of.label}: {what}",
            cause=exc,
            why=str(exc),
            fix=_next_step(call, exc, self.again),
        ) from exc

    def _known_grades(self) -> list[_Call]:
        """Return the grades to make now that each reply is there. Check them before the first call."""
        plan, ledger = self.plan, self.ledger
        replies: list[tuple[PreparedCase, str]] = []
        for case in prepare(plan.project):
            status = classify(case.path, case.request_key)
            if not isinstance(status, Fresh):
                raise _changed(plan, case.path)
            replies.append((case, status.recording.response.text))
        grades = _grades_to_make(plan.project, replies, replace_all=plan.replace_all)
        worst = sum((call.worst_usd for call in grades), Decimal(0))
        self.emit(GradesPlanned([call.name for call in grades], worst))
        _check_requests(grades)
        cap = ledger.max_cost_usd
        if cap is not None and ledger.spent_usd + worst > cap:
            how = "without --all and " if plan.replace_all else "again "
            raise BudgetExceeded(
                "the grades do not fit in the spend cap",
                why=f"The run spent {usd(ledger.spent_usd)} of {usd(cap)}; "
                f"{count(len(grades), 'grade')} can cost up to {usd(worst)}",
                fix=f"Run record {how}with a higher --max-cost. "
                "The new replies are in their recordings, so you do not pay for them again.",
            )
        return grades

    def _grade_all(self, grades: Sequence[_Call]) -> None:
        """Make the calls to the judges. Raise at the end if an answer has no valid score."""
        invalid: list[str] = []
        fixes: list[str] = []
        in_a_row: Counter[str] = Counter()
        cause = InvalidGradeError("")
        for call in grades:
            grade = call.of
            if not isinstance(grade, PreparedGrade):
                continue
            try:
                answer = self._next_call(call)
            except ProviderFailure as exc:
                if not _is_refused(call, exc):
                    raise
                # Not counted: it is free, and three such cases must not block all later ones.
                cause, what = InvalidGradeError(one_line(str(exc.cause))), "no grade"
            else:
                try:
                    grade.grader.grade(answer.text, grade.reply, answer.finish_reason)
                except InvalidGradeError as exc:
                    cause = InvalidGradeError(one_line(answer.problem or exc.problem))
                    what = "no valid grade"
                    fixes.append(exc.fix)
                    in_a_row[grade.metric] += 1
                else:
                    in_a_row[grade.metric] = 0
                    continue
            invalid.append(grade.label)
            self.emit(Warned(f"{grade.label}: {what}: {cause.problem}"))
            if in_a_row[grade.metric] == _MAX_INVALID:
                text = f"{_MAX_INVALID} answers in a row of the judge {grade.metric}"
                raise self._no_valid_grades(f"{text} have no valid score", invalid, fixes, cause)
        if invalid:
            text = count(len(invalid), "grade has", "grades have")
            raise self._no_valid_grades(f"{text} no valid score", invalid, fixes, cause)

    def _no_valid_grades(
        self, what: str, invalid: Sequence[str], fixes: Sequence[str], cause: InvalidGradeError
    ) -> ProviderFailure:
        """Return the error. ``fixes`` has a text for each paid answer, and none for a refused request."""
        first = grade_fix(fixes) if fixes else _REFUSED_FIX
        changed, each = "a changed rubric, model, or param", "for each grade of the grader"
        if fixes:
            cost = f"you pay for these grades again, and {each} after {changed}"
        else:
            cost = f"{changed} makes a new call necessary {each}"
        again = f"run record again{' without --all' if self.plan.replace_all else ''}"
        return ProviderFailure(
            what,
            cause=cause,
            why=f"Grades {path_list(invalid)}; the last problem: {cause.problem}",
            fix=f"{first} Then {again}: {cost}.",
        )


# ---------------------------------------------------------------- what a failed call means


def _cost(usage: Usage | None, worst: Decimal, price: ModelPrice | None) -> Decimal:
    """Return the cost of the reported tokens. If they are not known, it is the worst case."""
    if price is None:
        return Decimal(0)
    return worst if usage is None else usage_cost(usage, price)


def _is_free(exc: Exception) -> bool:
    """Return True if the provider refused the request, so that it bills nothing."""
    return isinstance(exc, providers.ProviderError) and exc.status_code in _FREE_STATUSES


def _failed_attempt_cost(exc: Exception, worst: Decimal, price: ModelPrice | None) -> Decimal:
    """Return the cost of one failed attempt: what the provider can have charged."""
    if isinstance(exc, providers.MalformedResponse):
        return _cost(exc.usage, worst, price)
    return Decimal(0) if _is_free(exc) else worst


def _retry_status(exc: BaseException) -> int | None:
    """Return the HTTP status if a new attempt can succeed: 429, or 5xx without 501."""
    cause = exc.cause if isinstance(exc, ProviderFailure) else None
    if isinstance(cause, providers.RateLimited | providers.ServerError):
        return cause.status_code
    return None


def _is_refused(call: _Call, exc: BaseException) -> bool:
    """Return True if the provider did not accept this one request to a judge: HTTP 400.

    For example, a filter can refuse the text of one case. This costs nothing.
    """
    cause = exc.cause if isinstance(exc, ProviderFailure) else None
    return call.is_grade and isinstance(cause, providers.BadRequest) and cause.status_code == 400


def _malformed_step(exc: providers.MalformedResponse) -> tuple[str, str]:
    if exc.is_error:
        return "", ""  # for example, the model is overloaded: only a new run can help
    if not exc.no_text:
        return "Check base_url in the config.", "base_url"
    if exc.cut:
        return f"Raise {OUTPUT_LIMIT} of the suite.", "param"
    return "Remove the case, or change the prompt.", "prompt"


def _step(call: _Call, exc: Exception) -> tuple[str, str]:
    """Return what to change, and the parts of it that are in the request key."""
    match exc:
        case providers.AuthError():
            variable = f"the environment variable that {_key_field(call.how.provider)} names"
            return f"Check the API key in {variable}.", ""
        case RecordingDataError():
            text = f"Remove the case, change the prompt, or raise {OUTPUT_LIMIT} of the suite."
            return text, "prompt or param"
        case providers.MalformedResponse():
            return _malformed_step(exc)
        case providers.UnexpectedRedirect():
            return "Correct base_url in the config.", "base_url"
        case providers.ConnectionFailed(bad_certificate=True):
            return "Correct base_url, or the certificate of the host.", "base_url"
        case providers.BadRequest(status_code=404 | 405 | 501):
            return "Correct the model or base_url in the config.", "model or base_url"
        case providers.BadRequest(status_code=400 | 413 | 422):
            text = "rubric" if call.is_grade else "prompt"
            step = f"Correct or remove the case, or correct the model, the params, or the {text}."
            return step, f"{text}, model, or param"
        case providers.BadRequest():
            return "Look for this status in the docs of the provider.", ""
        case _:
            return "", ""


def _next_step(call: _Call, exc: Exception, again: str) -> str:
    """Return what the user can do after a failed call, and what this costs.

    ``again`` is the text about a new run. A change of a part of the request key makes more
    recordings stale than the one of this call.
    """
    step, changed = _step(call, exc)
    not_sent = isinstance(exc, providers.ConnectionFailed) and exc.bad_certificate
    cost = "" if not_sent or _is_free(exc) else "You can pay for this call again"
    if changed:
        each = f"{'grade' if call.is_grade else 'case'} of the {call.owner}"
        if "base_url" in changed:  # more than one suite can have it
            each = "recording that uses it"
        new = f"changed {changed} makes a new call necessary for each {each}"
        cost = f"{cost}, and a {new}" if cost else f"A {new}"
    return " ".join(filter(None, [step, again, cost and f"{cost}."]))
