import hashlib
import itertools
import os
import sqlite3
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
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

from revocamen import scan as scan_module
from revocamen import vault as vault_module
from revocamen.scan import Entry, long_path, real_path
from revocamen.vault import Vault, VaultError


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "root"
    folder.mkdir()
    return folder


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    return Vault(tmp_path / "vault")


def contents(vault: Vault, snapshot_id: int) -> dict[str, bytes]:
    return {p: vault.read(e.sha256) for p, e in vault.entries(snapshot_id).items()}


def leftovers(tmp_path: Path) -> list[str]:
    return os.listdir(tmp_path / "vault" / "incoming")


def damage(vault: Vault, sha256: str) -> None:
    """Change one byte of a stored content, keeping its size."""
    with open(vault._content_path(sha256), "r+b") as file:
        first = file.read(1)
        file.seek(0)
        file.write(bytes([first[0] ^ 1]))


def test_every_kind_of_file_reads_back_exactly(
    vault: Vault, root: Path, tmp_path: Path
) -> None:
    files = {
        "plain.txt": b"hello",
        "empty": b"",
        "same as plain.txt": b"hello",
        "blåbær ÆØÅ/🎉.txt": "æøå 🎉".encode(),
        "/".join(["folder-" + "x" * 43] * 6) + "/deep.txt": b"deep",
        "large.bin": os.urandom(3 * 1024 * 1024 + 7),
    }
    for path, data in files.items():
        write(root / path, data)
    snapshot_id = vault.snapshot(root, "first")
    assert vault.skipped(snapshot_id) == {}
    assert contents(vault, snapshot_id) == files
    for path, entry in vault.entries(snapshot_id).items():
        assert entry.size == len(files[path])
        assert entry.mtime_ns == os.stat(long_path(root / path)).st_mtime_ns
    assert leftovers(tmp_path) == []


@windows
def test_name_that_is_not_valid_text(vault: Vault, root: Path) -> None:
    write(root / "odd\ud800.txt", b"odd")
    assert contents(vault, vault.snapshot(root)) == {"odd\ud800.txt": b"odd"}


def test_unchanged_files_are_not_copied_again(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)

    def fail(self: Vault, path: str) -> None:
        raise AssertionError("a file was copied")

    monkeypatch.setattr(Vault, "_store", fail)
    second = vault.snapshot(root)
    assert second != first
    assert vault.entries(second) == vault.entries(first)


def test_file_dated_close_to_the_snapshot_is_checked_again(
    vault: Vault, root: Path
) -> None:
    path = root / "a.txt"
    path.write_bytes(b"one")
    date = path.stat().st_mtime_ns
    vault.snapshot(root)
    path.write_bytes(b"two")
    os.utime(path, ns=(date, date))  # as if both edits fell in one clock tick
    assert contents(vault, vault.snapshot(root)) == {"a.txt": b"two"}


def test_edit_in_place_does_not_change_the_saved_copy(vault: Vault, root: Path) -> None:
    path = write(root / "a.txt", b"before")
    first = vault.snapshot(root)
    with open(path, "r+b") as file:
        file.write(b"after!")
    second = vault.snapshot(root)
    assert contents(vault, first) == {"a.txt": b"before"}
    assert contents(vault, second) == {"a.txt": b"after!"}


def test_read_only_file(vault: Vault, root: Path) -> None:
    path = write(root / "fixed.txt", b"keep")
    path.chmod(0o444)
    try:
        assert contents(vault, vault.snapshot(root)) == {"fixed.txt": b"keep"}
        assert not path.stat().st_mode & stat.S_IWUSR  # os.access says yes to root
    finally:
        path.chmod(0o644)


@windows
def test_locked_file_is_skipped_then_saved_once_free(vault: Vault, root: Path) -> None:
    write(root / "busy.txt", b"busy")
    write(root / "free.txt", b"free")
    with locked(root / "busy.txt"):
        first = vault.snapshot(root)
    assert contents(vault, first) == {"free.txt": b"free"}
    assert "locked" in vault.skipped(first)["busy.txt"]
    second = vault.snapshot(root)
    assert contents(vault, second) == {"busy.txt": b"busy", "free.txt": b"free"}


@windows
def test_junction_is_listed_as_skipped(
    vault: Vault, root: Path, tmp_path: Path, junction
) -> None:
    write(tmp_path / "outside" / "private.txt", b"not yours")
    junction(root / "link", tmp_path / "outside")
    snapshot_id = vault.snapshot(root)
    assert vault.entries(snapshot_id) == {}
    assert vault.skipped(snapshot_id) == {"link": scan_module.LINK_REASON}
    assert (tmp_path / "outside" / "private.txt").read_bytes() == b"not yours"


def edit_while_copying(monkeypatch: pytest.MonkeyPatch, versions) -> None:
    """Overwrite each file with the next version right after a chunk is copied."""
    original = vault_module.read_once

    def read_and_edit(path, write_chunk=lambda chunk: None):
        def write_then_edit(chunk: bytes) -> None:
            write_chunk(chunk)
            version = next(versions, None)
            if version is not None:
                Path(path).write_bytes(version)

        return original(path, write_then_edit)

    monkeypatch.setattr(vault_module, "read_once", read_and_edit)


def test_file_that_changes_once_while_copied_is_retried(
    vault: Vault, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"first")
    edit_while_copying(monkeypatch, iter([b"second version"]))
    snapshot_id = vault.snapshot(root)
    assert contents(vault, snapshot_id) == {"a.txt": b"second version"}
    assert leftovers(tmp_path) == []


def test_file_that_keeps_changing_is_skipped(
    vault: Vault, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"first")
    edit_while_copying(monkeypatch, (b"x" * n for n in itertools.count(10)))
    snapshot_id = vault.snapshot(root)
    assert vault.entries(snapshot_id) == {}
    assert vault.skipped(snapshot_id) == {"a.txt": scan_module.CHANGING_REASON}
    assert leftovers(tmp_path) == []


def test_failed_write_to_the_vault_stops_the_snapshot(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"one")

    def disk_full(file) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(vault_module, "_flush_to_disk", disk_full)
    with pytest.raises(OSError):
        vault.snapshot(root)
    with pytest.raises(VaultError):
        vault.entries(1)


CRASH = """
import os, sqlite3, sys
from pathlib import Path
from revocamen import vault
from revocamen.vault import Vault

step, folder, root = sys.argv[1:]
if step == "copying":
    def half(path, write):
        write(b"half")
        os._exit(9)
    vault.read_once = half
elif step == "published":
    publish = Vault._publish
    def publish_and_die(self, temp, sha256):
        publish(self, temp, sha256)
        os._exit(9)
    Vault._publish = publish_and_die
elif step == "saving the list":
    class Dying(sqlite3.Connection):
        def executemany(self, sql, rows):
            super().executemany(sql, rows)
            os._exit(9)
    Vault._connect = lambda self: sqlite3.connect(self._db, factory=Dying)
elif step == "half the list on disk":
    # With almost no memory to work in, SQLite writes to vault.db before the save is
    # complete. The next one to open it has to undo that from the journal.
    class Dying(sqlite3.Connection):
        def executemany(self, sql, rows):
            self.execute("PRAGMA cache_size = 1")
            self.execute("PRAGMA cache_spill = 1")
            super().executemany(sql, list(rows) + [
                (99, b"%d" % n * 50, 0, "0", "0", "0", "", "0") for n in range(2000)
            ])
            os._exit(9)
    Vault._connect = lambda self: sqlite3.connect(self._db, factory=Dying)
Vault(Path(folder)).snapshot(Path(root))
"""


@pytest.mark.parametrize(
    "step", ["copying", "published", "saving the list", "half the list on disk"]
)
def test_crash_leaves_no_partial_snapshot(
    vault: Vault, root: Path, tmp_path: Path, step: str
) -> None:
    write(root / "a.txt", b"one")
    first = vault.snapshot(root)
    size = os.path.getsize(tmp_path / "vault" / "vault.db")
    write(root / "b.txt", b"two")
    write(root / "c.txt", b"three")

    source = str(Path(vault_module.__file__).parents[1])
    crashed = subprocess.run(
        [sys.executable, "-c", CRASH, step, str(tmp_path / "vault"), str(root)],
        env={**os.environ, "PYTHONPATH": source},
    )
    assert crashed.returncode == 9
    if step == "half the list on disk":
        assert os.path.getsize(tmp_path / "vault" / "vault.db") > size
        assert os.path.getsize(tmp_path / "vault" / "vault.db-journal") > 0

    reopened = Vault(tmp_path / "vault")
    assert contents(reopened, first) == {"a.txt": b"one"}
    with pytest.raises(VaultError):
        reopened.entries(first + 1)
    second = reopened.snapshot(root)
    assert contents(reopened, second) == {
        "a.txt": b"one",
        "b.txt": b"two",
        "c.txt": b"three",
    }


def test_two_snapshots_at_once(vault: Vault, root: Path, tmp_path: Path) -> None:
    files = {f"{n}.txt": f"content {n % 20}".encode() for n in range(200)}
    for path, data in files.items():
        write(root / path, data)
    vaults = [vault, Vault(tmp_path / "vault")]
    with ThreadPoolExecutor(2) as pool:
        ids = list(pool.map(lambda v: v.snapshot(root), vaults))
    assert ids[0] != ids[1]
    for snapshot_id in ids:
        assert vault.skipped(snapshot_id) == {}
        assert contents(vault, snapshot_id) == files


def test_only_one_at_a_time_per_folder(vault: Vault, root: Path, tmp_path: Path) -> None:
    write(root / "a.txt", b"one")
    write(tmp_path / "beside" / "b.txt", b"two")
    other = Vault(tmp_path / "vault")
    with vault.hold(real_path(root)):
        with pytest.raises(VaultError, match="still running"):
            other.snapshot(root, wait=0)
        with ThreadPoolExecutor(1) as pool:  # another thread, though the same object
            with pytest.raises(VaultError, match="still running"):
                pool.submit(vault.snapshot, root, wait=0).result()
        other.snapshot(tmp_path / "beside", wait=0)
        vault.snapshot(root, wait=0)  # the holder itself may take snapshots
        with pytest.raises(VaultError, match="still running"):
            other.snapshot(root, wait=0)  # and still holds the folder afterwards
    other.snapshot(root, wait=0)


HOLDER = """
import sys
from pathlib import Path
from revocamen.scan import real_path
from revocamen.vault import Vault

with Vault(Path(sys.argv[1])).hold(real_path(sys.argv[2])):
    print("held", flush=True)
    sys.stdin.read()
"""


def test_other_process_is_waited_for_until_it_dies(
    vault: Vault, root: Path, tmp_path: Path
) -> None:
    write(root / "a.txt", b"one")
    source = str(Path(vault_module.__file__).parents[1])
    process = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(tmp_path / "vault"), str(root)],
        env={**os.environ, "PYTHONPATH": source},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "held"
        with pytest.raises(VaultError, match="still running"):
            vault.snapshot(root, wait=0.2)
    finally:
        process.kill()
        process.communicate()
    # The system releases the lock of a dead process, if not always at once.
    assert contents(vault, vault.snapshot(root, wait=10)) == {"a.txt": b"one"}


def test_damaged_content_is_refused(vault: Vault, root: Path, tmp_path: Path) -> None:
    write(root / "a.txt", b"saved")
    vault.snapshot(root)
    damage(vault, sha(b"saved"))
    target = write(tmp_path / "target" / "a.txt", b"current")
    with pytest.raises(VaultError, match="damaged"):
        vault.read(sha(b"saved"))
    with pytest.raises(VaultError, match="damaged"):
        vault.copy_to(sha(b"saved"), target)
    assert target.read_bytes() == b"current"
    assert os.listdir(target.parent) == ["a.txt"]


def test_missing_content_is_reported_then_saved_again(vault: Vault, root: Path) -> None:
    write(root / "a.txt", b"saved")
    vault.snapshot(root)
    os.unlink(vault._content_path(sha(b"saved")))
    with pytest.raises(VaultError, match="missing"):
        vault.read(sha(b"saved"))
    assert contents(vault, vault.snapshot(root)) == {"a.txt": b"saved"}


def test_copy_to_replaces_and_creates_files(
    vault: Vault, root: Path, tmp_path: Path
) -> None:
    write(root / "a.txt", b"saved")
    vault.snapshot(root)
    target = write(tmp_path / "target" / "a.txt", b"current, and longer")
    vault.copy_to(sha(b"saved"), target)
    assert target.read_bytes() == b"saved"
    assert os.listdir(target.parent) == ["a.txt"]

    deep = tmp_path / "/".join(["folder-" + "x" * 43] * 6)
    os.makedirs(long_path(deep))
    vault.copy_to(sha(b"saved"), deep / "new.txt")
    with open(long_path(deep / "new.txt"), "rb") as file:
        assert file.read() == b"saved"


@windows
def test_copy_to_keeps_access_rules_and_sets_them_before_any_content(
    vault: Vault, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"saved")
    vault.snapshot(root)
    folder = tmp_path / "target"
    target = write(folder / "a.txt", b"current")
    icacls(str(folder), "/grant", f"*{EVERY_USER}:(OI)(CI)R")
    keep_to_owner(target)
    rules = access_rules(target, tmp_path)
    keep_rules = vault_module.keep_rules
    sizes: list[int] = []

    def keep_and_look(source: str, new: str) -> None:
        keep_rules(source, new)
        sizes.append(os.path.getsize(new))

    monkeypatch.setattr(vault_module, "keep_rules", keep_and_look)
    vault.copy_to(sha(b"saved"), target)
    vault.copy_to(sha(b"saved"), folder / "named.txt", rules_from=target)
    vault.copy_to(sha(b"saved"), folder / "usual.txt")
    assert sizes == [0, 0, 0]
    assert access_rules(target, tmp_path) == rules
    assert access_rules(folder / "named.txt", tmp_path) == rules
    assert who_has_access(target, tmp_path) == [{user_name()}]
    assert "BU" in who_has_access(folder / "usual.txt", tmp_path)[0]


@windows
def test_saved_access_rules_are_set_before_any_content(
    vault: Vault, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keep_to_owner(write(root / "a.txt", b"saved"))
    entry = vault.entries(vault.snapshot(root))["a.txt"]
    set_rules = vault_module.set_rules
    sizes: list[int] = []

    def set_and_look(target: str, rules: str) -> None:
        set_rules(target, rules)
        sizes.append(os.path.getsize(target))

    monkeypatch.setattr(vault_module, "set_rules", set_and_look)
    vault.copy_to(entry.sha256, tmp_path / "copy.txt", rules=entry.rules)
    assert sizes == [0]
    assert access_rules(tmp_path / "copy.txt", tmp_path) == access_rules(
        root / "a.txt", tmp_path
    )


@windows
def test_copy_to_leaves_the_target_alone_if_its_access_rules_cannot_be_kept(
    vault: Vault, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"saved")
    vault.snapshot(root)
    target = write(tmp_path / "target" / "a.txt", b"current")
    keep_to_owner(target)
    access = vault_module._access_rules

    def not_for_new_files(path: str) -> str:
        return "" if path.endswith(".tmp") else access(path)

    monkeypatch.setattr(vault_module, "_access_rules", not_for_new_files)
    with pytest.raises(VaultError, match="access rules"):
        vault.copy_to(sha(b"saved"), target)
    assert target.read_bytes() == b"current"
    assert os.listdir(target.parent) == ["a.txt"]


@windows
def test_access_rules_are_saved_and_never_old_ones(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "usual.txt", b"one")
    keep_to_owner(write(root / "private.txt", b"two"))
    icacls(str(write(root / "shared.txt", b"three")), "/grant", f"*{EVERY_USER}:R")
    first = vault.entries(vault.snapshot(root))
    usual = first["usual.txt"].rules
    assert usual is not None and not vault_module.has_own_rules(usual)
    private = first["private.txt"].rules
    assert private is not None  # GitHub's machine adds rules for its own administrators
    assert private.startswith(f"D:P(A;;FA;;;{user_name()})") and "BU" not in private
    assert first["shared.txt"].rules and "(A;;FR;;;BU)" in first["shared.txt"].rules

    def fail(*_: object) -> None:
        raise AssertionError("a file was read again")

    # Changing the rules changes no date, so they are read even if the file isn't.
    keep_to_owner(root / "usual.txt")
    monkeypatch.setattr(vault_module, "read_once", fail)
    second = vault.entries(vault.snapshot(root))
    assert second["usual.txt"].rules == first["private.txt"].rules
    assert second["private.txt"].rules == first["private.txt"].rules
    assert second["shared.txt"].rules == first["shared.txt"].rules


def test_unchanged_files_in_folders_stay_in_the_list(vault: Vault, root: Path) -> None:
    write(root / "a" / "b" / "deep.txt", b"one")
    first, second = vault.snapshot(root), vault.snapshot(root)
    assert vault.skipped(second) == {}
    entry = vault.entries(second)["a/b/deep.txt"]
    assert entry == vault.entries(first)["a/b/deep.txt"]
    assert entry.rules is not None and entry.rules == vault.entries(first)["a/b/deep.txt"].rules
    assert None not in vault.folder_rules(second).values()


@windows
def test_rules_of_another_file_are_never_saved_with_a_private_one(
    vault: Vault, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keep_to_owner(write(root / "private.txt", b"a secret"))
    write(root / "shared.txt", b"for everyone")
    vault.snapshot(root)
    scan = vault_module.scan_with

    def scan_then_swap(*arguments, **options):
        found = scan(*arguments, **options)
        os.rename(root / "private.txt", root / "x")
        os.rename(root / "shared.txt", root / "private.txt")
        os.rename(root / "x", root / "shared.txt")
        return found

    monkeypatch.setattr(vault_module, "scan_with", scan_then_swap)
    snapshot = vault.snapshot(root)
    found = vault.entries(snapshot)
    assert contents(vault, snapshot)["shared.txt"] == b"a secret"
    assert found["shared.txt"].rules and "D:P" in found["shared.txt"].rules
    assert found["private.txt"].rules and "D:P" not in found["private.txt"].rules


def test_access_rules_do_not_count_when_entries_are_compared() -> None:
    one, other = Entry("a", 1, 0, "x", rules="D:P"), Entry("a", 1, 0, "x", rules="")
    assert one == other and hash(one) == hash(other)


def test_vault_and_protected_folder_must_be_separate(tmp_path: Path) -> None:
    folder = tmp_path / "folder"
    vault = Vault(folder / "vault")
    inner = folder / "vault" / "inner"
    inner.mkdir()
    for root in (folder, folder / "vault", inner):
        with pytest.raises(VaultError, match="separate"):
            vault.snapshot(root)
    beside = folder / "vault-2"  # shares the start of the name only
    beside.mkdir()
    vault.snapshot(beside)


@windows
def test_vault_reached_through_a_junction_is_refused(tmp_path: Path, junction) -> None:
    vault = Vault(tmp_path / "folder" / "vault")
    junction(tmp_path / "alias", tmp_path / "folder")
    with pytest.raises(VaultError, match="separate"):
        vault.snapshot(tmp_path / "alias")


def test_bad_hash_and_unknown_snapshot_are_refused(vault: Vault) -> None:
    with pytest.raises(VaultError):
        vault.read("../../vault.db")
    with pytest.raises(VaultError):
        vault.entries(99)
    with pytest.raises(VaultError):
        vault.skipped(99)


def test_files_left_out_of_a_snapshot_are_listed(vault: Vault, root: Path) -> None:
    write(root / "small.txt", b"1234")
    write(root / "big.txt", b"12345")
    write(root / "cache" / "x.txt", b"x")
    first = vault.snapshot(root, excluded=["cache"], max_file_bytes=4)
    assert contents(vault, first) == {"small.txt": b"1234"}
    assert set(vault.skipped(first)) == {"big.txt", "cache"}
    # The limits belong to one snapshot. The next one saves everything.
    second = vault.snapshot(root)
    assert set(vault.entries(second)) == {"small.txt", "big.txt", "cache/x.txt"}
    assert vault.skipped(second) == {}


@windows
def test_new_vault_is_private(vault: Vault, root: Path, tmp_path: Path) -> None:
    write(root / "a.txt", b"secret")
    vault.snapshot(root)
    access = who_has_access(tmp_path / "vault", tmp_path)
    # The vault, vault.db, objects, objects/ab, the stored file, incoming, locks,
    # the lock of this folder and the one for all.
    assert len(access) == 9
    assert all(accounts == {user_name(), "SY"} for accounts in access)


@windows
def test_open_vault_folder_is_made_private(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "a.txt", b"secret")
    folder = tmp_path / "vault"
    with monkeypatch.context() as patch:
        patch.setattr(vault_module, "_make_private", lambda folder: None)
        first = Vault(folder).snapshot(root)
    icacls(str(folder), "/grant", f"*{EVERY_USER}:(OI)(CI)R")
    assert all("BU" in accounts for accounts in who_has_access(folder, tmp_path))

    vault = Vault(folder)
    access = who_has_access(folder, tmp_path)
    assert len(access) == 9
    assert all(accounts == {user_name(), "SY"} for accounts in access)
    assert contents(vault, first) == {"a.txt": b"secret"}


@windows
@pytest.mark.parametrize(
    "part", ["objects", "incoming", "locks", "vault.db", "vault.db-journal", "tasks.db"]
)
def test_open_part_of_the_vault_is_made_private(
    vault: Vault, root: Path, tmp_path: Path, part: str
) -> None:
    folder = tmp_path / "vault"
    if part in ("vault.db-journal", "tasks.db"):
        (folder / part).write_bytes(b"")
    everything = "(OI)(CI)" if (folder / part).is_dir() else ""
    icacls(str(folder / part), "/grant", f"*{EVERY_USER}:{everything}R")
    # A file stored now takes the rules of `incoming` with it into `objects`.
    write(root / "a.txt", b"secret")
    first = vault.snapshot(root)
    if part != "vault.db-journal":  # SQLite removes that one when it saves
        assert any("BU" in accounts for accounts in who_has_access(folder, tmp_path))
    else:
        (folder / part).write_bytes(b"")
        icacls(str(folder / part), "/grant", f"*{EVERY_USER}:R")

    reopened = Vault(folder)
    assert all(
        accounts == {user_name(), "SY"} for accounts in who_has_access(folder, tmp_path)
    )
    assert contents(reopened, first) == {"a.txt": b"secret"}


@windows
def test_part_of_the_vault_that_stays_open_to_others_is_refused(
    vault: Vault, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    icacls(str(tmp_path / "vault" / "incoming"), "/grant", f"*{EVERY_USER}:R")
    monkeypatch.setattr(
        vault_module, "_run_system_tool", lambda *arguments, **options: b""
    )
    with pytest.raises(VaultError, match="private"):
        Vault(tmp_path / "vault")


@windows
def test_access_is_not_reset_through_a_junction_among_the_stored_files(
    vault: Vault, tmp_path: Path, junction
) -> None:
    outside = tmp_path / "outside"
    write(outside / "a.txt", b"not ours")
    icacls(str(outside / "a.txt"), "/grant", f"*{EVERY_USER}:R")
    rules = access_rules(outside, tmp_path)
    junction(tmp_path / "vault" / "objects" / "ab", outside)
    icacls(str(tmp_path / "vault" / "incoming"), "/grant", f"*{EVERY_USER}:R")
    with pytest.raises(VaultError, match="private"):
        Vault(tmp_path / "vault")
    assert access_rules(outside, tmp_path) == rules


@pytest.fixture
def no_access_change(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(folder: str) -> None:
        raise AssertionError("the access rules were touched")

    monkeypatch.setattr(vault_module, "_make_private", fail)


def files_in(folder: Path) -> dict[str, bytes | None]:
    """Everything in a folder: the content of each file, and None for each folder."""
    return {
        str(path.relative_to(folder)): path.read_bytes() if path.is_file() else None
        for path in folder.rglob("*")
    }


def test_folder_with_other_files_is_refused_and_left_alone(
    tmp_path: Path, no_access_change: None
) -> None:
    photo = write(tmp_path / "photos" / "2026" / "a.jpg", b"mine")
    with pytest.raises(VaultError, match="empty folder"):
        Vault(tmp_path / "photos")
    assert os.listdir(tmp_path / "photos") == ["2026"]
    assert photo.read_bytes() == b"mine"


def other_database(folder: Path) -> None:
    folder.mkdir()
    with closing(sqlite3.connect(folder / "vault.db")) as db, db:
        db.execute("CREATE TABLE passwords (name TEXT)")


def unmarked_database(folder: Path) -> None:
    """One with our table names, but without the mark."""
    folder.mkdir()
    with closing(sqlite3.connect(folder / "vault.db")) as db, db:
        for table in ("snapshots", "files", "skipped"):
            db.execute(f"CREATE TABLE {table} (id INTEGER, rules TEXT)")


def marked_database(folder: Path) -> None:
    """One with the mark, but without all of our tables."""
    folder.mkdir()
    with closing(sqlite3.connect(folder / "vault.db")) as db, db:
        db.execute(f"PRAGMA application_id = {vault_module.APPLICATION_ID}")
        db.execute("CREATE TABLE files (rules TEXT)")


def early_database(folder: Path) -> None:
    """One made before access rules were saved."""
    folder.mkdir()
    with closing(sqlite3.connect(folder / "vault.db")) as db, db:
        db.execute(f"PRAGMA application_id = {vault_module.APPLICATION_ID}")
        for table in ("snapshots", "files", "skipped"):
            db.execute(f"CREATE TABLE {table} (id INTEGER)")


def empty_database_among_files(folder: Path) -> None:
    write(folder / "vault.db", b"")
    write(folder / "letter.txt", b"mine")


@pytest.mark.parametrize(
    "prepare",
    [
        lambda folder: write(folder / "objects" / "chair.obj", b"mine"),
        lambda folder: write(folder / "incoming" / "letter.txt", b"mine"),
        lambda folder: write(folder / "locks" / "door.txt", b"mine"),
        lambda folder: write(folder / "objects", b"a file"),
        lambda folder: write(folder / "vault.db", b"some other program's own file"),
        lambda folder: write(folder / "vault.db" / "letter.txt", b"mine"),
        other_database,
        unmarked_database,
        marked_database,
        early_database,
        empty_database_among_files,
    ],
    ids=[
        "own objects folder",
        "own incoming folder",
        "own locks folder",
        "file named objects",
        "own vault.db",
        "folder named vault.db",
        "other database",
        "no mark",
        "no tables",
        "early version",
        "empty vault.db among files",
    ],
)
def test_folder_that_only_looks_like_a_vault_is_refused_and_left_alone(
    tmp_path: Path, no_access_change: None, prepare: Callable[[Path], object]
) -> None:
    prepare(tmp_path / "mine")
    before = files_in(tmp_path / "mine")
    with pytest.raises(VaultError, match="other files|not made by Revocamen"):
        Vault(tmp_path / "mine")
    assert files_in(tmp_path / "mine") == before


@pytest.mark.parametrize("list_file", ["missing", "empty"])
def test_stored_files_without_their_list_are_not_opened_as_a_new_vault(
    vault: Vault, root: Path, tmp_path: Path, list_file: str, no_access_change: None
) -> None:
    write(root / "a.txt", b"one")
    vault.snapshot(root)
    os.unlink(tmp_path / "vault" / "vault.db")
    if list_file == "empty":
        (tmp_path / "vault" / "vault.db").write_bytes(b"")
    before = files_in(tmp_path / "vault")
    with pytest.raises(VaultError, match="lost"):
        Vault(tmp_path / "vault")
    assert files_in(tmp_path / "vault") == before


@windows
@pytest.mark.parametrize("part", ["objects", "incoming", "locks"])
def test_vault_with_a_junction_for_a_part_is_refused(
    vault: Vault, tmp_path: Path, junction, part: str, no_access_change: None
) -> None:
    write(tmp_path / "outside" / "a.txt", b"not ours")
    os.rmdir(tmp_path / "vault" / part)
    junction(tmp_path / "vault" / part, tmp_path / "outside")
    with pytest.raises(VaultError, match="link"):
        Vault(tmp_path / "vault")
    assert os.listdir(tmp_path / "outside") == ["a.txt"]


def test_vault_with_a_link_for_its_list_is_refused(
    vault: Vault, tmp_path: Path, symlink, no_access_change: None
) -> None:
    os.rename(tmp_path / "vault" / "vault.db", tmp_path / "elsewhere.db")
    symlink(tmp_path / "vault" / "vault.db", tmp_path / "elsewhere.db")
    with pytest.raises(VaultError, match="link"):
        Vault(tmp_path / "vault")


@pytest.mark.parametrize(
    "left",
    [
        ["objects"],
        ["objects", "incoming"],
        ["objects", "incoming", "locks"],
        ["objects", "incoming", "locks", "vault.db"],
    ],
    ids=len,
)
def test_vault_opens_after_a_crash_while_it_was_created(
    root: Path, tmp_path: Path, left: list[str]
) -> None:
    for name in left:
        if name == "vault.db":
            (tmp_path / "vault" / name).write_bytes(b"")
            (tmp_path / "vault" / "vault.db-journal").write_bytes(b"")
        else:
            (tmp_path / "vault" / name).mkdir(parents=True)
    write(root / "a.txt", b"one")
    vault = Vault(tmp_path / "vault")
    assert contents(vault, vault.snapshot(root)) == {"a.txt": b"one"}


@windows
@pytest.mark.parametrize("name", ["v ", "v.", "v /inner", "v./inner"])
def test_vault_name_that_windows_would_shorten_is_refused(
    tmp_path: Path, no_access_change: None, name: str
) -> None:
    write(tmp_path / "v" / "letter.txt", b"mine")
    with pytest.raises(VaultError, match="space or dot"):
        Vault(tmp_path / name)
    assert files_in(tmp_path) == {"v": None, os.path.join("v", "letter.txt"): b"mine"}


@windows
def test_vault_that_leads_to_such_a_name_is_refused(
    tmp_path: Path, no_access_change: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Imitates a junction, because the usual tools can't make one to such a name.
    odd = long_path(tmp_path / "v ")
    monkeypatch.setattr(os.path, "realpath", lambda path, **options: odd)
    with pytest.raises(VaultError, match="space or dot"):
        Vault(tmp_path / "alias")
    assert os.listdir(tmp_path) == []


@windows
def test_vault_does_not_open_if_the_tools_are_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vault_module, "_system_folder", lambda: str(tmp_path))
    with pytest.raises(VaultError, match="private"):
        Vault(tmp_path / "vault")
    assert os.listdir(tmp_path / "vault") == []


@windows
def test_vault_does_not_open_if_the_folder_stays_open_to_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault_module._current_user_sid()  # remembered, so only icacls is replaced below
    monkeypatch.setattr(vault_module, "_run_system_tool", lambda *arguments: b"")
    with pytest.raises(VaultError, match="private"):
        Vault(tmp_path / "vault")
    assert os.listdir(tmp_path / "vault") == []


@windows
def test_private_vault_is_not_changed_again(
    vault: Vault, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*arguments: str, **options: int) -> bytes:
        raise AssertionError("a system tool was run")

    monkeypatch.setattr(vault_module, "_run_system_tool", fail)
    Vault(tmp_path / "vault")


USER = "S-1-5-21-1-2-3-1001"
OTHER = "S-1-5-21-1-2-3-1002"
PRIVATE = f"D:PAI(A;OICI;FA;;;{USER})(A;OICI;FA;;;SY)"


@pytest.mark.parametrize(
    ("rules", "private"),
    [
        (f"O:{USER}{PRIVATE}", True),
        (f"O:BA{PRIVATE}", True),
        (f"O:{OTHER}{PRIVATE}", False),
        (f"O:{USER}{PRIVATE}(A;OICI;FR;;;BU)", False),
        (f"O:{USER}{PRIVATE.replace('PAI', 'AI')}", False),
        (f"O:{USER}{PRIVATE.replace(USER, OTHER)}", False),
        (f"O:{USER}D:NO_ACCESS_CONTROL", False),
        ("", False),
    ],
)
def test_which_access_rules_count_as_private(
    monkeypatch: pytest.MonkeyPatch, rules: str, private: bool
) -> None:
    monkeypatch.setattr(vault_module, "_access_rules", lambda folder: rules)
    assert vault_module._is_private("anywhere", USER) is private


@pytest.mark.parametrize(
    ("rules", "own"),
    [
        (f"O:{USER}D:AI(A;ID;FA;;;{USER})(A;ID;FA;;;SY)", (False, [])),
        (f"O:BAD:PAI(A;;FA;;;{USER})", (True, [f"A;;FA;;;{USER}"])),
        (f"O:{USER}D:AI(A;;FR;;;BU)(A;ID;FA;;;SY)", (False, ["A;;FR;;;BU"])),
        (f"O:{USER}D:P", (True, [])),  # nobody has access
        (f"O:{USER}D:NO_ACCESS_CONTROL", (False, [])),
        ("D:P(nonsense)", (True, ["nonsense"])),
    ],
)
def test_which_access_rules_are_a_files_own(rules: str, own: tuple[bool, list[str]]) -> None:
    assert vault_module._own_rules(rules) == own


@pytest.mark.skipif(sys.platform == "win32", reason="Windows uses access rules instead")
def test_vault_folder_mode_on_other_systems(vault: Vault, tmp_path: Path) -> None:
    assert stat.S_IMODE(os.stat(tmp_path / "vault").st_mode) == 0o700


def test_ten_thousand_small_files(vault: Vault, root: Path) -> None:
    files = {f"{n % 100}/{n}.txt": f"file {n} ".encode() * 200 for n in range(10_000)}
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda item: write(root / item[0], item[1]), files.items()))

        first = vault.snapshot(root)
        entries = vault.entries(first)
        assert vault.skipped(first) == {}
        assert {p: e.sha256 for p, e in entries.items()} == {
            p: sha(data) for p, data in files.items()
        }
        # read() checks each hash and raises if the stored bytes don't match it.
        list(pool.map(lambda entry: vault.read(entry.sha256), entries.values()))

    second = vault.snapshot(root)
    assert vault.entries(second) == entries


@windows
def test_a_copy_that_is_locked_for_a_moment_is_still_read(vault: Vault, root: Path) -> None:
    write(root / "a.txt", b"one")
    entry = vault.entries(vault.snapshot(root))["a.txt"]
    with ThreadPoolExecutor(1) as other:
        with locked(Path(vault._content_path(entry.sha256))):
            reading = other.submit(vault.read, entry.sha256)
            time.sleep(0.2)
            assert not reading.done()
        assert reading.result(10) == b"one"
