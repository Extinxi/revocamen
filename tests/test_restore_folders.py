"""Folders that a task made and that an undo leaves empty."""

import os
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from conftest import windows, write

from revocamen import restore as restore_module
from revocamen import vault as vault_module
from revocamen.restore import Report, apply, plan
from revocamen.vault import Vault

pytestmark = windows  # other systems have no dependable creation date


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "root"
    folder.mkdir()
    write(folder / "mine.txt", b"mine")
    return folder


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    return Vault(tmp_path / "vault")


def saved(vault: Vault, root: Path) -> int:
    """A snapshot with some time around it. Windows' file dates can be 16 ms behind."""
    time.sleep(0.05)
    snapshot_id = vault.snapshot(root, reuse_last=True)
    time.sleep(0.05)
    return snapshot_id


def undo(vault: Vault, before: int, after: int) -> Report:
    return apply(vault, plan(vault, before, after))


def folders(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir()}


def test_folders_the_task_made_go_with_their_files(vault: Vault, root: Path) -> None:
    before = saved(vault, root)
    write(root / "Ny æøå" / "deep" / "a.txt", b"new")
    write(root / "Ny æøå" / "b.txt", b"new too")
    report = undo(vault, before, saved(vault, root))
    assert folders(root) == set()
    assert report.folders == ("Ny æøå/deep", "Ny æøå")
    assert (root / "mine.txt").read_bytes() == b"mine"


def test_an_empty_folder_of_the_person_stays(vault: Vault, root: Path) -> None:
    (root / "empty" / "inner").mkdir(parents=True)
    before = saved(vault, root)
    write(root / "empty" / "inner" / "task" / "a.txt", b"new")
    report = undo(vault, before, saved(vault, root))
    assert folders(root) == {"empty", "empty/inner"} and report.folders == ("empty/inner/task",)


def test_an_old_copy_that_does_not_list_empty_folders(vault: Vault, root: Path) -> None:
    (root / "empty").mkdir()
    before = saved(vault, root)
    with closing(sqlite3.connect(vault.folder / "vault.db")) as db, db:
        db.execute("DELETE FROM folders")  # as before version 1.0
    write(root / "empty" / "a.txt", b"new")
    assert undo(vault, before, saved(vault, root)).folders == ()
    assert folders(root) == {"empty"}


def test_a_folder_that_the_task_deleted_and_made_again_stays(vault: Vault, root: Path) -> None:
    (root / "output").mkdir()
    before = saved(vault, root)
    write(root / "output" / "a.txt", b"new")
    set_birth(root / "output", time.time_ns())  # as if it was made again long after
    after = saved(vault, root)
    assert undo(vault, before, after).folders == () and folders(root) == {"output"}


def test_a_folder_made_after_the_end_of_the_task_stays(vault: Vault, root: Path) -> None:
    before = saved(vault, root)
    write(root / "made" / "a.txt", b"new")
    time.sleep(0.05)
    ended = time.time_ns()
    time.sleep(0.05)
    # The copy at the end failed, and the next one was made much later.
    (root / "keep").mkdir()
    os.rename(root / "made" / "a.txt", root / "keep" / "a.txt")
    write(root / "made" / "b.txt", b"new too")
    after = saved(vault, root)
    report = apply(vault, plan(vault, before, after), made_until=ended)
    assert report.folders == ("made",) and folders(root) == {"keep"}


def test_nothing_goes_if_the_end_is_not_known(vault: Vault, root: Path) -> None:
    before = saved(vault, root)
    write(root / "made" / "a.txt", b"new")
    after = saved(vault, root)
    assert apply(vault, plan(vault, before, after), made_until=0).folders == ()
    assert folders(root) == {"made"}


def test_a_folder_whose_rules_cannot_be_read_stays(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = saved(vault, root)
    write(root / "made" / "a.txt", b"new")
    after = saved(vault, root)
    real = vault_module._saved_rules

    def unreadable(place: str, *rest: Any) -> str | None:
        return None if place.endswith("made") else real(place, *rest)

    monkeypatch.setattr(vault_module, "_saved_rules", unreadable)
    assert undo(vault, before, after).folders == () and folders(root) == {"made"}


def test_a_folder_that_held_a_file_before_stays(vault: Vault, root: Path) -> None:
    write(root / "sub" / "old.txt", b"old")
    before = saved(vault, root)
    write(root / "sub" / "new.txt", b"new")
    (root / "sub" / "old.txt").unlink()
    after = saved(vault, root)
    apply(vault, plan(vault, before, after, ["sub/new.txt"]))
    assert folders(root) == {"sub"}


def test_a_folder_moved_in_from_elsewhere_stays(
    vault: Vault, root: Path, tmp_path: Path
) -> None:
    write(tmp_path / "other" / "a.txt", b"old")
    before = saved(vault, root)
    os.rename(tmp_path / "other", root / "other")
    after = saved(vault, root)
    steps = plan(vault, before, after)
    apply(vault, steps, [step.path for step in steps.steps])
    assert not (root / "other" / "a.txt").exists() and folders(root) == {"other"}


@pytest.mark.parametrize("hidden", [False, True])
def test_a_folder_with_anything_left_in_it_stays(
    vault: Vault, root: Path, hidden: bool
) -> None:
    before = saved(vault, root)
    write(root / "made" / "a.txt", b"new")
    after = saved(vault, root)
    later = write(root / "made" / "later.txt", b"from the person")
    if hidden:
        subprocess.run(["attrib", "+h", "+s", str(later)], check=True)
    assert undo(vault, before, after).folders == ()
    assert later.read_bytes() == b"from the person" and not (root / "made" / "a.txt").exists()


def test_a_folder_with_a_file_that_was_not_saved_stays(vault: Vault, root: Path) -> None:
    before = vault.snapshot(root, max_file_bytes=10)
    time.sleep(0.05)
    write(root / "made" / "a.txt", b"new")
    write(root / "made" / "large.bin", b"x" * 100)
    after = vault.snapshot(root, max_file_bytes=10)
    assert undo(vault, before, after).folders == ()
    assert (root / "made" / "large.bin").exists()


def test_a_folder_with_an_empty_folder_of_somebody_else_stays(vault: Vault, root: Path) -> None:
    before = saved(vault, root)
    write(root / "made" / "a.txt", b"new")
    after = saved(vault, root)
    (root / "made" / "later").mkdir()
    assert undo(vault, before, after).folders == ()
    assert folders(root) == {"made", "made/later"}


def test_a_folder_made_again_after_the_task_stays(vault: Vault, root: Path) -> None:
    before = saved(vault, root)
    write(root / "made" / "a.txt", b"new")
    after = saved(vault, root)
    os.rename(root / "made", root / "made by the task")
    write(root / "made" / "a.txt", b"new")  # by the person, and by chance the same
    # Windows can give the new folder the old one's date, so that is set by hand.
    set_birth(root / "made", time.time_ns())
    undo(vault, before, after)
    assert "made" in folders(root)


def test_a_junction_is_never_removed(
    vault: Vault, root: Path, tmp_path: Path, junction, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = saved(vault, root)
    write(root / "made" / "a.txt", b"new")
    after = saved(vault, root)
    outside = tmp_path / "outside"
    outside.mkdir()
    real = restore_module._take_away

    def swap(top: str, path: str, entry: object) -> None:
        real(top, path, entry)  # type: ignore[arg-type]
        os.rmdir(root / "made")
        junction(root / "made", outside)

    monkeypatch.setattr(restore_module, "_take_away", swap)
    assert undo(vault, before, after).folders == ()
    assert os.path.isjunction(root / "made") and outside.is_dir()


def test_undo_of_the_undo_and_back(vault: Vault, root: Path) -> None:
    write(root / "sub" / "old.txt", b"old")
    before = saved(vault, root)
    write(root / "made" / "deep" / "a.txt", b"new")
    os.replace(root / "sub" / "old.txt", root / "made" / "old.txt")
    os.rmdir(root / "sub")
    after = saved(vault, root)

    first = undo(vault, before, after)
    assert folders(root) == {"sub"} and (root / "sub" / "old.txt").read_bytes() == b"old"
    assert first.finished is not None
    time.sleep(0.05)
    second = undo(vault, first.restore_point, first.finished)
    assert (root / "made" / "deep" / "a.txt").read_bytes() == b"new"
    assert (root / "made" / "old.txt").read_bytes() == b"old"
    assert not (root / "sub" / "old.txt").exists()
    assert second.finished is not None
    undo(vault, second.restore_point, second.finished)
    assert not (root / "made" / "deep" / "a.txt").exists()
    assert (root / "sub" / "old.txt").read_bytes() == b"old"


def test_trouble_with_folders_does_not_hide_what_happened(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = saved(vault, root)
    write(root / "made" / "a.txt", b"new")
    after = saved(vault, root)
    real = os.rmdir

    def refuse(path: str, *more: object, **named: object) -> None:
        if str(path).endswith("made"):
            raise PermissionError(13, "in use")
        real(path)

    monkeypatch.setattr(os, "rmdir", refuse)
    report = undo(vault, before, after)
    assert [r.status for r in report.results] == ["removed"]
    assert report.folders == () and report.finished is not None


def set_birth(folder: Path, when_ns: int) -> None:
    """Give a folder another creation date."""
    seconds = when_ns / 1e9
    script = (
        "param($p,$s) (Get-Item -LiteralPath $p).CreationTimeUtc = "
        "[DateTimeOffset]::FromUnixTimeMilliseconds([long]($s*1000)).UtcDateTime"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"& {{{script}}} '{folder}' {seconds}"],
        check=True,
    )
