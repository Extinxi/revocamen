import os
from pathlib import Path

import pytest
from conftest import windows, write

from revocamen.changes import SAME_NAME_REASON, Change, ChangeSet, compare
from revocamen.scan import Entry, real_path
from revocamen.vault import Vault, VaultError


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "root"
    folder.mkdir()
    return folder


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    return Vault(tmp_path / "vault")


def erase(root: Path, path: str) -> None:
    full = real_path(root / path)
    assert full.startswith(real_path(root) + os.sep)
    os.unlink(full)


def kinds(found: ChangeSet) -> dict[str, tuple[str, str | None]]:
    return {change.path: (change.kind, change.old_path) for change in found.changes}


def test_each_kind_of_change(vault: Vault, root: Path) -> None:
    for name in ("same.txt", "edited.txt", "deleted.txt", "old.txt"):
        write(root / name, name.encode())
    first = vault.snapshot(root)
    write(root / "edited.txt", b"something longer than before")
    erase(root, "deleted.txt")
    write(root / "sub" / "created.txt", b"new")
    (root / "old.txt").rename(root / "sub" / "moved.txt")
    second = vault.snapshot(root)

    before, after = vault.entries(first), vault.entries(second)
    assert compare(vault, first, second) == ChangeSet(
        [
            Change("deleted", "deleted.txt", None, before["deleted.txt"], None),
            Change("edited", "edited.txt", None, before["edited.txt"], after["edited.txt"]),
            Change("created", "sub/created.txt", None, None, after["sub/created.txt"]),
            Change(
                "moved", "sub/moved.txt", "old.txt", before["old.txt"], after["sub/moved.txt"]
            ),
        ],
        {},
    )
    assert compare(vault, first, first) == ChangeSet([], {})


def test_new_date_alone_is_not_a_change(vault: Vault, root: Path) -> None:
    path = write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    os.utime(path)
    assert compare(vault, first, vault.snapshot(root)) == ChangeSet([], {})


def test_swapped_names_are_two_edits(vault: Vault, root: Path) -> None:
    write(root / "a", b"first")
    write(root / "b", b"the second")
    first = vault.snapshot(root)
    (root / "a").rename(root / "c")
    (root / "b").rename(root / "a")
    (root / "c").rename(root / "b")
    found = compare(vault, first, vault.snapshot(root))
    assert kinds(found) == {"a": ("edited", None), "b": ("edited", None)}


def test_skipped_files_are_unknown_never_deleted_or_created(vault: Vault, root: Path) -> None:
    write(root / "big.txt", b"12345")
    write(root / "cache" / "deep" / "x.txt", b"x")
    write(root / "cache-2.txt", b"y")  # shares the start of the name only
    full = vault.snapshot(root)
    partial = vault.snapshot(root, excluded=["cache"], max_file_bytes=4)
    for before, after in ((full, partial), (partial, full)):
        found = compare(vault, before, after)
        assert found.changes == []
        assert set(found.unknown) == {"big.txt", "cache", "cache/deep/x.txt"}
        assert "size limit" in found.unknown["big.txt"]
        assert "leave out" in found.unknown["cache/deep/x.txt"]


def test_skipped_file_is_not_half_of_a_move(vault: Vault, root: Path) -> None:
    write(root / "a.txt", b"content")
    first = vault.snapshot(root)
    write(root / "b.txt", b"content")
    second = vault.snapshot(root, excluded=["a.txt"])
    found = compare(vault, first, second)
    assert kinds(found) == {"b.txt": ("created", None)}
    assert set(found.unknown) == {"a.txt"}


def test_copies_with_the_same_content_are_matched_the_same_way(
    vault: Vault, root: Path
) -> None:
    for path in ("x/one.txt", "y/two.txt"):
        write(root / path, b"same")
    first = vault.snapshot(root)
    for path in ("x/one.txt", "y/two.txt"):
        erase(root, path)
    for path in ("p/two.txt", "q/new.txt", "r/newer.txt"):
        write(root / path, b"same")
    # The file that kept its name goes first, then the rest by path.
    assert kinds(compare(vault, first, vault.snapshot(root))) == {
        "p/two.txt": ("moved", "y/two.txt"),
        "q/new.txt": ("moved", "x/one.txt"),
        "r/newer.txt": ("created", None),
    }


def test_empty_files_move_only_with_their_name(vault: Vault, root: Path) -> None:
    write(root / "a" / "__init__.py", b"")
    write(root / "log.txt", b"")
    first = vault.snapshot(root)
    erase(root, "a/__init__.py")
    erase(root, "log.txt")
    write(root / "b" / "__init__.py", b"")
    write(root / "other.txt", b"")
    assert kinds(compare(vault, first, vault.snapshot(root))) == {
        "b/__init__.py": ("moved", "a/__init__.py"),
        "log.txt": ("deleted", None),
        "other.txt": ("created", None),
    }


@windows
def test_folder_with_new_letter_case_is_the_same_folder(vault: Vault, root: Path) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    os.rename(root, root.parent / "ROOT")
    assert compare(vault, first, vault.snapshot(root)) == ChangeSet([], {})


def test_swapped_files_with_the_same_size_and_date_are_two_edits(
    vault: Vault, root: Path
) -> None:
    write(root / "a", b"first")
    write(root / "b", b"other")
    date = (root / "a").stat().st_mtime_ns
    os.utime(root / "b", ns=(date, date))
    first = vault.snapshot(root)
    (root / "a").rename(root / "c")
    (root / "b").rename(root / "a")
    (root / "c").rename(root / "b")
    second = vault.snapshot(root)
    assert vault.read(vault.entries(second)["a"].sha256) == b"other"
    found = compare(vault, first, second)
    assert kinds(found) == {"a": ("edited", None), "b": ("edited", None)}


def test_file_id_does_not_count_when_entries_are_compared(vault: Vault, root: Path) -> None:
    path = write(root / "a.txt", b"one")
    date = path.stat().st_mtime_ns
    first = vault.snapshot(root)
    # Made beside the old file, so that it can't get the same ID.
    write(root / "b.txt", b"one")
    os.utime(root / "b.txt", ns=(date, date))
    os.replace(root / "b.txt", path)
    second = vault.snapshot(root)
    old, new = vault.entries(first)["a.txt"], vault.entries(second)["a.txt"]
    assert old.file_id != new.file_id
    assert old == new and hash(old) == hash(new)
    assert compare(vault, first, second) == ChangeSet([], {})


@windows
def test_new_letter_case_is_one_file(vault: Vault, root: Path) -> None:
    write(root / "a.txt", b"one")
    write(root / "b.txt", b"two")
    first = vault.snapshot(root)
    os.rename(root / "a.txt", root / "A.txt")
    os.rename(root / "b.txt", root / "B.txt")
    write(root / "B.txt", b"two, edited")
    second = vault.snapshot(root)
    found = compare(vault, first, second)
    assert kinds(found) == {"A.txt": ("moved", "a.txt"), "B.txt": ("edited", None)}


class TwoLists:
    """Stands in for a vault, because making such files needs a special folder."""

    def __init__(self, *lists: list[str]) -> None:
        self.lists = lists

    def root(self, snapshot_id: int) -> Path:
        return Path("root")

    def entries(self, snapshot_id: int) -> dict[str, Entry]:
        return {p: Entry(p, 1, 0, f"{p} {snapshot_id}") for p in self.lists[snapshot_id]}

    def skipped(self, snapshot_id: int) -> dict[str, str]:
        return {}


@windows
def test_two_files_that_differ_in_letter_case_are_unknown() -> None:
    found = compare(TwoLists(["a.txt"], ["a.txt", "A.txt", "b.txt"]), 0, 1)
    assert kinds(found) == {"b.txt": ("created", None)}
    assert found.unknown == {"a.txt": SAME_NAME_REASON, "A.txt": SAME_NAME_REASON}


def test_snapshots_must_exist_and_be_of_one_folder(
    vault: Vault, root: Path, tmp_path: Path
) -> None:
    (tmp_path / "other").mkdir()
    first = vault.snapshot(root)
    other = vault.snapshot(tmp_path / "other")
    with pytest.raises(VaultError, match="different folders"):
        compare(vault, first, other)
    with pytest.raises(VaultError, match="no snapshot"):
        compare(vault, first, 99)


def test_root_has_the_spelling_that_people_know(vault: Vault, tmp_path: Path) -> None:
    folder = tmp_path / "My Projects ÆØÅ"
    folder.mkdir()
    first = vault.snapshot(folder)
    assert str(vault.root(first)) == str(folder.resolve())
    with pytest.raises(VaultError, match="no snapshot"):
        vault.root(99)
