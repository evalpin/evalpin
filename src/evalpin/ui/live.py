"""A run of ``record`` in the app: the question before it, the stop, and its end. No Textual.

``run_record`` works in its own thread, and it asks this module before each step that has an effect.
The rule is: only a yes of a running app permits a call. With no answer, after a stop, or if the app
is gone, the answer is no. So a bug in the screen can start no call.
"""

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Final

from evalpin.check_text import count
from evalpin.errors import EvalpinError, ExitCode, error_lines
from evalpin.ledger import usd
from evalpin.record_events import (
    CallDone,
    CallFailed,
    CallRetried,
    CallStarted,
    Planned,
    RecordEvent,
    Warned,
)
from evalpin.record_text import Progress, done_text, plan_facts
from evalpin.run_record import run_record
from evalpin.styled import safe

QUIET_S: Final = 1.0  # so long no key can come before a "y" counts
_LOOK_S: Final = 0.5  # how often a question looks if the app is still there


class RunState(StrEnum):
    """Where a run is. After the last five, the run is over."""

    PLANS = "plans"
    ASKS = "asks"
    RUNS = "runs"
    DONE = "done"
    # The answer was no: no call, and no file is different. A new empty folder is possible, because
    # record tests its folders before the question.
    DECLINED = "declined"
    STOPPED = "stopped"
    FAILED = "failed"  # a normal error of record, for example the spend cap
    BUG = "bug"


_OVER: Final = frozenset(
    {RunState.DONE, RunState.DECLINED, RunState.STOPPED, RunState.FAILED, RunState.BUG}
)


class _NotPermittedError(Exception):
    """The run must end here, because nobody permits the next step."""


class Confirm:
    """The keys while a question is visible. ``shown`` and ``now`` are seconds of one clock.

    ``now`` is the time when somebody pressed the key, not when the app reads it: after a slow
    moment of the app, a key from before the question can come.

    A ``y`` counts only after one second with no key. So a key that somebody holds, or a word such
    as "try", never starts a run.
    """

    def __init__(self, shown: float) -> None:
        self._last = shown

    def key(self, name: str, now: float) -> bool | None:
        """Return the answer, or ``None`` if the question stays: the ``y`` came too early."""
        if name != "y":
            return False
        if now - self._last >= QUIET_S:
            return True
        # Not before `shown`: a key can come while the question is drawn.
        self._last = max(self._last, now)
        return None


@dataclass(slots=True)
class Session:
    """The money of all runs since the app started. Each run has the full spend cap again."""

    spent_usd: Decimal = Decimal(0)


@dataclass(frozen=True, slots=True)
class Question:
    """What the user must know before a yes. Each text is safe for the screen."""

    title: str
    facts: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Status:
    """A picture of the run. It does not change, so the screen can read it with no lock."""

    state: RunState
    progress: Progress
    question: Question | None = None
    current: str = ""  # the case of the current call, also during the wait before a retry
    calling: bool = False  # a call is open, so the provider can bill it
    stopping: bool = False  # the current call is the last one
    warnings: tuple[str, ...] = ()
    error: EvalpinError | None = None
    bug: BaseException | None = None

    @property
    def over(self) -> bool:
        return self.state in _OVER

    def last_lines(self) -> list[str]:
        """Return the lines for the normal terminal after the app: the money, and the error."""
        if self.state in (RunState.PLANS, RunState.ASKS, RunState.DECLINED):
            return []
        lines = [] if self.progress.plan is None else [f"record: {done_text(self.progress)}"]
        if self.calling:
            lines.append(f"record: the call for {self.current} did not end. You can pay for it")
        if self.error is not None:
            lines += map(safe, error_lines(self.error))
        return lines


@dataclass(slots=True)
class LiveRun:
    """One run of ``record``, from the plan to the end.

    ``changed`` is called in the thread of the run after each event. It must only send a message to
    the screen, and not wait for it: the app can wait for the end of this thread at that time. If it
    fails, there is no screen, and that is a no.
    """

    config: Path
    suites: Sequence[str]
    environ: Mapping[str, str]
    session: Session
    changed: Callable[[], None]
    max_cost: Decimal | None = None
    max_calls: int | None = None
    _status: Status = field(init=False)
    _answer: bool | None = field(default=None, init=False)
    _gone: bool = field(default=False, init=False)
    _news: threading.Condition = field(default_factory=threading.Condition, init=False)
    _thread: threading.Thread = field(init=False)

    def __post_init__(self) -> None:
        self._status = Status(RunState.PLANS, Progress())
        # A daemon thread, so that Ctrl-C can end the process during a long call.
        self._thread = threading.Thread(target=self._run, name="evalpin-record", daemon=True)

    # ---------------------------------------------------------------- for the screen

    def start(self) -> None:
        """Load the project and make the plan. The run then waits for the answer."""
        self._thread.start()

    @property
    def status(self) -> Status:
        with self._news:
            return self._status

    def answer(self, *, yes: bool) -> None:
        """Answer the question. Only the first answer counts, and only while the run asks.

        After a yes, the status is the one of a run at once, and not when the thread wakes up. So
        no reader can take the question for an open one.
        """
        with self._news:
            if self._status.state is RunState.ASKS and self._answer is None:
                self._answer = yes
                if yes:
                    self._status = replace(self._status, state=RunState.RUNS, question=None)
                self._news.notify_all()

    def stop(self) -> None:
        """Permit no more calls. The current call ends, and its recording stays."""
        with self._news:
            if not self._status.over:
                self._status = replace(self._status, stopping=True)
                self._news.notify_all()

    def close(self) -> None:
        """Tell the run that the app is gone, for any reason. No new call starts."""
        with self._news:
            self._gone = True
        self.stop()

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for the end of the thread, and return whether it is over.

        The process can end without this. But then a write can leave a temporary file.
        """
        if self._thread.ident is not None:
            self._thread.join(timeout)
        return not self._thread.is_alive()

    # ---------------------------------------------------------------- in the thread of the run

    def _run(self) -> None:
        state = RunState.DONE
        error: EvalpinError | None = None
        bug: BaseException | None = None
        try:
            run_record(
                config=self.config,
                suites=self.suites,
                max_cost=self.max_cost,
                max_calls=self.max_calls,
                environ=self.environ,
                emit=self._emit,
            )
        except _NotPermittedError:
            state = RunState.STOPPED if self._answer else RunState.DECLINED
        except EvalpinError as exc:
            if exc.exit_code == ExitCode.INTERNAL_ERROR:
                state, bug = RunState.BUG, exc
            else:
                state, error = RunState.FAILED, exc
        except BaseException as exc:  # the app reports it, with exit 70
            state, bug = RunState.BUG, exc
        with self._news:
            self.session.spent_usd += self._status.progress.spent_usd
            self._status = replace(
                self._status,
                state=state,
                question=None,
                current="",
                calling=False,
                error=error,
                bug=bug,
            )
        self._tell()

    def _tell(self) -> None:
        try:
            self.changed()
        except BaseException:  # no screen (CancelledError too): no more calls, and no error here
            self.close()

    def _permitted(self) -> bool:
        """Return whether the app is there and wants more calls. The caller has the lock."""
        alive = threading.main_thread().is_alive()
        return alive and not self._gone and not self._status.stopping

    def _need_permission(self) -> None:
        """Raise if nobody permits the next step. This look comes after all that can fail."""
        with self._news:
            if not (self._answer and self._permitted()):
                raise _NotPermittedError

    def _emit(self, event: RecordEvent) -> None:
        """Take an event of ``run_record``. Only the plan and the start of a call can raise."""
        if isinstance(event, CallStarted):
            self._need_permission()
        with self._news:
            self._add(event)
        self._tell()
        if isinstance(event, CallStarted):
            self._need_permission()  # again: the message can show that the app is gone
        if isinstance(event, Planned) and not _cannot_start(event):
            self._ask(event)

    def _add(self, event: RecordEvent) -> None:
        old = self._status.progress
        # A copy: the screen can still read the old one.
        progress = replace(old, suites={name: replace(x) for name, x in old.suites.items()})
        progress.add(event)
        self._status = replace(self._status, progress=progress)
        if isinstance(event, CallStarted):
            current = safe(f"{event.suite}/{event.case_id}")
            self._status = replace(self._status, current=current, calling=True)
        if isinstance(event, CallRetried):
            self._status = replace(self._status, calling=False)
        if isinstance(event, CallDone | CallFailed):
            self._status = replace(self._status, current="", calling=False)
        if isinstance(event, Warned):
            warnings = (*self._status.warnings, safe(event.text))
            self._status = replace(self._status, warnings=warnings)

    def _ask(self, plan: Planned) -> None:
        """Wait for the answer. Raise if it is no, or if nobody can answer."""
        with self._news:
            question = _question(plan, self.session)
            self._status = replace(self._status, state=RunState.ASKS, question=question)
        self._tell()
        with self._news:
            while self._answer is None and self._permitted():
                self._news.wait(_LOOK_S)
            if not (self._answer and self._permitted()):
                self._answer = False
                raise _NotPermittedError
        self._tell()
        self._need_permission()  # with no call, record writes the scores now


def _cannot_start(plan: Planned) -> bool:
    """Return whether ``run_record`` stops directly after this plan, so a question has no sense.

    A call is not possible after this in any case: each one needs a yes.
    """
    return plan.cap_usd is not None and plan.worst_case_usd > plan.cap_usd


def _question(plan: Planned, session: Session) -> Question:
    if not plan.cases:
        return Question("0 calls. Write the scores?", ())
    facts = plan_facts(plan, always_cap=True)
    # Only the lines of the providers have texts of the project. A short key, such as "1", must not
    # hide a part of the cost.
    first = len(facts) - len(plan.providers)
    facts[first:] = map(safe, facts[first:])
    if session.spent_usd:
        spent = f"spent since the app started: {usd(session.spent_usd)}"
        facts.append(spent if plan.cap_usd is None else f"{spent}. This run has its own spend cap")
    calls = count(len(plan.cases), "call")
    if plan.max_calls is not None and plan.max_calls < len(plan.cases):
        calls = f"{plan.max_calls} of {calls}"
        most = count(plan.max_calls, "call")
        facts.insert(1, f"call cap {plan.max_calls}, so the run makes at most {most}")
    if plan.waiting:
        calls = f"up to {calls}"
    title = f"Record now? This makes {calls}."
    if plan.fresh:
        title += f" {count(plan.fresh, 'recording is', 'recordings are')} fresh."
    return Question(title, tuple(facts))
