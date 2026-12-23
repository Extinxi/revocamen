import ctypes
import hashlib
import os
from collections.abc import Collection, Mapping
from pathlib import Path

import pytest
from conftest import locked, windows, write

from revocamen import scan as scan_module
from revocamen.scan import Entry, FileChanged, ScanResult, long_path, read_once, scan_with


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def scan(
    root: Path,
    previous: Mapping[str, Entry] | None = None,
    excluded: Collection[str] = (),
    max_file_bytes: int | None = None,
) -> ScanResult:
    """List a folder without a vault, so without copies and access rules."""
    return scan_with(
        lambda path: (*scan_module.read_once(path), None), root, previous, excluded, max_file_bytes
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "root"
    folder.mkdir()
    return folder


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    write(tmp_path / "outside" / "private.txt", b"not yours")
    return tmp_path / "outside"


def forbid_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(path: str) -> None:
        raise AssertionError("a file was read")

    monkeypatch.setattr(scan_module, "read_once", fail)


def test_lists_files_with_size_date_and_hash(root: Path) -> None:
    write(root / "a.txt", b"one")
    write(root / "sub" / "deeper" / "b.txt", b"three")
    result = scan(root)
    assert set(result.entries) == {"a.txt", "sub/deeper/b.txt"}
    assert result.skipped == {}
    entry = result.entries["sub/deeper/b.txt"]
    assert entry.path == "sub/deeper/b.txt"
    assert entry.size == 5
    assert entry.mtime_ns == os.stat(root / "sub" / "deeper" / "b.txt").st_mtime_ns
    assert entry.sha256 == sha(b"three")


def test_unchanged_files_are_not_hashed_again(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"one")
    write(root / "sub" / "b.txt", b"two")
    first = scan(root)
    forbid_reading(monkeypatch)
    assert scan(root, first.entries) == first


def test_only_the_changed_file_is_hashed_again(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"one")
    write(root / "b.txt", b"two")
    first = scan(root)
    (root / "b.txt").write_bytes(b"new")  # same size, new date
    names: list[str] = []

    def record(path: str):
        names.append(os.path.basename(path))
        return read_once(path)

    monkeypatch.setattr(scan_module, "read_once", record)
    second = scan(root, first.entries)
    assert names == ["b.txt"]
    assert second.entries["b.txt"].sha256 == sha(b"new")
    assert second.entries["a.txt"] == first.entries["a.txt"]


def test_edit_through_one_hard_link_is_seen_under_both_names(root: Path) -> None:
    write(root / "a.txt", b"before")
    os.link(root / "a.txt", root / "b.txt")
    first = scan(root)
    with open(root / "a.txt", "r+b") as file:
        file.write(b"after!")
    second = scan(root, first.entries)
    assert second.entries["a.txt"].sha256 == sha(b"after!")
    assert second.entries["b.txt"].sha256 == sha(b"after!")


def test_empty_file(root: Path) -> None:
    write(root / "empty", b"")
    entry = scan(root).entries["empty"]
    assert (entry.size, entry.sha256) == (0, sha(b""))


def test_path_over_300_characters(root: Path) -> None:
    relative = "/".join(["folder-" + "x" * 43] * 6) + "/file.txt"
    assert len(relative) > 300
    write(root / relative, b"deep")
    result = scan(root)
    assert result.skipped == {}
    assert result.entries[relative].sha256 == sha(b"deep")


def test_names_with_norwegian_letters_and_emoji(root: Path) -> None:
    names = {"blåbær ÆØÅ.txt", "mappe æøå/🎉 fest.txt"}
    for name in names:
        write(root / name, name.encode())
    result = scan(root)
    assert {p: e.sha256 for p, e in result.entries.items()} == {
        name: sha(name.encode()) for name in names
    }


@windows
def test_name_ending_in_a_dot(root: Path) -> None:
    write(root / "odd.", b"dot")
    assert scan(root).entries["odd."].sha256 == sha(b"dot")


def test_read_only_file(root: Path) -> None:
    path = write(root / "fixed.txt", b"keep")
    path.chmod(0o444)
    try:
        assert scan(root).entries["fixed.txt"].sha256 == sha(b"keep")
    finally:
        path.chmod(0o644)


@windows
def test_locked_file_is_skipped_and_the_rest_is_listed(root: Path) -> None:
    write(root / "busy.txt", b"busy")
    write(root / "free.txt", b"free")
    with locked(root / "busy.txt"):
        result = scan(root)
    assert set(result.entries) == {"free.txt"}
    assert "locked" in result.skipped["busy.txt"]


def check_link_is_not_followed(root: Path, outside: Path) -> None:
    write(root / "own.txt", b"mine")
    before = os.stat(outside / "private.txt")
    result = scan(root)
    assert set(result.entries) == {"own.txt"}
    assert result.skipped == {"link": scan_module.LINK_REASON}
    after = os.stat(outside / "private.txt")
    assert os.listdir(outside) == ["private.txt"]
    assert (outside / "private.txt").read_bytes() == b"not yours"
    assert after.st_mtime_ns == before.st_mtime_ns


@windows
def test_junction_is_not_followed(root: Path, outside: Path, junction) -> None:
    junction(root / "link", outside)
    check_link_is_not_followed(root, outside)


def test_symlink_to_folder_is_not_followed(root: Path, outside: Path, symlink) -> None:
    symlink(root / "link", outside)
    check_link_is_not_followed(root, outside)


def test_symlink_to_file_is_not_followed(root: Path, outside: Path, symlink) -> None:
    symlink(root / "link", outside / "private.txt")
    check_link_is_not_followed(root, outside)


@windows
def test_cloud_only_file_is_never_opened(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(root / "cloud.txt", b"stand-in")
    offline = 0x1000
    assert ctypes.windll.kernel32.SetFileAttributesW(str(path), offline)
    forbid_reading(monkeypatch)
    result = scan(root)
    assert result.entries == {}
    assert result.skipped == {"cloud.txt": scan_module.CLOUD_REASON}


def test_excluded_paths_and_size_limit(root: Path) -> None:
    write(root / "small.txt", b"1234")
    write(root / "big.txt", b"12345")
    write(root / "cache" / "x.txt", b"x")
    write(root / "sub" / "cache" / "y.txt", b"y")
    result = scan(root, excluded=["cache/"], max_file_bytes=4)
    assert set(result.entries) == {"small.txt", "sub/cache/y.txt"}
    assert set(result.skipped) == {"big.txt", "cache"}


def test_missing_root_is_an_error_not_an_empty_result(root: Path) -> None:
    with pytest.raises(FileNotFoundError):
        scan(root / "missing")


def test_change_during_reading_is_noticed(root: Path) -> None:
    path = write(root / "a.txt", b"first")
    with pytest.raises(FileChanged):
        read_once(long_path(path), lambda chunk: path.write_bytes(b"other"))
