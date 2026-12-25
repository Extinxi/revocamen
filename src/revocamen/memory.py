"""What the app remembers between two starts: the checker's answers, the restores that can
be undone, and a few choices.

It must never be needed to put a file back. Losing `app.db` only means that tasks are
checked again.
"""

import json
import os
import sqlite3
import time
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from typing import Any

from revocamen.check import Finding
from revocamen.scan import is_link
from revocamen.vault import Vault, VaultError

VERSION = 1
SCHEMA = f"""
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS answers (
    task_id INTEGER PRIMARY KEY,
    version TEXT NOT NULL,
    findings TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS counts (
    task_id INTEGER PRIMARY KEY,
    version TEXT NOT NULL,
    changes INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS restores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    before_id INTEGER NOT NULL,
    after_id INTEGER NOT NULL,
    done_ns INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS choices (name TEXT PRIMARY KEY, value TEXT NOT NULL);
PRAGMA user_version = {VERSION};
COMMIT;
"""


@dataclass(frozen=True)
class Restore:
    """One undo. Going from `after_id` back to `before_id` takes it back."""

    id: int
    task_id: int | None
    before_id: int
    after_id: int
    done_ns: int


class Memory:
    """The app's own list. Every method raises sqlite3.Error if it is damaged or busy."""

    def __init__(self, vault: Vault) -> None:
        """Open the list in the vault's folder, creating it if needed. Raises VaultError
        if it is a link or was made by another version."""
        self._db = os.path.join(vault.folder, "app.db")
        if os.path.lexists(self._db) and is_link(os.lstat(self._db)):
            raise VaultError("The app's list is a link to another place.")
        with closing(self._connect()) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.executescript(SCHEMA)
            elif version != VERSION:
                raise VaultError("The app's list was made by another version of Revocamen.")

    def save_answers(
        self, task_id: int, version: str, findings: Sequence[Finding]
    ) -> None:
        """Keep the checker's answers. `version` says which snapshots they are about."""
        text = json.dumps([asdict(finding) for finding in findings])
        with self._change() as db:
            db.execute("INSERT OR REPLACE INTO answers VALUES (?, ?, ?)", (task_id, version, text))

    def answers(self, task_id: int, version: str) -> list[Finding] | None:
        """Return the answers, or None if there are none for this version of the task."""
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT findings FROM answers WHERE task_id = ? AND version = ?",
                (task_id, version),
            ).fetchone()
        return None if row is None else [Finding(**finding) for finding in json.loads(row[0])]

    def forget_answers(self) -> int:
        """Drop every answer of the checker, and return how many there were."""
        with self._change() as db:
            return db.execute("DELETE FROM answers").rowcount

    def save_count(self, task_id: int, version: str, changes: int) -> None:
        """Keep the number of changes, so that the list of tasks opens fast."""
        with self._change() as db:
            db.execute("INSERT OR REPLACE INTO counts VALUES (?, ?, ?)", (task_id, version, changes))

    def count(self, task_id: int, version: str) -> int | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT changes FROM counts WHERE task_id = ? AND version = ?",
                (task_id, version),
            ).fetchone()
        return None if row is None else row[0]

    def add_restore(self, task_id: int | None, before_id: int, after_id: int) -> int:
        """Write down an undo, from the snapshots of its report, and return its id."""
        with self._change() as db:
            new = db.execute(
                "INSERT INTO restores (task_id, before_id, after_id, done_ns) VALUES (?, ?, ?, ?)",
                (task_id, before_id, after_id, time.time_ns()),
            ).lastrowid
        assert new is not None
        return new

    def restores(self, limit: int = 50) -> list[Restore]:
        """Return the newest restores, newest first."""
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT id, task_id, before_id, after_id, done_ns FROM restores "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [Restore(*row) for row in rows]

    def choose(self, name: str, value: Any) -> None:
        with self._change() as db:
            db.execute("INSERT OR REPLACE INTO choices VALUES (?, ?)", (name, json.dumps(value)))

    def choice(self, name: str, default: Any = None) -> Any:
        with closing(self._connect()) as db:
            row = db.execute("SELECT value FROM choices WHERE name = ?", (name,)).fetchone()
        return default if row is None else json.loads(row[0])

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db, timeout=10)

    @contextmanager
    def _change(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as db, db:
            yield db
