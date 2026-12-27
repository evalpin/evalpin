"""Tests for the rules of ``record --prune``: which file is a recording, and what permits a delete.

``tests/integration/test_record_prune.py`` tests the command. Each case here has a file that must
stay, because a lost file of a user is the worst error of this code.
"""

from __future__ import annotations

import errno
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from evalpin import record_prune
from evalpin.config import FakeProviderConfig, load_project
from evalpin.errors import UsageError
from evalpin.keys import build_grading_material
from evalpin.messages import Message, ProviderResponse
from evalpin.record_events import Pruned, RecordEvent, Warned
from evalpin.record_prune import Orphans
from evalpin.recordings import make_recording, write_recording

if TYPE_CHECKING:
    from evalpin.config import Project
    from evalpin.messages import JsonValue

DATA = ".evalpin/recordings"


def write(path: Path, *, grade: bool = False, text: str = "yes") -> Path:
    """Write the recording of a reply, or the recording of a grade."""
    material: dict[str, JsonValue] = build_grading_material(
        {}, FakeProviderConfig(type="fake"), "m", {}, [Message("user", "q")]
    )
    if not grade:
        del material["grader"]
        material["kind"] = "completion"
    response = ProviderResponse(text=text, model="m", finish_reason="stop", usage=None, raw={})
    path.parent.mkdir(parents=True, exist_ok=True)
    write_recording(path, make_recording(material, response, Decimal(0)))
    return path


def orphans(root: Path, *found: Path) -> Orphans:
    """Return the orphans with the state that the files have now."""
    states = {path: record_prune._state(path) for path in found}
    return Orphans(root, {p: s for p, s in states.items() if s is not None}, (), ())


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """Return a project. Its suite ``qa`` has the case ``a`` and no recording."""
    (tmp_path / "evalpin.yaml").write_text(
        "version: 1\n"
        "providers: {demo: {type: fake}}\n"
        "suites:\n"
        "  - name: qa\n"
        "    provider: demo\n"
        "    model: m\n"
        "    prompt: prompt.yaml\n"
        "    cases: cases.jsonl\n"
        "    graders: [{id: g, type: exact}]\n",
        encoding="utf-8",
    )
    (tmp_path / "prompt.yaml").write_text(
        "messages: [{role: user, content: q}]\n", encoding="utf-8"
    )
    (tmp_path / "cases.jsonl").write_text(
        '{"id": "a", "vars": {}, "expected": "yes"}\n', encoding="utf-8"
    )
    return tmp_path


def project(root: Path) -> Project:
    return load_project(root / "evalpin.yaml")


@pytest.mark.parametrize(
    ("name", "grade", "expected"),
    [
        ("qa/c1.json", False, True),
        ("qa/c1.judge.json", True, True),
        ("qa/c1.old.json", False, False),  # a copy that a user made of c1.json
        ("qa/C1.json", False, False),  # evalpin writes no capital letter
        ("qa/c1.Judge.json", True, False),
        ("QA/c1.json", False, False),
        ("qa/my notes.json", False, False),
        ("qa/c1..json", True, False),
    ],
)
def test_the_name_and_the_content_make_a_recording(
    tmp_path: Path, name: str, grade: bool, expected: bool
) -> None:
    assert record_prune._is_recording(write(tmp_path / name, grade=grade)) is expected


@pytest.mark.parametrize("content", ["", "{}", "[1, 2]", "my notes"])
def test_a_file_that_evalpin_cannot_read_is_not_a_recording(tmp_path: Path, content: str) -> None:
    path = tmp_path / "qa" / "c1.json"
    path.parent.mkdir()
    path.write_text(content, encoding="utf-8")
    assert record_prune._is_recording(path) is False


def test_a_file_that_is_gone_is_not_a_recording_and_has_no_state(tmp_path: Path) -> None:
    assert record_prune._is_recording(tmp_path / "qa" / "c1.json") is False
    assert record_prune._state(tmp_path / "qa" / "c1.json") is None


def test_find_divides_the_files(root: Path) -> None:
    qa = root / DATA / "qa"
    write(qa / "a.json")  # the case uses it
    orphan = write(qa / "b.json")
    other = write(qa / "b.old.json")
    removed = write(root / DATA / "gone" / "x.json")
    temporary = qa / ".b.json.0123456789abcdef.tmp"
    temporary.write_bytes(b"")
    score = root / ".evalpin" / ".scores.json.0123456789abcdef.tmp"
    score.write_bytes(b"")
    in_removed = root / DATA / "gone" / ".x.json.0123456789abcdef.tmp"
    in_removed.write_bytes(b"")
    for name in ("0123456789abcde", "0123456789abcdef0", "0123456789abcdeg"):
        (qa / f".b.json.{name}.tmp").write_bytes(b"")  # evalpin gives 16 hexadecimal characters

    found = record_prune.find(project(root), all_suites=True)
    assert list(found.recordings) == [orphan, removed]
    assert found.others == (other,)
    assert found.temporary == (temporary, in_removed, score)

    found = record_prune.find(project(root), all_suites=False)
    assert list(found.recordings) == [orphan]
    assert found.temporary == (temporary,)


def test_find_in_a_project_with_no_recordings(root: Path) -> None:
    assert record_prune.find(project(root), all_suites=True) == Orphans(root, {}, (), ())


def test_the_look_for_temporary_files_follows_no_link(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (target / ".b.json.0123456789abcdef.tmp").write_bytes(b"")
    (tmp_path / DATA).mkdir(parents=True)
    (tmp_path / DATA / "qa").symlink_to(target, target_is_directory=True)
    with pytest.raises(UsageError):
        record_prune._temporary_files(tmp_path / DATA / "qa")


def test_a_file_in_the_place_of_a_folder_has_no_temporary_files(tmp_path: Path) -> None:
    (tmp_path / "qa").write_bytes(b"")
    assert record_prune._temporary_files(tmp_path / "qa") == []


def test_a_file_that_cannot_be_read_does_not_count_as_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(path: Path) -> None:
        raise PermissionError(errno.EACCES, "Permission denied", str(path))

    with monkeypatch.context() as patch:
        patch.setattr("os.lstat", refuse)
        with pytest.raises(PermissionError):
            record_prune._state(tmp_path / "b.json")


def test_a_folder_that_cannot_be_read_is_one_clear_error(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_project: object, *, all_suites: bool) -> list[Path]:
        raise PermissionError(errno.EACCES, "Permission denied", str(all_suites))

    monkeypatch.setattr(record_prune, "orphan_recordings", refuse)
    with pytest.raises(UsageError) as caught:
        record_prune.find(project(root), all_suites=True)
    assert caught.value.lines() == [
        "error: cannot look for orphan recordings. Permission denied. "
        "Check the permissions of the folders in .evalpin/."
    ]


def test_show_names_the_files_and_deletes_nothing(tmp_path: Path) -> None:
    path = write(tmp_path / DATA / "qa" / "b.json")
    state = orphans(tmp_path, path).recordings
    events: list[RecordEvent] = []
    Orphans(tmp_path, state, (tmp_path / "x.json",), (tmp_path / ".t.tmp",)).show(events.append)
    assert events == [
        Pruned([f"{DATA}/qa/b.json"], deleted=False),
        Warned("not deleted, because they are not the recording of a case (1): x.json"),
        Warned("temporary files. If no other run is active, delete them (1): .t.tmp"),
    ]
    assert path.exists()


def test_delete_takes_only_a_file_with_the_same_state_in_both_lists(tmp_path: Path) -> None:
    qa = tmp_path / DATA / "qa"
    same, used, gone = (write(qa / f"{name}.json") for name in ("same", "used", "gone"))
    replaced, late = (write(qa / f"{name}.json") for name in ("replaced", "late"))
    before = orphans(tmp_path, same, used, gone, replaced, late)
    write(replaced, text="a new reply")  # before the second look
    gone.unlink()
    again = orphans(tmp_path, same, replaced, late)  # a case uses "used" again
    write(late, text="a new reply")  # after the second look

    events: list[RecordEvent] = []
    before.delete(again, events.append)
    assert sorted(path.name for path in qa.iterdir()) == ["late.json", "replaced.json", "used.json"]
    assert events == [
        Pruned([f"{DATA}/qa/same.json"], deleted=True),
        Warned(
            "not deleted, because the files or the cases changed during the run (3): "
            f"{DATA}/qa/used.json, {DATA}/qa/replaced.json, {DATA}/qa/late.json"
        ),
    ]


def test_an_error_names_the_file_and_what_is_already_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qa = tmp_path / DATA / "qa"
    first, second, third = (write(qa / f"{name}.json") for name in ("a", "b", "c"))
    found = orphans(tmp_path, first, second, third)
    real = Path.unlink

    def unlink(path: Path) -> None:
        if path == second:
            raise PermissionError(errno.EACCES, "Permission denied")
        real(path)

    monkeypatch.setattr(Path, "unlink", unlink)
    events: list[RecordEvent] = []
    with pytest.raises(UsageError) as caught:
        found.delete(found, events.append)
    assert caught.value.what == f"cannot delete the recording {DATA}/qa/b.json"
    assert events == [Pruned([f"{DATA}/qa/a.json"], deleted=True)]
    assert sorted(path.name for path in qa.iterdir()) == ["b.json", "c.json"]
