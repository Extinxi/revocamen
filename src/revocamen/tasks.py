"""Links changes in protected folders to what a person asked an AI tool to do.

It must never say that nothing changed when it can't know, guess which of two tasks made
a change, or lose a request because a copy failed or the program was stopped.

The list of tasks is `tasks.db` in the vault's folder, because requests are private.
Every event is written down there before any file is copied. Until a copy is finished,
the list says that it isn't, so being stopped at any moment leaves a true answer.
"""

import json
import os
import sqlite3
import time
from collections.abc import Collection, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from revocamen.changes import ChangeSet, compare, folders_above, path_key
from revocamen.scan import LEFT_OUT_REASON, is_link, long_path, plain_path, real_path
from revocamen.vault import Vault, VaultError

Ending = Literal["open", "background", "done", "failed", "interrupted", "not seen"]
ENDINGS = {"background", "done", "failed", "interrupted", "not seen"}

# A task without any event for this long is closed as "not seen". If its end does come
# later, that end still counts, so a long task loses nothing.
UNSEEN_AFTER_NS = 6 * 3600 * 1_000_000_000

# How long to wait for a restore of the same folder. Claude waits at the start of a task,
# and the hook gives up after 20 seconds there.
WAIT_AT_START = 10
WAIT_AT_END = 60

BUSY_SECONDS = 10  # each use of the list takes a moment, so this is never normally reached
FOREVER = 2**63 - 1
KEEP_TEXT_NS = 3600 * 1_000_000_000  # of a task that changed nothing
PASTED = "pasted"  # the tool of a request that a person pasted, up to version 1.0.1

# Stands in for a request when only background work has reported to the task.
NO_REQUEST = "(No request: background work reported back)"
# The same if the tool worked on long after a task that had changed nothing.
REMOVED_REQUEST = "(The request was removed, because nothing had changed by then)"

UNFINISHED = "The copying was stopped, or is still going on."
AT_START = "It could not be saved at the start, so its changes are not known."
AT_END = (
    "It could not be saved at the end. Its changes run up to the next copy, "
    "so later ones may be among them."
)
GONE_AT_END = "The folder was gone when the task ended."
UNPROTECTED = "It was no longer protected when the task ended."
NOT_YET_PROTECTED = "It was not protected yet when the task started."
STILL_OPEN = "The task has not ended yet."
NO_COPY_SINCE = "No copy has been made since the task."
END_NOT_SEEN = (
    "Its end was not seen. Its changes run up to the next copy, "
    "so later ones may be among them."
)
NOTHING_PROTECTED = "No folder was protected when it started."
# These don't say which task started the command: it may have been one further back.
COMMAND_LEFT_RUNNING = (
    "A background command was still running at the next request. "
    "Later changes by that command are listed under later requests."
)
COMMAND_FROM_BEFORE = (
    "A background command from an earlier request was still running when it started. "
    "Some of the changes may be from that command."
)

# `until_ns` is when the last copy that the task's changes run up to was made. Another
# task that started before then may have made some of them.
# `only_commands` is 1 while a task waits for nothing but commands, which may never stop.
# `next_id` is the task that closed such a task by starting.
# A row in `requests` with `notice` 1 is a report from background work. Its text isn't
# kept, only its key. 2 is a request whose text was removed.
# `quiet` is 1 for a task that is known to have changed nothing. It isn't listed, and is 2
# once the text of its requests is gone too.
# A row in `sides` is one folder at the start or end of a task. While `waits` is 1, the
# next copy of that folder is used if the task's own copy never arrives. `asked_ns` says
# which event the row belongs to, so a slow older copy can't take the place of a newer.
VERSION = 3
SCHEMA = f"""
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS folders (
    key BLOB PRIMARY KEY,
    path BLOB NOT NULL,
    excluded TEXT NOT NULL,
    max_file_bytes INTEGER
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool TEXT NOT NULL,
    session TEXT NOT NULL,
    state TEXT NOT NULL,
    started_ns INTEGER NOT NULL,
    ended_ns INTEGER,
    until_ns INTEGER NOT NULL,
    active_ns INTEGER NOT NULL,
    only_commands INTEGER NOT NULL DEFAULT 0,
    next_id INTEGER,
    quiet INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS tasks_until ON tasks (until_ns);
CREATE INDEX IF NOT EXISTS tasks_session ON tasks (session);
CREATE INDEX IF NOT EXISTS tasks_next ON tasks (next_id);
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    request TEXT NOT NULL,
    notice INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS requests_task ON requests (task_id);
CREATE TABLE IF NOT EXISTS ends (
    task_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    ending TEXT NOT NULL,
    PRIMARY KEY (task_id, key, ending)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sides (
    task_id INTEGER NOT NULL,
    side TEXT NOT NULL,
    folder_key BLOB NOT NULL,
    path BLOB NOT NULL,
    asked_ns INTEGER NOT NULL,
    snapshot_id INTEGER,
    problem TEXT NOT NULL,
    waits INTEGER NOT NULL,
    PRIMARY KEY (task_id, side, folder_key)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS sides_waiting ON sides (folder_key) WHERE waits = 1;
PRAGMA user_version = {VERSION};
COMMIT;
"""


# From the version before, which had no `quiet`.
UPGRADE = """
ALTER TABLE tasks ADD COLUMN quiet INTEGER NOT NULL DEFAULT 0;
PRAGMA user_version = 3;
"""


@dataclass(frozen=True)
class Folder:
    """A protected folder and what its copies leave out."""

    path: Path
    excluded: tuple[str, ...]
    max_file_bytes: int | None


@dataclass(frozen=True)
class Task:
    """What a person asked for, from the first request until the work had ended."""

    id: int
    tool: str  # "claude-code", or PASTED in older tasks
    # The first, then any that came before it had ended. Only NO_REQUEST if a person
    # didn't ask for anything.
    requests: tuple[str, ...]
    started_ns: int
    ended_ns: int | None  # None while it runs, and when its end was not seen
    ending: Ending
    overlaps: tuple[int, ...]  # other tasks that were open at the same time
    problems: tuple[str, ...]  # plain words, such as a folder that could not be saved


class Tasks:
    """The tasks and protected folders of one vault. Several programs may use the same
    vault at once.

    Besides the errors listed below, every method raises sqlite3.Error if `tasks.db` is
    damaged or stays busy for ten seconds.
    """

    def __init__(self, vault: Vault) -> None:
        """Open the list of tasks in the vault's folder, creating it if needed.

        Raises VaultError if the list is a link to another place, or was made by another
        version of this program.
        """
        self._vault = vault
        self._db = os.path.join(vault.folder, "tasks.db")
        if os.path.lexists(self._db) and is_link(os.lstat(self._db)):
            raise VaultError("The list of tasks is a link to another place.")
        db = self._connect()
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.executescript(SCHEMA)
            elif version == 2:
                _upgrade(db)
            elif version != VERSION:
                raise VaultError("The list of tasks was made by another version of Revocamen.")
        finally:
            db.close()

    def protect(
        self,
        path: Path,
        excluded: Collection[str] = (),
        max_file_bytes: int | None = None,
    ) -> Folder:
        """Take the first snapshot of a folder, and one at both ends of every task from
        now on. Returns the folder with links resolved.

        `excluded` holds paths relative to it. For a folder that is already protected,
        the new limits replace the old ones.

        Raises VaultError if it overlaps the vault or another protected folder, and
        OSError if it can't be listed or the vault can't be written to. It is then not
        protected, or keeps its old limits.
        """
        folder = Folder(Path(plain_path(real_path(path))), tuple(excluded), max_file_bytes)
        key = path_key(long_path(folder.path))
        for other in self.folders():
            theirs = path_key(long_path(other.path))
            if key != theirs and (key in folders_above(theirs) or theirs in folders_above(key)):
                raise VaultError(f"It overlaps a folder that is already protected: {other.path}")
        began = time.time_ns()
        snapshot_id = self._snapshot(folder)
        with self._transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO folders VALUES (?, ?, ?, ?)",
                (
                    _key(folder.path),
                    os.fsencode(folder.path),
                    json.dumps(folder.excluded),
                    max_file_bytes,
                ),
            )
            _fill_waiting(db, _key(folder.path), snapshot_id, began, began)
        return folder

    def unprotect(self, path: Path) -> None:
        """Take no more snapshots of a folder. Earlier ones are kept.

        Raises VaultError if it isn't protected. The folder itself may be gone.
        """
        keys = {_key(path)}
        try:
            keys.add(_key(plain_path(real_path(path))))
        except OSError:
            pass  # it is gone, so only the name can be compared
        with self._transaction() as db:
            gone = [
                db.execute("DELETE FROM folders WHERE key = ?", (key,)).rowcount
                for key in keys
            ]
        if not any(gone):
            raise VaultError("That folder is not protected.")

    def folders(self) -> list[Folder]:
        """Return the protected folders, sorted by path."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT path, excluded, max_file_bytes FROM folders ORDER BY key"
            ).fetchall()
        return [
            Folder(Path(os.fsdecode(path)), tuple(json.loads(excluded)), limit)
            for path, excluded, limit in rows
        ]

    def start(
        self, tool: str, request: str, session: str = "", key: str = "", notice: bool = False
    ) -> int:
        """Write down a request, save every protected folder, and return the task's id.

        If the session has a task that is open or has background work, the request joins
        that one and nothing is saved. But if that task only waits for commands, which
        may never stop, a request from a person ends it as "done" and starts a new one.
        One snapshot is then the end of the old task and the start of the new.

        `notice` says that this is a report from background work and not a request from
        a person. Its text is not kept. It joins a task that waits, whatever for.

        A `key` that this session has used before changes nothing. Without a session,
        every request is a task of its own.

        A folder that can't be saved becomes one of the task's `problems`. If this is
        stopped or raises after the request is written down, the folders that weren't
        finished are among the `problems` too.
        """
        now = time.time_ns()
        tool, request, session, key = map(_storable, (tool, request, session, key))
        with self._transaction() as db:
            if session and key and (known := _with_key(db, tool, session, key)):
                return known
            old = None if notice else _waiting_for_commands(db, tool, session)
            if old is not None:
                # Before `_close_forgotten`, because the end of this one is known.
                db.execute(
                    "UPDATE tasks SET state = 'done', ended_ns = ?, until_ns = ?, "
                    "active_ns = ? WHERE id = ?",
                    (now, now, now, old),
                )
                _expect_copies(db, old, "end", now)
            _close_forgotten(db, now)
            if old is None and (running := _running(db, tool, session)):
                db.execute(
                    "UPDATE tasks SET state = 'open', only_commands = 0, active_ns = ? "
                    "WHERE id = ?",
                    (now, running),
                )
                # The end that was saved for its background work is no longer the end.
                db.execute("DELETE FROM sides WHERE task_id = ? AND side = 'end'", (running,))
                _add_request(db, running, key, request, notice)
                return running
            task_id = db.execute(
                "INSERT INTO tasks (tool, session, state, started_ns, until_ns, active_ns) "
                "VALUES (?, ?, 'open', ?, ?, ?)",
                (tool, session, now, FOREVER, now),
            ).lastrowid
            assert task_id is not None
            _add_request(db, task_id, key, request, notice)
            _expect_copies(db, task_id, "start", now)
            copies = [(task_id, "start")]
            _forget_texts(db, now)
            if old is not None:
                db.execute("UPDATE tasks SET next_id = ? WHERE id = ?", (task_id, old))
                copies.append((old, "end"))
        self._save_all(copies, now)
        return task_id

    def end(
        self,
        task_id: int,
        ending: str,
        key: str = "",
        went_on: bool = False,
        only_commands: bool = False,
    ) -> None:
        """Write down how a task ended and save every protected folder.

        `ending` is one of ENDINGS. "background" saves the folders but leaves the task
        waiting for more. `only_commands` then says that nothing but commands is still
        running, so the next request from a person closes the task. "not seen" saves
        nothing: the changes run up to the next copy. "interrupted" counts as "done" for
        a task that only waited for commands, because its turn had already ended.

        `key` is the key of the request that ended, if it is known. A second end changes
        nothing, unless it is for a request that joined the task and hasn't ended yet, or
        `went_on` says that the tool worked on after the first one. A task that was
        closed by the next request stays closed.

        A task from a tool that is known to have changed nothing at all is then left out
        of `list`, and the text of its requests is removed an hour later or at the
        next request in its session. The tool may work on until then.

        Folders that can't be saved, or weren't finished, end up in `problems`. Raises
        VaultError if there is no such task and ValueError for an unknown ending.
        """
        if ending not in ENDINGS:
            raise ValueError(f"Unknown ending: {ending!r}")
        now = time.time_ns()
        key = _storable(key)
        with self._transaction() as db:
            if not _end_counts(db, task_id, ending, key, went_on):
                return
            if ending == "not seen":
                _close_unseen(db, task_id, now)
                return
            if ending == "interrupted" and _waits_for_commands(db, task_id):
                ending = "done"  # its turn had ended, and only a command was cut off
            db.execute("INSERT OR IGNORE INTO ends VALUES (?, ?, ?)", (task_id, key, ending))
            waiting = ending == "background"
            db.execute(
                "UPDATE tasks SET state = ?, ended_ns = ?, until_ns = ?, active_ns = ?, "
                "only_commands = ?, quiet = 0 WHERE id = ?",
                (
                    ending,
                    None if waiting else now,
                    FOREVER if waiting else now,
                    now,
                    waiting and only_commands,
                    task_id,
                ),
            )
            _expect_copies(db, task_id, "end", now)
            _forget_texts(db, now)
        self._save_all([(task_id, "end")], now)
        if not waiting:
            self._hide_if_nothing(task_id, key, now)

    def _hide_if_nothing(self, task_id: int, key: str, ended_ns: int) -> None:
        """Take a task out of the list if its copies show for sure that nothing changed.

        Only if both copies of every folder are the same one, and `key` leaves no doubt that
        the last request has ended. If anything couldn't be saved or seen, the person must
        be able to find the task.
        """
        with self._transaction() as db:
            tool, state = db.execute(
                "SELECT tool, state FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if tool == PASTED or _problems(db, task_id, state):
                return
            if not _last_has_ended(db, task_id, key):
                return
        pairs = self.snapshots(task_id).values()
        if not pairs or any(before is None or before != after for before, after in pairs):
            return
        for before, _ in pairs:
            assert before is not None
            if set(self._vault.skipped(before).values()) - {LEFT_OUT_REASON}:
                return
        with self._transaction() as db:
            # Not if another event for it has come in meanwhile.
            db.execute(
                "UPDATE tasks SET quiet = 1 WHERE id = ? AND active_ns = ? AND quiet = 0 "
                "AND state NOT IN ('open', 'background')",
                (task_id, ended_ns),
            )

    def find(self, tool: str, session: str, key: str = "") -> int | None:
        """Return the task in a session that has the request `key`. If there is none,
        return the task that is open or has background work, or None."""
        tool, session, key = map(_storable, (tool, session, key))
        with self._transaction() as db:
            known = _with_key(db, tool, session, key) if key else None
            return known or _running(db, tool, session)

    def session(self, task_id: int) -> tuple[str, tuple[str, ...]]:
        """Return the tool's name for the session a task belongs to, and the keys of its
        requests in their order. Both can be empty, also if there is no such task."""
        with self._transaction() as db:
            row = db.execute("SELECT session FROM tasks WHERE id = ?", (task_id,)).fetchone()
            keys = db.execute(
                "SELECT key FROM requests WHERE task_id = ? AND notice != 1 AND key != '' "
                "ORDER BY id",
                (task_id,),
            ).fetchall()
        return row[0] if row else "", tuple(key for (key,) in keys)

    def snapshots(self, task_id: int) -> dict[Path, tuple[int | None, int | None]]:
        """Return the snapshots before and after a task, per folder. `restore` needs them.

        None stands for one that doesn't exist. Raises VaultError if there is no such
        task.
        """
        return {
            path: (before, after) for path, (before, after, _) in self._pairs(task_id).items()
        }

    def changes(self, task_id: int) -> dict[Path, ChangeSet]:
        """Return what changed in each protected folder during a task.

        If a folder can't be compared, its ChangeSet has the path "" under `unknown`,
        which stands for the whole folder. It never looks like a folder without changes.

        Raises VaultError if there is no such task.
        """
        found: dict[Path, ChangeSet] = {}
        for path, (before, after, reason) in self._pairs(task_id).items():
            if before is None or after is None:
                found[path] = ChangeSet([], {"": reason})
                continue
            try:
                found[path] = compare(self._vault, before, after)
            except VaultError as error:
                found[path] = ChangeSet([], {"": str(error)})
        return found

    def snapshots_in_use(self, since_ns: int) -> set[int]:
        """Return the snapshots of every task that hasn't ended, still waits for its last
        copy, or whose changes run past `since_ns`. Clean-up must leave them."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT snapshot_id FROM sides JOIN tasks ON tasks.id = sides.task_id "
                "WHERE snapshot_id IS NOT NULL "
                "AND (ended_ns IS NULL OR until_ns >= ? OR active_ns >= ? OR tasks.id IN "
                "(SELECT task_id FROM sides WHERE waits = 1))",
                (since_ns, since_ns),
            )
            return {snapshot_id for (snapshot_id,) in rows}

    # The last public method on purpose: below it, "list" in a type means this method.
    def list(self, limit: int = 100, only: int | None = None) -> list[Task]:
        """Return the newest tasks, newest first, or just the task `only` if it exists.

        Tasks that are known to have changed nothing are only returned as `only`.
        """
        with self._transaction() as db:
            _close_forgotten(db, time.time_ns())
            _forget_texts(db, time.time_ns())
            rows = db.execute(
                "SELECT id, tool, started_ns, ended_ns, state, until_ns FROM tasks "
                "WHERE CASE WHEN ? IS NULL THEN quiet = 0 ELSE id = ? END "
                "ORDER BY id DESC LIMIT ?",
                (only, only, limit),
            ).fetchall()
            return [
                Task(
                    task_id,
                    tool,
                    _requests(db, task_id),
                    started,
                    ended,
                    cast(Ending, state),
                    _overlaps(db, task_id, started, until),
                    _problems(db, task_id, state),
                )
                for task_id, tool, started, ended, state, until in rows
            ]

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._db, timeout=BUSY_SECONDS, isolation_level=None)
        db.execute("PRAGMA secure_delete = ON")  # a text that is removed is overwritten
        return db

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Do several things to the list as one. An error undoes all of them.

        It takes the lock before the first read, so two programs can't both decide on
        the same old state. Nothing slow may happen inside.
        """
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.execute("COMMIT")
        finally:
            db.close()  # also undoes what wasn't committed

    def _snapshot(self, folder: Folder, wait: float = WAIT_AT_END) -> int:
        full = long_path(folder.path)
        # The saved path had every link resolved, so any difference is a new link.
        if path_key(real_path(full)) != path_key(full):
            raise VaultError("The folder is now a link to another place.")
        return self._vault.snapshot(
            folder.path,
            excluded=folder.excluded,
            max_file_bytes=folder.max_file_bytes,
            reuse_last=True,
            wait=wait,
        )

    def _save_all(self, copies: Sequence[tuple[int, str]], asked_ns: int) -> None:
        """Save the protected folders side by side, so that a slow one doesn't use up
        the time of the others. `copies` holds the tasks and sides that need them."""
        folders = self.folders()
        if not folders:
            return
        with ThreadPoolExecutor(min(len(folders), 8)) as pool:
            jobs = [pool.submit(self._save, folder, copies, asked_ns) for folder in folders]
        for job in jobs:
            job.result()  # raises what went wrong with the list itself

    def _save(self, folder: Folder, copies: Sequence[tuple[int, str]], asked_ns: int) -> None:
        """Take one snapshot of a folder and use it for every task and side in `copies`."""
        key = _key(folder.path)
        this_row = "WHERE task_id = ? AND side = ? AND folder_key = ? AND asked_ns = ?"
        began = time.time_ns()
        at_start = any(side == "start" for _, side in copies)
        try:
            snapshot_id = self._snapshot(folder, WAIT_AT_START if at_start else WAIT_AT_END)
        except (VaultError, OSError, sqlite3.Error) as error:
            reason = _reason(error)
            gone = not os.path.lexists(long_path(folder.path))
            with self._transaction() as db:
                for task_id, side in copies:
                    problem = f"{AT_START if side == 'start' else AT_END} {reason}"
                    waits = side == "end"
                    if side == "end" and gone:
                        # A later copy could be of a folder that was put back, and would
                        # then say that nothing had happened.
                        problem, waits = GONE_AT_END, False
                    db.execute(
                        f"UPDATE sides SET problem = ?, waits = MIN(waits, ?) {this_row}",
                        (problem, waits, task_id, side, key, asked_ns),
                    )
            return

        with self._transaction() as db:
            for task_id, side in copies:
                used = db.execute(
                    f"UPDATE sides SET snapshot_id = ?, problem = '', waits = 0 {this_row}",
                    (snapshot_id, task_id, side, key, asked_ns),
                ).rowcount
                if used and side == "end":
                    db.execute(
                        "UPDATE tasks SET until_ns = MAX(until_ns, ?) WHERE id = ?",
                        (time.time_ns(), task_id),
                    )
            _fill_waiting(db, key, snapshot_id, began, asked_ns)

    def _pairs(self, task_id: int) -> dict[Path, tuple[int | None, int | None, str]]:
        """Both snapshots per folder, and why one is missing."""
        with self._transaction() as db:
            _state(db, task_id)
            rows = db.execute(
                "SELECT folder_key, path, side, snapshot_id, problem FROM sides "
                "WHERE task_id = ? ORDER BY folder_key",
                (task_id,),
            ).fetchall()
        paths = {key: Path(os.fsdecode(path)) for key, path, *_ in rows}
        sides = {(key, side): (saved, problem) for key, _, side, saved, problem in rows}
        pairs: dict[Path, tuple[int | None, int | None, str]] = {}
        for key, path in paths.items():
            before, start_problem = sides.get((key, "start"), (None, NOT_YET_PROTECTED))
            after, end_problem = sides.get((key, "end"), (None, STILL_OPEN))
            if before is None:
                reason = start_problem
            elif after is None:
                reason = end_problem or NO_COPY_SINCE
            else:
                reason = ""
            pairs[path] = (before, after, reason)
        return pairs


def _upgrade(db: sqlite3.Connection) -> None:
    """Bring the list of the version before up to date. Another program may do so too."""
    db.execute("BEGIN IMMEDIATE")
    try:
        if db.execute("PRAGMA user_version").fetchone()[0] == 2:
            for statement in UPGRADE.strip().splitlines():
                db.execute(statement)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def _forget_texts(db: sqlite3.Connection, now: int) -> None:
    """Remove what was asked in tasks that changed nothing. Not at once: another hook can
    make the tool work on after its end, and the request is then still needed."""
    rows = db.execute(
        "SELECT id FROM tasks WHERE quiet = 1 AND (active_ns < ? OR (session != '' AND EXISTS "
        "(SELECT 1 FROM tasks AS newer WHERE newer.session = tasks.session "
        "AND newer.tool = tasks.tool AND newer.id > tasks.id)))",
        (now - KEEP_TEXT_NS,),
    ).fetchall()
    for (task_id,) in rows:
        # Only the key is still needed, in case the tool does work on.
        db.execute(
            "UPDATE requests SET request = '', notice = 2 WHERE task_id = ? AND notice = 0",
            (task_id,),
        )
        db.execute("UPDATE tasks SET quiet = 2 WHERE id = ?", (task_id,))


def _state(db: sqlite3.Connection, task_id: int) -> str:
    row = db.execute("SELECT state FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise VaultError(f"There is no task {task_id}.")
    return row[0]


def _with_key(db: sqlite3.Connection, tool: str, session: str, key: str) -> int | None:
    row = db.execute(
        "SELECT tasks.id FROM tasks JOIN requests ON requests.task_id = tasks.id "
        "WHERE session = ? AND tool = ? AND key = ? ORDER BY tasks.id DESC LIMIT 1",
        (session, tool, key),
    ).fetchone()
    return row and row[0]


def _running(db: sqlite3.Connection, tool: str, session: str) -> int | None:
    if not session:
        return None
    row = db.execute(
        "SELECT id FROM tasks WHERE session = ? AND tool = ? "
        "AND state IN ('open', 'background') ORDER BY id DESC LIMIT 1",
        (session, tool),
    ).fetchone()
    return row and row[0]


def _waiting_for_commands(db: sqlite3.Connection, tool: str, session: str) -> int | None:
    """The session's running task, if its turn has ended and only commands still run."""
    running = _running(db, tool, session)
    return running if running and _waits_for_commands(db, running) else None


def _waits_for_commands(db: sqlite3.Connection, task_id: int) -> bool:
    row = db.execute(
        "SELECT 1 FROM tasks WHERE id = ? AND state = 'background' AND only_commands = 1",
        (task_id,),
    ).fetchone()
    return row is not None


def _add_request(
    db: sqlite3.Connection, task_id: int, key: str, request: str, notice: bool
) -> None:
    db.execute(
        "INSERT INTO requests (task_id, key, request, notice) VALUES (?, ?, ?, ?)",
        (task_id, key, "" if notice else request, notice),
    )


def _end_counts(
    db: sqlite3.Connection, task_id: int, ending: str, key: str, went_on: bool
) -> bool:
    """Whether an end is news, or only the same event once more."""
    state = _state(db, task_id)
    if state == "background":
        return True
    rows = db.execute("SELECT ending FROM ends WHERE task_id = ? AND key = ?", (task_id, key))
    known = {row[0] for row in rows} if key else set()
    if state == "open":
        return went_on or ending not in known
    # It is closed. If the next request did that, its turn had ended already. Only the
    # same event once more can still arrive, and it must not open the task again.
    next_id, quiet = db.execute(
        "SELECT next_id, quiet FROM tasks WHERE id = ?", (task_id,)
    ).fetchone()
    if next_id is not None:
        return False
    # After Esc, the next request can be written down before the end of the first one,
    # and join its task. The end of that request must still count. So must a late end of
    # a task that was closed as "not seen".
    joined = db.execute(
        "SELECT 1 FROM requests WHERE task_id = ? AND key = ?", (task_id, key)
    ).fetchone()
    # Another kind of end, for a task that isn't listed, means that the tool worked on after
    # the first one. It may have changed something since.
    worked_on = quiet and ending not in known
    return bool(key and joined) and (went_on or worked_on or not known - {"background"})


def _last_has_ended(db: sqlite3.Connection, task_id: int, key: str) -> bool:
    """Whether the newest request of a task is known to have ended. An end without a key is
    about the whole session. A request without one can't be found again if the tool works
    on, so then the answer is no."""
    (newest,) = db.execute(
        "SELECT key FROM requests WHERE task_id = ? ORDER BY id DESC LIMIT 1", (task_id,)
    ).fetchone()
    ended = db.execute(
        "SELECT 1 FROM ends WHERE task_id = ? AND key = ? AND ending != 'background'",
        (task_id, newest),
    ).fetchone()
    return bool(newest) and (not key or ended is not None)


def _expect_copies(db: sqlite3.Connection, task_id: int, side: str, now: int) -> None:
    """Note that every folder has yet to be saved. Each note is replaced when its copy is
    finished, so it is only still there if something went wrong."""
    db.execute("DELETE FROM sides WHERE task_id = ? AND side = ?", (task_id, side))
    problem = f"{AT_START if side == 'start' else AT_END} {UNFINISHED}"
    folders = db.execute("SELECT key, path FROM folders").fetchall()
    rows = [
        (task_id, side, key, path, now, None, problem, side == "end") for key, path in folders
    ]
    if side == "end":
        protected = {key for key, _ in folders}
        started_with = db.execute(
            "SELECT folder_key, path FROM sides WHERE task_id = ? AND side = 'start'",
            (task_id,),
        ).fetchall()
        rows += [
            (task_id, side, key, path, now, None, UNPROTECTED, False)
            for key, path in started_with
            if key not in protected
        ]
    db.executemany("INSERT INTO sides VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)


def _fill_waiting(
    db: sqlite3.Connection, key: bytes, snapshot_id: int, began_ns: int, asked_ns: int
) -> None:
    """Use a new copy of a folder as the end of tasks that have none of their own.

    Only a copy that began after such a task was closed can show all it did. `asked_ns`
    is the time of the event the copy was made for. A task that began with that event
    had not changed anything yet, so it doesn't overlap.
    """
    waiting = [
        task_id
        for (task_id,) in db.execute(
            "SELECT task_id FROM sides "
            "WHERE folder_key = ? AND waits = 1 AND side = 'end' AND asked_ns <= ?",
            (key, began_ns),
        )
    ]
    for task_id in waiting:
        db.execute(
            "UPDATE sides SET snapshot_id = ?, waits = 0 "
            "WHERE task_id = ? AND side = 'end' AND folder_key = ?",
            (snapshot_id, task_id, key),
        )
        db.execute(
            "UPDATE tasks SET until_ns = MAX(until_ns, ?) WHERE id = ?", (asked_ns, task_id)
        )


def _close_forgotten(db: sqlite3.Connection, now: int) -> None:
    rows = db.execute(
        "SELECT id FROM tasks WHERE until_ns = ? AND active_ns < ?",
        (FOREVER, now - UNSEEN_AFTER_NS),
    ).fetchall()
    for (task_id,) in rows:
        _close_unseen(db, task_id, now)


def _close_unseen(db: sqlite3.Connection, task_id: int, now: int) -> None:
    db.execute(
        "UPDATE tasks SET state = 'not seen', ended_ns = NULL, until_ns = ? WHERE id = ?",
        (now, task_id),
    )
    db.execute("DELETE FROM sides WHERE task_id = ? AND side = 'end'", (task_id,))
    db.execute(
        "INSERT INTO sides SELECT task_id, 'end', folder_key, path, ?, NULL, '', 1 "
        "FROM sides WHERE task_id = ? AND side = 'start'",
        (now, task_id),
    )


def _requests(db: sqlite3.Connection, task_id: int) -> tuple[str, ...]:
    rows = db.execute(
        "SELECT request, notice FROM requests WHERE task_id = ? AND notice != 1 ORDER BY id",
        (task_id,),
    )
    return tuple(REMOVED_REQUEST if notice else request for request, notice in rows) or (
        NO_REQUEST,
    )


def _overlaps(
    db: sqlite3.Connection, task_id: int, started: int, until: int
) -> tuple[int, ...]:
    rows = db.execute(
        "SELECT id FROM tasks WHERE until_ns > ? AND started_ns < ? AND id != ? "
        "AND quiet = 0 ORDER BY id",  # those that changed nothing can't be the cause
        (started, until, task_id),
    ).fetchall()
    return tuple(
        other
        for (other,) in rows
        if not _share_a_copy(db, min(task_id, other), max(task_id, other))
    )


def _share_a_copy(db: sqlite3.Connection, old: int, new: int) -> bool:
    """Whether `new` closed `old`, and the copies between them are the same ones.

    Their times overlap while that copy is made, but `new` hasn't changed anything yet.
    If the copy failed, a later one became the end of `old`. It can hold changes by
    `new`, so then they do overlap.
    """
    closed_by = db.execute("SELECT next_id FROM tasks WHERE id = ?", (old,)).fetchone()
    if closed_by != (new,):
        return False
    different = db.execute(
        "SELECT 1 FROM sides AS before JOIN sides AS after USING (folder_key) "
        "WHERE before.task_id = ? AND before.side = 'end' "
        "AND after.task_id = ? AND after.side = 'start' "
        "AND before.snapshot_id IS NOT after.snapshot_id LIMIT 1",
        (old, new),
    ).fetchone()
    return different is None


def _problems(db: sqlite3.Connection, task_id: int, state: str) -> tuple[str, ...]:
    rows = db.execute(
        "SELECT path, side, problem FROM sides WHERE task_id = ? "
        "ORDER BY side DESC, folder_key",
        (task_id,),
    ).fetchall()
    found: list[str] = []
    if not any(side == "start" for _, side, _ in rows):
        found.append(NOTHING_PROTECTED)
    if state == "not seen":
        found.append(END_NOT_SEEN)
    if db.execute("SELECT 1 FROM tasks WHERE next_id = ?", (task_id,)).fetchone():
        found.append(COMMAND_FROM_BEFORE)
    if db.execute(
        "SELECT 1 FROM tasks WHERE id = ? AND next_id IS NOT NULL", (task_id,)
    ).fetchone():
        found.append(COMMAND_LEFT_RUNNING)
    found += [f"{os.fsdecode(path)}: {problem}" for path, _, problem in rows if problem]
    return tuple(found)


def _key(path: Path | str) -> bytes:
    return os.fsencode(path_key(long_path(path)))


def _storable(text: str) -> str:
    """Text that SQLite accepts. JSON can hold half a character, such as "\\ud800"."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _reason(error: Exception) -> str:
    """A plain reason. System messages are left out, because they hold full paths."""
    if isinstance(error, VaultError):
        return str(error)
    if isinstance(error, FileNotFoundError):
        return "The folder is gone, or a part of the vault is."
    if isinstance(error, PermissionError):
        return "You don't have permission to open it, or another program has it locked."
    if isinstance(error, OSError):
        return f"It could not be read, or the vault could not be written to (error {error.errno})."
    return "The vault's list of snapshots could not be used."
