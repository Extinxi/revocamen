import errno
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Collection
from contextlib import closing
from pathlib import Path

import pytest
from conftest import (
    EVERY_USER,
    access_rules,
    icacls,
    keep_to_owner,
    locked,
    user_name,
    who_has_access,
    windows,
    write,
)

from revocamen import restore as restore_module
from revocamen import vault as vault_module
from revocamen.changes import SAME_NAME_REASON, compare
from revocamen.restore import (
    CHANGED_REASON,
    OLDER_REASON,
    UNSAVED_REASON,
    Plan,
    Report,
    apply,
    bring_back,
    plan,
)
from revocamen.scan import CannotRead, Entry, long_path, real_path
from revocamen.vault import Vault, VaultError, set_rules

LONG = "/".join(["mappe-æøå-🎉-" + "x" * 40] * 6)

Tree = dict[str, tuple[bytes, int]]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "root"
    folder.mkdir()
    return folder


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    return Vault(tmp_path / "vault")


def tree(folder: Path) -> Tree:
    """Every file with its content and date. Temporary files that were left behind
    would show up here too."""
    top = long_path(folder)
    found: Tree = {}
    for place, _, names in os.walk(top):
        for name in names:
            full = os.path.join(place, name)
            with open(full, "rb") as file:
                data = file.read()
            path = full[len(top) + 1 :].replace(os.sep, "/")
            found[path] = (data, os.stat(full).st_mtime_ns)
    return found


def inside(root: Path, path: str) -> str:
    """The full path of an existing file, after checking that it is in the test folder."""
    full = real_path(root / path)
    assert full.startswith(real_path(root) + os.sep)
    return full


def erase(root: Path, path: str) -> None:
    os.unlink(inside(root, path))


def move(root: Path, old: str, new: str) -> None:
    goal = long_path(root / new)
    os.makedirs(os.path.dirname(goal), exist_ok=True)
    assert real_path(os.path.dirname(goal)).startswith(real_path(root))
    os.rename(inside(root, old), goal)


def run(root: Path, vault: Vault, todo: Plan, overwrite: Collection[str] = ()) -> Report:
    """Apply a plan, but only to the test's own folder."""
    assert os.path.samefile(todo.root, root)
    return apply(vault, todo, overwrite)


def undo(vault: Vault, report: Report) -> Plan:
    assert report.finished is not None
    return plan(vault, report.restore_point, report.finished)


def statuses(report: Report) -> dict[str, str]:
    return {result.path: result.status for result in report.results}


def states(todo: Plan) -> dict[str, str]:
    return {step.path: step.state for step in todo.steps}


def reason(report: Report, path: str) -> str:
    return next(result.reason for result in report.results if result.path == path)


def after_first_snapshot(monkeypatch: pytest.MonkeyPatch, action: Callable[[], object]) -> None:
    """Do something right after the next restore point has been taken."""
    original = Vault.snapshot
    taken: list[int] = []

    def snapshot(self: Vault, *arguments, **options) -> int:
        result = original(self, *arguments, **options)
        taken.append(result)
        if len(taken) == 1:
            action()
        return result

    monkeypatch.setattr(Vault, "snapshot", snapshot)


def test_every_kind_of_change_is_reversed_and_the_undo_too(vault: Vault, root: Path) -> None:
    for path in (
        "same.txt",
        "docs/edited.txt",
        "gone/deep/deleted.txt",
        "old name.txt",
        f"{LONG}/edited.txt",
        f"{LONG}/deleted.txt",
        f"{LONG}/moved.txt",
    ):
        write(root / path, f"before: {path}".encode())
    write(root / "emptied.txt", b"was not empty")
    assert len(f"{LONG}/edited.txt") > 300
    before = tree(root)
    first = vault.snapshot(root)

    write(root / "docs/edited.txt", b"after")
    write(root / "emptied.txt", b"")
    erase(root, "gone/deep/deleted.txt")
    os.rmdir(inside(root, "gone/deep"))
    os.rmdir(inside(root, "gone"))
    move(root, "old name.txt", "new folder/new name.txt")
    write(root / "created.txt", b"made by the task")
    write(root / LONG / "edited.txt", b"after")
    erase(root, f"{LONG}/deleted.txt")
    move(root, f"{LONG}/moved.txt", "blåbær 🎉.txt")
    write(root / LONG / "created 🎉.txt", b"made by the task, too")
    after = tree(root)
    second = vault.snapshot(root)

    todo = plan(vault, first, second)
    assert {(step.state, step.reason) for step in todo.steps} == {("ready", "")}
    assert tree(root) == after  # planning changes nothing
    report = run(root, vault, todo)
    assert statuses(report) == {
        "docs/edited.txt": "restored",
        "emptied.txt": "restored",
        "gone/deep/deleted.txt": "restored",
        "old name.txt": "restored",
        f"{LONG}/edited.txt": "restored",
        f"{LONG}/deleted.txt": "restored",
        f"{LONG}/moved.txt": "restored",
        "new folder/new name.txt": "removed",
        "created.txt": "removed",
        "blåbær 🎉.txt": "removed",
        f"{LONG}/created 🎉.txt": "removed",
    }
    assert {result.reason for result in report.results} == {""}
    assert tree(root) == before
    assert (root / "new folder").is_dir() == (os.name != "nt")  # see test_restore_folders

    again = run(root, vault, undo(vault, report))
    assert tree(root) == after
    run(root, vault, undo(vault, again))
    assert tree(root) == before


def test_running_a_finished_plan_again_changes_nothing(vault: Vault, root: Path) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    write(root / "a.txt", b"edited")
    write(root / "new.txt", b"new")
    todo = plan(vault, first, vault.snapshot(root))
    run(root, vault, todo)
    done = tree(root)
    assert statuses(run(root, vault, todo)) == {"a.txt": "already", "new.txt": "already"}
    assert set(states(plan(vault, first, todo.after_id)).values()) == {"done"}
    assert tree(root) == done


def test_only_chosen_files_are_touched(vault: Vault, root: Path) -> None:
    write(root / "a.txt", b"one")
    write(root / "b.txt", b"two")
    first = vault.snapshot(root)
    write(root / "a.txt", b"one, edited")
    write(root / "b.txt", b"two, edited")
    write(root / "new.txt", b"new")
    second = vault.snapshot(root)
    after = tree(root)
    report = run(root, vault, plan(vault, first, second, ["b.txt"]))
    assert statuses(report) == {"b.txt": "restored"}
    now = tree(root)
    assert now.pop("b.txt")[0] == b"two"
    assert now == {path: after[path] for path in ("a.txt", "new.txt")}


def test_choosing_a_file_without_a_known_change_is_an_error(vault: Vault, root: Path) -> None:
    write(root / "a.txt", b"one")
    write(root / "cache" / "x.txt", b"x")
    first = vault.snapshot(root)
    second = vault.snapshot(root, excluded=["cache"])
    for path in ("a.txt", "cache/x.txt", "../a.txt"):
        with pytest.raises(VaultError, match="no known change"):
            plan(vault, first, second, [path])


def test_skipped_files_are_never_part_of_a_plan(vault: Vault, root: Path) -> None:
    write(root / "big.txt", b"12345")
    write(root / "cache" / "x.txt", b"x")
    full = vault.snapshot(root)
    partial = vault.snapshot(root, excluded=["cache"], max_file_bytes=4)
    assert plan(vault, full, partial).steps == []  # not deleted, so nothing to write
    assert plan(vault, partial, full).steps == []  # not created, so nothing to remove


@pytest.mark.parametrize("skipped", ["private", "private/diary.txt"])
def test_file_that_may_be_older_than_the_task_is_not_removed_without_a_yes(
    vault: Vault, root: Path, skipped: str
) -> None:
    write(root / "private" / "diary.txt", b"written long before the task")
    write(root / "edited.txt", b"one")
    first = vault.snapshot(root, excluded=[skipped])
    move(root, "private/diary.txt", "private-old/diary.txt")
    os.rmdir(inside(root, "private"))
    write(root / "edited.txt", b"one, edited")
    write(root / "created.txt", b"new")
    second = vault.snapshot(root, excluded=[skipped])

    todo = plan(vault, first, second)
    assert states(todo) == {
        "edited.txt": "ready",
        "created.txt": "conflict",
        "private-old/diary.txt": "conflict",
    }
    report = run(root, vault, todo)
    assert statuses(report) == {
        "edited.txt": "restored",
        "created.txt": "skipped",
        "private-old/diary.txt": "skipped",
    }
    assert reason(report, "private-old/diary.txt") in (OLDER_REASON, UNSAVED_REASON)
    assert reason(report, "created.txt") == UNSAVED_REASON
    assert tree(root)["private-old/diary.txt"][0] == b"written long before the task"

    report = run(root, vault, todo, overwrite=["created.txt"])
    assert statuses(report)["created.txt"] == "removed"
    assert set(tree(root)) == {"edited.txt", "private-old/diary.txt"}


def test_skipped_things_that_are_still_there_do_not_stop_removals(
    vault: Vault, root: Path
) -> None:
    write(root / "big.txt", b"12345")
    write(root / "cache" / "x.txt", b"x")
    write(root / "seen later" / "y.txt", b"y")
    first = vault.snapshot(root, excluded=["cache", "seen later"], max_file_bytes=4)
    write(root / "new.txt", b"new")
    second = vault.snapshot(root, excluded=["cache"], max_file_bytes=4)
    assert states(plan(vault, first, second)) == {"new.txt": "ready"}


def test_newer_work_is_left_alone_unless_told_and_can_be_brought_back(
    vault: Vault, root: Path
) -> None:
    write(root / "edited.txt", b"one")
    write(root / "deleted.txt", b"two")
    first = vault.snapshot(root)
    write(root / "edited.txt", b"by the task")
    erase(root, "deleted.txt")
    write(root / "created.txt", b"new, by the task")
    second = vault.snapshot(root)
    for name in ("edited.txt", "deleted.txt", "created.txt"):
        write(root / name, f"newer work in {name}".encode())
    newer = tree(root)

    todo = plan(vault, first, second)
    assert set(states(todo).values()) == {"conflict"}
    assert all(step.reason for step in todo.steps)
    report = run(root, vault, todo)
    assert set(statuses(report).values()) == {"skipped"}
    assert tree(root) == newer

    report = run(root, vault, todo, overwrite=["edited.txt", "created.txt"])
    assert statuses(report) == {
        "edited.txt": "restored",
        "deleted.txt": "skipped",
        "created.txt": "removed",
    }
    assert {path: data for path, (data, _) in tree(root).items()} == {
        "edited.txt": b"one",
        "deleted.txt": b"newer work in deleted.txt",
    }
    run(root, vault, undo(vault, report))
    assert tree(root) == newer


def test_newer_work_with_the_same_size_and_date_is_noticed(vault: Vault, root: Path) -> None:
    path = write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    write(path, b"by the task")
    date = path.stat().st_mtime_ns
    todo = plan(vault, first, vault.snapshot(root))
    path.write_bytes(b"by the user")
    os.utime(path, ns=(date, date))
    newer = tree(root)

    assert statuses(run(root, vault, todo)) == {"a.txt": "skipped"}
    assert tree(root) == newer
    todo = plan(vault, first, todo.after_id)
    assert states(todo) == {"a.txt": "conflict"}
    report = run(root, vault, todo, overwrite=["a.txt"])
    assert path.read_bytes() == b"one"
    run(root, vault, undo(vault, report))
    assert tree(root) == newer


def test_yes_to_overwrite_covers_only_the_version_that_was_shown(
    vault: Vault, root: Path
) -> None:
    for name in ("conflict.txt", "ready.txt", "deleted.txt"):
        write(root / name, b"one")
    first = vault.snapshot(root)
    write(root / "conflict.txt", b"by the task")
    write(root / "ready.txt", b"by the task")
    write(root / "deleted.txt", b"by the task")
    write(root / "created.txt", b"new, by the task")
    second = vault.snapshot(root)
    write(root / "conflict.txt", b"shown to the user")
    write(root / "created.txt", b"also shown to the user")
    todo = plan(vault, first, second)
    assert states(todo) == {
        "conflict.txt": "conflict",
        "ready.txt": "ready",
        "deleted.txt": "ready",
        "created.txt": "conflict",
    }

    for name in ("conflict.txt", "ready.txt", "created.txt"):
        write(root / name, f"hours of new work in {name}".encode())
    erase(root, "deleted.txt")
    newer = tree(root)
    report = run(root, vault, todo, overwrite=list(states(todo)))
    assert set(statuses(report).values()) == {"skipped"}
    assert {result.reason for result in report.results} == {CHANGED_REASON}
    assert tree(root) == newer


def test_edit_after_the_restore_point_is_left_alone_even_when_told_to_overwrite(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "deleted.txt", b"zero")
    write(root / "edited.txt", b"one")
    write(root / "free.txt", b"two")
    first = vault.snapshot(root)
    erase(root, "deleted.txt")
    write(root / "edited.txt", b"by the task")
    write(root / "free.txt", b"by the task")
    write(root / "created.txt", b"new, by the task")
    todo = plan(vault, first, vault.snapshot(root))

    late = ["deleted.txt", "edited.txt", "created.txt"]

    def edit() -> None:
        for name in late:
            write(root / name, b"written at the last moment")

    after_first_snapshot(monkeypatch, edit)
    report = run(root, vault, todo, overwrite=late)
    assert statuses(report) == {
        "deleted.txt": "skipped",
        "edited.txt": "skipped",
        "free.txt": "restored",
        "created.txt": "skipped",
    }
    now = {path: data for path, (data, _) in tree(root).items()}
    assert now.pop("free.txt") == b"two"
    assert now == dict.fromkeys(late, b"written at the last moment")


@windows
def test_file_that_appears_after_the_last_check_is_not_replaced(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"saved")
    first = vault.snapshot(root)
    erase(root, "a.txt")
    todo = plan(vault, first, vault.snapshot(root))
    check = restore_module._check_unchanged

    def check_then_write(top: str, path: str, saved: Entry | None) -> None:
        check(top, path, saved)
        write(root / "a.txt", b"written at the last instant")

    monkeypatch.setattr(restore_module, "_check_unchanged", check_then_write)
    report = run(root, vault, todo)
    assert statuses(report) == {"a.txt": "skipped"}
    assert (root / "a.txt").read_bytes() == b"written at the last instant"


def test_nothing_else_can_run_from_the_restore_point_to_the_last_snapshot(
    vault: Vault, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("one.txt", "two.txt"):
        write(root / name, name.encode())
    before = tree(root)
    first = vault.snapshot(root)
    for name in ("one.txt", "two.txt"):
        move(root, name, f"moved/{name}")
    second = vault.snapshot(root)
    todo = plan(vault, first, second)

    other = Vault(tmp_path / "vault")
    snapshot, copy_to = Vault.snapshot, Vault.copy_to
    moments: list[str] = []

    def try_others(moment: str) -> None:
        moments.append(moment)
        with pytest.raises(VaultError, match="still running"):
            snapshot(other, root, wait=0)
        with pytest.raises(VaultError, match="still running"):
            apply(other, plan(other, second, first), wait=0)

    def snapshot_and_try(self: Vault, *arguments, **options) -> int:
        result = snapshot(self, *arguments, **options)
        try_others("snapshot")
        return result

    def copy_and_try(self: Vault, *arguments, **options) -> None:
        copy_to(self, *arguments, **options)
        try_others("copy")

    with monkeypatch.context() as patch:
        patch.setattr(Vault, "snapshot", snapshot_and_try)
        patch.setattr(Vault, "copy_to", copy_and_try)
        report = run(root, vault, todo)
    assert moments == ["snapshot", "copy", "copy", "snapshot"]
    assert statuses(report) == {
        "one.txt": "restored",
        "two.txt": "restored",
        "moved/one.txt": "removed",
        "moved/two.txt": "removed",
    }
    assert tree(root) == before
    snapshot(other, root, wait=0)  # released at the end


def test_moved_file_stays_if_the_copy_that_was_put_back_disappears(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "edited.txt", b"one")
    write(root / "gone.txt", b"two")
    write(root / "kept.txt", b"three")
    first = vault.snapshot(root)
    for name in ("edited.txt", "gone.txt", "kept.txt"):
        move(root, name, f"moved/{name}")
    todo = plan(vault, first, vault.snapshot(root))
    put_back = restore_module._put_back

    def put_back_and_interfere(vault: Vault, top: str, want, *others) -> str:
        remark = put_back(vault, top, want, *others)
        if want.entry.path == "gone.txt":
            erase(root, "gone.txt")
        elif want.entry.path == "edited.txt":
            write(root / "edited.txt", b"by another program")
        return remark

    monkeypatch.setattr(restore_module, "_put_back", put_back_and_interfere)
    report = run(root, vault, todo)
    assert statuses(report) == {
        "edited.txt": "restored",
        "gone.txt": "restored",
        "kept.txt": "restored",
        "moved/edited.txt": "skipped",
        "moved/gone.txt": "skipped",
        "moved/kept.txt": "removed",
    }
    assert "gone or has changed" in reason(report, "moved/gone.txt")
    assert {path: data for path, (data, _) in tree(root).items()} == {
        "edited.txt": b"by another program",
        "kept.txt": b"three",
        "moved/edited.txt": b"one",
        "moved/gone.txt": b"two",
    }


@windows
@pytest.mark.parametrize("moment", ["before the plan", "after the plan", "after saving"])
def test_folder_swapped_for_a_junction_is_refused(
    vault: Vault,
    root: Path,
    tmp_path: Path,
    junction,
    monkeypatch: pytest.MonkeyPatch,
    moment: str,
) -> None:
    write(root / "sub" / "deep" / "edited.txt", b"one")
    write(root / "sub" / "deleted.txt", b"two")
    write(root / "free.txt", b"three")
    first = vault.snapshot(root)
    write(root / "sub" / "deep" / "edited.txt", b"by the task")
    erase(root, "sub/deleted.txt")
    write(root / "sub" / "created.txt", b"new")
    write(root / "free.txt", b"by the task")
    second = vault.snapshot(root)
    outside = tmp_path / "outside"

    # The files outside hold exactly what the plan expects, so only the check for
    # links can protect them.
    def swap() -> None:
        assert (root / "sub").resolve().is_relative_to(tmp_path.resolve())
        os.rename(root / "sub", outside)
        junction(root / "sub", outside)

    untouched = {path[4:]: file for path, file in tree(root).items() if path[:4] == "sub/"}
    if moment == "before the plan":
        swap()
    todo = plan(vault, first, second)
    if moment == "before the plan":
        assert set(states(todo).values()) == {"ready", "refused"}
    elif moment == "after the plan":
        swap()
    else:
        after_first_snapshot(monkeypatch, swap)
    report = run(root, vault, todo)
    assert statuses(report) == {
        "free.txt": "restored",
        "sub/deep/edited.txt": "failed",
        "sub/deleted.txt": "failed",
        "sub/created.txt": "failed",
    }
    assert "link" in reason(report, "sub/deleted.txt")
    assert tree(outside) == untouched
    assert (root / "free.txt").read_bytes() == b"three"


@windows
@pytest.mark.parametrize("edited", [False, True])
def test_new_letter_case_is_reversed(vault: Vault, root: Path, edited: bool) -> None:
    write(root / "a.txt", b"one")
    before = tree(root)
    first = vault.snapshot(root)
    move(root, "a.txt", "A.txt")
    if edited:
        write(root / "A.txt", b"one, edited")
    after = tree(root)
    assert list(after) == ["A.txt"]

    todo = plan(vault, first, vault.snapshot(root))
    assert [(step.action, step.path, step.state) for step in todo.steps] == [
        ("write", "a.txt", "ready")
    ]
    report = run(root, vault, todo)
    assert statuses(report) == {"a.txt": "restored"}
    assert tree(root) == before
    assert statuses(run(root, vault, todo)) == {"a.txt": "already"}
    run(root, vault, undo(vault, report))
    assert tree(root) == after


@pytest.mark.parametrize(("old", "new"), [("x", "x/deep/y.txt"), ("x/deep/y.txt", "x")])
def test_file_and_folder_that_swapped_places_are_left_alone(
    vault: Vault, root: Path, old: str, new: str
) -> None:
    write(root / old, b"one")
    write(root / "free.txt", b"two")
    first = vault.snapshot(root)
    erase(root, old)
    if "/" in old:
        os.rmdir(inside(root, "x/deep"))
        os.rmdir(inside(root, "x"))
    write(root / new, b"by the task")
    write(root / "free.txt", b"two, edited")
    after = tree(root)
    todo = plan(vault, first, vault.snapshot(root))
    assert states(todo) == {"free.txt": "ready", old: "refused", new: "refused"}
    report = run(root, vault, todo)
    assert statuses(report) == {"free.txt": "restored", old: "failed", new: "failed"}
    now = tree(root)
    assert now.pop("free.txt")[0] == b"two"
    assert now == {new: after[new]}

    # Once the user has cleared the way, the same plan works.
    erase(root, new)
    if "/" in new:
        os.rmdir(inside(root, "x/deep"))
        os.rmdir(inside(root, "x"))
    assert statuses(run(root, vault, todo))[old] == "restored"
    assert tree(root)[old][0] == b"one"


def test_swapped_names_are_swapped_back(vault: Vault, root: Path) -> None:
    write(root / "a", b"first")
    write(root / "b", b"the second")
    before = tree(root)
    first = vault.snapshot(root)
    move(root, "a", "c")
    move(root, "b", "a")
    move(root, "c", "b")
    after = tree(root)
    report = run(root, vault, plan(vault, first, vault.snapshot(root)))
    assert statuses(report) == {"a": "restored", "b": "restored"}
    assert tree(root) == before
    run(root, vault, undo(vault, report))
    assert tree(root) == after


@pytest.mark.parametrize("trouble", ["damaged", "missing"])
def test_bad_saved_copy_stops_everything_before_the_first_write(
    vault: Vault, root: Path, trouble: str
) -> None:
    write(root / "a.txt", b"one")
    write(root / "z.txt", b"two")
    first = vault.snapshot(root)
    write(root / "a.txt", b"one, edited")
    write(root / "z.txt", b"two, edited")
    write(root / "new.txt", b"new")
    after = tree(root)
    todo = plan(vault, first, vault.snapshot(root))

    copy = vault._content_path(vault.entries(first)["z.txt"].sha256)
    if trouble == "missing":
        os.unlink(copy)
    else:
        with open(copy, "r+b") as file:
            file.write(b"TWO")
    with pytest.raises(VaultError, match=trouble):
        run(root, vault, todo)
    assert tree(root) == after


def test_failed_restore_point_stops_everything(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    write(root / "a.txt", b"one, edited")
    after = tree(root)
    todo = plan(vault, first, vault.snapshot(root))

    def fail(self: Vault, path: str) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Vault, "_store", fail)
    with pytest.raises(OSError):
        run(root, vault, todo)
    assert tree(root) == after


def test_results_are_kept_when_the_last_snapshot_fails(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    write(root / "a.txt", b"one, edited")
    todo = plan(vault, first, vault.snapshot(root))

    def fail(self: Vault, path: str) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    after_first_snapshot(monkeypatch, lambda: monkeypatch.setattr(Vault, "_store", fail))
    report = run(root, vault, todo)
    assert report.finished is None
    assert statuses(report) == {"a.txt": "restored"}


@windows
def test_locked_files_fail_and_the_rest_is_restored(vault: Vault, root: Path) -> None:
    for name in ("busy.txt", "free.txt", "open.txt"):
        write(root / name, b"one")
    first = vault.snapshot(root)
    for name in ("busy.txt", "free.txt", "open.txt", "created.txt"):
        write(root / name, f"by the task: {name}".encode())
    after = tree(root)
    todo = plan(vault, first, vault.snapshot(root))
    # An ordinary open lets others read the file, but not replace or remove it.
    with locked(root / "busy.txt"), open(root / "open.txt", "rb"), open(root / "created.txt"):
        report = run(root, vault, todo)
    assert statuses(report) == {
        "busy.txt": "failed",
        "free.txt": "restored",
        "open.txt": "failed",
        "created.txt": "failed",
    }
    assert "could not be saved first" in reason(report, "busy.txt")
    now = tree(root)
    assert now.pop("free.txt")[0] == b"one"
    assert now == {name: after[name] for name in ("busy.txt", "open.txt", "created.txt")}

    assert statuses(run(root, vault, todo)) == {
        "busy.txt": "restored",
        "free.txt": "already",
        "open.txt": "restored",
        "created.txt": "removed",
    }


def test_read_only_files_are_left_alone(vault: Vault, root: Path) -> None:
    write(root / "edited.txt", b"one")
    write(root / "free.txt", b"two")
    first = vault.snapshot(root)
    for name in ("edited.txt", "free.txt", "created.txt"):
        write(root / name, f"by the task: {name}".encode())
    after = tree(root)
    todo = plan(vault, first, vault.snapshot(root))
    fixed = [root / "edited.txt", root / "created.txt"]
    for path in fixed:
        path.chmod(0o444)
    try:
        report = run(root, vault, todo)
        assert statuses(report) == {
            "edited.txt": "failed",
            "free.txt": "restored",
            "created.txt": "failed",
        }
        assert "read-only" in reason(report, "created.txt")
        now = tree(root)
        assert now.pop("free.txt")[0] == b"two"
        assert now == {name: after[name] for name in ("edited.txt", "created.txt")}
    finally:
        for path in fixed:
            path.chmod(0o644)


def test_moved_file_stays_if_its_old_place_is_taken(vault: Vault, root: Path) -> None:
    write(root / "old.txt", b"content")
    first = vault.snapshot(root)
    move(root, "old.txt", "new.txt")
    todo = plan(vault, first, vault.snapshot(root))
    write(root / "old.txt", b"newer work")
    now = tree(root)
    report = run(root, vault, todo)
    assert statuses(report) == {"old.txt": "skipped", "new.txt": "skipped"}
    assert tree(root) == now


def test_full_disk_skips_the_rest_and_the_plan_can_be_finished_later(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a.txt", "b.txt", "c.txt"):
        write(root / name, b"before " + name.encode())
    before = tree(root)
    first = vault.snapshot(root)
    for name in ("a.txt", "b.txt", "c.txt", "new.txt"):
        write(root / name, b"by the task " + name.encode())
    after = tree(root)
    todo = plan(vault, first, vault.snapshot(root))

    copy_to = Vault.copy_to
    calls: list[str] = []

    def full_at_the_second(self: Vault, sha256: str, target: Path, **options) -> None:
        calls.append(sha256)
        if len(calls) == 2:
            raise OSError(errno.ENOSPC, "No space left on device")
        copy_to(self, sha256, target, **options)

    with monkeypatch.context() as patch:
        patch.setattr(Vault, "copy_to", full_at_the_second)
        report = run(root, vault, todo)
    assert len(calls) == 2
    assert statuses(report) == {
        "a.txt": "restored",
        "b.txt": "failed",
        "c.txt": "skipped",
        "new.txt": "skipped",
    }
    assert "full" in reason(report, "b.txt") and "full" in reason(report, "new.txt")
    assert tree(root) == {**after, "a.txt": before["a.txt"]}
    run(root, vault, todo)
    assert tree(root) == before


def test_file_that_does_not_read_back_is_not_called_restored(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    write(root / "a.txt", b"one, edited")
    todo = plan(vault, first, vault.snapshot(root))
    replace = os.replace

    def replace_and_spoil(source: str, target: str) -> None:
        replace(source, target)
        if os.path.basename(target) == "a.txt":
            write(root / "a.txt", b"spoiled")

    monkeypatch.setattr(os, "replace", replace_and_spoil)
    report = run(root, vault, todo)
    assert statuses(report) == {"a.txt": "failed"}
    assert "read back" in reason(report, "a.txt")


def test_file_that_was_replaced_but_cannot_be_checked_is_reported_as_that(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    write(root / "a.txt", b"one, edited")
    todo = plan(vault, first, vault.snapshot(root))
    place, look = restore_module._place, restore_module._look
    placed: list[str] = []

    def place_and_note(top: str, path: str, temp: str, saved: Entry | None) -> None:
        place(top, path, temp, saved)
        placed.append(path)

    def look_unless_placed(top: str, path: str) -> Entry | None:
        if path in placed:
            raise CannotRead("Another program has it locked")
        return look(top, path)

    monkeypatch.setattr(restore_module, "_place", place_and_note)
    monkeypatch.setattr(restore_module, "_look", look_unless_placed)
    report = run(root, vault, todo)
    assert statuses(report) == {"a.txt": "failed"}
    assert "was put in place, but could not be read back" in reason(report, "a.txt")
    assert "locked" in reason(report, "a.txt")
    assert (root / "a.txt").read_bytes() == b"one"


def test_plan_that_does_not_fit_its_snapshots_is_refused(vault: Vault, root: Path) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    write(root / "new.txt", b"new")
    second = vault.snapshot(root)
    after = tree(root)
    todo = plan(vault, first, second)
    with pytest.raises(VaultError, match="does not fit"):
        run(root, vault, Plan(todo.root, second, first, todo.steps))
    assert tree(root) == after


def test_swapped_files_with_the_same_size_and_date_are_swapped_back(
    vault: Vault, root: Path
) -> None:
    write(root / "a", b"first")
    write(root / "b", b"other")
    date = (root / "a").stat().st_mtime_ns
    os.utime(root / "b", ns=(date, date))
    before = tree(root)
    first = vault.snapshot(root)
    move(root, "a", "c")
    move(root, "b", "a")
    move(root, "c", "b")
    after = tree(root)
    report = run(root, vault, plan(vault, first, vault.snapshot(root)))
    assert tree(root) == before
    run(root, vault, undo(vault, report))
    assert tree(root) == after


@windows
def test_restored_file_keeps_its_own_access_rules(
    vault: Vault, root: Path, tmp_path: Path
) -> None:
    icacls(str(root), "/grant", f"*{EVERY_USER}:(OI)(CI)R")
    names = ("private.env", "shared.txt", "usual.txt")
    for name in names:
        write(root / name, b"one")
    before = access_rules(root / "shared.txt", tmp_path)
    first = vault.snapshot(root)
    for name in names:
        write(root / name, b"one, edited")
    keep_to_owner(root / "private.env")
    icacls(str(root / "shared.txt"), "/grant", f"*{EVERY_USER}:W")  # besides inherited ones
    rules = {name: access_rules(root / name, tmp_path) for name in names}
    rules["shared.txt"] = before  # the task may not leave it more open than it was

    report = run(root, vault, plan(vault, first, vault.snapshot(root)))
    assert statuses(report) == dict.fromkeys(names, "restored")
    assert {data for data, _ in tree(root).values()} == {b"one"}
    assert {name: access_rules(root / name, tmp_path) for name in names} == rules
    assert who_has_access(root / "private.env", tmp_path) == [{user_name()}]
    assert "BU" in who_has_access(root / "usual.txt", tmp_path)[0]


@windows
def test_file_whose_access_rules_cannot_be_kept_is_left_alone(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    write(root / "a.txt", b"one, edited")
    after = tree(root)
    todo = plan(vault, first, vault.snapshot(root))
    monkeypatch.setattr(vault_module, "_access_rules", lambda path: "")
    report = run(root, vault, todo)
    assert statuses(report) == {"a.txt": "failed"}
    assert "access rules" in reason(report, "a.txt")
    assert tree(root) == after


def erase_folder(tmp_path: Path, folder: Path) -> None:
    full = real_path(folder)
    assert full.startswith(real_path(tmp_path) + os.sep)
    shutil.rmtree(full)


@windows
@pytest.mark.parametrize("task", ["moved", "swapped", "deleted", "remade", "folder deleted"])
def test_private_file_comes_back_with_the_access_rules_it_was_saved_with(
    vault: Vault, root: Path, tmp_path: Path, task: str
) -> None:
    # On the parent, so that a protected folder that is made again gets it too. The
    # vault shuts it out.
    icacls(str(tmp_path), "/grant", f"*{EVERY_USER}:(OI)(CI)R")
    write(root / "private.txt", b"a secret")
    keep_to_owner(root / "private.txt")
    write(root / "usual.txt", b"for everyone")
    rules = access_rules(root / "private.txt", tmp_path)
    before = tree(root)
    first = vault.snapshot(root)

    if task == "folder deleted":
        erase_folder(tmp_path, root)
        report = bring_back(vault, first)
    else:
        if task == "moved":
            move(root, "private.txt", "config/private.txt")
        elif task == "swapped":
            move(root, "private.txt", "x")
            move(root, "usual.txt", "private.txt")
            move(root, "x", "usual.txt")
        else:
            erase(root, "private.txt")
            erase(root, "usual.txt")
        if task == "remade":
            # Written now. With an old date it would look like a file that was moved here.
            (root / "private.txt").write_bytes(b"open to all users")
        report = run(root, vault, plan(vault, first, vault.snapshot(root)))
    assert set(statuses(report).values()) <= {"restored", "removed"}
    assert {result.reason for result in report.results} == {""}
    assert tree(root) == before
    assert access_rules(root / "private.txt", tmp_path) == rules
    assert who_has_access(root / "private.txt", tmp_path) == [{user_name()}]
    assert "BU" in who_has_access(root / "usual.txt", tmp_path)[0]


@windows
@pytest.mark.parametrize("when", ["before the task", "after the task", "made again after it"])
def test_file_that_its_owner_made_private_is_not_opened_again(
    vault: Vault, root: Path, tmp_path: Path, when: str
) -> None:
    file = write(root / "a.txt", b"one")
    icacls(str(file), "/grant", f"*{EVERY_USER}:R")
    vault.snapshot(root)

    def make_private() -> None:  # changes neither the content nor the date
        icacls(str(file), "/remove", f"*{EVERY_USER}")
        keep_to_owner(file)

    if when == "before the task":
        make_private()
    first = vault.snapshot(root)
    if when == "made again after it":
        erase(root, "a.txt")
        second = vault.snapshot(root)
        write(file, b"new work")
    else:
        file.write_bytes(b"by the task")
        second = vault.snapshot(root)
    if when != "before the task":
        make_private()
    private = access_rules(file, tmp_path)

    report = run(root, vault, plan(vault, first, second), overwrite=["a.txt"])
    assert statuses(report) == {"a.txt": "restored"}
    assert file.read_bytes() == b"one"
    assert access_rules(file, tmp_path) == private


@windows
@pytest.mark.parametrize("gone", ["a folder in it", "the protected folder"])
def test_files_of_a_private_folder_do_not_come_back_open(
    vault: Vault, root: Path, tmp_path: Path, gone: str
) -> None:
    icacls(str(tmp_path), "/grant", f"*{EVERY_USER}:(OI)(CI)R")
    private = root if gone == "the protected folder" else root / "private"
    private.mkdir(exist_ok=True)
    user = vault_module._current_user_sid()
    icacls(str(private), "/inheritance:r", "/grant:r", f"*{user}:(OI)(CI)F")
    write(private / "sub" / "secret.txt", b"a secret")  # has no rules of its own
    rules = access_rules(private, tmp_path)
    first = vault.snapshot(root)
    erase_folder(tmp_path, private)
    if private == root:
        report = bring_back(vault, first)
    else:
        report = run(root, vault, plan(vault, first, vault.snapshot(root)))
    assert {(result.status, result.reason) for result in report.results} == {("restored", "")}
    assert access_rules(private, tmp_path) == rules


def only_owner_and_system(place: Path, tmp_path: Path) -> bool:
    return who_has_access(place, tmp_path)[0] <= {user_name(), "SY", "BA", "OW"}


@windows
@pytest.mark.parametrize(
    "case",
    [
        "folder made again",
        "folder made again for others",
        "came from a private folder",
        "folder made private",
    ],
)
def test_file_that_only_inherited_never_comes_back_more_open(
    vault: Vault, root: Path, tmp_path: Path, case: str
) -> None:
    icacls(str(root), "/grant", f"*{EVERY_USER}:(OI)(CI)R")
    user = vault_module._current_user_sid()

    def make_private(folder: Path) -> None:
        folder.mkdir(exist_ok=True)
        icacls(str(folder), "/inheritance:r", "/grant:r", f"*{user}:(OI)(CI)F")

    path = "a/secret.txt"
    if case == "folder made again":
        make_private(root / "a")
        write(root / path, b"a secret")
        first = vault.snapshot(root)
        erase_folder(tmp_path, root / "a")
        (root / "a").mkdir()
        second = vault.snapshot(root)
    elif case == "folder made again for others":
        write(root / path, b"a secret")
        first = vault.snapshot(root)
        erase_folder(tmp_path, root / "a")
        make_private(root / "a")
        icacls(str(root / "a"), "/grant", "*S-1-5-11:(OI)(CI)R")  # not who had it before
        second = vault.snapshot(root)
    elif case == "came from a private folder":
        make_private(tmp_path / "elsewhere")
        write(tmp_path / "elsewhere" / "secret.txt", b"a secret")
        (root / "a").mkdir()
        os.rename(tmp_path / "elsewhere" / "secret.txt", root / path)
        first = vault.snapshot(root)
        (root / path).write_bytes(b"by the task")
        second = vault.snapshot(root)
    else:
        write(root / path, b"a secret")
        first = vault.snapshot(root)
        os.rename(root / "a", root / "b")
        second = vault.snapshot(root)
        make_private(root / "b")
        assert only_owner_and_system(root / "b" / "secret.txt", tmp_path)
    report = run(root, vault, plan(vault, first, second))
    assert statuses(report)[path] == "restored"
    assert (root / path).read_bytes() == b"a secret"
    assert only_owner_and_system(root / path, tmp_path)


@windows
def test_old_file_that_was_moved_over_a_saved_one_is_not_replaced_without_a_yes(
    vault: Vault, root: Path
) -> None:
    write(root / "drafts" / "report.txt", b"a draft from long ago")
    write(root / "report.txt", b"old report")
    for name in ("saved by a program.txt", "saved in another way.txt"):
        write(root / name, b"one")
    first = vault.snapshot(root, excluded=["drafts"])
    os.replace(root / "drafts" / "report.txt", root / "report.txt")
    (root / "new.tmp").write_bytes(b"two")  # how many programs save a file
    os.replace(root / "new.tmp", root / "saved by a program.txt")
    (root / "new.tmp").write_bytes(b"two")
    os.unlink(root / "saved in another way.txt")
    os.rename(root / "new.tmp", root / "saved in another way.txt")  # gets the old date
    todo = plan(vault, first, vault.snapshot(root, excluded=["drafts"]))
    report = run(root, vault, todo)
    assert statuses(report) == {
        "report.txt": "skipped",
        "saved by a program.txt": "restored",
        "saved in another way.txt": "restored",
    }
    assert (root / "report.txt").read_bytes() == b"a draft from long ago"


@windows
def test_folder_whose_saved_access_rules_cannot_be_set_is_not_made(
    vault: Vault, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "private" / "secret.txt", b"a secret")
    icacls(str(root / "private"), "/grant", f"*{EVERY_USER}:(OI)(CI)R")
    first = vault.snapshot(root)
    erase_folder(tmp_path, root / "private")
    todo = plan(vault, first, vault.snapshot(root))

    def fail(target: str, rules: str) -> None:
        raise VaultError("Its access rules could not be kept")

    monkeypatch.setattr(restore_module, "set_rules", fail)
    assert statuses(run(root, vault, todo)) == {"private/secret.txt": "failed"}
    assert not (root / "private").exists()


@windows
def test_moved_file_that_its_owner_made_private_is_not_opened_again(
    vault: Vault, root: Path, tmp_path: Path
) -> None:
    icacls(str(root), "/grant", f"*{EVERY_USER}:(OI)(CI)R")
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    move(root, "a.txt", "sub/a.txt")
    second = vault.snapshot(root)
    keep_to_owner(root / "sub" / "a.txt")
    private = access_rules(root / "sub" / "a.txt", tmp_path)
    report = run(root, vault, plan(vault, first, second))
    assert statuses(report) == {"a.txt": "restored", "sub/a.txt": "removed"}
    assert access_rules(root / "a.txt", tmp_path) == private


@windows
@pytest.mark.parametrize("source", ["left out", "left out, name used again", "outside"])
def test_old_file_that_was_moved_here_is_not_removed_without_a_yes(
    vault: Vault, root: Path, tmp_path: Path, source: str
) -> None:
    place = tmp_path / "elsewhere" if source == "outside" else root / "private"
    write(place / "diary.txt", b"from long ago")
    first = vault.snapshot(root, excluded=["private"])
    if source == "left out, name used again":
        os.rename(place, root / "old")
        place.mkdir()
        path = "old/diary.txt"
    else:
        os.rename(place / "diary.txt", root / "diary.txt")
        path = "diary.txt"
    write(root / "by-task.txt", b"new")
    todo = plan(vault, first, vault.snapshot(root, excluded=["private"]))

    report = run(root, vault, todo)
    assert statuses(report) == {"by-task.txt": "removed", path: "skipped"}
    assert "older than the task" in reason(report, path)
    assert (root / path).read_bytes() == b"from long ago"
    assert statuses(run(root, vault, todo, overwrite=[path]))[path] == "removed"


def test_file_that_the_task_moved_and_edited_needs_no_yes(vault: Vault, root: Path) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    move(root, "a.txt", "b.txt")
    (root / "b.txt").write_bytes(b"one, edited")
    report = run(root, vault, plan(vault, first, vault.snapshot(root)))
    assert statuses(report) == {"a.txt": "restored", "b.txt": "removed"}


def test_file_whose_saved_access_rules_cannot_be_set_is_left_alone(
    vault: Vault, root: Path, tmp_path: Path
) -> None:
    write(root / "a.txt", b"one")
    write(root / "free.txt", b"two")
    first = vault.snapshot(root)
    write(root / "a.txt", b"one, edited")
    write(root / "free.txt", b"two, edited")
    after = tree(root)
    todo = plan(vault, first, vault.snapshot(root))
    with closing(sqlite3.connect(tmp_path / "vault" / "vault.db")) as db, db:
        db.execute(
            "UPDATE files SET rules = 'D:P(nonsense)' WHERE snapshot_id = ? AND path = ?",
            (first, b"a.txt"),
        )
    report = run(root, vault, todo)
    assert statuses(report) == {"a.txt": "failed", "free.txt": "restored"}
    assert "access rules" in reason(report, "a.txt")
    now = tree(root)
    assert now.pop("free.txt")[0] == b"two"
    assert now == {"a.txt": after["a.txt"]}


def test_deleted_folder_is_brought_back(vault: Vault, tmp_path: Path) -> None:
    root = tmp_path / "My Project"
    for path in ("a.txt", "empty", "sub/deep/b.txt", f"{LONG}/æøå 🎉.txt"):
        write(root / path, f"content of {path}".encode() if path != "empty" else b"")
    before = tree(root)
    first = vault.snapshot(root)
    erase_folder(tmp_path, root)

    report = bring_back(vault, first)
    assert set(statuses(report)) == set(before)
    assert set(statuses(report).values()) == {"restored"}
    assert tree(root) == before
    assert "My Project" in os.listdir(tmp_path)  # with its own letter case
    assert vault.entries(report.restore_point) == {}
    assert compare(vault, first, report.finished).changes == []


@windows
def test_files_that_cannot_be_brought_back_are_reported(
    vault: Vault, root: Path, tmp_path: Path
) -> None:
    # Works only on an empty folder. Files made in it may then differ in case alone.
    allowed = subprocess.run(
        ["fsutil", "file", "setCaseSensitiveInfo", str(root), "enable"], capture_output=True
    )
    if allowed.returncode != 0:
        pytest.skip("Windows doesn't allow a case-sensitive folder here")
    write(root / "a.txt", b"first")
    write(root / "A.txt", b"second")
    write(root / "other.txt", b"other")
    if len(os.listdir(root)) != 3:
        pytest.skip("The folder didn't become case-sensitive")
    first = vault.snapshot(root)
    assert len(vault.entries(first)) == 3
    erase_folder(tmp_path, root)

    report = bring_back(vault, first)
    assert statuses(report) == {"a.txt": "failed", "A.txt": "failed", "other.txt": "restored"}
    assert reason(report, "a.txt") == reason(report, "A.txt") == SAME_NAME_REASON
    assert {path: data for path, (data, _) in tree(root).items()} == {"other.txt": b"other"}


def test_folder_is_not_brought_back_while_another_restore_runs(
    vault: Vault, root: Path, tmp_path: Path
) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    erase_folder(tmp_path, root)
    with vault.hold(vault.root(first)):
        with pytest.raises(VaultError, match="still running"):
            bring_back(Vault(tmp_path / "vault"), first, wait=0)
    assert not root.exists()


def test_existing_folder_is_not_brought_back(vault: Vault, root: Path) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    erase(root, "a.txt")
    with pytest.raises(VaultError, match="still exists"):
        bring_back(vault, first)
    assert tree(root) == {}


def test_folder_whose_parent_is_missing_is_not_brought_back(
    vault: Vault, tmp_path: Path
) -> None:
    write(tmp_path / "work" / "root" / "a.txt", b"one")
    first = vault.snapshot(tmp_path / "work" / "root")
    erase_folder(tmp_path, tmp_path / "work")
    with pytest.raises(VaultError, match="missing too"):
        bring_back(vault, first)
    assert not (tmp_path / "work").exists()


@windows
def test_folder_is_not_brought_back_through_a_junction(
    vault: Vault, tmp_path: Path, junction
) -> None:
    write(tmp_path / "work" / "root" / "a.txt", b"one")
    first = vault.snapshot(tmp_path / "work" / "root")
    erase_folder(tmp_path, tmp_path / "work")
    (tmp_path / "outside").mkdir()
    junction(tmp_path / "work", tmp_path / "outside")
    with pytest.raises(VaultError, match="link"):
        bring_back(vault, first)
    assert os.listdir(tmp_path / "outside") == []


@pytest.mark.parametrize("trouble", ["damaged copy", "failed snapshot"])
def test_folder_stays_gone_if_it_cannot_be_brought_back(
    vault: Vault, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trouble: str
) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    erase_folder(tmp_path, root)
    if trouble == "damaged copy":
        with open(vault._content_path(vault.entries(first)["a.txt"].sha256), "r+b") as file:
            file.write(b"ONE")
    else:

        def fail(self: Vault, *arguments, **options) -> int:
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(Vault, "snapshot", fail)
    with pytest.raises((VaultError, OSError)):
        bring_back(vault, first)
    assert not root.exists()


STOPPED_HALFWAY = """
import os, sys
from pathlib import Path
from revocamen.restore import bring_back
from revocamen.vault import Vault

copy_to, copies = Vault.copy_to, []

def copy_and_die(*arguments, **options):
    copy_to(*arguments, **options)
    copies.append(1)
    if len(copies) == 2:
        os._exit(9)

Vault.copy_to = copy_and_die
bring_back(Vault(Path(sys.argv[1])), int(sys.argv[2]))
"""


def test_folder_that_was_brought_back_halfway_can_be_finished(
    vault: Vault, root: Path, tmp_path: Path
) -> None:
    for path in ("a.txt", "b.txt", "sub/c.txt", "sub/d.txt"):
        write(root / path, f"content of {path}".encode())
    before = tree(root)
    first = vault.snapshot(root)
    erase_folder(tmp_path, root)
    source = str(Path(vault_module.__file__).parents[1])
    stopped = subprocess.run(
        [sys.executable, "-c", STOPPED_HALFWAY, str(tmp_path / "vault"), str(first)],
        env={**os.environ, "PYTHONPATH": source},
    )
    assert stopped.returncode == 9
    # One file is back, and a temporary file holds the content of the next one.
    half = tree(root)
    assert half.pop("a.txt") == before["a.txt"]
    assert [path.startswith(".revocamen-") for path in half] == [True]

    # The user goes on working before the job is finished.
    write(root / "a.txt", b"newer work")
    write(root / "notes.txt", b"new")
    kept = tree(root)

    # These lines are the ones in the docstring of `bring_back`.
    now = vault.snapshot(vault.root(first))
    changes = compare(vault, first, now).changes
    missing = [c.old_path or c.path for c in changes if c.kind in ("deleted", "moved")]
    report = run(root, vault, plan(vault, first, now, missing))
    assert statuses(report) == dict.fromkeys(("b.txt", "sub/c.txt", "sub/d.txt"), "restored")
    assert tree(root) == {**before, **kept}


# Each entry names a function and how many times it returns before the process dies.
# The plan writes a.txt, gone/b.txt and old.txt, then removes moved/new.txt and new.txt.
CRASH = """
import os, sys
from pathlib import Path
from revocamen import restore
from revocamen.vault import Vault

STEPS = {
    "restore point": (Vault, "snapshot", 1),
    "temporary copy": (Vault, "copy_to", 1),
    "old date": (os, "utime", 1),
    "first file in place": (restore, "_place", 1),
    "folder made": (restore, "_make_folders", 2),
    "every write": (restore, "_put_back", 3),
    "first removal": (restore, "_take_away", 1),
    "every removal": (restore, "_take_away", 2),
    "last snapshot": (Vault, "snapshot", 2),
}
step, folder, before, after = sys.argv[1:]
vault = Vault(Path(folder))
todo = restore.plan(vault, int(before), int(after))
owner, name, left = STEPS[step]
original = getattr(owner, name)

def run_and_die(*arguments, **options):
    global left
    result = original(*arguments, **options)
    left -= 1
    if left == 0:
        os._exit(9)
    return result

setattr(owner, name, run_and_die)
restore.apply(vault, todo)
"""


@pytest.mark.parametrize(
    "step",
    [
        "restore point",
        "temporary copy",
        "old date",
        "first file in place",
        "folder made",
        "every write",
        "first removal",
        "every removal",
        "last snapshot",
    ],
)
def test_crash_loses_nothing_and_the_same_plan_finishes_the_job(
    vault: Vault, root: Path, tmp_path: Path, step: str
) -> None:
    write(root / "a.txt", b"one")
    write(root / "gone" / "b.txt", b"number two")
    write(root / "old.txt", b"moved by the task")
    before = tree(root)
    first = vault.snapshot(root)
    write(root / "a.txt", b"one, edited")
    erase(root, "gone/b.txt")
    os.rmdir(inside(root, "gone"))
    move(root, "old.txt", "moved/new.txt")
    write(root / "new.txt", b"made by the task")
    after = tree(root)
    second = vault.snapshot(root)
    todo = plan(vault, first, second)
    assert os.path.samefile(todo.root, root)

    source = str(Path(vault_module.__file__).parents[1])
    crashed = subprocess.run(
        [sys.executable, "-c", CRASH, step, str(tmp_path / "vault"), str(first), str(second)],
        env={**os.environ, "PYTHONPATH": source},
    )
    assert crashed.returncode == 9

    # Every file is whole, either as before or as after. Only a temporary file may be
    # left over, and the vault still holds everything.
    def without_leftovers() -> Tree:
        return {p: f for p, f in tree(root).items() if ".revocamen-" not in p}

    for path, file in without_leftovers().items():
        assert file in (before.get(path), after.get(path))
    reopened = Vault(tmp_path / "vault")
    for snapshot_id in (first, second):
        for entry in reopened.entries(snapshot_id).values():
            reopened.check(entry.sha256)

    report = run(root, reopened, todo)
    assert set(statuses(report).values()) <= {"restored", "removed", "already"}
    assert without_leftovers() == before


def _everyone_but(first: str = "") -> str:
    """Folder rules that let in everybody, after the rules in `first`."""
    return f"D:P{first}(A;OICI;FA;;;{user_name()})(A;OICI;FR;;;WD)"


@windows
def test_a_change_to_the_folder_alone_never_opens_a_private_file(vault: Vault, root: Path) -> None:
    set_rules(str(root), _everyone_but() + "(A;OICI;FR;;;BU)")
    secret = write(root / "secret.txt", b"secret")
    keep_to_owner(secret)
    before = vault.snapshot(root)
    write(root / "new.tmp", b"by the task")
    os.replace(root / "new.tmp", secret)  # this one gets the folder's open rules
    after = vault.snapshot(root)
    set_rules(str(root), _everyone_but())  # the owner shuts out some users
    assert statuses(apply(vault, plan(vault, before, after))) == {"secret.txt": "restored"}
    assert "WD)" not in vault_module._access_rules(str(secret))


@windows
def test_a_moved_private_file_stays_private_if_only_the_folder_changes(
    vault: Vault, root: Path
) -> None:
    set_rules(str(root), _everyone_but() + "(A;OICI;FR;;;BU)")
    secret = write(root / "secret.txt", b"secret")
    keep_to_owner(secret)
    before = vault.snapshot(root)
    write(root / "copy.txt", b"secret")  # "moved" by a copy and a removal
    secret.unlink()
    after = vault.snapshot(root)
    set_rules(str(root), _everyone_but())
    apply(vault, plan(vault, before, after))
    assert secret.read_bytes() == b"secret"
    assert "WD)" not in vault_module._access_rules(str(secret))


@windows
def test_a_rule_against_everybody_does_not_shut_out_the_owner(vault: Vault, root: Path) -> None:
    me = user_name()
    folder = f"D:P(D;OIIO;FR;;;WD)(A;OICI;FA;;;{me})"
    set_rules(str(root), folder)
    mine = root / "mine.txt"
    mine.write_bytes(b"mine")
    set_rules(str(mine), f"D:(A;;FA;;;{me})")
    before = vault.snapshot(root)
    mine.unlink()
    after = vault.snapshot(root)
    set_rules(str(root), folder + "(A;OICI;FR;;;BU)")
    assert statuses(apply(vault, plan(vault, before, after))) == {"mine.txt": "restored"}
    assert mine.read_bytes() == b"mine"
    assert "BU)" not in vault_module._access_rules(str(mine))


@windows
def test_a_rule_against_somebody_keeps_its_place_before_the_open_ones(
    vault: Vault, root: Path
) -> None:
    guests_out = f"D:P(D;OICI;FR;;;BG)(A;OICI;FA;;;{user_name()})"
    set_rules(str(root), guests_out)
    secret = write(root / "private" / "secret.txt", b"secret")
    set_rules(str(root / "private"), guests_out + "(A;OICI;FR;;;WD)")
    before = vault.snapshot(root)
    shutil.rmtree(root / "private")
    (root / "private").mkdir()
    set_rules(str(root / "private"), "D:(A;OICI;FR;;;WD)")
    after = vault.snapshot(root)
    apply(vault, plan(vault, before, after))
    rules = vault_module._rule_list(vault_module._access_rules(str(secret)))
    assert rules.index("D;;FR;;;BG") < rules.index("A;;FR;;;WD")


@windows
def test_a_rule_with_a_condition_counts_as_letting_people_in() -> None:
    me = f"(A;;FA;;;{user_name()})"
    conditional = "(XA;ID;FR;;;WD;(Member_of {SID(WD)}))"
    assert vault_module.lets_in_more("D:" + me + conditional, "D:" + me)
    assert not vault_module.lets_in_more("D:" + me, "D:" + me + conditional)
    assert vault_module.lets_in_more("D:" + me, "D:" + me + "(XD;;FR;;;WD;(Member_of {SID(WD)}))")


@windows
def test_an_older_file_edited_during_the_task_still_needs_a_yes(vault: Vault, root: Path) -> None:
    draft = write(root / "drafts" / "report.txt", b"my own draft")
    time.sleep(0.05)  # so that the two get different creation dates
    write(root / "report.txt", b"old report")
    before = vault.snapshot(root, excluded=["drafts"])
    with open(draft, "ab") as out:
        out.write(b", with one more line")
    os.replace(draft, root / "report.txt")
    after = vault.snapshot(root, excluded=["drafts"])
    (step,) = plan(vault, before, after).steps
    assert step.state == "conflict"


@windows
@pytest.mark.parametrize("moved", [True, False])
def test_a_private_file_that_was_saved_again_since_does_not_come_back_open(
    vault: Vault, root: Path, moved: bool
) -> None:
    set_rules(str(root), _everyone_but())
    secret = write(root / "secret.txt", b"secret")
    keep_to_owner(secret)
    before = vault.snapshot(root)
    left = root / "notes.txt" if moved else secret
    if moved:
        os.rename(secret, left)
    else:
        left.write_bytes(b"edited by the task")
    after = vault.snapshot(root)
    (root / "new.tmp").write_bytes(b"edited by the user")  # gets the folder's open rules
    os.replace(root / "new.tmp", left)
    apply(vault, plan(vault, before, after), overwrite=[] if moved else ["secret.txt"])
    assert secret.read_bytes() == b"secret"
    assert "WD)" not in vault_module._access_rules(str(secret))


@windows
@pytest.mark.parametrize("moved", [True, False])
def test_who_may_open_a_newly_saved_file_stays_as_its_owner_chose(
    vault: Vault, root: Path, moved: bool
) -> None:
    set_rules(str(root), _everyone_but())
    first = write(root / "plans.txt", b"plans")
    before = vault.snapshot(root)
    left = root / "notes.txt" if moved else first
    if moved:
        os.rename(first, left)
    else:
        left.write_bytes(b"edited by the task")
    after = vault.snapshot(root)
    (root / "new.tmp").write_bytes(b"edited by the user")
    os.replace(root / "new.tmp", left)
    set_rules(str(left), f"D:P(A;;FA;;;{user_name()})(A;;FR;;;BG)")  # and one more account
    apply(vault, plan(vault, before, after), overwrite=[] if moved else ["plans.txt"])
    assert first.read_bytes() == b"plans"
    assert "WD)" not in vault_module._access_rules(str(first))
