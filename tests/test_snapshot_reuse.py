"""The `reuse_last` option of `Vault.snapshot`. Kept apart from test_vault.py so that the
addition is easy to review."""

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from conftest import icacls, keep_to_owner, write

from revocamen import vault as vault_module
from revocamen.vault import Vault


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "root"
    folder.mkdir()
    return folder


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    return Vault(tmp_path / "vault")


def test_unchanged_folder_gets_its_last_snapshot_again(
    vault: Vault, root: Path, tmp_path: Path
) -> None:
    write(root / "a.txt", b"one")
    write(root / "big.txt", b"too large")
    first = vault.snapshot(root, max_file_bytes=4, reuse_last=True)
    assert vault.snapshot(root, max_file_bytes=4, reuse_last=True) == first
    with closing(sqlite3.connect(tmp_path / "vault" / "vault.db")) as db:
        assert db.execute("SELECT count(*) FROM snapshots").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM files").fetchone()[0] == 1
    # Without the option, the behaviour is what it was.
    assert vault.snapshot(root, max_file_bytes=4) != first


def test_any_difference_makes_a_new_snapshot(vault: Vault, root: Path) -> None:
    path = write(root / "a.txt", b"one")
    write(root / "big.txt", b"large")
    ids = [vault.snapshot(root, reuse_last=True)]
    path.write_bytes(b"two")
    ids.append(vault.snapshot(root, reuse_last=True))
    os.utime(path, ns=(1, 1_000_000_000))  # only its date
    ids.append(vault.snapshot(root, reuse_last=True))
    ids.append(vault.snapshot(root, max_file_bytes=4, reuse_last=True))  # only what is left out
    path.unlink()
    ids.append(vault.snapshot(root, max_file_bytes=4, reuse_last=True))
    assert len(set(ids)) == len(ids)


def test_replaced_file_with_the_same_content_and_date_makes_a_new_snapshot(
    vault: Vault, root: Path
) -> None:
    path = write(root / "a.txt", b"one")
    date = path.stat().st_mtime_ns
    first = vault.snapshot(root, reuse_last=True)
    write(root / "b.txt", b"one")
    os.utime(root / "b.txt", ns=(date, date))
    os.replace(root / "b.txt", path)
    second = vault.snapshot(root, reuse_last=True)
    assert second != first
    assert vault.snapshot(root, reuse_last=True) == second


def test_files_that_were_new_at_the_first_snapshot_are_not_read_forever(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / "a.txt").write_bytes(b"made just now")
    first = vault.snapshot(root, reuse_last=True)
    real_time = time.time_ns
    monkeypatch.setattr(vault_module.time, "time_ns", lambda: real_time() + 10_000_000_000)
    assert vault.snapshot(root, reuse_last=True) == first

    def fail(self: Vault, path: str) -> None:
        raise AssertionError("a file was copied")

    monkeypatch.setattr(Vault, "_store", fail)
    assert vault.snapshot(root, reuse_last=True) == first


def test_missing_copy_is_saved_again_although_the_snapshot_is_reused(
    vault: Vault, root: Path
) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root, reuse_last=True)
    sha256 = vault.entries(first)["a.txt"].sha256
    assert sha256 is not None
    os.unlink(vault._content_path(sha256))
    assert vault.snapshot(root, reuse_last=True) == first
    assert vault.read(sha256) == b"one"


@pytest.mark.skipif(os.name != "nt", reason="Windows access rules")
def test_new_access_rules_make_a_new_snapshot(vault: Vault, root: Path) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root, reuse_last=True)
    keep_to_owner(root / "a.txt")
    second = vault.snapshot(root, reuse_last=True)
    assert second != first
    assert vault.snapshot(root, reuse_last=True) == second


@pytest.mark.skipif(os.name != "nt", reason="Windows access rules")
def test_new_access_rules_of_a_folder_make_a_new_snapshot(vault: Vault, root: Path) -> None:
    write(root / "private" / "a.txt", b"one")
    first = vault.snapshot(root, reuse_last=True)
    keep_to_owner(root / "private" / "a.txt")
    second = vault.snapshot(root, reuse_last=True)
    icacls(str(root / "private"), "/grant", "*S-1-5-32-545:R")
    assert len({first, second, vault.snapshot(root, reuse_last=True)}) == 3
