"""Tasks that changed nothing in a protected folder: not listed, and their text goes."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from conftest import write

from revocamen import hook
from revocamen import tasks as tasks_module
from revocamen.check import NOTHING_ASKED, check
from revocamen.describe import Description
from revocamen.tasks import REMOVED_REQUEST, Tasks
from revocamen.vault import Vault

TOOL = "claude-code"
SECRET = "a private question about something else"


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    return Vault(tmp_path / "vault")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    write(tmp_path / "project" / "a.txt", b"a")
    return (tmp_path / "project").resolve()


@pytest.fixture
def tasks(vault: Vault, project: Path) -> Tasks:
    made = Tasks(vault)
    made.protect(project)
    return made


def stored(vault: Vault) -> bytes:
    return (vault.folder / "tasks.db").read_bytes()


def later(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks_module, "KEEP_TEXT_NS", 0)


def test_not_listed_and_the_text_goes_with_the_next_request(vault: Vault, tasks: Tasks) -> None:
    task_id = tasks.start(TOOL, SECRET, "s", "1")
    assert [task.id for task in tasks.list()] == [task_id]  # while it runs
    tasks.end(task_id, "done", "1")
    assert tasks.list() == []
    assert tasks.list(only=task_id)[0].requests == (SECRET,)  # the tool may still go on
    tasks.start(TOOL, "next", "s", "2")
    assert tasks.list(only=task_id)[0].requests == (REMOVED_REQUEST,)
    assert SECRET.encode() not in stored(vault)


def test_the_text_also_goes_after_an_hour(
    vault: Vault, tasks: Tasks, monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks.end(tasks.start(TOOL, SECRET, "s", "1"), "done", "1")
    tasks.list()
    assert SECRET.encode() in stored(vault)
    later(monkeypatch)
    tasks.list()
    assert SECRET.encode() not in stored(vault)


def test_a_task_with_a_change_keeps_everything(
    tasks: Tasks, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    later(monkeypatch)
    task_id = tasks.start(TOOL, "change it", "s", "1")
    write(project / "a.txt", b"b")
    tasks.end(task_id, "done", "1")
    tasks.start(TOOL, "next", "s", "2")
    assert tasks.list()[-1].requests == ("change it",)


def test_a_tool_that_goes_on_after_its_end_gets_its_task_back(
    tasks: Tasks, project: Path
) -> None:
    task_id = tasks.start(TOOL, "change it", "s", "1")
    tasks.end(task_id, "done", "1")
    assert tasks.list() == []
    write(project / "a.txt", b"b")  # another hook refused the end
    tasks.end(task_id, "done", "1", went_on=True)
    assert [task.requests for task in tasks.list()] == [("change it",)]


def test_anything_unknown_keeps_the_task(
    vault: Vault, tasks: Tasks, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path / "limited" / "large.bin", b"x" * 100)
    tasks.protect(tmp_path / "limited", max_file_bytes=10)
    task_id = tasks.start(TOOL, "one", "s", "1")
    tasks.end(task_id, "done", "1")
    later(monkeypatch)
    assert [task.requests for task in tasks.list()] == [("one",)]


def test_what_the_person_left_out_is_not_unknown(tasks: Tasks, project: Path) -> None:
    write(project / "out" / "b.txt", b"b")
    tasks.protect(project, ["out"])
    tasks.end(tasks.start(TOOL, "one", "s", "1"), "done", "1")
    assert tasks.list() == []


def test_a_task_that_could_not_be_saved_stays(
    tasks: Tasks, project: Path, tmp_path: Path
) -> None:
    task_id = tasks.start(TOOL, "one", "s", "1")
    project.rename(tmp_path / "away")
    tasks.end(task_id, "done", "1")
    assert tasks.list()[0].problems


def test_without_protected_folders_nothing_is_known(vault: Vault) -> None:
    tasks = Tasks(vault)
    tasks.end(tasks.start(TOOL, "one", "s", "1"), "done", "1")
    assert len(tasks.list()) == 1


def test_waiting_unseen_and_pasted_tasks_stay(tasks: Tasks) -> None:
    tasks.end(tasks.start(TOOL, "one", "a", "1"), "background", "1")
    tasks.end(tasks.start(TOOL, "two", "b", "1"), "not seen")
    tasks.end(tasks.start("pasted", "three"), "done")
    assert [task.requests for task in tasks.list()] == [("three",), ("two",), ("one",)]


def test_it_is_not_blamed_for_the_changes_of_another_task(tasks: Tasks, project: Path) -> None:
    working = tasks.start(TOOL, "work", "a", "1")
    asking = tasks.start(TOOL, "ask", "b", "1")
    assert tasks.list(only=working)[0].overlaps == (asking,)
    tasks.end(asking, "done", "1")
    write(project / "a.txt", b"b")
    tasks.end(working, "done", "1")
    assert tasks.list(only=working)[0].overlaps == ()


def test_the_list_of_the_version_before_is_upgraded(vault: Vault, tasks: Tasks, project: Path) -> None:
    task_id = tasks.start(TOOL, "old", "s", "1")
    write(project / "a.txt", b"b")
    tasks.end(task_id, "done", "1")
    with closing(sqlite3.connect(vault.folder / "tasks.db")) as db:
        db.executescript("ALTER TABLE tasks DROP COLUMN quiet; PRAGMA user_version = 2;")
    again = Tasks(vault)
    assert [task.requests for task in again.list()] == [("old",)]
    again.end(again.start(TOOL, "new", "s", "2"), "done", "2")
    assert [task.requests for task in Tasks(vault).list()] == [("old",)]


@pytest.mark.parametrize("last", ["Stop", "SessionEnd"])
def test_a_late_end_of_the_first_request_does_not_hide_the_second(
    vault: Vault, tasks: Tasks, project: Path, monkeypatch: pytest.MonkeyPatch, last: str
) -> None:
    def send(name: str, key: str, **more: object) -> None:
        event = {"hook_event_name": name, "session_id": "s", "prompt_id": key, **more}
        hook.handle(event, vault.folder)

    later(monkeypatch)
    send("UserPromptSubmit", "1", prompt="one")
    send("UserPromptSubmit", "2", prompt="two")  # after Esc
    send("Interrupt", "1")  # the end of the first comes late
    assert [task.requests for task in tasks.list()] == [("one", "two")]
    write(project / "a.txt", b"b")
    send(last, "2", background_tasks=[])
    (task,) = tasks.list()
    assert task.requests == ("one", "two")
    if last == "Stop":
        assert [c.path for c in tasks.changes(task.id)[project].changes] == ["a.txt"]


@pytest.mark.parametrize("ending", ["interrupted", "failed"])
def test_work_after_a_refused_end_that_ends_badly(
    tasks: Tasks, project: Path, ending: str
) -> None:
    task_id = tasks.start(TOOL, "change it", "s", "1")
    tasks.end(task_id, "done", "1")
    assert tasks.list() == []
    write(project / "a.txt", b"b")
    tasks.end(task_id, ending, "1")
    assert [(task.requests, task.ending) for task in tasks.list()] == [(("change it",), ending)]


def test_a_request_that_can_not_be_found_again_stays(tasks: Tasks) -> None:
    tasks.end(tasks.start(TOOL, "one", "s"), "done")
    assert len(tasks.list()) == 1


def test_a_removed_request_is_not_judged(
    tasks: Tasks, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    later(monkeypatch)
    task_id = tasks.start(TOOL, "change it", "s", "1")
    tasks.end(task_id, "done", "1")
    tasks.list()
    write(project / "a.txt", b"b")
    tasks.end(task_id, "done", "1", went_on=True)
    assert tasks.list()[0].requests == (REMOVED_REQUEST,)
    change = Description("a.txt", "edited", (), "", None)
    assert check(REMOVED_REQUEST, [change], None)[0].reason == NOTHING_ASKED
