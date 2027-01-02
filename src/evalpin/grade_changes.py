"""Compare the grades of the judges with the grades on the base branch (#60).

A grade is one digit in a file, and a pull request can edit it. So ``check`` shows each grade that
is different from the base. The comparison uses the request key and not the path: a new id of a
grader hides nothing. This is information, and it has no effect on the gate.
"""

import contextlib
import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from operator import itemgetter
from pathlib import Path
from typing import TYPE_CHECKING, Final

from evalpin import baseref, paths
from evalpin.check_result import GradeCause, GradeChange, GradeReview, JudgeGrade
from evalpin.check_text import quoted
from evalpin.errors import BaseRefError, KeyMaterialError
from evalpin.graders.rubric import InvalidGradeError
from evalpin.keys import canonical_bytes, request_key
from evalpin.messages import JsonValue
from evalpin.recordings import Fresh, Recording, RecordingReadError, parse_recording
from evalpin.scoring import gate_units
from evalpin.text import count, first_names

if TYPE_CHECKING:
    from evalpin.run_check import EvaluatedGrade, PreparedGrade

_MAX_MODELS: Final = 3
# The words for the changed fields of the key material. All other fields keep their name.
_FIELDS: Final = {
    "grader": "template",
    "messages": "rubric or scale",
    "object_params": "params",
}


@dataclass(frozen=True, slots=True)
class Comparison:
    """The result for all suites.

    ``new_replies`` maps ``<suite>/<case>`` to the change of the score of each grader whose reply is
    new, in steps. It is above 0 if the new reply is better. A grade with nothing to compare is not
    in it. ``changed_parts`` maps ``<suite>/<grader>`` to what is different in the grader,
    and ``old_judges`` has the key material of one of its grades on the base.
    """

    review: GradeReview = field(default_factory=GradeReview)
    new_replies: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    changed_parts: Mapping[str, str] = field(default_factory=dict)
    old_judges: Mapping[str, Mapping[str, JsonValue]] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    problem: str | None = None


type _BaseFiles = Mapping[str, Recording]


def judge_grade(item: "EvaluatedGrade") -> JudgeGrade | None:
    """Return the grade for the output, or ``None`` if there is no valid one."""
    if item.grade is None:
        return None
    limit = item.prepared.grader.limit
    return JudgeGrade(item.grade.points, limit.scale, item.grade.reason, limit.pass_at)


def compare(
    root: Path,
    commit: baseref.BaseCommit | None,
    grades: Sequence["EvaluatedGrade"],
    changed: Sequence["EvaluatedGrade"],
) -> Comparison:
    """Compare the ``changed`` grades with the base. Their files are not the files of the base."""
    warnings = list(_mixed_models(grades))
    items = [(x.prepared, x, after) for x in changed if (after := judge_grade(x)) is not None]
    if commit is None or not items:
        return Comparison(warnings=tuple(warnings))
    suites = dict.fromkeys(prepared.case.suite.name for prepared, _, _ in items)
    try:
        bases = {suite: _read_base(root, commit, suite) for suite in suites}
    except BaseRefError as exc:
        review = GradeReview(files=len(items), not_compared=len(items))
        return Comparison(review, warnings=tuple(warnings), problem=exc.what)
    by_key = {suite: _by_key(files) for suite, files in bases.items()}
    changes: list[GradeChange] = []
    new_replies: dict[str, dict[str, int]] = {}
    judges: dict[str, list[PreparedGrade]] = {}
    models: dict[str, list[tuple[str, str]]] = {}
    for prepared, item, after in items:
        suite = prepared.case.suite.name
        judges.setdefault(prepared.metric, []).append(prepared)
        found = _find(prepared, bases[suite], by_key[suite])
        if found is None:
            continue
        cause, before, old_model = found
        model = _model(item)
        if model and old_model and model != old_model:
            models.setdefault(prepared.metric, []).append((old_model, model))
        change = GradeChange(prepared.label, cause, before, after, _lower_is_better(prepared))
        changes.append(change)
        if cause is GradeCause.NEW_REPLY:
            of = new_replies.setdefault(prepared.case.label, {})
            of[prepared.grader.grader_id] = change.gain
    for metric, pairs in models.items():
        (was, now), come = pairs[0], count(len(pairs), "grade comes", "grades come")
        text = f"{come} from a different model than on the base"
        warnings.append(f"{metric}: {text}: was {quoted(was)}, now {quoted(now)}")
    old_judges = {
        metric: old
        for metric, of in judges.items()
        if (old := _old_material(of, bases[of[0].case.suite.name])) is not None
    }
    parts = {
        name: text
        for name, old in old_judges.items()
        if (text := _changed_parts(old, judges[name][0].material))
    }
    shown = tuple(sorted((change for change in changes if change.delta), key=_order))
    review = GradeReview(shown, len(items), not_compared=len(items) - len(changes))
    return Comparison(review, new_replies, parts, old_judges, tuple(warnings))


def _order(change: GradeChange) -> tuple[bool, bool, int]:
    """Sort the changes: the largest one with the same request that helps the score first.

    A pull request can edit a grade, and only such a change helps it.
    """
    return change.cause is not GradeCause.SAME_REQUEST, not change.helps, -abs(change.delta)


def _lower_is_better(prepared: "PreparedGrade") -> bool:
    """Return whether fewer points are better. The gate of this run decides, also for the base."""
    gate = gate_units(prepared.grader.config.gate)
    return gate is not None and gate.lower_is_better


def _read_base(root: Path, commit: baseref.BaseCommit, suite: str) -> _BaseFiles:
    """Return the grades of the suite on the base by name. A file that is not valid is left out."""
    folder = paths.recording_path(Path(), suite, "x").parent.as_posix()
    files = baseref.read_base_folder(root, commit, folder, lambda name: name.count(".") == 2)
    found: dict[str, Recording] = {}
    for name, content in sorted(files.items()):
        with contextlib.suppress(RecordingReadError):
            found[name.removesuffix(".json")] = parse_recording(content)
    return found


def _by_key(files: _BaseFiles) -> dict[str, list[str]]:
    """Return the names for each request. The key is calculated, and not read from the file."""
    names: dict[str, list[str]] = {}
    for name, recording in files.items():
        with contextlib.suppress(KeyMaterialError, RecursionError):
            names.setdefault(request_key(recording.key_material), []).append(name)
    return names


def _find(
    prepared: "PreparedGrade", files: _BaseFiles, by_key: Mapping[str, Sequence[str]]
) -> tuple[GradeCause, int, str | None] | None:
    """Return the points and the model of the grade of the same request, or of the same case.

    More than one file can have the same request. The file with the same name is the best one, then
    the files of the same case, then all. The worst grade of these counts: a pull request selects
    its ids, and a change that helps the score must be visible.
    """
    reply: str | None = prepared.reply
    cause = GradeCause.SAME_REQUEST
    if names := by_key.get(prepared.request_key):
        case = f"{prepared.case.case.id}."
        same_case = [name for name in names if name.startswith(case)]
        names = [prepared.name] if prepared.name in names else same_case or names
    elif prepared.name in files:
        names, cause = [prepared.name], GradeCause.NEW_REPLY
        reply = _old_reply(files[prepared.name].key_material, prepared.material)
    if not names or reply is None:
        return None
    found: list[tuple[GradeCause, int, str | None]] = []
    for response in (files[name].response for name in names):
        with contextlib.suppress(InvalidGradeError):
            points = prepared.grader.grade(response.text, reply).points
            found.append((cause, points, response.model))
    worst = max if _lower_is_better(prepared) else min
    return worst(found, key=itemgetter(1), default=None)


def _old_reply(old: Mapping[str, JsonValue], new: Mapping[str, JsonValue]) -> str | None:
    """Return the reply that the old request has, if the two grades are comparable.

    They are not comparable with a different judge or ``expected`` text, or with an equal reply,
    because then only the input is different. A new input with a new reply is comparable: a changed
    prompt has this effect on each case.
    """
    try:
        if canonical_bytes(_grader_part(old)) != canonical_bytes(_grader_part(new)):
            return None
        before, after = _data(old), _data(new)
        if before.get("expected") != after.get("expected"):
            return None
    except (KeyMaterialError, ValueError, RecursionError):
        return None
    reply = before.get("reply")
    return reply if isinstance(reply, str) and reply != after.get("reply") else None


def _grader_part(material: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """Return the material with only the first message, which has the rubric and the scale."""
    messages = material.get("messages")
    return {**material, "messages": messages[:-1] if isinstance(messages, list) else None}


def _data(material: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """Return the data of the last message: the input, the ``expected`` text, and the reply."""
    messages = material.get("messages")
    last = messages[-1] if isinstance(messages, list) and messages else None
    content = last.get("content") if isinstance(last, dict) else None
    data = json.loads(content) if isinstance(content, str) else None
    return data if isinstance(data, dict) else {}


def _old_material(
    grades: Sequence["PreparedGrade"], files: _BaseFiles
) -> Mapping[str, JsonValue] | None:
    """Return the key material of a grade that the grader has on the base.

    The file of a case that is still there comes first. Another file can be of an older judge.
    """
    end = f".{grades[0].grader.grader_id}"
    names = [item.name for item in grades] + [name for name in files if name.endswith(end)]
    return next((files[name].key_material for name in names if name in files), None)


def _changed_parts(old: Mapping[str, JsonValue], new: Mapping[str, JsonValue]) -> str:
    """Return the names of what is different in the grader, for example ``model, params``."""
    before, after = _grader_part(old), _grader_part(new)
    try:
        names = [
            _FIELDS.get(key, key)
            for key in sorted(before.keys() | after.keys())
            if canonical_bytes(before.get(key)) != canonical_bytes(after.get(key))
        ]
    except (KeyMaterialError, RecursionError):
        return ""
    return ", ".join(dict.fromkeys(names))


def _model(item: "EvaluatedGrade") -> str | None:
    return item.status.recording.response.model if isinstance(item.status, Fresh) else None


def _mixed_models(grades: Sequence["EvaluatedGrade"]) -> Iterator[str]:
    """Yield a warning for each metric with grades of more than one model.

    The name in the config can be an alias, and the provider can move it to a new model.
    """
    found: dict[str, dict[str, None]] = {}
    for item in grades:
        if item.grade is not None and (model := _model(item)) is not None:
            found.setdefault(item.prepared.metric, {})[quoted(model)] = None
    for metric, models in found.items():
        if len(models) > 1:
            names = first_names(list(models), _MAX_MODELS)
            yield f"{metric}: the grades come from {len(models)} models: {names}"
