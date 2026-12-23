"""Requests while a background command, such as a web server, never stops.

The events have the shape that a real session sends. Their contents are invented.
"""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from conftest import write
from test_hook import (  # noqa: F401  (the fixtures are used by name)
    changed,
    documents,
    environment,
    event,
    project,
    run_changed,
    send,
    start_hook,
    tasks,
)

from revocamen import tasks as tasks_module
from revocamen.tasks import (
    AT_END,
    AT_START,
    COMMAND_FROM_BEFORE,
    COMMAND_LEFT_RUNNING,
    NO_REQUEST,
    Tasks,
)
from revocamen.vault import Vault, VaultError

SERVER = {"id": "invented-1", "type": "shell", "status": "running"}
MONITOR = {"id": "invented-2", "type": "monitor", "status": "running"}
SUBAGENT = {"id": "invented-3", "type": "subagent", "status": "running"}
NOTICE = "<task-notification>\n<task-id>invented-1</task-id>\n</task-notification>"

Send = Callable[[dict], None]


def prompt(prompt_id: str, text: str, session: str = "s1") -> dict:
    return event("UserPromptSubmit", prompt_id, session, prompt=text)


def stop(prompt_id: str, *running: object, session: str = "s1") -> dict:
    return event("Stop", prompt_id, session, background_tasks=list(running))


def snapshot_count(tmp_path: Path) -> int:
    with closing(sqlite3.connect(tmp_path / "vault" / "vault.db")) as db:
        return db.execute("SELECT count(*) FROM snapshots").fetchone()[0]


def fail_for_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    real = Vault.snapshot

    def snapshot(self: Vault, root: Path, *arguments, **options) -> int:
        if root.name == "documents":
            raise PermissionError(13, "a system message")
        return real(self, root, *arguments, **options)

    monkeypatch.setattr(Vault, "snapshot", snapshot)


def test_requests_in_a_row_while_a_server_runs(
    tasks: Tasks, project: Path, send: Send
) -> None:
    send(prompt("p1", "Start the server"))
    write(project / "one.txt", b"1")
    send(stop("p1", SERVER))
    assert tasks.list()[0].ending == "background"
    write(project / "by-server.txt", b"between the requests")

    send(prompt("p2", "Change the title"))
    write(project / "two.txt", b"2")
    send(stop("p2", SERVER, MONITOR))
    send(prompt("p3", "And the footer"))
    write(project / "three.txt", b"3")
    send(stop("p3"))

    third, second, first = tasks.list()
    assert [task.requests for task in (first, second, third)] == [
        ("Start the server",),
        ("Change the title",),
        ("And the footer",),
    ]
    assert {task.ending for task in (first, second, third)} == {"done"}
    assert first.ended_ns == second.started_ns
    assert first.problems == (COMMAND_LEFT_RUNNING,)
    assert second.problems == (COMMAND_FROM_BEFORE, COMMAND_LEFT_RUNNING)
    assert third.problems == (COMMAND_FROM_BEFORE,)
    assert {task.overlaps for task in (first, second, third)} == {()}
    assert changed(tasks, first.id) == {"project/one.txt", "project/by-server.txt"}
    assert changed(tasks, second.id) == {"project/two.txt"}
    assert changed(tasks, third.id) == {"project/three.txt"}


def test_one_snapshot_is_the_end_of_one_task_and_the_start_of_the_next(
    tasks: Tasks, project: Path, tmp_path: Path, send: Send, monkeypatch: pytest.MonkeyPatch
) -> None:
    send(prompt("p1", "one"))
    send(stop("p1", SERVER))
    write(project / "by-server.txt", b"x")
    taken: list[str] = []
    real = Vault.snapshot

    def count(self: Vault, root: Path, *arguments, **options) -> int:
        taken.append(root.name)
        return real(self, root, *arguments, **options)

    monkeypatch.setattr(Vault, "snapshot", count)
    before = snapshot_count(tmp_path)
    send(prompt("p2", "two"))
    assert sorted(taken) == ["documents", "project"]
    assert snapshot_count(tmp_path) == before + 1  # documents didn't change
    new, old = tasks.list()
    ends = {path: after for path, (_, after) in tasks.snapshots(old.id).items()}
    starts = {path: first for path, (first, _) in tasks.snapshots(new.id).items()}
    assert ends == starts and None not in ends.values()


def test_notification_joins_the_task_that_waits(
    tasks: Tasks, project: Path, tmp_path: Path, send: Send
) -> None:
    send(prompt("p1", "Run the long command"))
    send(stop("p1", SERVER))
    write(project / "result.txt", b"x")
    send(prompt("p2", NOTICE))
    assert tasks.list()[0].ending == "open"
    send(stop("p2"))
    (task,) = tasks.list()
    assert (task.requests, task.ending, task.problems) == (
        ("Run the long command",),
        "done",
        (),
    )
    assert changed(tasks, task.id) == {"project/result.txt"}
    assert b"task-notification" not in (tmp_path / "vault" / "tasks.db").read_bytes()


def test_notification_after_which_another_command_still_runs(
    tasks: Tasks, project: Path, send: Send
) -> None:
    send(prompt("p1", "one"))
    send(stop("p1", SERVER, MONITOR))
    send(prompt("p2", NOTICE))
    send(stop("p2", SERVER))
    send(prompt("p3", "two"))
    second, first = tasks.list()
    assert (first.requests, first.ending) == (("one",), "done")
    assert second.requests == ("two",)


def test_notification_while_no_task_waits_is_a_task_of_its_own(
    tasks: Tasks, project: Path, send: Send
) -> None:
    send(prompt("p1", "one"))
    write(project / "one.txt", b"x")
    send(stop("p1"))
    send(prompt("p2", NOTICE))
    send(prompt("p2", NOTICE))  # the same event twice
    write(project / "after-report.txt", b"x")
    send(stop("p2"))
    report, first = tasks.list()
    assert first.requests == ("one",)
    assert (report.requests, report.ending, report.problems) == ((NO_REQUEST,), "done", ())
    assert changed(tasks, report.id) == {"project/after-report.txt"}


def test_person_who_joins_a_task_made_of_a_notification(tasks: Tasks, send: Send) -> None:
    send(prompt("p1", NOTICE))
    send(prompt("p2", "one"))
    (task,) = tasks.list()
    assert task.requests == ("one",)


@pytest.mark.parametrize(
    "running",
    [
        [SUBAGENT],
        [SERVER, SUBAGENT],
        [SERVER, {"type": "something new"}],
        [{"id": "no type"}],
        [{"type": ["shell"]}],
        ["shell"],
    ],
    ids=["subagent", "both", "unknown", "no type", "odd type", "not an object"],
)
def test_request_still_joins_while_other_work_runs(
    tasks: Tasks, send: Send, running: list
) -> None:
    send(prompt("p1", "one"))
    send(stop("p1", *running))
    send(prompt("p2", "two"))
    (task,) = tasks.list()
    assert (task.requests, task.problems) == (("one", "two"), ())


def test_request_in_the_middle_of_a_turn_still_joins(tasks: Tasks, send: Send) -> None:
    send(prompt("p1", "one"))
    send(stop("p1", SERVER))
    send(prompt("p2", "two"))
    send(prompt("p3", "sent while it worked"))
    assert [task.requests for task in tasks.list()] == [
        ("two", "sent while it worked"),
        ("one",),
    ]


def test_same_events_again_do_not_open_the_old_task(
    tasks: Tasks, project: Path, send: Send
) -> None:
    send(prompt("p1", "one"))
    send(stop("p1", SERVER))
    send(prompt("p2", "two"))
    before = tasks.list()
    write(project / "two.txt", b"x")
    for again in (prompt("p1", "one"), stop("p1", SERVER), stop("p1"), prompt("p2", "two")):
        send(again)
    assert tasks.list() == before
    assert changed(tasks, before[1].id) == set()


def test_server_that_ran_overnight(
    tasks: Tasks, send: Send, monkeypatch: pytest.MonkeyPatch
) -> None:
    send(prompt("p1", "one"))
    send(stop("p1", SERVER))
    monkeypatch.setattr(tasks_module, "UNSEEN_AFTER_NS", -1)
    send(prompt("p2", "two"))
    monkeypatch.undo()
    second, first = tasks.list()
    assert (first.ending, first.problems) == ("done", (COMMAND_LEFT_RUNNING,))
    assert (second.ending, second.problems) == ("open", (COMMAND_FROM_BEFORE,))


def test_another_session_is_not_closed_but_overlaps(
    tasks: Tasks, project: Path, send: Send
) -> None:
    send(prompt("p1", "one", session="s1"))
    send(stop("p1", SERVER, session="s1"))
    send(prompt("p1", "two", session="s2"))
    write(project / "whose.txt", b"x")
    send(stop("p1", session="s2"))
    send(prompt("p2", "three", session="s1"))
    third, second, first = tasks.list()
    assert (first.overlaps, second.overlaps, third.overlaps) == ((second.id,), (first.id,), ())
    assert changed(tasks, first.id) == changed(tasks, second.id) == {"project/whose.txt"}


@pytest.mark.parametrize(("how", "code"), [("hang", 0), ("die", 9)])
def test_hook_stopped_between_closing_the_old_task_and_the_snapshot(
    tasks: Tasks,
    tmp_path: Path,
    project: Path,
    documents: Path,
    environment: dict[str, str],
    how: str,
    code: int,
) -> None:
    vault = tmp_path / "vault"
    start_hook(vault, prompt("p1", "one"), environment, tmp_path)
    write(project / "one.txt", b"1")
    write(documents / "one.txt", b"1")
    start_hook(vault, stop("p1", SERVER), environment, tmp_path)
    done = run_changed(how, vault, prompt("p2", "two"), environment)
    assert (done.returncode, done.stdout, done.stderr) == (code, b"", b"")

    # The project was finished. The documents have no copy between the two tasks.
    second, first = tasks.list()
    assert (first.ending, first.requests) == ("done", ("one",))
    assert (second.ending, second.requests) == ("open", ("two",))
    assert first.problems[0] == COMMAND_LEFT_RUNNING
    assert first.problems[1].startswith(f"{documents}: {AT_END}")
    assert second.problems[0] == COMMAND_FROM_BEFORE
    assert second.problems[1].startswith(f"{documents}: {AT_START}")
    assert len(first.problems) == len(second.problems) == 2
    assert [c.path for c in tasks.changes(first.id)[project].changes] == ["one.txt"]
    assert set(tasks.changes(first.id)[documents].unknown) == {""}

    # The next copy fills the gap. It also holds what the second task did, and says so.
    write(documents / "two.txt", b"2")
    start_hook(vault, stop("p2"), environment, tmp_path)
    second, first = tasks.list()
    assert changed(tasks, first.id) == {
        "project/one.txt",
        "documents/one.txt",
        "documents/two.txt",
    }
    assert AT_END in first.problems[1]
    assert (first.overlaps, second.overlaps) == ((second.id,), (first.id,))
    assert set(tasks.changes(second.id)[documents].unknown) == {""}


def test_old_task_whose_end_snapshot_fails(
    tasks: Tasks,
    project: Path,
    documents: Path,
    send: Send,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    send(prompt("p1", "one"))
    write(project / "one.txt", b"1")
    write(documents / "one.txt", b"1")
    send(stop("p1", SERVER))
    with monkeypatch.context() as patch:
        fail_for_documents(patch)
        send(prompt("p2", "two"))
    second, first = tasks.list()
    assert first.ending == "done"
    assert first.problems[1].startswith(f"{documents}: {AT_END}")
    assert second.problems[1].startswith(f"{documents}: {AT_START}")
    assert "permission" in first.problems[1] and "permission" in second.problems[1]
    # The earlier copy, from the end of its turn, isn't passed off as the end.
    assert set(tasks.changes(first.id)[documents].unknown) == {""}
    assert [c.path for c in tasks.changes(first.id)[project].changes] == ["one.txt"]

    send(stop("p2"))
    assert changed(tasks, first.id) == {"project/one.txt", "documents/one.txt"}


def test_list_from_another_version_is_refused(tasks: Tasks, tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "vault" / "tasks.db")) as db:
        db.execute("PRAGMA user_version = 1")
    with pytest.raises(VaultError, match="another version"):
        Tasks(Vault(tmp_path / "vault"))


@pytest.mark.parametrize(("running", "ending"), [(SERVER, "done"), (SUBAGENT, "interrupted")])
def test_claude_code_is_closed_while_something_still_runs(
    tasks: Tasks, project: Path, send: Send, running: dict, ending: str
) -> None:
    send(prompt("p1", "Start it"))
    send(stop("p1", running))
    write(project / "late.txt", b"before closing")
    send(event("SessionEnd", "p1"))
    assert tasks.list()[0].ending == ending
    assert "late.txt" in str(tasks.changes(tasks.list()[0].id))


def test_request_does_not_wait_long_for_a_restore(
    tasks: Tasks, project: Path, tmp_path: Path, send: Send, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tasks_module, "WAIT_AT_START", 0.1)
    with Vault(tmp_path / "vault").hold(project):  # as another program would
        send(prompt("p1", "Change something"))
    assert any("still running" in problem for problem in tasks.list()[0].problems)
