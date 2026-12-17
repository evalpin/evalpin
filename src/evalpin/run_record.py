"""The ``record`` pipeline: call the provider for each stale or missing case, then score.

Only this module imports ``evalpin.providers``, and only inside a function body
(03 section 5.4).
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from evalpin import scorefile
from evalpin.config import (
    FakeProviderConfig,
    Project,
    ProviderConfig,
    SuiteFiles,
    load_project,
)
from evalpin.errors import (
    BudgetExceeded,
    CliUsageError,
    KeyMaterialError,
    LiveRulesError,
    ProviderFailure,
    UsageError,
)
from evalpin.graders import build_grader
from evalpin.keys import build_key_material, request_key
from evalpin.ledger import Ledger
from evalpin.messages import JsonValue, ProviderRequest
from evalpin.paths import recording_path, score_file_path
from evalpin.recordings import (
    Fresh,
    RecordingDataError,
    classify,
    make_recording,
    write_recording,
)
from evalpin.render import make_environment, render_suite
from evalpin.scoring import MetricScore, format_units, score_metric

_CENT = Decimal("0.01")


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
    request: ProviderRequest
    material: dict[str, JsonValue]
    path: Path
    display: str


@dataclass(frozen=True, slots=True)
class _Plan:
    project: Project
    selected: tuple[SuiteFiles, ...]
    request_keys: dict[tuple[str, str], str]  # (suite, case id) -> current key
    calls: list[_PlannedCall]


def _usd(value: Decimal) -> str:
    """Format money: two decimals when that is exact, else the plain normalized decimal."""
    if value == value.quantize(_CENT):
        return f"${value.quantize(_CENT):f}"
    return f"${value.normalize():f}"


def _summary(ledger: Ledger, tokens_in: int, tokens_out: int, written: int) -> str:
    return (
        f"calls: {ledger.attempts}, cost: {_usd(ledger.spent_usd)}, "
        f"tokens: {tokens_in} in, {tokens_out} out, recordings written: {written}"
    )


def _select(project_names: Sequence[str], suites: Sequence[str]) -> list[str]:
    for name in suites:
        if name not in project_names:
            raise CliUsageError(
                f'unknown suite "{name}"',
                fix=f"Use one of these suites: {', '.join(project_names)}.",
            )
    if not suites:
        return list(project_names)
    wanted = set(suites)
    return [name for name in project_names if name in wanted]


def _plan(config: Path, suites: Sequence[str]) -> _Plan:
    project = load_project(config)
    config_data = project.loaded.config
    names = [files.suite.name for files in project.suites]
    selected = set(_select(names, suites))
    request_keys: dict[tuple[str, str], str] = {}
    planned: list[_PlannedCall] = []
    for files in project.suites:
        suite = files.suite
        if suite.name not in selected:
            continue
        provider_config = config_data.providers[suite.provider]
        rendered = render_suite(make_environment(), files)
        for case, messages in zip(files.cases, rendered, strict=True):
            where = f"{suite.name}/{case.id}"
            try:
                material = build_key_material(suite, provider_config, messages)
                key = request_key(material)
            except KeyMaterialError as exc:
                raise KeyMaterialError(
                    f"{where}: the request cannot be used as key material",
                    why=exc.why or exc.what,
                ) from None
            request_keys[suite.name, case.id] = key
            path = recording_path(project.loaded.root, suite.name, case.id)
            if isinstance(classify(path, key), Fresh):
                continue
            request = ProviderRequest(
                model=suite.model,
                messages=messages,
                params=suite.params,
                timeout_s=config_data.live.timeout_s,
            )
            display = path.relative_to(project.loaded.root).as_posix()
            planned.append(
                _PlannedCall(
                    suite.name,
                    case.id,
                    suite.provider,
                    provider_config,
                    request,
                    material,
                    path,
                    display,
                )
            )
    return _Plan(
        project=project,
        selected=tuple(files for files in project.suites if files.suite.name in selected),
        request_keys=request_keys,
        calls=planned,
    )


def _read_old_scores(plan: _Plan) -> scorefile.ScoreFile | None:
    """Read the score file before the first call, so that a bad file costs no call.

    A run of all suites replaces every entry, so it can write a bad file again. A run of
    some suites keeps the other entries, so it needs a file that it can read. No run replaces
    a file with another format version: ``ScoreFileVersionError`` goes to the caller.
    """
    try:
        return scorefile.read_score_file(score_file_path(plan.project.loaded.root))
    except scorefile.ScoreFileError as exc:
        if len(plan.selected) == len(plan.project.suites):
            return None
        raise UsageError(
            "cannot read the score file, and --suite keeps its other entries",
            why=exc.why or exc.what,
            fix="Run record with no --suite to write the file again.",
        ) from None


def _score(plan: _Plan) -> list[MetricScore]:
    """Score the selected suites from the recordings on disk."""
    root = plan.project.loaded.root
    metrics: list[MetricScore] = []
    for files in plan.selected:
        name = files.suite.name
        outputs: dict[str, str] = {}
        for case in files.cases:
            path = recording_path(root, name, case.id)
            status = classify(path, plan.request_keys[name, case.id])
            if not isinstance(status, Fresh):
                raise UsageError(
                    f"the recording {path.relative_to(root).as_posix()} changed during the run",
                    fix="Run record again.",
                )
            outputs[case.id] = status.recording.response.text
        metrics.extend(
            score_metric(name, build_grader(grader), files.cases, outputs, gate=grader.gate)
            for grader in files.suite.graders
        )
    return metrics


def _finish(plan: _Plan, old: scorefile.ScoreFile | None, emit: Callable[[str], None]) -> None:
    """Write the score file if a compared field changed, then emit one line for each score."""
    root = plan.project.loaded.root
    path = score_file_path(root)
    metrics = _score(plan)
    new = scorefile.updated(
        old,
        scorefile.from_metrics(metrics),
        config_suites=[files.suite.name for files in plan.project.suites],
    )
    try:
        scorefile.write_if_changed(path, new)
    except OSError as exc:
        raise UsageError(
            f"cannot write the score file {path.relative_to(root).as_posix()}",
            why=exc.strerror or type(exc).__name__,
            fix="Check the permissions and the free space of the folder.",
        ) from None
    for metric in metrics:
        emit(f"{metric.suite}/{metric.grader_id} {format_units(metric.score_e4)}")


def run_record(
    *,
    config: Path,
    suites: Sequence[str],
    max_cost: Decimal | None,
    max_calls: int | None,
    environ: Mapping[str, str],
    emit: Callable[[str], None],
) -> RecordResult:
    """Record each case whose recording is stale or missing, then write the score file.

    A run that stops (exit 4 or 5) does not write the score file.
    """
    # EG-036 applies the spend cap.
    del max_cost
    if max_calls is not None and max_calls < 1:
        raise CliUsageError("--max-calls must be at least 1", fix="Use a number of 1 or more.")
    plan = _plan(config, suites)
    planned = plan.calls
    for call in planned:
        if not isinstance(call.provider_config, FakeProviderConfig):
            raise LiveRulesError(
                f'suite "{call.suite}": record supports only the fake provider in this version',
                fix="Use a fake provider.",
            )
    old_scores = _read_old_scores(plan)
    config_max_calls = plan.project.loaded.config.live.max_calls
    ledger = Ledger(max_calls=max_calls if max_calls is not None else config_max_calls)
    tokens_in = tokens_out = written = 0
    if not planned:
        emit(_summary(ledger, 0, 0, 0))
        _finish(plan, old_scores, emit)
        return RecordResult(calls=0, cost_usd=ledger.spent_usd, recordings_written=0)

    import evalpin.providers as providers  # lazy import: see 03 section 5.4

    built: dict[str, providers.Provider] = {}
    try:
        try:
            for call in planned:
                if call.provider_id not in built:
                    built[call.provider_id] = providers.build_provider(
                        call.provider_config, environ=environ
                    )
            for call in planned:
                where = f"{call.suite}/{call.case_id}"
                if ledger.stop_reason() is not None:
                    raise BudgetExceeded(
                        "the call cap is reached",
                        why=f"the run made {ledger.attempts} of {ledger.max_calls} calls",
                        fix="Run record again to continue. Use --max-calls to raise the cap.",
                    )
                ledger.count_attempt()
                try:
                    response = built[call.provider_id].complete(call.request)
                except providers.ProviderError as exc:
                    raise ProviderFailure(
                        f"{where}: the provider call failed",
                        cause=exc,
                        why=str(exc),
                        fix="Run record again to continue with the missing cases.",
                    ) from None
                cost = Decimal(0)  # The fake provider has no price. EG-036 adds real costs.
                ledger.add_cost(cost)
                try:
                    recording = make_recording(call.material, response, cost)
                except RecordingDataError as exc:
                    raise ProviderFailure(
                        f"{where}: the provider response cannot be stored",
                        cause=exc,
                        why=str(exc),
                        fix="Run record again to continue with the missing cases.",
                    ) from None
                try:
                    write_recording(call.path, recording)
                except OSError as exc:
                    raise UsageError(
                        f"cannot write the recording {call.display}",
                        why=exc.strerror or type(exc).__name__,
                        fix="Check the permissions and the free space of the folder.",
                    ) from None
                written += 1
                usage = response.usage
                if usage is None:
                    emit(f"{where} completion ok no usage, {_usd(cost)}")
                else:
                    tokens_in += usage.input_tokens
                    tokens_out += usage.output_tokens
                    emit(
                        f"{where} completion ok {usage.input_tokens} in, "
                        f"{usage.output_tokens} out, {_usd(cost)}"
                    )
        finally:
            for provider in built.values():
                provider.close()
    finally:
        emit(_summary(ledger, tokens_in, tokens_out, written))
    _finish(plan, old_scores, emit)
    return RecordResult(
        calls=ledger.attempts, cost_usd=ledger.spent_usd, recordings_written=written
    )
