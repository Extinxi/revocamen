"""Keeps safe copies of protected folders: file contents by SHA-256, and a list of
files per snapshot in SQLite.

It must never change a protected file, hand out content that doesn't match its hash,
show an unfinished snapshot, or store anything in a folder other users can open.

Layout of the vault folder:
    vault.db            snapshots, their files and what was skipped
    tasks.db            requests and protected folders, see `revocamen.tasks`
    app.db              answers of the checker and restores, see `revocamen.memory`
    objects/ab/abcd...  one file per content, named by its hash
    incoming/           copies in progress; nothing here is ever read
    locks/              one empty file per protected folder, see `Vault.hold`, and one
                        named "all", see `Vault.hold_all`
"""

import ctypes
import hashlib
import os
import random
import re
import sqlite3
import stat
import subprocess
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext, suppress
from dataclasses import replace
from functools import cache, lru_cache
from itertools import chain
from pathlib import Path
from typing import Any, BinaryIO, Literal
from urllib.parse import quote
from uuid import uuid4

from revocamen.scan import (
    CHUNK,
    CannotRead,
    Entry,
    FileChanged,
    ScanResult,
    identity,
    is_link,
    long_path,
    make_entry,
    plain_path,
    read_once,
    read_with_retries,
    real_path,
    scan_with,
)

if os.name == "nt":
    import msvcrt
else:
    import fcntl

# A file edited twice within one clock tick can keep its date. Dates this close to
# the start of a snapshot are not trusted by the next one.
CLOCK_MARGIN_NS = 2_000_000_000

# How long to wait between two tries to get a lock, in seconds.
POLL = 0.05

# How often to try to open a saved copy that is locked, a twentieth of a second apart.
OPEN_ATTEMPTS = 20

# How long to wait for another restore or snapshot of the same folder, in seconds.
WAIT = 60.0

# How many restores and snapshots of different folders can run at once.
SLOTS = 64

SYSTEM_SID = "S-1-5-18"

RULE_THREADS = 4  # more didn't make reading access rules faster
MOST_RULES = 4096  # different access rules whose text is kept while the program runs

FOLDERS = {"objects", "incoming", "locks"}
# The lists of `vault`, `tasks` and `memory`. SQLite makes the other files beside them
# while they are in use.
DATABASE_FILES = {
    name + ending
    for name in ("vault.db", "tasks.db", "app.db")
    for ending in ("", "-journal", "-wal", "-shm")
}

# Marks a vault.db as ours. The bytes spell "Revo".
APPLICATION_ID = 0x5265766F
TABLES = {"snapshots", "files", "folders", "skipped"}

# Paths are stored as bytes because Windows allows names that aren't valid text.
# Dates and file IDs are stored as text because they can be too large for SQLite.
# `root` is for showing, `root_key` for finding the folder whatever its letter case.
# `rules` of a file holds inherited ones too. NULL means that they couldn't be read.
# `folders` holds every folder, also empty ones. Copies from before version 1.0 hold only
# those with rules of their own, or whose rules couldn't be read.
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
    rules TEXT,
    born_ns TEXT,
    PRIMARY KEY (snapshot_id, path)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS folders (
    snapshot_id INTEGER NOT NULL,
    path BLOB NOT NULL,
    rules TEXT,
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


FOLDER_BUSY = "Another restore or snapshot of this folder is still running."
VAULT_BUSY = "A restore or snapshot is still running. Try again when it is done."
CLEANING = "Old copies are being removed. Try again in a moment."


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
        self._locks = os.path.join(self._folder, "locks")
        self._all_lock = os.path.join(self._locks, "all")
        self._held = threading.local()
        # Plain form: SQLite's handling of the \\?\ prefix isn't tested here. It means
        # the same folder, because names that Windows would shorten were refused above.
        self._db = os.path.join(plain_path(self._folder), "vault.db")
        _refuse_other_files(self._folder, self._db)
        _make_private(self._folder)
        os.makedirs(self._objects, exist_ok=True)
        os.makedirs(self._incoming, exist_ok=True)
        os.makedirs(self._locks, exist_ok=True)
        with closing(self._connect()) as db:
            if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
                db.executescript(SCHEMA)

    @property
    def folder(self) -> Path:
        """The vault's own folder, with links resolved, in the form people know. A file
        made in it is as private as the vault. Never fails."""
        return Path(plain_path(self._folder))

    @contextmanager
    def hold(self, root: Path | str, wait: float = WAIT) -> Iterator[None]:
        """Keep other restores and snapshots of the protected folder `root` waiting.

        For use in a `with` statement. It counts for every program that uses this vault,
        and ends when the block does or the process dies. The same thread may hold a
        folder again through the same Vault object, so a restore can take snapshots.
        Other folders are not affected, not even one inside `root`. That is why `Tasks`
        never protects a folder inside another. `root` must have its links resolved, but the
        folder doesn't have to exist.

        Raises VaultError if another one is still running after `wait` seconds, and
        OSError if the vault can't be written to. The block is not run in these cases.
        """
        key = os.path.normcase(long_path(root))
        if not hasattr(self._held, "keys"):
            self._held.keys = set()
        keys: set[str] = self._held.keys
        if key in keys:
            yield
            return
        name = hashlib.sha256(os.fsencode(key)).hexdigest()[:32]
        deadline = time.monotonic() + wait
        # One slot per thread, so that a thread never waits for itself here.
        slot = nullcontext() if keys else _system_lock(self._all_lock, wait, "one", CLEANING)
        with slot:
            left = max(0.0, deadline - time.monotonic())
            with _system_lock(os.path.join(self._locks, name), left, "one", FOLDER_BUSY):
                keys.add(key)
                try:
                    yield
                finally:
                    keys.discard(key)

    @contextmanager
    def hold_all(self, wait: float = WAIT) -> Iterator[None]:
        """Keep every restore and snapshot in this vault waiting, for any folder and in any
        program. For clean-up only, and only for a moment: an AI tool may be waiting.

        Raises VaultError if one is still running after `wait` seconds, or if this thread
        holds a folder. Raises OSError if the vault can't be written to.
        """
        if getattr(self._held, "keys", None):
            raise VaultError("A restore or snapshot is running here.")
        with _system_lock(self._all_lock, wait, "all", VAULT_BUSY):
            yield

    def snapshot(
        self,
        root: Path,
        note: str = "",
        excluded: Collection[str] = (),
        max_file_bytes: int | None = None,
        reread: Collection[str] = (),
        wait: float = WAIT,
        reuse_last: bool = False,
    ) -> int:
        """Copy what is new or changed under `root` and return the snapshot's id.

        `excluded` holds paths relative to `root`. Those, files over `max_file_bytes`
        and files that can't be read are listed by `skipped`. Files in `reread`, also
        relative to `root`, are read and copied even if their size and date are known.
        The access rules that each file has now are saved too, also for a file that
        needn't be read.

        With `reuse_last`, the id of the last snapshot of this folder is returned if a
        new one would say exactly the same, note included.

        Raises VaultError if the vault and `root` overlap, a copy can't be put in place,
        or another restore or snapshot of `root` is still running after `wait` seconds.
        Raises OSError if `root` can't be listed or the vault can't be written to. A
        failure leaves no snapshot, and earlier ones stay as they were.
        """
        top = real_path(root)
        if _inside(self._folder, top) or _inside(top, self._folder):
            raise VaultError(
                "The vault and the protected folder must be separate, "
                "with neither inside the other."
            )
        with self.hold(top, wait):
            # It may have been swapped for a link during the wait.
            if os.path.normcase(real_path(top)) != os.path.normcase(top):
                raise VaultError("The protected folder is now a link to another place.")
            return self._snapshot(top, note, excluded, max_file_bytes, reread, reuse_last)

    def _snapshot(
        self,
        top: str,
        note: str,
        excluded: Collection[str],
        max_file_bytes: int | None,
        reread: Collection[str],
        reuse_last: bool,
    ) -> int:
        started_ns = time.time_ns()
        key = os.fsencode(os.path.normcase(top))
        again = {os.path.normcase(path) for path in reread}
        trusted = {
            path: entry
            for path, entry in self._trusted(key).items()
            if os.path.normcase(path) not in again
        }
        result = scan_with(self._store, top, trusted, excluded, max_file_bytes)
        entries, skipped = self._with_rules_of_today(top, result, trusted)
        read = _shared_reader()
        rules = _in_threads(
            lambda path: _saved_rules(_full_path(top, path), read), result.folders
        )
        folders = dict(zip(result.folders, rules))
        if reuse_last:
            last_id = self._same_as_last(key, note, entries, folders, skipped, started_ns)
            if last_id is not None:
                return last_id

        # Every content file is in place by now. This one transaction makes the
        # snapshot exist, so a crash before the commit leaves no trace of it.
        with closing(self._connect()) as db, db:
            snapshot_id = db.execute(
                "INSERT INTO snapshots (root, root_key, started_ns, note) VALUES (?, ?, ?, ?)",
                (os.fsencode(plain_path(top)), key, started_ns, note),
            ).lastrowid
            assert snapshot_id is not None
            db.executemany(
                "INSERT INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        snapshot_id,
                        os.fsencode(e.path),
                        e.size,
                        str(e.mtime_ns),
                        e.sha256,
                        str(e.file_id),
                        e.rules,
                        None if e.born_ns is None else str(e.born_ns),
                    )
                    for e in entries.values()
                ],
            )
            db.executemany(
                "INSERT INTO skipped VALUES (?, ?, ?)",
                [
                    (snapshot_id, os.fsencode(path), reason)
                    for path, reason in skipped.items()
                ],
            )
            db.executemany(
                "INSERT INTO folders VALUES (?, ?, ?)",
                [(snapshot_id, os.fsencode(path), now) for path, now in folders.items()],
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

    def about(self, snapshot_id: int) -> tuple[int, str]:
        """Return when a snapshot was started, in nanoseconds since 1970, and its note.

        Raises VaultError if there is no such snapshot.
        """
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT started_ns, note FROM snapshots WHERE id = ?", (snapshot_id,)
            ).fetchone()
        if row is None:
            raise _no_snapshot(snapshot_id)
        return row

    def folder_rules(self, snapshot_id: int) -> dict[str, str | None]:
        """Return the access rules of the folders by path, in the form of `Entry.rules`:
        "" for none of its own, and None if they couldn't be read. The path "" stands for
        the protected folder itself.

        In a copy from before version 1.0, folders without rules of their own are missing.

        Raises VaultError if there is no such snapshot.
        """
        rows = self._rows("SELECT path, rules FROM folders", snapshot_id)
        return {os.fsdecode(path): rules for path, rules in rows}

    def entries(self, snapshot_id: int) -> dict[str, Entry]:
        """Return the files saved in a snapshot, by path.

        Raises VaultError if there is no such snapshot, never an empty answer.
        """
        rows = self._rows(
            "SELECT path, size, mtime_ns, sha256, file_id, rules, born_ns FROM files",
            snapshot_id,
        )
        found = (
            Entry(
                os.fsdecode(path), size, int(date), sha256, int(file_id), rules,
                None if born is None else int(born),
            )
            for path, size, date, sha256, file_id, rules, born in rows
        )  # fmt: skip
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

    def copy_to(
        self,
        sha256: str,
        target: Path,
        rules_from: Path | None = None,
        rules: str | None = None,
    ) -> None:
        """Write a stored content to `target`, replacing the file if there is one.

        The new file gets its access rules before any content, from the first of these
        that exists: `rules`, as saved in an Entry; the file `rules_from`; the folder.
        The default for `rules_from` is `target` itself. A caller that renames the new
        file over another one must name that one here. If the folder would let in anybody
        that those rules don't, the file shuts them out.

        Returns nothing. Raises VaultError if the content is missing or damaged or the
        access rules can't be set, and OSError if `target` can't be written: its folder
        is missing, or it is locked or read-only. On failure `target` is as it was. The
        caller must check that `target` is a place it may write to.
        """
        goal = long_path(target)
        example = goal if rules_from is None else long_path(rules_from)
        temp = os.path.join(os.path.dirname(goal), f".revocamen-{uuid4().hex}.tmp")
        digest = hashlib.sha256()
        try:
            with self._open(sha256) as source, open(temp, "xb") as out:
                if rules is not None:
                    _give_rules(temp, rules)
                else:
                    keep_rules(example, temp)
                while chunk := source.read(CHUNK):
                    digest.update(chunk)
                    out.write(chunk)
                _flush_to_disk(out)
            if digest.hexdigest() != sha256:
                raise _damaged(sha256)
            os.replace(temp, goal)
        finally:
            _discard(temp)

    # --- For `storage` only, which decides what may go

    def snapshots(self) -> list[tuple[int, Path, int, str]]:
        """Return id, folder, start in nanoseconds since 1970 and note of every snapshot,
        oldest first."""
        with closing(self._connect()) as db:
            rows = db.execute("SELECT id, root, started_ns, note FROM snapshots ORDER BY id")
            return [(id_, Path(os.fsdecode(root)), ns, note) for id_, root, ns, note in rows]

    def only_used_by(self, snapshot_ids: Collection[int]) -> int:
        """Return the size in bytes of the contents that no other snapshot uses."""
        with closing(self._connect()) as db:
            db.execute("CREATE TEMP TABLE going (id INTEGER PRIMARY KEY)")
            db.executemany("INSERT INTO going VALUES (?)", [(n,) for n in set(snapshot_ids)])
            return db.execute(
                "SELECT COALESCE(SUM(size), 0) FROM (SELECT MAX(size) AS size FROM files "
                "GROUP BY sha256 HAVING MIN(snapshot_id IN (SELECT id FROM temp.going)) = 1)"
            ).fetchone()[0]

    def forget(self, snapshot_ids: Collection[int]) -> None:
        """Remove snapshots from the list, all or none. Their contents stay until `sweep`.

        The caller must hold everything with `hold_all`, and have chosen after that.
        """
        ids = [(snapshot_id,) for snapshot_id in set(snapshot_ids)]
        with closing(self._connect()) as db, db:
            # Contents are deleted after this, so it must be on the disk by then, even if
            # the power goes.
            db.execute("PRAGMA journal_mode = TRUNCATE")
            db.execute("PRAGMA synchronous = FULL")
            for table, column in (
                ("files", "snapshot_id"),
                ("folders", "snapshot_id"),
                ("skipped", "snapshot_id"),
                ("snapshots", "id"),
            ):
                db.executemany(f"DELETE FROM {table} WHERE {column} = ?", ids)

    def sweep(self, at_once: int = 1000, seconds: float = 1.0) -> Iterator[int]:
        """Remove the contents that no snapshot uses, and unfinished copies that a crash
        left. Gives the number of bytes that came free after each step, which ends after
        `at_once` files or about so many `seconds`, since an AI tool may be waiting.

        It lets waiting restores and snapshots run between two steps, and may be stopped
        there: the next sweep finds the rest. A content that is in use stays until then
        too. Raises VaultError if the vault is busy for a minute.
        """
        # Listed before `used` is read, so that a content stored later isn't on it.
        stored = list(self._stored())
        with closing(self._connect()) as db:
            # Read together, so that `last` is the newest snapshot that `used` knows.
            db.execute("BEGIN")
            last = _newest(db)
            used = {sha256 for (sha256,) in db.execute("SELECT DISTINCT sha256 FROM files")}
            db.rollback()
        unused = [name for name in stored if name not in used]

        with self.hold_all():  # nobody is storing anything now
            freed = sum(map(_remove, self._unfinished()))
        yield freed  # not while everybody waits
        while unused:
            with self.hold_all():
                until = time.monotonic() + seconds
                # A snapshot that finished since then may use an old content again, and
                # none is running now.
                with closing(self._connect()) as db:
                    again = db.execute("SELECT sha256 FROM files WHERE snapshot_id > ?", (last,))
                    used = {sha256 for (sha256,) in again}
                freed = 0
                for _ in range(min(at_once, len(unused))):
                    sha256 = unused.pop()
                    if sha256 not in used:
                        freed += _remove(self._content_path(sha256))
                    if time.monotonic() > until:
                        break
            yield freed
            # Who waits looks every POLL seconds, and must get a chance to go first.
            time.sleep(POLL * 3)

    def delete_all(self) -> None:
        """Delete all that the vault made in its folder. See `storage.remove_everything`.

        The list of snapshots goes last. Without it this can't be opened as a vault, so
        being stopped earlier would leave private copies that nobody can remove.
        """
        for path in [*map(self._content_path, self._stored()), *self._unfinished()]:
            _remove(path)
        if any(True for _ in self._stored()) or self._unfinished():
            raise VaultError("Some saved copies are in use by another program. Try again later.")
        for name in sorted(DATABASE_FILES, key=lambda name: name.startswith("vault.db")):
            with suppress(FileNotFoundError):
                os.unlink(os.path.join(self._folder, name))
        for name in os.listdir(self._locks):
            if re.fullmatch(r"[0-9a-f]{32}|app", name):  # "all" is held right now
                _remove(os.path.join(self._locks, name))
        for folder in self._content_folders():
            with suppress(OSError):  # it isn't empty
                os.rmdir(os.path.join(self._objects, folder))
        for path in (self._objects, self._incoming):
            with suppress(OSError):
                os.rmdir(path)

    def size(self) -> int:
        """Return how many bytes the saved contents and the list take."""
        total = 0
        for path in chain(map(self._content_path, self._stored()), self._unfinished(), [self._db]):
            with suppress(OSError):
                total += os.path.getsize(path)
        return total

    def _stored(self) -> Iterator[str]:
        for folder in self._content_folders():
            for name in os.listdir(os.path.join(self._objects, folder)):
                if re.fullmatch(r"[0-9a-f]{64}", name) and name.startswith(folder):
                    yield name

    def _content_folders(self) -> list[str]:
        """The folders that hold contents. A link leads to files that aren't ours."""
        with os.scandir(self._objects) as found:
            return [
                folder.name
                for folder in found
                if re.fullmatch(r"[0-9a-f]{2}", folder.name)
                and not is_link(folder.stat(follow_symlinks=False))
            ]

    def _unfinished(self) -> Iterable[str]:
        names = os.listdir(self._incoming)
        return [os.path.join(self._incoming, n) for n in names if re.fullmatch(r"[0-9a-f]{32}", n)]

    # --- Inner parts

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db, timeout=60)

    def _rows(self, select: str, snapshot_id: int) -> list[tuple]:
        with closing(self._connect()) as db:
            db.execute("BEGIN")  # one view of both, in case it is removed in between
            known = db.execute("SELECT 1 FROM snapshots WHERE id = ?", (snapshot_id,))
            if known.fetchone() is None:
                # An empty answer would read as "every file was deleted".
                raise _no_snapshot(snapshot_id)
            return db.execute(f"{select} WHERE snapshot_id = ?", (snapshot_id,)).fetchall()

    def _same_as_last(
        self,
        key: bytes,
        note: str,
        entries: dict[str, Entry],
        folders: dict[str, str | None],
        skipped: dict[str, str],
        started_ns: int,
    ) -> int | None:
        """The last snapshot of this folder if it says exactly the same."""
        with closing(self._connect()) as db:
            last = db.execute(
                "SELECT id, note FROM snapshots WHERE root_key = ? ORDER BY id DESC LIMIT 1",
                (key,),
            ).fetchone()
        if last is None or last[1] != note:
            return None
        snapshot_id = last[0]
        known = self.entries(snapshot_id)
        if known != entries or self.skipped(snapshot_id) != skipped:
            return None
        if self.folder_rules(snapshot_id) != folders:
            return None
        # "!=" doesn't look at these two. With an old file ID in the list, that file would
        # be read again every time. With old rules, a restore could open a private file.
        if any(
            (known[path].file_id, known[path].rules) != (entry.file_id, entry.rules)
            for path, entry in entries.items()
        ):
            return None
        # The files were just found to be the same, so their dates can be trusted as if
        # this were a new snapshot. Without this, files that were new when the snapshot
        # was made would be read and copied again every time.
        with closing(self._connect()) as db, db:
            db.execute(
                "UPDATE snapshots SET started_ns = MAX(started_ns, ?) WHERE id = ?",
                (started_ns, snapshot_id),
            )
        return snapshot_id

    def _with_rules_of_today(
        self, top: str, result: ScanResult, trusted: dict[str, Entry]
    ) -> tuple[dict[str, Entry], dict[str, str]]:
        """The entries with the access rules that the files have now, and what was skipped.

        Changing the rules changes no date, so nothing else shows it. With old rules in
        the list, a restore could open a file that its owner has made private since.
        """
        entries, skipped = dict(result.entries), dict(result.skipped)
        read = _shared_reader()

        def rules_of_today(path: str) -> Entry | str:
            full = _full_path(top, path)
            rules = _file_rules(full, read)
            entry = entries[path]
            # The rules were read by name, so make sure it is still the same file.
            with suppress(OSError):
                if identity(os.lstat(full)) == (entry.file_id, entry.size, entry.mtime_ns):
                    return replace(entry, rules=rules)
            found = read_with_retries(self._store, full)
            return found if isinstance(found, str) else make_entry(path, *found)

        unread = [path for path, entry in entries.items() if trusted.get(path) is entry]
        for path, found in zip(unread, _in_threads(rules_of_today, unread), strict=True):
            if isinstance(found, str):
                del entries[path]
                skipped[path] = found
            else:
                entries[path] = found
        return entries, skipped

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
        path = self._content_path(sha256)
        for attempt in range(OPEN_ATTEMPTS):
            try:
                return open(path, "rb")
            except OSError as error:
                # Windows refuses for a moment while another snapshot puts the same
                # content in place.
                if isinstance(error, PermissionError) and attempt < OPEN_ATTEMPTS - 1:
                    time.sleep(0.05)
                    continue
                raise VaultError(
                    f"The saved copy {sha256[:12]} is missing or can't be opened."
                ) from error
        raise AssertionError("the last attempt returns or raises")

    def _store(self, path: str) -> tuple[str, os.stat_result, str | None]:
        """Copy one file into the vault. The hash is of the bytes that were written.
        Also returns the file's own access rules."""
        temp = os.path.join(self._incoming, uuid4().hex)
        try:
            with open(temp, "xb") as out:
                sha256, info = read_once(path, out.write)
                _flush_to_disk(out)
            rules = _file_rules(path)
            # The rules were read by name, so make sure it is still the same file.
            try:
                named = os.lstat(path)
            except OSError as error:
                raise FileChanged from error
            if identity(named) != identity(info):
                raise FileChanged
            self._publish(temp, sha256)
            return sha256, info, rules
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


@contextmanager
def hold_file(path: Path) -> Iterator[bool]:
    """Hold a lock on a file for as long as the block runs, and say whether it was free.
    The system releases it if the program dies."""
    lock = _system_lock(long_path(path), 0, "one", FOLDER_BUSY)
    try:
        lock.__enter__()
    except VaultError:
        yield False
        return
    try:
        yield True
    finally:
        lock.__exit__(None, None, None)


def _newest(db: sqlite3.Connection) -> int:
    return db.execute("SELECT COALESCE(MAX(id), 0) FROM snapshots").fetchone()[0]


def _remove(path: str) -> int:
    """Remove one file of the vault and return its size, or 0 if it stays."""
    try:
        size = os.lstat(path).st_size
        os.unlink(path)
    except OSError:
        return 0  # another program has it open, so it goes next time
    return size


@contextmanager
def _system_lock(
    path: str, wait: float, slots: Literal["one", "all"], busy: str
) -> Iterator[None]:
    """Hold a lock on the file `path`. The system releases it if the process dies, so
    the file itself can stay: only the lock counts.

    The file called "all" has many slots. Each user of the vault takes any one of them,
    and clean-up takes all. Raises VaultError with the text `busy` after `wait` seconds.
    """
    shared = os.path.basename(path) == "all"
    deadline = time.monotonic() + wait
    handle = os.open(path, os.O_RDWR | os.O_CREAT)
    try:
        while (taken := _try_lock(handle, shared, slots == "all")) is None:
            if time.monotonic() >= deadline:
                raise VaultError(busy)
            time.sleep(POLL)
        try:
            yield
        finally:
            _unlock(handle, *taken)
    finally:
        os.close(handle)


def _try_lock(handle: int, shared: bool, everything: bool) -> tuple[int, int] | None:
    """Which bytes were locked, as start and number, or None if they are taken."""
    if os.name != "nt":
        kind = fcntl.LOCK_SH if shared and not everything else fcntl.LOCK_EX
        try:
            fcntl.flock(handle, kind | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            return None
        return 0, 1
    if everything:
        choices = [(0, SLOTS)]
    elif shared:
        first = random.randrange(SLOTS)
        choices = [((first + step) % SLOTS, 1) for step in range(SLOTS)]
    else:
        choices = [(0, 1)]
    for start, number in choices:
        os.lseek(handle, start, os.SEEK_SET)
        with suppress(BlockingIOError, PermissionError):
            msvcrt.locking(handle, msvcrt.LK_NBLCK, number)
            return start, number
    return None


def _unlock(handle: int, start: int, number: int) -> None:
    # Closing the file is enough, but Windows may then take a moment to release it.
    with suppress(OSError):
        if os.name == "nt":
            os.lseek(handle, start, os.SEEK_SET)
            msvcrt.locking(handle, msvcrt.LK_UNLCK, number)
        else:
            fcntl.flock(handle, fcntl.LOCK_UN)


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
                "The vault.db in this folder was not made by Revocamen, is from an early "
                "test version, or is damaged. Nothing was changed."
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
            # Fails for a list made before these columns were added.
            db.execute("SELECT rules, born_ns FROM files LIMIT 0")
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

    parts = ["objects", "locks", *sorted(DATABASE_FILES), "incoming"]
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


def _full_path(top: str, path: str) -> str:
    # Windows takes a long_path literally, so "/" doesn't work in it.
    return os.path.join(top, *path.split("/")) if path else top


def _saved_rules(path: str, read: Callable[[str], str] | None = None) -> str | None:
    """A folder's own access rules as text for the vault: "" if it only has those of the
    folder above, or None if they can't be read. On other systems, the mode. `read` can be
    a `_shared_reader`."""
    if os.name != "nt":
        try:
            return f"{stat.S_IMODE(os.lstat(path).st_mode):o}"
        except OSError:
            return None
    rules = (read or _access_rules)(path)
    return _own_part(rules) if rules else None


@lru_cache(MOST_RULES)
def _own_part(rules: str) -> str:
    protected, granted = _own_rules(rules)
    if not protected and not granted:
        return ""
    return _rules_text(protected, granted)


def _file_rules(path: str, read: Callable[[str], str] | None = None) -> str | None:
    """All access rules of a file as text for the vault, or None if they can't be read.
    Those marked ID came from a folder, and not always the one it is in now: a moved file
    keeps them. On other systems, the file mode. `read` can be a `_shared_reader`."""
    if os.name != "nt":
        return _saved_rules(path)
    rules = (read or _access_rules)(path)
    return _every_part(rules) if rules else None


@lru_cache(MOST_RULES)
def _every_part(rules: str) -> str:
    protected, _ = _own_rules(rules)
    return _rules_text(protected, _each_rule(rules))


def _give_rules(target: str, rules: str) -> None:
    """Give a new, empty file the access rules from an Entry.

    The file also inherits from its folder, which may have changed since. If that would
    let in anybody the saved rules don't, the file stops inheriting and keeps only what
    both allow, besides what this user, the administrators and the system could do.
    Raises VaultError if that fails.
    """
    if os.name != "nt":
        set_rules(target, rules)
        return
    protected, own = _own_rules(rules)
    if protected or own:
        set_rules(target, _rules_text(protected, own))
    now_text = _access_rules(target)
    if not now_text:
        raise _rules_not_set()
    if not lets_in_more(now_text, rules):
        return
    # Windows goes through the rules in order and the first that fits decides, so the saved
    # order stays. New rules against somebody go before the first one that lets others in.
    saved, now = _rule_list(rules), _rule_list(now_text)
    kept = [r for r in dict.fromkeys(saved) if not _is_for_others(r) or r in now]
    first = next((n for n, rule in enumerate(kept) if _is_for_others(rule)), len(kept))
    kept[first:first] = [r for r in dict.fromkeys(now) if _denies(r) and r not in saved]
    user = _user_in_rules()
    if not any(rule.startswith("A;") and rule.split(";")[5] == user for rule in kept):
        kept.append(f"A;;FA;;;{user}")
    set_rules(target, _rules_text(True, kept))


def lets_in_more(rules: str, than: str) -> bool:
    """Whether a file with `rules` may be open to somebody that `than` shuts out. This
    user, the administrators and the system don't count. When in doubt, it says yes."""
    if os.name != "nt":
        try:
            return bool(int(rules, 8) & ~int(than, 8))
        except ValueError:  # damaged in the list, and one file must not stop a restore
            return True
    here, there = _rule_list(rules), _rule_list(than)
    if any(_is_for_others(rule) and rule not in there for rule in here):
        return True
    if not any(map(_denies, there)):
        return False
    # The first rule that fits decides, so a rule against somebody also needs its place.
    return any(_denies(rule) and rule not in here for rule in there) or (
        [r for r in dict.fromkeys(here) if r in there]
        != [r for r in dict.fromkeys(there) if r in here]
    )


def _rule_list(rules: str) -> list[str]:
    return [_not_inherited(rule) for rule in _each_rule(rules)]


def _denies(rule: str) -> bool:
    return rule.partition(";")[0] in {"D", "OD", "XD"}


def _is_for_others(rule: str) -> bool:
    """Whether a rule lets in somebody else. A kind we don't know counts as one that does,
    such as XA, which has a condition."""
    return not _denies(rule) and rule.split(";")[5] not in {_user_in_rules(), "SY", "BA"}


def _user_in_rules() -> str:
    sid = _current_user_sid()
    return "LA" if sid.endswith("-500") else sid  # Windows shortens that account


def set_rules(target: str, rules: str) -> None:
    """Give the file or folder `target` rules of its own, as in `folder_rules`, and read
    them back. Raises VaultError if that fails."""
    if os.name != "nt":
        try:
            os.chmod(target, int(rules, 8))
        except (OSError, ValueError) as error:
            raise _rules_not_set() from error
        return

    own = _own_rules(rules)
    advapi32 = ctypes.WinDLL("advapi32")
    kernel32 = ctypes.WinDLL("kernel32")
    file_object, access, revision = 1, 4, 1
    # Whether to shut out the folder's rules, or to add them as Windows normally does.
    inheritance = 0x80000000 if own[0] else 0x20000000
    descriptor = ctypes.c_void_p()
    listed = ctypes.c_void_p()
    present, defaulted = ctypes.c_int(), ctypes.c_int()
    try:
        done = (
            advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                ctypes.c_wchar_p(rules), revision, ctypes.byref(descriptor), None
            )
            and advapi32.GetSecurityDescriptorDacl(
                descriptor, ctypes.byref(present), ctypes.byref(listed), ctypes.byref(defaulted)
            )
            # Without a list, Windows would open the file to everybody.
            and present.value
            and listed.value
            and not advapi32.SetNamedSecurityInfoW(
                ctypes.c_wchar_p(target), file_object, ctypes.c_uint32(access | inheritance),
                None, None, listed, None,
            )
        )  # fmt: skip
    finally:
        kernel32.LocalFree(descriptor)
    if not done or _own_rules(_access_rules(target)) != own:
        raise _rules_not_set()


def keep_rules(source: str, target: str) -> None:
    """Give the new file `target` the access rules of the file `source`, if there is one.
    Raises VaultError if that fails."""
    try:
        info = os.lstat(source)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode):
        return
    rules = _file_rules(source)
    if rules is None:
        raise _rules_not_set()
    _give_rules(target, rules)


def has_own_rules(rules: str) -> bool:
    """Whether a file with these rules, from an Entry, has any besides inherited ones."""
    return _own_rules(rules) != (False, [])


def own_rules_differ(rules: str, others: str) -> bool:
    """Whether somebody gave the file itself other rules. What it inherits doesn't count,
    since that also changes when only the folder's rules do."""
    if os.name != "nt":
        return rules != others
    return _own_rules(rules) != _own_rules(others)


def _own_rules(rules: str) -> tuple[bool, list[str]]:
    """Whether the folder's rules are shut out, and the rules that aren't inherited."""
    flags = rules.partition("D:")[2].partition("(")[0]
    return "P" in flags, [rule for rule in _each_rule(rules) if rule == _not_inherited(rule)]


def _each_rule(rules: str) -> list[str]:
    granted = rules.partition("D:")[2].partition("(")[2]
    return granted.removesuffix(")").split(")(") if granted else []


def _not_inherited(rule: str) -> str:
    """The rule without the mark that says it came from a folder: ID, in its second part."""
    kind, _, rest = rule.partition(";")
    flags, _, rest = rest.partition(";")
    pairs = [flags[i : i + 2] for i in range(0, len(flags), 2)]
    if "ID" not in pairs:
        return rule
    return f"{kind};{''.join(pair for pair in pairs if pair != 'ID')};{rest}"


def _rules_text(protected: bool, rules: list[str]) -> str:
    return "D:" + "P" * protected + "".join(f"({rule})" for rule in rules)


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


def _in_threads[Item, Found](work: Callable[[Item], Found], items: Sequence[Item]) -> list[Found]:
    """What `work` returns for each item, in the same order. An error in one is raised.

    Each thread gets many items at a time. For work this short, handing over one at a time
    takes longer than the work."""
    size = len(items) // (RULE_THREADS * 4) + 1
    parts = [items[start : start + size] for start in range(0, len(items), size)]
    with ThreadPoolExecutor(RULE_THREADS) as pool:
        done = pool.map(lambda part: [work(item) for item in part], parts)
        return [found for part in done for found in part]


def _shared_reader() -> Callable[[str], str]:
    """A function that returns the same as `_access_rules`, but faster for many files.

    Every file's rules are still read each time, as bytes. Turning them into text is slow,
    because Windows then also looks at the folder above to tell which rules came from there.
    So one text is used for all files in one folder that have exactly the same bytes, and
    never for those in another folder.

    Use it for one snapshot only, because the rules of the folder above can change. Don't
    use one reader for both files and folders: they inherit in different ways. It may be
    called from several threads.
    """
    known: dict[tuple[str, bytes], str] = {}

    def read(path: str) -> str:
        raw = _raw_rules(path)
        if raw is None:
            return _access_rules(path)
        key = os.path.dirname(path), raw
        if key in known:
            return known[key]
        rules = _access_rules(path)
        # Another file may have taken the name in between. Its text is then only used for
        # this name, where the caller looks at which file it is.
        if rules and _raw_rules(path) == raw:
            known[key] = rules
        return rules

    return read


def _raw_rules(path: str) -> bytes | None:
    """The owner and access rules as Windows keeps them, or None if they can't be read this
    way, are unusually long, or this isn't Windows."""
    if os.name != "nt":
        return None
    buffer = ctypes.create_string_buffer(1024)
    needed = ctypes.c_uint32()
    if not _file_security()(path, 1 | 4, buffer, len(buffer), ctypes.byref(needed)):
        return None
    # Without a length, different rules would look the same.
    return buffer.raw[: needed.value] if 0 < needed.value <= len(buffer) else None


@cache
def _file_security() -> Any:
    function = ctypes.WinDLL("advapi32").GetFileSecurityW
    function.argtypes = [
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
    ]  # fmt: skip
    return function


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


def _rules_not_set() -> VaultError:
    return VaultError("Its access rules could not be kept, so it was not replaced.")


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
