import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
from conftest import windows, write

from revocamen import tasks as tasks_module
from revocamen.changes import ChangeSet
from revocamen.restore import bring_back
from revocamen.tasks import Task, Tasks
from revocamen.vault import Vault, VaultError

TOOL = "claude-code"


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    return Vault(tmp_path / "vault")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    write(tmp_path / "project" / "main.txt", b"main")
    return (tmp_path / "project").resolve()


@pytest.fixture
def documents(tmp_path: Path) -> Path:
    write(tmp_path / "documents" / "letter.txt", b"letter")
    return (tmp_path / "documents").resolve()


@pytest.fixture
def tasks(vault: Vault, project: Path, documents: Path) -> Tasks:
    made = Tasks(vault)
    made.protect(project)
    made.protect(documents)
    return made


def changed(tasks: Tasks, task_id: int) -> dict[str, set[str]]:
    """The changed paths per folder name. Fails if a folder couldn't be compared."""
    found = tasks.changes(task_id)
    assert all(not changes.unknown for changes in found.values()), found
    return {
        path.name: {change.path for change in changes.changes}
        for path, changes in found.items()
    }


def get(tasks: Tasks, task_id: int) -> Task:
    return next(task for task in tasks.list() if task.id == task_id)


def fail_for(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """Make the snapshot of the folders with these names fail."""
    real = Vault.snapshot

    def snapshot(self: Vault, root: Path, *arguments, **options) -> int:
        if root.name in names:
            raise PermissionError(13, "a system message with a path")
        return real(self, root, *arguments, **options)

    monkeypatch.setattr(Vault, "snapshot", snapshot)


def test_task_from_start_to_end(tasks: Tasks, project: Path) -> None:
    task_id = tasks.start(TOOL, "Shorten the text", "session", "p1")
    running = get(tasks, task_id)
    assert (running.ending, running.ended_ns, running.problems) == ("open", None, ())
    assert all(c.unknown == {"": tasks_module.STILL_OPEN} for c in tasks.changes(task_id).values())

    write(project / "main.txt", b"m")
    tasks.end(task_id, "done", "p1")
    task = get(tasks, task_id)
    assert task.requests == ("Shorten the text",)
    assert (task.tool, task.ending, task.overlaps, task.problems) == (TOOL, "done", (), ())
    assert task.ended_ns is not None and task.ended_ns > task.started_ns
    assert changed(tasks, task_id) == {"project": {"main.txt"}, "documents": set()}


def test_edit_between_two_tasks_belongs_to_neither(tasks: Tasks, project: Path) -> None:
    first = tasks.start(TOOL, "one", "session", "p1")
    write(project / "one.txt", b"1")
    tasks.end(first, "done", "p1")
    write(project / "mine.txt", b"by hand")
    second = tasks.start(TOOL, "two", "session", "p2")
    write(project / "two.txt", b"2")
    tasks.end(second, "done", "p2")
    write(project / "later.txt", b"by hand")

    assert first != second
    assert changed(tasks, first)["project"] == {"one.txt"}
    assert changed(tasks, second)["project"] == {"two.txt"}
    assert [task.overlaps for task in tasks.list()] == [(), ()]
    assert [task.id for task in tasks.list()] == [second, first]
    assert [task.id for task in tasks.list(limit=1)] == [second]


def test_unchanged_folders_share_one_snapshot(tasks: Tasks, tmp_path: Path) -> None:
    for number in range(5):
        tasks.end(tasks.start(TOOL, "look", "session", f"p{number}"), "done", f"p{number}")
    with closing(sqlite3.connect(tmp_path / "vault" / "vault.db")) as db:
        assert db.execute("SELECT count(*) FROM snapshots").fetchone()[0] == 2


def test_request_joins_a_task_that_is_open(tasks: Tasks, project: Path) -> None:
    first = tasks.start(TOOL, "one", "session", "p1")
    write(project / "one.txt", b"1")
    assert tasks.start(TOOL, "and this", "session", "p2") == first
    write(project / "two.txt", b"2")
    tasks.end(first, "done", "p2")
    assert get(tasks, first).requests == ("one", "and this")
    assert changed(tasks, first)["project"] == {"one.txt", "two.txt"}


def test_background_work_that_finishes_later(tasks: Tasks, project: Path) -> None:
    first = tasks.start(TOOL, "one", "session", "p1")
    write(project / "one.txt", b"1")
    tasks.end(first, "background", "p1")
    waiting = get(tasks, first)
    assert (waiting.ending, waiting.ended_ns) == ("background", None)
    assert changed(tasks, first)["project"] == {"one.txt"}

    write(project / "later.txt", b"2")
    assert tasks.start(TOOL, "a report", "session", "p2") == first
    assert get(tasks, first).ending == "open"
    tasks.end(first, "done", "p2")
    assert get(tasks, first).ending == "done"
    assert changed(tasks, first)["project"] == {"one.txt", "later.txt"}


@pytest.mark.parametrize("ending", ["interrupted", "failed"])
def test_other_endings_have_their_changes(tasks: Tasks, project: Path, ending: str) -> None:
    task_id = tasks.start(TOOL, "one", "session", "p1")
    write(project / "half.txt", b"1")
    tasks.end(task_id, ending, "p1")
    assert get(tasks, task_id).ending == ending
    assert changed(tasks, task_id)["project"] == {"half.txt"}
    assert tasks.start(TOOL, "two", "session", "p2") != task_id


def test_the_same_event_twice_changes_nothing(tasks: Tasks, project: Path) -> None:
    task_id = tasks.start(TOOL, "one", "session", "p1")
    assert tasks.start(TOOL, "one", "session", "p1") == task_id
    write(project / "one.txt", b"1")
    tasks.end(task_id, "done", "p1")
    before = tasks.list()
    write(project / "mine.txt", b"by hand")
    tasks.end(task_id, "done", "p1")
    tasks.end(task_id, "failed", "p1")
    tasks.end(task_id, "done")
    assert tasks.start(TOOL, "one", "session", "p1") == task_id
    assert tasks.list() == before
    assert changed(tasks, task_id)["project"] == {"one.txt"}


def test_end_that_arrives_after_the_next_request_has_joined(
    tasks: Tasks, project: Path
) -> None:
    """After Esc, the next request can overtake the end of the first one."""
    task_id = tasks.start(TOOL, "one", "session", "p1")
    assert tasks.start(TOOL, "two", "session", "p2") == task_id
    tasks.end(task_id, "interrupted", "p1")
    write(project / "two.txt", b"2")
    tasks.end(task_id, "done", "p2")
    assert get(tasks, task_id).ending == "done"
    assert changed(tasks, task_id)["project"] == {"two.txt"}


def test_tool_that_works_on_after_its_first_stop(tasks: Tasks, project: Path) -> None:
    task_id = tasks.start(TOOL, "one", "session", "p1")
    tasks.end(task_id, "done", "p1")
    write(project / "more.txt", b"1")
    tasks.end(task_id, "done", "p1", went_on=True)
    assert changed(tasks, task_id)["project"] == {"more.txt"}


def test_task_that_is_never_ended_runs_up_to_the_next_copy(
    tasks: Tasks, project: Path
) -> None:
    lost = tasks.start(TOOL, "one", "session", "p1")
    write(project / "lost.txt", b"1")
    tasks.end(lost, "not seen")
    assert all(
        found.unknown == {"": tasks_module.NO_COPY_SINCE}
        for found in tasks.changes(lost).values()
    )
    following = tasks.start(TOOL, "two", "session", "p2")
    write(project / "two.txt", b"2")
    tasks.end(following, "done", "p2")

    task = get(tasks, lost)
    assert (task.ending, task.ended_ns, task.overlaps) == ("not seen", None, ())
    assert task.problems == (tasks_module.END_NOT_SEEN,)
    assert changed(tasks, lost)["project"] == {"lost.txt"}
    assert changed(tasks, following)["project"] == {"two.txt"}


def test_forgotten_task_is_closed_and_a_late_end_still_counts(
    tasks: Tasks, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = tasks.start(TOOL, "one", "session", "p1")
    with monkeypatch.context() as patch:
        patch.setattr(tasks_module, "UNSEEN_AFTER_NS", -1)
        assert get(tasks, slow).ending == "not seen"
    write(project / "slow.txt", b"1")
    tasks.end(slow, "done", "p1")
    assert (get(tasks, slow).ending, get(tasks, slow).problems) == ("done", ())
    assert changed(tasks, slow)["project"] == {"slow.txt"}


def test_two_sessions_at_once_both_list_a_change(tasks: Tasks, project: Path) -> None:
    first = tasks.start(TOOL, "one", "session 1", "p1")
    second = tasks.start(TOOL, "two", "session 2", "p1")
    write(project / "whose.txt", b"1")
    tasks.end(first, "done", "p1")
    tasks.end(second, "done", "p1")
    third = tasks.start(TOOL, "three", "session 1", "p2")
    assert changed(tasks, first)["project"] == {"whose.txt"}
    assert changed(tasks, second)["project"] == {"whose.txt"}
    assert get(tasks, first).overlaps == (second,)
    assert get(tasks, second).overlaps == (first,)
    assert get(tasks, third).overlaps == ()


def test_pasted_requests_are_tasks_of_their_own(tasks: Tasks) -> None:
    first = tasks.start("pasted", "one")
    second = tasks.start("pasted", "two")
    assert first != second
    assert get(tasks, first).overlaps == (second,)
    assert tasks.find("pasted", "") is None


def test_many_events_at_the_same_moment(vault: Vault, tasks: Tasks) -> None:
    ready = threading.Barrier(8)

    def turn(number: int) -> int:
        own = Tasks(vault)
        ready.wait()
        task_id = own.start(TOOL, f"request {number}", f"session {number}", "p1")
        own.end(task_id, "done", "p1")
        return task_id

    with ThreadPoolExecutor(8) as pool:
        ids = list(pool.map(turn, range(8)))
    assert len(set(ids)) == 8
    found = [task for task_id in ids for task in tasks.list(only=task_id)]
    assert {task.requests for task in found} == {(f"request {n}",) for n in range(8)}
    assert all((task.ending, task.problems) == ("done", ()) for task in tasks.list())


def test_same_event_at_the_same_moment_is_one_task(vault: Vault, tasks: Tasks) -> None:
    ready = threading.Barrier(4)

    def begin(_: int) -> int:
        own = Tasks(vault)
        ready.wait()
        return own.start(TOOL, "one", "session", "p1")

    with ThreadPoolExecutor(4) as pool:
        assert len(set(pool.map(begin, range(4)))) == 1
    assert tasks.list()[0].requests == ("one",)


def test_one_folder_fails_at_the_start(
    tasks: Tasks, project: Path, documents: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        fail_for(patch, "documents")
        task_id = tasks.start(TOOL, "one", "session", "p1")
    write(project / "one.txt", b"1")
    tasks.end(task_id, "done", "p1")
    problems = get(tasks, task_id).problems
    assert len(problems) == 1
    assert problems[0].startswith(f"{documents}: {tasks_module.AT_START}")
    assert "permission" in problems[0] and "system message" not in problems[0]
    found = tasks.changes(task_id)
    assert [change.path for change in found[project].changes] == ["one.txt"]
    assert found[documents].changes == []
    assert set(found[documents].unknown) == {""}


def test_one_folder_fails_at_the_end(
    tasks: Tasks, project: Path, documents: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id = tasks.start(TOOL, "one", "session", "p1")
    write(project / "one.txt", b"1")
    write(documents / "two.txt", b"2")
    with monkeypatch.context() as patch:
        fail_for(patch, "documents")
        tasks.end(task_id, "done", "p1")
    assert set(tasks.changes(task_id)[documents].unknown) == {""}
    following = tasks.start(TOOL, "two", "session", "p2")
    # The next copy shows the changes, and the problem is still there to see.
    assert changed(tasks, task_id) == {"project": {"one.txt"}, "documents": {"two.txt"}}
    assert tasks_module.AT_END in get(tasks, task_id).problems[0]
    assert get(tasks, following).problems == ()
    assert get(tasks, following).overlaps == ()


def test_protected_folder_that_the_task_deleted(
    vault: Vault, tasks: Tasks, tmp_path: Path, documents: Path
) -> None:
    task_id = tasks.start(TOOL, "Clean up", "session", "p1")
    assert documents.parent == tmp_path.resolve()
    os.unlink(documents / "letter.txt")
    os.rmdir(documents)
    tasks.end(task_id, "done", "p1")
    gone = ChangeSet([], {"": tasks_module.GONE_AT_END})
    assert tasks.changes(task_id)[documents] == gone
    assert get(tasks, task_id).problems == (f"{documents}: {tasks_module.GONE_AT_END}",)

    before, after = tasks.snapshots(task_id)[documents]
    assert before is not None and after is None
    bring_back(vault, before)
    assert (documents / "letter.txt").read_bytes() == b"letter"
    tasks.start(TOOL, "two", "session", "p2")
    assert tasks.changes(task_id)[documents] == gone  # it doesn't turn into "no changes"


@windows
def test_folder_that_became_a_link_is_not_followed(
    tasks: Tasks, tmp_path: Path, documents: Path, junction
) -> None:
    write(tmp_path / "elsewhere" / "private.txt", b"not protected")
    os.rename(documents, tmp_path / "old documents")
    junction(documents, tmp_path / "elsewhere")
    task_id = tasks.start(TOOL, "one", "session", "p1")
    assert any("link" in problem for problem in get(tasks, task_id).problems)
    assert tasks.snapshots(task_id)[documents][0] is None


def test_protecting_and_unprotecting_during_a_task(
    tasks: Tasks, tmp_path: Path, documents: Path
) -> None:
    write(tmp_path / "photos" / "a.jpg", b"a")
    task_id = tasks.start(TOOL, "one", "session", "p1")
    photos = tasks.protect(tmp_path / "photos").path
    tasks.unprotect(documents)
    tasks.end(task_id, "done", "p1")
    found = tasks.changes(task_id)
    assert found[photos].unknown == {"": tasks_module.NOT_YET_PROTECTED}
    assert found[documents].unknown == {"": tasks_module.UNPROTECTED}


def test_protected_folders(vault: Vault, tasks: Tasks, project: Path, tmp_path: Path) -> None:
    write(project / "cache" / "x.txt", b"x")
    folder = tasks.protect(project, excluded=["cache"], max_file_bytes=1000)
    assert (folder.path, folder.excluded, folder.max_file_bytes) == (project, ("cache",), 1000)
    assert Tasks(vault).folders()[1] == folder
    assert len(tasks.folders()) == 2

    for bad, error in ((tmp_path, VaultError), (tmp_path / "missing", OSError)):
        with pytest.raises(error):
            tasks.protect(bad)
    assert len(tasks.folders()) == 2

    tasks.unprotect(project)
    assert [folder.path.name for folder in tasks.folders()] == ["documents"]
    with pytest.raises(VaultError, match="not protected"):
        tasks.unprotect(project)


def test_nothing_protected_is_a_problem(vault: Vault) -> None:
    tasks = Tasks(vault)
    task_id = tasks.start("pasted", "one")
    tasks.end(task_id, "done")
    assert get(tasks, task_id).problems == (tasks_module.NOTHING_PROTECTED,)


def test_unknown_task_and_ending(tasks: Tasks) -> None:
    for use in (tasks.changes, tasks.snapshots, lambda number: tasks.end(number, "done")):
        with pytest.raises(VaultError, match="no task"):
            use(99)
    with pytest.raises(ValueError):
        tasks.end(tasks.start("pasted", "one"), "finished")


def test_request_with_half_a_character(tasks: Tasks) -> None:
    task_id = tasks.start(TOOL, "odd \ud800 æøå 🎉", "session", "p1")
    assert get(tasks, task_id).requests == ("odd ? æøå 🎉",)


def test_vault_still_opens_with_the_list_of_tasks_in_it(tasks: Tasks, tmp_path: Path) -> None:
    assert (tmp_path / "vault" / "tasks.db").is_file()
    assert len(Tasks(Vault(tmp_path / "vault")).folders()) == 2


def test_folder_inside_a_protected_one_is_refused(tasks: Tasks, tmp_path: Path) -> None:
    (tmp_path / "outer" / "middle" / "inner").mkdir(parents=True)
    tasks.protect(tmp_path / "outer" / "middle")
    before = tasks.folders()
    for place in ("outer", "outer/middle/inner"):
        with pytest.raises(VaultError, match="already protected"):
            tasks.protect(tmp_path / place)
    assert tasks.folders() == before
    tasks.protect(tmp_path / "outer" / "middle", excluded=["inner"])  # itself is fine
