# 02: Changes and restore

**Goal:** Show what changed between two snapshots, and put chosen files back exactly as they were without ever losing newer work. This is the code that writes to people's own files.

**Read first:** `docs/DESIGN.md` (Restore), `CONTRIBUTING.md`, `src/revocamen/scan.py`, `src/revocamen/vault.py`, `.claude/agents/restore-reviewer.md`

**Interface**

```python
# src/revocamen/changes.py
@dataclass(frozen=True)
class Change:
    kind: Literal["created", "edited", "deleted", "moved"]
    path: str                 # where the file is now, or where it was if deleted
    old_path: str | None      # only for "moved"
    before: Entry | None
    after: Entry | None

@dataclass(frozen=True)
class ChangeSet:
    changes: list[Change]
    unknown: dict[str, str]   # path -> why we can't tell

def compare(vault: Vault, before_id: int, after_id: int) -> ChangeSet: ...

# src/revocamen/restore.py
@dataclass(frozen=True)
class Step:
    path: str
    action: Literal["write", "remove"]
    entry: Entry              # content to write, or the content expected before removal
    state: Literal["ready", "done", "conflict", "refused"]
    reason: str               # plain words; empty when ready

@dataclass(frozen=True)
class Plan:
    root: Path
    before_id: int
    after_id: int
    steps: list[Step]

@dataclass(frozen=True)
class FileResult:
    path: str
    status: Literal["restored", "removed", "already", "skipped", "failed"]
    reason: str

@dataclass(frozen=True)
class Report:
    restore_point: int        # snapshot of the folder just before the restore
    finished: int             # snapshot just after it
    results: list[FileResult]

def plan(vault: Vault, before_id: int, after_id: int,
         paths: Collection[str] | None = None) -> Plan: ...      # reads only
def apply(vault: Vault, plan: Plan, overwrite: Collection[str] = ()) -> Report: ...
```

Add `Vault.root(snapshot_id) -> Path`. Undoing a restore uses the same code: `plan(vault, report.restore_point, report.finished)`.

**Limits**

- Compare a file's current content with the `after` snapshot. The same means ready, the same as `before` means done, and anything else is a conflict. A conflict is left alone unless its path is in `overwrite`.
- A path that is skipped in either snapshot, or lies below a skipped folder, is unknown. Never call it deleted, and never write or remove it.
- `apply` takes the restore point first, then checks that every saved copy it needs can be read and matches its hash. If either fails, no file is touched. A file the restore point couldn't save is not changed.
- Just before each write or removal, check again that the file still holds what the restore point saved. If it doesn't, skip it and say so, even when it is in `overwrite`.
- Write through a temporary file in the same folder, verify, set the old date, then replace. Read the file back before calling it restored.
- Remove a file only when the vault holds a verified copy of exactly that content. Do all writes before any removals.
- Refuse a path when any folder on the way to it, inside the root, is a junction or symlink, or when it resolves outside the root.
- Letter case: renaming `a.txt` to `A.txt` is one file on Windows. Writing the old name and then removing the new one would delete the file that was just restored.
- A file can have become a folder, or the other way round. If that can't be reversed without loss, report it as failed and leave both alone.
- One file that fails doesn't stop the others. A full disk does: the rest are reported as skipped.
- A crash at any point loses nothing. Running the same plan again finishes the job.
- Moves are found by content. When several files share it, choose the same way every time. A wrong pairing may only affect the wording, never what gets restored.
- Folders that become empty are left in place. Missing parent folders are created.
- Standard library only. File contents never go into errors or logs.

**Done when** `tests/test_changes.py` and `tests/test_restore.py` cover: each kind of change reversed exactly, including date, and the undo of that undo; a chosen subset; a conflict left alone, and the same conflict overwritten and then undone; a file edited between the restore point and its write; a parent folder swapped for a junction to a folder outside, whose files stay untouched; the letter-case rename; a file that became a folder and the reverse; swapped names (`a` and `b` exchanged); a damaged or missing saved copy that stops everything before the first write; locked and read-only targets; a full disk halfway; the process killed after each step of a restore and then run again; a skipped file that is never reported as deleted; paths over 300 characters, and names with æøå and emoji. Destructive tests stay inside `tmp_path` and check the resolved path first.
