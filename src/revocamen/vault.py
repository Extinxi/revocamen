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
import stat
import subprocess
import time
from collections.abc import Collection
from contextlib import closing, suppress
from functools import cache
from pathlib import Path
from typing import BinaryIO
from urllib.parse import quote
from uuid import uuid4

from revocamen.scan import (
    CHUNK,
    CannotRead,
    Entry,
    FileChanged,
    is_link,
    long_path,
    plain_path,
    read_once,
    real_path,
    scan_with,
)

# A file edited twice within one clock tick can keep its date. Dates this close to
# the start of a snapshot are not trusted by the next one.
CLOCK_MARGIN_NS = 2_000_000_000

SYSTEM_SID = "S-1-5-18"

FOLDERS = {"objects", "incoming"}
# SQLite makes the last three beside the list while it is in use.
DATABASE_FILES = {"vault.db", "vault.db-journal", "vault.db-wal", "vault.db-shm"}

# Marks a vault.db as ours. The bytes spell "Revo".
APPLICATION_ID = 0x5265766F
TABLES = {"snapshots", "files", "skipped"}

# Paths are stored as bytes because Windows allows names that aren't valid text.
# Dates and file IDs are stored as text because they can be too large for SQLite.
# `root` is for showing, `root_key` for finding the folder whatever its letter case.
# All in one transaction, so that a crash leaves either nothing or a whole list.
SCHEMA = f"""
BEGIN IMMEDIATE;
PRAGMA application_id = {APPLICATION_ID};
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    root BLOB NOT NULL,
    root_key BLOB NOT NULL,
    started_ns INTEGER NOT NULL,
    note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    snapshot_id INTEGER NOT NULL,
    path BLOB NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    file_id TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, path)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS skipped (
    snapshot_id INTEGER NOT NULL,
    path BLOB NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, path)
) WITHOUT ROWID;
COMMIT;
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

        Raises VaultError if a name in the path ends in a space or dot, if the folder
        holds anything other than a vault, if the vault's list of snapshots is lost, if
        part of the vault is a link, or if access can't be limited to this user and the
        system. Raises OSError if the folder can't be created. Nothing is stored in it
        in any of these cases, and only the last VaultError comes after a change to who
        can open it.
        """
        _refuse_unsafe_name(folder)
        os.makedirs(long_path(folder), exist_ok=True)
        self._folder = real_path(folder)
        self._objects = os.path.join(self._folder, "objects")
        self._incoming = os.path.join(self._folder, "incoming")
        # Plain form: SQLite's handling of the \\?\ prefix isn't tested here. It means
        # the same folder, because names that Windows would shorten were refused above.
        self._db = os.path.join(plain_path(self._folder), "vault.db")
        _refuse_other_files(self._folder, self._db)
        _make_private(self._folder)
        os.makedirs(self._objects, exist_ok=True)
        os.makedirs(self._incoming, exist_ok=True)
        with closing(self._connect()) as db:
            if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
                db.executescript(SCHEMA)

    def snapshot(
        self,
        root: Path,
        note: str = "",
        excluded: Collection[str] = (),
        max_file_bytes: int | None = None,
        reread: Collection[str] = (),
    ) -> int:
        """Copy what is new or changed under `root` and return the snapshot's id.

        `excluded` holds paths relative to `root`. Those, files over `max_file_bytes`
        and files that can't be read are listed by `skipped`. Files in `reread`, also
        relative to `root`, are read and copied even if their size and date are known.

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
        again = {os.path.normcase(path) for path in reread}
        trusted = {
            path: entry
            for path, entry in self._trusted(key).items()
            if os.path.normcase(path) not in again
        }
        result = scan_with(self._store, top, trusted, excluded, max_file_bytes)

        # Every content file is in place by now. This one transaction makes the
        # snapshot exist, so a crash before the commit leaves no trace of it.
        with closing(self._connect()) as db, db:
            snapshot_id = db.execute(
                "INSERT INTO snapshots (root, root_key, started_ns, note) VALUES (?, ?, ?, ?)",
                (os.fsencode(plain_path(top)), key, started_ns, note),
            ).lastrowid
            assert snapshot_id is not None
            db.executemany(
                "INSERT INTO files VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        snapshot_id,
                        os.fsencode(e.path),
                        e.size,
                        str(e.mtime_ns),
                        e.sha256,
                        str(e.file_id),
                    )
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

    def root(self, snapshot_id: int) -> Path:
        """Return the full path of the folder a snapshot is of, with links resolved.

        It has the spelling the folder had then, and is meant for showing. Pass it
        through `long_path` before opening anything. Raises VaultError if there is no
        such snapshot.
        """
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT root FROM snapshots WHERE id = ?", (snapshot_id,)
            ).fetchone()
        if row is None:
            raise _no_snapshot(snapshot_id)
        return Path(os.fsdecode(row[0]))

    def entries(self, snapshot_id: int) -> dict[str, Entry]:
        """Return the files saved in a snapshot, by path.

        Raises VaultError if there is no such snapshot, never an empty answer.
        """
        rows = self._rows(
            "SELECT path, size, mtime_ns, sha256, file_id FROM files", snapshot_id
        )
        found = (
            Entry(os.fsdecode(path), size, int(date), sha256, int(file_id))
            for path, size, date, sha256, file_id in rows
        )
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

    def check(self, sha256: str) -> None:
        """Read a stored content through and compare its hash, a piece at a time.

        Returns nothing if it is intact. Raises VaultError if it is missing or damaged,
        and OSError if the disk fails while reading.
        """
        digest = hashlib.sha256()
        with self._open(sha256) as source:
            while chunk := source.read(CHUNK):
                digest.update(chunk)
        if digest.hexdigest() != sha256:
            raise _damaged(sha256)

    def copy_to(self, sha256: str, target: Path, rules_from: Path | None = None) -> None:
        """Write a stored content to `target`, replacing the file if there is one.

        If the file `rules_from` has access rules of its own, the new file gets them
        before any content. The default is `target` itself. A caller that renames the
        new file over another one must name that one here. If there is no such file, the
        new one gets the rules of its folder.

        Returns nothing. Raises VaultError if the content is missing or damaged or the
        access rules can't be kept, and OSError if `target` can't be written: its folder
        is missing, or it is locked or read-only. On failure `target` is as it was. The
        caller must check that `target` is a place it may write to.
        """
        goal = long_path(target)
        example = goal if rules_from is None else long_path(rules_from)
        temp = os.path.join(os.path.dirname(goal), f".revocamen-{uuid4().hex}.tmp")
        digest = hashlib.sha256()
        try:
            with self._open(sha256) as source, open(temp, "xb") as out:
                _keep_rules(example, temp)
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
                raise _no_snapshot(snapshot_id)
            return db.execute(f"{select} WHERE snapshot_id = ?", (snapshot_id,)).fetchall()

    def _trusted(self, key: bytes) -> dict[str, Entry]:
        """Files from the last snapshot of this folder that needn't be read again
        if their size, date and file ID still match."""
        with closing(self._connect()) as db:
            last = db.execute(
                "SELECT id, started_ns FROM snapshots WHERE root_key = ? "
                "ORDER BY id DESC LIMIT 1",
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


def _refuse_unsafe_name(folder: Path) -> None:
    """Raise VaultError if Windows' own tools could take the path for another folder.

    They drop dots and spaces at the end of a name, so `icacls` would change the folder
    "v" when asked about "v ". The long form of a path keeps them.
    """
    if os.name != "nt":
        return
    full = long_path(folder)
    # Also where it leads: a junction can hide such a name.
    for path in (full, os.path.realpath(full)):
        plain = plain_path(path)
        shortened = any(part.endswith((" ", ".")) for part in plain.split("\\"))
        # abspath asks Windows, which also knows special names such as NUL.
        if shortened or os.path.abspath(plain) != plain:
            raise VaultError(
                "The vault can't be in a folder whose name ends in a space or dot, "
                "or is reserved by Windows."
            )


def _refuse_other_files(folder: str, database: str) -> None:
    """Raise VaultError unless `folder` is empty, a vault, or what a crash left while a
    vault was being created. Changes nothing.

    Opening it would otherwise take away other people's access to the user's own files.
    """
    names = {os.path.normcase(name) for name in os.listdir(folder)}
    other_files = VaultError(
        "The vault needs a new or empty folder. This one holds other files."
    )
    for name in names & (FOLDERS | DATABASE_FILES):
        try:
            info = os.lstat(os.path.join(folder, name))
        except FileNotFoundError:
            continue  # SQLite's side files come and go while another program saves
        if is_link(info):
            raise VaultError(
                "A part of the vault is a link to another place, so it was not opened."
            )
        if stat.S_ISDIR(info.st_mode) != (name in FOLDERS):
            raise other_files

    if "vault.db" in names and os.path.getsize(os.path.join(folder, "vault.db")) > 0:
        if not _is_our_list(database):
            raise VaultError(
                "The vault.db in this folder was not made by Revocamen, or is damaged. "
                "Nothing was changed."
            )
        return

    if "objects" in names and any(
        re.fullmatch(r"[0-9a-f]{2}", name)
        for name in os.listdir(os.path.join(folder, "objects"))
    ):
        # Opened as new, it would look empty although the saved files are still here.
        raise VaultError(
            "This vault still has saved files, but its list of snapshots (vault.db) is "
            "lost. Nothing was changed. If you have a copy of vault.db, put it back."
        )
    in_use = any(os.listdir(os.path.join(folder, name)) for name in names & FOLDERS)
    if in_use or names - FOLDERS - {"vault.db", "vault.db-journal"}:
        raise other_files


def _is_our_list(database: str) -> bool:
    # "immutable" reads the file as it is and makes no other file. Plain read-only mode
    # fails after a crash in the middle of a save, until SQLite may write and undo it.
    # The mark and the tables never change after creation, so what it sees is right.
    address = f"file:{quote(database)}?mode=ro&immutable=1"
    try:
        with closing(sqlite3.connect(address, uri=True)) as db:
            mark = db.execute("PRAGMA application_id").fetchone()[0]
            rows = db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            tables = {name for (name,) in rows}
    except sqlite3.Error:
        return False
    return mark == APPLICATION_ID and tables >= TABLES


def _make_private(folder: str) -> None:
    """Limit `folder` and everything in it to this user and the system, or raise
    VaultError."""
    if os.name != "nt":
        try:
            os.chmod(folder, 0o700)
        except OSError as error:
            raise _not_private() from error
        return

    folder = plain_path(folder)  # icacls may not accept the \\?\ prefix
    user = _current_user_sid()
    if not _is_private(folder, user):
        limit = ["/inheritance:r"]
        for sid in (user, SYSTEM_SID):
            limit += ["/grant:r", f"*{sid}:(OI)(CI)F"]
        _run_system_tool("icacls.exe", folder, *limit)
        if not _is_private(folder, user):
            # Access given to others on the folder itself survives that. Clear it first.
            _run_system_tool("icacls.exe", folder, "/reset")
            _run_system_tool("icacls.exe", folder, *limit)
            if not _is_private(folder, user):
                raise _not_private()
    _make_inside_private(folder, user)


def _make_inside_private(folder: str, user: str) -> None:
    """Make the main parts of the vault take their access from the vault folder alone,
    or raise VaultError. Single stored files are only put right if a part was wrong."""

    def wrong(name: str) -> bool:
        path = os.path.join(folder, name)
        flags = "OICIID" if name in FOLDERS else "ID"
        # The order matters: a side file that has just gone is not wrong.
        return not _is_private(path, user, flags) and os.path.lexists(path)

    parts = ["objects", *sorted(DATABASE_FILES), "incoming"]
    if not any(wrong(name) for name in parts):
        return
    for name in FOLDERS:
        _refuse_links_inside(os.path.join(folder, name))
    # A stored file keeps the rules it got in `incoming` when it is moved to `objects`,
    # so all of them are reset. `incoming` comes last: if this is stopped, it is still
    # wrong the next time, and everything is done again.
    for name in parts:
        path = os.path.join(folder, name)
        if not os.path.lexists(path):
            continue
        everything = ["/T"] if name in FOLDERS else []
        try:
            _run_system_tool("icacls.exe", path, "/reset", *everything, timeout=3600)
        except VaultError:
            if os.path.lexists(path):
                raise
    if any(wrong(name) for name in parts):
        raise _not_private()


def _refuse_links_inside(folder: str) -> None:
    """Raise VaultError if there is a link in `folder`. `icacls /T` could follow it and
    change files outside the vault."""
    waiting = [folder] if os.path.lexists(folder) else []
    while waiting:
        with os.scandir(long_path(waiting.pop())) as listing:
            for item in listing:
                info = item.stat(follow_symlinks=False)
                if is_link(info):
                    raise _not_private()
                if stat.S_ISDIR(info.st_mode):
                    waiting.append(item.path)


def _keep_rules(source: str, target: str) -> None:
    """Give the file `target` the access rules of the file `source`, if there is one
    and it has any of its own. Raises VaultError if that fails."""
    try:
        info = os.lstat(source)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode):
        return
    failed = VaultError("Its access rules could not be kept, so it was not replaced.")
    if os.name != "nt":
        try:
            os.chmod(target, stat.S_IMODE(info.st_mode))
        except OSError as error:
            raise failed from error
        return

    rules = _access_rules(source)
    if not rules:
        raise failed
    own = _own_rules(rules)
    protected, granted = own
    if not protected and not granted:
        return  # everything is inherited, and the new file inherits the same

    advapi32 = ctypes.WinDLL("advapi32")
    kernel32 = ctypes.WinDLL("kernel32")
    file_object, access = 1, 4
    # Whether to shut out the folder's rules, or to add them as Windows normally does.
    inheritance = 0x80000000 if protected else 0x20000000
    descriptor = ctypes.c_void_p()
    listed = ctypes.c_void_p()
    try:
        error = advapi32.GetNamedSecurityInfoW(
            ctypes.c_wchar_p(source), file_object, access,
            None, None, ctypes.byref(listed), None, ctypes.byref(descriptor),
        ) or advapi32.SetNamedSecurityInfoW(
            ctypes.c_wchar_p(target), file_object, ctypes.c_uint32(access | inheritance),
            None, None, listed, None,
        )  # fmt: skip
    finally:
        kernel32.LocalFree(descriptor)
    if error or _own_rules(_access_rules(target)) != own:
        raise failed


def _own_rules(rules: str) -> tuple[bool, list[str]]:
    """Whether the folder's rules are shut out, and the rules that aren't inherited."""
    flags, _, granted = rules.partition("D:")[2].partition("(")
    each = granted.removesuffix(")").split(")(") if granted else []
    return "P" in flags, [rule for rule in each if "ID" not in rule.split(";")[1]]


def _is_private(folder: str, user: str, inherited_as: str = "OICI") -> bool:
    """Whether only `user` and the system have access.

    By default it must be passed on to everything inside, with nothing inherited from
    the parent folder. For something inside the vault, `inherited_as` holds the flags
    that access inherited from the vault folder has.
    """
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
        and ("P" in flags or "ID" in inherited_as)
        and set(re.findall(r"\(([^)]*)\)", granted))
        == {f"A;{inherited_as};FA;;;{name}", f"A;{inherited_as};FA;;;SY"}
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


def _run_system_tool(name: str, *arguments: str, timeout: int = 60) -> bytes:
    try:
        return subprocess.run(
            [os.path.join(_system_folder(), name), *arguments],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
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


def _no_snapshot(snapshot_id: int) -> VaultError:
    return VaultError(f"There is no snapshot {snapshot_id}.")
