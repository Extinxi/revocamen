import os
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

from conftest import windows, write
from revocamen import app, storage, vault as vault_module
from revocamen.restore import AFTER_NOTE, BEFORE_NOTE, EMPTY_NOTE, apply, plan
from revocamen.storage import DAY_NS, clean_up, plan_clean_up
from revocamen.tasks import Tasks
from revocamen.vault import Vault, VaultError


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    return Vault(tmp_path / "vault")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


@pytest.fixture
def tasks(vault: Vault) -> Tasks:
    return Tasks(vault)


def date(vault: Vault, snapshot_id: int, days_ago: float) -> None:
    with closing(vault._connect()) as db, db:
        db.execute(
            "UPDATE snapshots SET started_ns = ? WHERE id = ?",
            (time.time_ns() - int(days_ago * DAY_NS), snapshot_id),
        )


def versions(vault: Vault, root: Path, number: int, days_ago: float = 40) -> list[int]:
    """Snapshots of a file with new content each time, all from long ago."""
    ids = []
    for version in range(number):
        write(root / "a.txt", b"version %d" % version)
        ids.append(vault.snapshot(root, reread=["a.txt"]))
        date(vault, ids[-1], days_ago)
    return ids


def ids(vault: Vault) -> list[int]:
    return [snapshot_id for snapshot_id, *_ in vault.snapshots()]


def stored(vault: Vault) -> set[str]:
    return set(vault._stored())


def everything_intact(vault: Vault) -> bool:
    for snapshot_id in ids(vault):
        for entry in vault.entries(snapshot_id).values():
            vault.check(entry.sha256)
    return True


def ago(days: float) -> int:
    return time.time_ns() - int(days * DAY_NS)


def test_old_snapshots_go_and_all_others_stay_whole(
    vault: Vault, tasks: Tasks, root: Path
) -> None:
    write(root / "same.txt", b"in every snapshot")
    old = versions(vault, root, 4)
    todo = plan_clean_up(vault, tasks, ago(10))
    assert todo.snapshots == tuple(old[:2]) and todo.kept == 2
    assert todo.frees == 2 * len(b"version 0")
    assert ids(vault) == old  # a plan changes nothing

    assert clean_up(vault, tasks, todo) == todo.frees
    assert ids(vault) == old[2:]
    assert everything_intact(vault)
    used = {e.sha256 for n in old[2:] for e in vault.entries(n).values()}
    assert stored(vault) == used
    with closing(vault._connect()) as db, db:
        for table in ("files", "folders", "skipped"):
            assert not db.execute(
                f"SELECT 1 FROM {table} WHERE snapshot_id NOT IN (SELECT id FROM snapshots)"
            ).fetchall()
    with pytest.raises(VaultError):
        vault.entries(old[0])


def test_what_must_stay_whatever_its_date(vault: Vault, tasks: Tasks, root: Path) -> None:
    tasks.protect(root)
    first = ids(vault)
    date(vault, first[0], 50)
    old = versions(vault, root, 6)
    for number, note in ((old[1], AFTER_NOTE), (old[2], BEFORE_NOTE)):
        with closing(vault._connect()) as db, db:
            db.execute("UPDATE snapshots SET note = ? WHERE id = ?", (note, number))
    date(vault, old[1], 35)  # restores of more and less than 30 days ago
    for number in old[2:]:
        date(vault, number, 20)
    write(root / "a.txt", b"new, so that the task gets a snapshot of its own")
    task = tasks.start("tool", "session", "key", "do something")
    with tasks._transaction() as db:  # an open task that began with an old snapshot
        db.execute("UPDATE sides SET snapshot_id = ? WHERE task_id = ?", (old[3], task))
    versions(vault, root, 2, days_ago=0)
    todo = plan_clean_up(vault, tasks, ago(10))
    assert todo.snapshots == (*first, old[0], old[1], *old[4:6])
    clean_up(vault, tasks, todo)
    assert {old[2], old[3]} <= set(ids(vault)) and everything_intact(vault)


def test_each_folder_keeps_its_two_newest(vault: Vault, tasks: Tasks, tmp_path: Path) -> None:
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    one, two = versions(vault, tmp_path / "one", 3), versions(vault, tmp_path / "two", 3)
    assert plan_clean_up(vault, tasks, ago(1.5)).snapshots == (one[0], two[0])


def test_the_last_day_always_stays(vault: Vault, tasks: Tasks, root: Path) -> None:
    versions(vault, root, 4, days_ago=0.5)
    with pytest.raises(VaultError, match="24 hours"):
        plan_clean_up(vault, tasks, ago(0.5))


def test_only_what_was_shown_goes_and_only_if_it_still_may(
    vault: Vault, tasks: Tasks, root: Path
) -> None:
    old = versions(vault, root, 5)
    todo = plan_clean_up(vault, tasks, ago(10))
    assert todo.snapshots == tuple(old[:3])
    date(vault, old[2], 0)  # used again by a task that started just now
    versions(vault, root, 2)  # and old[3:] would be free to go now, but weren't shown
    clean_up(vault, tasks, todo)
    assert set(old) & set(ids(vault)) == {old[2], old[3], old[4]}
    assert everything_intact(vault)


@pytest.mark.parametrize("stop_after", [0, 1])
def test_being_stopped_leaves_files_too_many_and_the_next_one_ends_it(
    vault: Vault, tasks: Tasks, root: Path, monkeypatch: pytest.MonkeyPatch, stop_after: int
) -> None:
    write(root / "keep.txt", b"keep")
    versions(vault, root, 5)
    sweep = vault.sweep
    monkeypatch.setattr(vault, "sweep", lambda: sweep(at_once=1))
    calls = []

    def stop(_: int) -> None:
        calls.append(1)
        if len(calls) > stop_after:
            raise KeyboardInterrupt

    todo = plan_clean_up(vault, tasks, ago(10))
    with pytest.raises(KeyboardInterrupt):
        clean_up(vault, tasks, todo, stop)
    assert len(ids(vault)) == 2 and everything_intact(vault)
    assert len(stored(vault)) == 6 - stop_after
    clean_up(vault, tasks, plan_clean_up(vault, tasks, ago(10)))
    assert len(stored(vault)) == 3 and everything_intact(vault)


def test_leftovers_of_a_crash_go_but_nothing_unknown(
    vault: Vault, tasks: Tasks, root: Path
) -> None:
    versions(vault, root, 1)
    left = write(vault.folder / "incoming" / ("a" * 32), b"half a copy")
    unknown = [
        write(vault.folder / "incoming" / "notes.txt", b"not ours"),
        write(vault.folder / "objects" / "ab" / "notes.txt", b"not ours"),
    ]
    clean_up(vault, tasks, plan_clean_up(vault, tasks, ago(10)))
    assert not left.exists() and all(path.exists() for path in unknown)


def test_a_content_that_is_stored_again_meanwhile_stays(
    vault: Vault, tasks: Tasks, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    versions(vault, root, 5)
    todo = plan_clean_up(vault, tasks, ago(10))
    new: list[int] = []
    sweep = vault.sweep
    monkeypatch.setattr(vault, "sweep", lambda: sweep(at_once=1))

    def use_the_oldest_again(_: int) -> None:
        # Between two steps, when the first content was already chosen to go.
        if not new:
            write(root / "a.txt", b"version 0")
            new.append(vault.snapshot(root, reread=["a.txt"]))

    clean_up(vault, tasks, todo, use_the_oldest_again)
    assert vault.read(vault.entries(new[0])["a.txt"].sha256) == b"version 0"
    assert everything_intact(vault)


def test_it_waits_for_a_snapshot_that_has_stored_but_not_listed_its_files(
    vault: Vault, tasks: Tasks, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    versions(vault, root, 4)
    write(root / "a.txt", b"version 0")
    stored_all, go_on = threading.Event(), threading.Event()
    real = vault._with_rules_of_today

    def pause(*arguments: object) -> object:
        stored_all.set()
        go_on.wait(20)
        return real(*arguments)

    monkeypatch.setattr(vault, "_with_rules_of_today", pause)
    snapshot = threading.Thread(target=vault.snapshot, args=(root,), kwargs={"reread": ["a.txt"]})
    snapshot.start()
    assert stored_all.wait(20)
    other = Vault(vault.folder)  # as another program would
    with pytest.raises(VaultError, match="still running"):
        with other.hold_all(wait=0.2):
            pass
    cleaning = threading.Thread(
        target=lambda: clean_up(other, tasks, plan_clean_up(other, tasks, ago(10)))
    )
    cleaning.start()
    time.sleep(0.3)
    assert len(ids(vault)) == 4  # nothing has gone yet
    go_on.set()
    snapshot.join(30)
    cleaning.join(30)
    assert len(ids(vault)) == 3 and everything_intact(vault)


def test_snapshots_wait_while_everything_is_held(vault: Vault, root: Path, tmp_path: Path) -> None:
    other = Vault(vault.folder)
    with vault.hold_all():
        with pytest.raises(VaultError, match="being removed"):
            other.snapshot(root, wait=0.2)
        with pytest.raises(VaultError):
            with other.hold_all(wait=0):
                pass
    with vault.hold(tmp_path / "one"), other.hold(tmp_path / "two", wait=0):
        with pytest.raises(VaultError, match="running here"):
            with vault.hold_all(wait=0):
                pass
    with vault.hold_all(wait=0):  # both slots were given back
        pass


# Changes files and takes snapshots until told to stop. Ends with an error if a snapshot
# fails or its contents aren't there.
WORKER = """
import sys, time
from pathlib import Path
from revocamen.vault import Vault
vault, root, end = Vault(Path(sys.argv[1])), Path(sys.argv[2]), Path(sys.argv[3])
number = 0
while not end.exists():
    for name in range(5):
        (root / f"{name}.txt").write_bytes(b"content %d" % ((number * 7 + name) % 23))
    snapshot = vault.snapshot(root)
    for entry in vault.entries(snapshot).values():
        vault.check(entry.sha256)
    number += 1
    time.sleep(0.05)  # no program works without a pause, and clean-up needs one
print(number)
"""


def test_two_programs_take_snapshots_while_a_third_cleans_up(
    vault: Vault, tasks: Tasks, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The same few contents come and go, so many are stored again while they are removed.
    monkeypatch.setattr(storage, "DAY_NS", 0)
    end = tmp_path / "end"
    workers = []
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        workers.append(
            subprocess.Popen(
                [sys.executable, "-c", WORKER, vault.folder, tmp_path / name, end],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=os.environ | {"PYTHONPATH": str(Path(storage.__file__).parents[1])},
            )
        )
    try:
        cleanings = removed = 0
        until = time.monotonic() + 8
        while time.monotonic() < until:
            todo = plan_clean_up(vault, tasks, time.time_ns())
            clean_up(vault, tasks, todo)
            removed += len(todo.snapshots)
            cleanings += 1
    finally:
        end.touch()
        results = [(*worker.communicate(timeout=60), worker.returncode) for worker in workers]
    assert [(errors, code) for _, errors, code in results] == [("", 0)] * 2
    assert all(int(output) > 5 for output, _, _ in results) and removed > 5 and cleanings > 5
    assert everything_intact(vault)


def test_an_undo_still_works_after_a_clean_up(vault: Vault, tasks: Tasks, root: Path) -> None:
    before, after = versions(vault, root, 5)[-2:]
    clean_up(vault, tasks, plan_clean_up(vault, tasks, ago(10)))
    report = apply(vault, plan(vault, before, after))
    assert [result.status for result in report.results] == ["restored"]
    assert (root / "a.txt").read_bytes() == b"version 3"


def test_size_counts_contents_and_the_list(vault: Vault, root: Path) -> None:
    empty = vault.size()
    write(root / "a.bin", os.urandom(300_000))
    vault.snapshot(root)
    assert vault.size() - empty >= 300_000
    assert vault_module.SLOTS == 64


def test_removing_everything_leaves_only_what_is_not_ours(
    vault: Vault, tasks: Tasks, root: Path
) -> None:
    versions(vault, root, 3)
    mine = write(vault.folder / "objects" / "my notes.txt", b"mine")
    storage.remove_everything(vault)
    left = {path.name for path in vault.folder.rglob("*") if path.is_file()}
    assert left == {"my notes.txt", "all"} and mine.read_bytes() == b"mine"
    assert (root / "a.txt").exists()


@pytest.mark.parametrize("there", [True, False])
def test_the_uninstaller_removes_the_whole_vault_or_nothing(tmp_path: Path, there: bool) -> None:
    folder = tmp_path / "vault"
    if there:
        write(tmp_path / "project" / "a.txt", b"one")
        Tasks(Vault(folder)).protect(tmp_path / "project")
    assert app._remove_copies(folder) == 0
    assert not folder.exists() and (tmp_path / "project").exists() == there


def test_only_one_app_at_a_time(vault: Vault) -> None:
    with app._only_one(vault) as first, app._only_one(Vault(vault.folder)) as second:
        assert first and not second
    with app._only_one(vault) as again:
        assert again


def test_a_restore_that_stopped_halfway_never_pushes_out_the_last_whole_copy(
    vault: Vault, tasks: Tasks, root: Path
) -> None:
    whole = versions(vault, root, 3)
    for note in (BEFORE_NOTE, BEFORE_NOTE, AFTER_NOTE):  # as `bring_back` leaves them
        (root / "a.txt").unlink(missing_ok=True)
        date(vault, vault.snapshot(root, note), 35)
    todo = plan_clean_up(vault, tasks, ago(10))
    assert whole[0] in todo.snapshots and not {*whole[1:]} & {*todo.snapshots}


def test_a_clock_that_was_slow_does_not_make_new_copies_old(
    vault: Vault, tasks: Tasks, root: Path
) -> None:
    old = versions(vault, root, 1, days_ago=2)
    slow = versions(vault, root, 4, days_ago=400)
    assert plan_clean_up(vault, tasks, ago(30)).snapshots == ()
    assert plan_clean_up(vault, tasks, ago(1.5)).snapshots == (*old, *slow[:2])
    date(vault, slow[0], -400)  # a clock that was fast for one of them
    assert plan_clean_up(vault, tasks, ago(1.5)).snapshots == (*old, slow[1])


def test_the_plan_tells_the_date_of_the_newest_that_would_go(
    vault: Vault, tasks: Tasks, root: Path
) -> None:
    assert plan_clean_up(vault, tasks, ago(10)).newest_ns is None
    old = versions(vault, root, 4)
    date(vault, old[1], 20)
    assert plan_clean_up(vault, tasks, ago(10)).newest_ns == pytest.approx(ago(20), abs=10**11)


def test_a_task_that_waits_for_its_last_copy_keeps_its_first(
    vault: Vault, tasks: Tasks, root: Path
) -> None:
    tasks.protect(root)
    task = tasks.start("tool", "do something")
    (first,) = (before for before, _ in tasks.snapshots(task).values())
    with tasks._transaction() as db:
        db.execute("UPDATE tasks SET ended_ns = 1, active_ns = 1, until_ns = 1 WHERE id = ?", (task,))
        db.execute("UPDATE sides SET waits = 1 WHERE task_id = ?", (task,))
    assert first in tasks.snapshots_in_use(ago(10))


def test_who_waits_gets_a_turn_between_two_steps(vault: Vault, root: Path) -> None:
    for number in range(40):
        name = f"{number:064x}"
        write(vault.folder / "objects" / name[:2] / name, b"unused")
    other = Vault(vault.folder)
    passed: list[int] = []
    steps = 0

    def ask() -> None:
        first = steps
        with other.hold(root):
            passed.append(steps - first)

    for _ in vault.sweep(at_once=1):
        steps += 1
        if steps == 3:
            waiting = threading.Thread(target=ask)
            waiting.start()
    waiting.join(30)
    assert passed and passed[0] <= 3


def test_removing_everything_can_be_run_again(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    versions(vault, root, 3)
    real, calls = vault_module._remove, []

    def stopped(path: str) -> int:
        calls.append(path)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(path)

    monkeypatch.setattr(vault_module, "_remove", stopped)
    with pytest.raises(KeyboardInterrupt):
        storage.remove_everything(vault)
    monkeypatch.setattr(vault_module, "_remove", lambda _: 0)  # another program has them open
    with pytest.raises(VaultError, match="in use"):
        app._remove_copies(vault.folder)
    monkeypatch.setattr(vault_module, "_remove", real)
    assert app._remove_copies(vault.folder) == 0 and not vault.folder.exists()


@windows
def test_nothing_is_removed_through_a_link_or_among_the_locks(
    vault: Vault, tasks: Tasks, tmp_path: Path, junction
) -> None:
    mine = write(vault.folder / "locks" / "my notes.txt", b"mine")
    name = "ab" + "0" * 62
    theirs = write(tmp_path / "elsewhere" / name, b"another vault's")
    junction(vault.folder / "objects" / "ab", tmp_path / "elsewhere")
    clean_up(vault, tasks, plan_clean_up(vault, tasks, ago(10)))
    storage.remove_everything(vault)
    assert theirs.exists() and mine.exists()
    assert (vault.folder / "objects" / "ab").exists()


def test_the_copy_a_folder_was_brought_back_from_stays_for_a_month(
    vault: Vault, tasks: Tasks, root: Path
) -> None:
    whole = versions(vault, root, 3)
    (root / "a.txt").unlink()
    empty = vault.snapshot(root, EMPTY_NOTE)
    versions(vault, root, 3, days_ago=0)  # tasks in the half folder
    todo = plan_clean_up(vault, tasks, ago(10))
    assert todo.snapshots == tuple(whole[:2])
    date(vault, empty, 35)
    assert whole[2] in plan_clean_up(vault, tasks, ago(10)).snapshots


def test_a_slow_disk_ends_a_step_early(vault: Vault) -> None:
    for number in range(5):
        name = f"{number:064x}"
        write(vault.folder / "objects" / name[:2] / name, b"unused")
    assert len(list(vault.sweep(seconds=-1))) == 6
    assert not stored(vault)


def test_the_copy_after_an_undo_also_stays_if_the_folder_was_brought_back_from_it(
    vault: Vault, tasks: Tasks, root: Path
) -> None:
    versions(vault, root, 2)
    write(root / "b.txt", b"put back by an undo")
    after_undo = vault.snapshot(root, AFTER_NOTE)
    date(vault, after_undo, 40)
    (root / "a.txt").unlink()
    (root / "b.txt").unlink()
    date(vault, vault.snapshot(root, EMPTY_NOTE), 3)
    versions(vault, root, 3, days_ago=2)  # tasks in the half folder
    clean_up(vault, tasks, plan_clean_up(vault, tasks, ago(1.5)))
    assert "b.txt" in vault.entries(after_undo) and everything_intact(vault)
