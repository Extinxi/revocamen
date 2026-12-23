"""Keeps safe copies of protected folders: file contents by SHA-256, and a list of
files per snapshot in SQLite.

It must never change a protected file, hand out content that doesn't match its hash,
show an unfinished snapshot, or store anything in a folder other users can open.

Layout of the vault folder:
    vault.db            snapshots, their files and what was skipped
    objects/ab/abcd...  one file per content, named by its hash
    incoming/           copies in progress; nothing here is ever read
"""

import ctypes
import hashlib
import os
import re
import sqlite3
import subprocess
import time
from collections.abc import Collection
from contextlib import closing, suppress
from functools import cache
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from revocamen.scan import (
    CHUNK,
    CannotRead,
    Entry,
    FileChanged,
    long_path,
    read_once,
    real_path,
    scan_with,
)

# A file edited twice within one clock tick can keep its date. Dates this close to
# the start of a snapshot are not trusted by the next one.
CLOCK_MARGIN_NS = 2_000_000_000

SYSTEM_SID = "S-1-5-18"

# Paths are stored as bytes because Windows allows names that aren't valid text.
# Dates are stored as text because an odd one can be too large for SQLite.
SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    root BLOB NOT NULL,
    started_ns INTEGER NOT NULL,
    note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    snapshot_id INTEGER NOT NULL,
    path BLOB NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, path)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS skipped (
    snapshot_id INTEGER NOT NULL,
    path BLOB NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, path)
) WITHOUT ROWID;
"""


class VaultError(Exception):
    """The vault can't do what was asked. The message is safe to show."""


class Vault:
    """One vault folder. Several may be open on the same folder at once.

    Besides the errors listed below, any method that uses the snapshot list raises
    sqlite3.Error if `vault.db` is damaged or stays busy for a minute.
    """

    def __init__(self, folder: Path) -> None:
        """Open the vault in `folder`, creating it if needed, and make it private.

        Raises VaultError if the folder holds anything other than a vault, or if access
        can't be limited to this user and the system. Raises OSError if the folder can't
        be created. Nothing is stored or changed in it in any of these cases.
        """
        os.makedirs(long_path(folder), exist_ok=True)
        self._folder = real_path(folder)
        _refuse_other_files(self._folder)
        _make_private(self._folder)
        self._objects = os.path.join(self._folder, "objects")
        self._incoming = os.path.join(self._folder, "incoming")
        os.makedirs(self._objects, exist_ok=True)
        os.makedirs(self._incoming, exist_ok=True)
        # Plain form: SQLite's handling of the \\?\ prefix isn't tested here.
        self._db = os.path.join(os.path.abspath(folder), "vault.db")
        with closing(self._connect()) as db:
            db.executescript(SCHEMA)

    def snapshot(
        self,
        root: Path,
        note: str = "",
        excluded: Collection[str] = (),
        max_file_bytes: int | None = None,
    ) -> int:
        """Copy what is new or changed under `root` and return the snapshot's id.

        `excluded` holds paths relative to `root`. Those, files over `max_file_bytes`
        and files that can't be read are listed by `skipped`.

        Raises VaultError if the vault and `root` overlap or a copy can't be put in
        place, and OSError if `root` can't be listed or the vault can't be written to.
        A failure leaves no snapshot, and earlier ones stay as they were.
        """
        started_ns = time.time_ns()
        top = real_path(root)
        if _inside(self._folder, top) or _inside(top, self._folder):
            raise VaultError(
                "The vault and the protected folder must be separate, "
                "with neither inside the other."
            )
        key = os.fsencode(os.path.normcase(top))
        result = scan_with(self._store, top, self._trusted(key), excluded, max_file_bytes)

        # Every content file is in place by now. This one transaction makes the
        # snapshot exist, so a crash before the commit leaves no trace of it.
        with closing(self._connect()) as db, db:
            snapshot_id = db.execute(
                "INSERT INTO snapshots (root, started_ns, note) VALUES (?, ?, ?)",
                (key, started_ns, note),
            ).lastrowid
            assert snapshot_id is not None
            db.executemany(
                "INSERT INTO files VALUES (?, ?, ?, ?, ?)",
                [
                    (snapshot_id, os.fsencode(e.path), e.size, str(e.mtime_ns), e.sha256)
                    for e in result.entries.values()
                ],
            )
            db.executemany(
                "INSERT INTO skipped VALUES (?, ?, ?)",
                [
                    (snapshot_id, os.fsencode(path), reason)
                    for path, reason in result.skipped.items()
                ],
            )
        return snapshot_id

    def entries(self, snapshot_id: int) -> dict[str, Entry]:
        """Return the files saved in a snapshot, by path.

        Raises VaultError if there is no such snapshot, never an empty answer.
        """
        rows = self._rows("SELECT path, size, mtime_ns, sha256 FROM files", snapshot_id)
        found = (Entry(os.fsdecode(p), size, int(date), sha) for p, size, date, sha in rows)
        return {entry.path: entry for entry in found}

    def skipped(self, snapshot_id: int) -> dict[str, str]:
        """Return what a snapshot left out, by path, each with a plain reason.

        A skipped folder stands for everything in it. Its files are unknown, not
        deleted. Raises VaultError if there is no such snapshot.
        """
        rows = self._rows("SELECT path, reason FROM skipped", snapshot_id)
        return {os.fsdecode(path): reason for path, reason in rows}

    def read(self, sha256: str) -> bytes:
        """Return a stored content, all of it in memory, after checking its hash.

        Raises VaultError if it is missing or damaged, and OSError if the disk fails
        while reading. Damaged content is never returned.
        """
        with self._open(sha256) as source:
            data = source.read()
        if hashlib.sha256(data).hexdigest() != sha256:
            raise _damaged(sha256)
        return data

    def copy_to(self, sha256: str, target: Path) -> None:
        """Write a stored content to `target`, replacing the file if there is one.

        Returns nothing. Raises VaultError if the content is missing or damaged, and
        OSError if `target` can't be written: its folder is missing, or it is locked or
        read-only. On failure `target` is as it was. The caller must check that `target`
        is a place it may write to.
        """
        goal = long_path(target)
        temp = os.path.join(os.path.dirname(goal), f".revocamen-{uuid4().hex}.tmp")
        digest = hashlib.sha256()
        try:
            with self._open(sha256) as source, open(temp, "xb") as out:
                while chunk := source.read(CHUNK):
                    digest.update(chunk)
                    out.write(chunk)
                _flush_to_disk(out)
            if digest.hexdigest() != sha256:
                raise _damaged(sha256)
            os.replace(temp, goal)
        finally:
            _discard(temp)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db, timeout=60)

    def _rows(self, select: str, snapshot_id: int) -> list[tuple]:
        with closing(self._connect()) as db:
            known = db.execute("SELECT 1 FROM snapshots WHERE id = ?", (snapshot_id,))
            if known.fetchone() is None:
                # An empty answer would read as "every file was deleted".
                raise VaultError(f"There is no snapshot {snapshot_id}.")
            return db.execute(f"{select} WHERE snapshot_id = ?", (snapshot_id,)).fetchall()

    def _trusted(self, key: bytes) -> dict[str, Entry]:
        """Files from the last snapshot of this folder that needn't be read again
        if their size and date still match."""
        with closing(self._connect()) as db:
            last = db.execute(
                "SELECT id, started_ns FROM snapshots WHERE root = ? ORDER BY id DESC LIMIT 1",
                (key,),
            ).fetchone()
        if last is None:
            return {}
        snapshot_id, started_ns = last
        return {
            path: entry
            for path, entry in self.entries(snapshot_id).items()
            if entry.mtime_ns < started_ns - CLOCK_MARGIN_NS and self._has_content(entry)
        }

    def _has_content(self, entry: Entry) -> bool:
        assert entry.sha256 is not None
        try:
            return os.path.getsize(self._content_path(entry.sha256)) == entry.size
        except OSError:
            return False

    def _content_path(self, sha256: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise VaultError("That is not a valid content hash.")
        return os.path.join(self._objects, sha256[:2], sha256)

    def _open(self, sha256: str) -> BinaryIO:
        try:
            return open(self._content_path(sha256), "rb")
        except OSError as error:
            raise VaultError(
                f"The saved copy {sha256[:12]} is missing or can't be opened."
            ) from error

    def _store(self, path: str) -> tuple[str, os.stat_result]:
        """Copy one file into the vault. The hash is of the bytes that were written."""
        temp = os.path.join(self._incoming, uuid4().hex)
        try:
            with open(temp, "xb") as out:
                sha256, info = read_once(path, out.write)
                _flush_to_disk(out)
            self._publish(temp, sha256)
            return sha256, info
        finally:
            _discard(temp)

    def _publish(self, temp: str, sha256: str) -> None:
        """Move a finished copy to its place, replacing an older copy of the same
        content in case that one is damaged."""
        target = self._content_path(sha256)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        for attempt in range(10):
            try:
                os.replace(temp, target)
                return
            except PermissionError:
                # Windows refuses while either file is open, for example when another
                # snapshot is storing the same content or a virus scanner is reading.
                with suppress(CannotRead, FileChanged):
                    if read_once(target)[0] == sha256:
                        return
            time.sleep(0.05 * (attempt + 1))
        raise VaultError("A saved copy could not be put in place. Another program is using it.")


def _refuse_other_files(folder: str) -> None:
    """Raise VaultError unless `folder` is empty or already a vault. Making it private
    would otherwise take away other people's access to files that were there before."""
    names = set(os.listdir(folder))
    # A crash while a vault is being created can leave these two without a vault.db.
    if "vault.db" not in names and names - {"objects", "incoming"}:
        raise VaultError("The vault needs a new or empty folder. This one holds other files.")


def _make_private(folder: str) -> None:
    """Limit `folder` and everything in it to this user and the system, or raise
    VaultError."""
    if os.name != "nt":
        try:
            os.chmod(folder, 0o700)
        except OSError as error:
            raise _not_private() from error
        return

    # icacls may not accept the \\?\ prefix.
    if folder.startswith("\\\\?\\UNC\\"):
        folder = "\\\\" + folder[8:]
    folder = folder.removeprefix("\\\\?\\")
    user = _current_user_sid()
    if _is_private(folder, user):
        return
    limit = ["/inheritance:r"]
    for sid in (user, SYSTEM_SID):
        limit += ["/grant:r", f"*{sid}:(OI)(CI)F"]
    _run_system_tool("icacls.exe", folder, *limit)
    if not _is_private(folder, user):
        # Access given to others on the folder itself survives that. Clear it all first.
        _run_system_tool("icacls.exe", folder, "/reset")
        _run_system_tool("icacls.exe", folder, *limit)
        if not _is_private(folder, user):
            raise _not_private()


def _is_private(folder: str, user: str) -> bool:
    """Whether only `user` and the system have access, passed on to everything inside,
    with nothing inherited from the parent folder."""
    # Windows shortens some accounts: SY is the system, BA the administrators group and
    # LA the built-in administrator, whose SID ends in -500.
    names = {SYSTEM_SID: "SY"}
    name = "LA" if user.endswith("-500") else names.get(user, user)
    rules = re.fullmatch(r"O:(.+?)D:(\w*)((?:\([^)]*\))*)", _access_rules(folder))
    if rules is None:
        return False
    owner, flags, granted = rules.groups()
    # An owner can always change the access, so a folder that another user prepared is
    # not private. Files made by an elevated program can belong to the administrators.
    return (
        owner in {name, "SY", "BA"}
        and "P" in flags
        and set(re.findall(r"\(([^)]*)\)", granted))
        == {f"A;OICI;FA;;;{name}", "A;OICI;FA;;;SY"}
    )


def _access_rules(folder: str) -> str:
    """The owner and access rules in Windows' text form (SDDL), or "" if they can't be
    read. Unlike the output of icacls, it isn't translated."""
    advapi32 = ctypes.WinDLL("advapi32")
    kernel32 = ctypes.WinDLL("kernel32")
    file_object, owner_and_access, revision = 1, 1 | 4, 1
    descriptor = ctypes.c_void_p()
    text = ctypes.c_wchar_p()
    try:
        if advapi32.GetNamedSecurityInfoW(
            ctypes.c_wchar_p(folder), file_object, owner_and_access,
            None, None, None, None, ctypes.byref(descriptor),
        ):  # fmt: skip
            return ""
        if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, revision, owner_and_access, ctypes.byref(text), None
        ):
            return ""
        return text.value or ""
    finally:
        kernel32.LocalFree(text)
        kernel32.LocalFree(descriptor)


@cache
def _current_user_sid() -> str:
    output = _run_system_tool("whoami.exe", "/user", "/fo", "csv", "/nh")
    # Matched as bytes: the account name before it can be in any encoding.
    found = re.search(rb'"(S-1-[0-9-]+)"\s*$', output)
    if found is None:
        raise _not_private()
    return found[1].decode("ascii")


def _run_system_tool(name: str, *arguments: str) -> bytes:
    try:
        return subprocess.run(
            [os.path.join(_system_folder(), name), *arguments],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=60,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise _not_private() from error


def _system_folder() -> str:
    # Asks Windows, because the SystemRoot variable can be changed by whoever starts us.
    buffer = ctypes.create_unicode_buffer(260)
    if not ctypes.WinDLL("kernel32").GetSystemDirectoryW(buffer, len(buffer)):
        raise _not_private()
    return buffer.value


def _not_private() -> VaultError:
    return VaultError("The vault folder could not be made private, so it was not opened.")


def _inside(path: str, folder: str) -> bool:
    """Whether `path` is `folder` or below it. Compares the folders themselves, so
    letter case and different names for the same place don't matter."""
    return any(os.path.samefile(p, folder) for p in (Path(path), *Path(path).parents))


def _flush_to_disk(file: BinaryIO) -> None:
    file.flush()
    os.fsync(file.fileno())


def _discard(temp: str) -> None:
    with suppress(OSError):
        os.unlink(temp)


def _damaged(sha256: str) -> VaultError:
    return VaultError(f"The saved copy {sha256[:12]} is damaged and was not used.")
