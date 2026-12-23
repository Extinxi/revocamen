"""Puts chosen files back as they were in an earlier snapshot.

It must never overwrite or remove content that the vault doesn't hold a checked copy
of, touch newer work without being told to, follow a link out of the protected folder,
or call a file restored without reading it back.
"""

import errno
import os
import sqlite3
import stat
import time
from collections.abc import Collection, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal
from uuid import uuid4

from revocamen.changes import (
    SAME_NAME_REASON,
    by_key,
    compare,
    folders_above,
    path_key,
    why_left_out,
)
from revocamen.scan import (
    CHANGING_REASON,
    CLOUD_REASON,
    LINK_REASON,
    RETRY_DELAY,
    TRIES,
    CannotRead,
    Entry,
    FileChanged,
    is_cloud_only,
    is_link,
    long_path,
    read_once,
    real_path,
)
from revocamen.vault import (
    WAIT,
    Vault,
    VaultError,
    has_own_rules,
    lets_in_more,
    own_rules_differ,
    set_rules,
)

CHANGED_REASON = "It changed after it was last checked, so it was left alone"
FULL_REASON = "The disk was full before its turn came"
SWAP_REASON = "A file and a folder have swapped places here, so both were left alone"
UNSAVED_REASON = "It may be a file that could not be saved before the task"
OLDER_REASON = "It is older than the task, so it may be a file of yours that was moved here"
FOLDER_RULES_REASON = "The access rules of its folder were never saved"

# Notes of the snapshots that a restore makes.
BEFORE_NOTE = "Before a restore"
AFTER_NOTE = "After a restore"
EMPTY_NOTE = "Before a folder is brought back"
RESTORE_NOTES = {BEFORE_NOTE, AFTER_NOTE, EMPTY_NOTE}

# Not every "disk full" code from Windows is translated to ENOSPC.
FULL_ERRNO = {errno.ENOSPC, errno.EDQUOT}
FULL_WINERROR = {39, 112, 1295}

Action = Literal["write", "remove"]
State = Literal["ready", "done", "conflict", "refused"]
Status = Literal["restored", "removed", "already", "skipped", "failed"]


@dataclass(frozen=True)
class Step:
    """One file to write or remove, and how it looked when the plan was made."""

    path: str
    action: Action
    entry: Entry  # content to write, or the content expected before removal
    state: State
    reason: str  # plain words; empty when ready
    # Hash of what was at the path. None if there was no file or it couldn't be read.
    seen: str | None = None


@dataclass(frozen=True)
class Plan:
    """What `apply` would do to go from one snapshot back to the other."""

    root: Path
    before_id: int
    after_id: int
    steps: list[Step]


@dataclass(frozen=True)
class FileResult:
    path: str
    status: Status
    reason: str


@dataclass(frozen=True)
class Report:
    """What happened to each step of a plan, in the plan's order."""

    restore_point: int  # snapshot of the folder just before the restore
    finished: int | None  # snapshot just after it, or None if it couldn't be made
    results: list[FileResult]
    # Folders that the task had made and that were empty once its files were gone.
    folders: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Want:
    """A step without its state. `after` is what the task left at this path."""

    action: Action
    entry: Entry
    after: Entry | None
    unsure: str = ""  # why this needs a yes even if nothing has changed
    moved_to: Entry | None = None  # where the task left the file that was here
    swapped: bool = False  # what is here now is another saved file

    @property
    def key(self) -> str:
        return path_key(self.entry.path)


class _LeftAlone(Exception):
    """This file must not be changed. The message is the plain reason."""

    def __init__(self, reason: str, status: Status = "failed") -> None:
        super().__init__(reason)
        self.status: Status = status


class _Swapped(_LeftAlone):
    """A folder is where the file should be, or a file where its folder should be."""


# Everything that can go wrong with one file without stopping the others.
FILE_TROUBLE = (_LeftAlone, VaultError, CannotRead, FileChanged, OSError)


def plan(
    vault: Vault,
    before_id: int,
    after_id: int,
    paths: Collection[str] | None = None,
) -> Plan:
    """Return the steps that take the folder from `after_id` back to `before_id`.

    Reads files but changes nothing. `paths` limits the plan to those files. To undo a
    move, give both its old and its new path. Unknown paths never get a step; `compare`
    lists them.

    A file that is older than the task but new in its place is a conflict: the task may
    have moved it here from a place that isn't saved. If something that `before_id`
    skipped is no longer there in `after_id`, every removal is one, for the same reason.

    Raises VaultError if a snapshot doesn't exist, the snapshots are of different
    folders, a chosen path has no known change, or the folder has become a link to
    another place. Raises OSError if the folder is gone.
    """
    top = _open_root(vault, before_id)
    wants = _wanted(vault, before_id, after_id)
    if paths is not None:
        known = {want.key for want in wants}
        for path in paths:
            if path_key(path) not in known:
                raise VaultError(f"There is no known change to undo for {path!r}.")
        chosen = {path_key(path) for path in paths}
        wants = [want for want in wants if want.key in chosen]

    steps: list[Step] = []
    swapped: set[str] = set()
    above_swapped: set[str] = set()
    for want in wants:
        path = want.entry.path
        seen: str | None = None
        try:
            now = _look(top, path)
            seen = now.sha256 if now else None
            state, reason = _judge(want, now)
        except FILE_TROUBLE as error:
            state, reason = "refused", _reason(error)
            if isinstance(error, _Swapped) and want.action == "write":
                swapped.add(want.key)
                above_swapped |= _on_the_way_to([want.key])
        # Writes come first in `wants`, so `swapped` is complete at the first removal.
        if want.action == "remove" and state != "done":
            if _in_the_way(want.key, swapped, above_swapped):
                state, reason = "refused", SWAP_REASON
        steps.append(Step(path, want.action, want.entry, state, reason, seen))
    return Plan(Path(top), before_id, after_id, steps)


def apply(
    vault: Vault,
    plan: Plan,
    overwrite: Collection[str] = (),
    wait: float = WAIT,
    made_until: int | None = None,
) -> Report:
    """Carry out a plan and return what happened to each file.

    A conflict is left alone unless its path is in `overwrite`. That yes covers only the
    content that `plan` saw: if the file has changed since, it is skipped. The states in
    the plan are for showing: each file is judged again here, so newer work is safe even
    if the plan is old, and the same plan can be run again after a crash.

    A file that is put back gets the first of these: the access rules saved with it, the
    rules of its own that the file in its place has now, the rules of its folder. Rules
    that were changed after the task are newer, and stay, also on a file that the task
    had moved. A folder that is made again gets the rules saved with it.

    A folder that is left empty is removed if the task made it. `made_until` is when the
    task ended, in nanoseconds since 1970, because the copy after it can be much later.
    Give 0 if that isn't known. Then no folder is removed.

    No other restore or snapshot of the folder can run until this one is finished.

    Raises VaultError if another one is still running after `wait` seconds. Raises
    VaultError or OSError, or sqlite3.Error from the vault's list, if the plan doesn't
    fit its snapshots, the restore point can't be made, or a saved copy that is needed
    is missing or damaged. No file has been touched in any of these cases. After that,
    trouble with a file goes into its result instead.
    """
    with vault.hold(vault.root(plan.before_id), wait):
        return _apply(vault, plan, overwrite, made_until)


def _apply(
    vault: Vault, plan: Plan, overwrite: Collection[str], made_until: int | None
) -> Report:
    top = _open_root(vault, plan.before_id)
    known = {
        (want.action, want.entry): want
        for want in _wanted(vault, plan.before_id, plan.after_id)
    }
    wants: list[_Want] = []
    seen: dict[_Want, str | None] = {}
    for step in plan.steps:
        want = known.get((step.action, step.entry))
        if want is None or step.path != step.entry.path:
            raise VaultError("This plan does not fit the snapshots it was made from.")
        wants.append(want)
        seen[want] = step.seen

    # What the task's snapshot left out can't be part of the plan. Leaving it out here
    # too keeps large ignored folders from being copied by every restore.
    left_out = list(vault.skipped(plan.after_id))
    paths = [want.entry.path for want in wants]
    point = vault.snapshot(Path(top), BEFORE_NOTE, left_out, reread=paths)

    folder_rules = {path_key(p): r for p, r in vault.folder_rules(plan.before_id).items()}
    results: dict[_Want, FileResult] = {}
    agreed = {path_key(path) for path in overwrite}
    saved = _judge_all(vault, point, wants, seen, agreed, results)
    to_do = [want for want in wants if want not in results]
    needed = {want.entry.sha256 for want in to_do if want.action == "write"}
    needed |= {entry.sha256 for want in to_do if (entry := saved.get(want.key))}
    for sha256 in needed:
        assert sha256 is not None
        vault.check(sha256)

    # From here on files change. All writes come before any removal, so a file that was
    # moved is back in its old place before it disappears from the new one.
    disk_full = False

    def carry_out(want: _Want) -> None:
        nonlocal disk_full
        path = want.entry.path
        status: Status
        if disk_full:
            results[want] = FileResult(path, "skipped", FULL_REASON)
            return
        try:
            if want.action == "write":
                reason = _put_back(vault, top, want, saved, folder_rules)
                status = "restored"
            else:
                _take_away(top, path, saved.get(want.key))
                status, reason = "removed", ""
        except FILE_TROUBLE as error:
            status = error.status if isinstance(error, _LeftAlone) else "failed"
            reason = _reason(error)
            disk_full = isinstance(error, OSError) and _is_disk_full(error)
        results[want] = FileResult(path, status, reason)

    for want in to_do:
        if want.action == "write":
            carry_out(want)

    unfinished: list[_Want] = []
    put_back: dict[str | None, list[str]] = {}  # hash -> paths that should hold it
    for want in wants:
        if want.action != "write":
            continue
        if results[want].status in ("restored", "already"):
            put_back.setdefault(want.entry.sha256, []).append(want.entry.path)
        else:
            unfinished.append(want)
    blocking = {want.key for want in unfinished}
    above_blocking = _on_the_way_to(blocking)
    not_back = {want.entry.sha256 for want in unfinished}
    for want in to_do:
        if want.action != "remove":
            continue
        entry = saved.get(want.key)
        if disk_full or entry is None:
            carry_out(want)
        elif _in_the_way(want.key, blocking, above_blocking):
            results[want] = FileResult(want.entry.path, "failed", SWAP_REASON)
        elif entry.sha256 in not_back:
            # Probably a moved file. The vault has it, but the user would see it vanish.
            reason = "The same content could not be put back in its old place, so this copy stays"
            results[want] = FileResult(want.entry.path, "skipped", reason)
        elif entry.sha256 in put_back and not _any_holds(
            top, put_back[entry.sha256], entry.sha256
        ):
            # Another program, such as one that syncs files, may have removed it since.
            reason = "The copy that was put back is gone or has changed, so this one stays"
            results[want] = FileResult(want.entry.path, "skipped", reason)
        else:
            carry_out(want)

    finished: int | None = None
    folders: list[str] = []
    # The files are already changed, so the results must be returned whatever happens.
    with suppress(VaultError, OSError, sqlite3.Error):
        gone = [want.entry.path for want in to_do if results[want].status == "removed"]
        _take_away_folders(vault, plan, point, made_until, top, gone, folders)
    with suppress(VaultError, OSError, sqlite3.Error):
        finished = vault.snapshot(Path(top), AFTER_NOTE, left_out, reread=paths)
    return Report(point, finished, [results[want] for want in wants], tuple(folders))


def bring_back(vault: Vault, before_id: int, wait: float = WAIT) -> Report:
    """Create a protected folder that is gone, with every file `before_id` has of it.

    Returns the report from `apply`. Every file saved in the snapshot has a result
    there. Those that can't be put back, because two names differ only in letter case,
    are `failed`; the vault still has them. Files that the snapshot skipped were never
    saved; `vault.skipped(before_id)` lists them. The files get the access rules saved
    with them, and so do the folders.

    Raises VaultError if the folder exists, its parent is missing, a folder on the way
    is now a link to another place, a saved copy is missing or damaged, or another
    restore or snapshot of the folder is still running after `wait` seconds. Raises
    OSError if the folder can't be created, and OSError or sqlite3.Error if the vault
    fails. If the folder was gone, it still is in all of these cases, unless something
    else has put files in it meanwhile.

    If this is stopped halfway, for example by a crash or a full disk, the folder exists
    and holds some of the files, so this can't be run again. Finish the job by asking
    only for files that are missing, which leaves alone what was put there since:

        now = vault.snapshot(vault.root(before_id))
        changes = compare(vault, before_id, now).changes
        missing = [c.old_path or c.path for c in changes if c.kind in ("deleted", "moved")]
        apply(vault, plan(vault, before_id, now, missing))

    The same steps bring back the rest when a damaged copy stops this: create the folder
    and leave the damaged files out of `missing`.
    """
    top = long_path(vault.root(before_id))
    with vault.hold(top, wait):
        return _bring_back(vault, before_id, top)


def _bring_back(vault: Vault, before_id: int, top: str) -> Report:
    try:
        os.lstat(top)
    except FileNotFoundError:
        pass
    else:
        raise VaultError("The folder still exists, so it can't be brought back as a whole.")
    parent = os.path.dirname(top)
    try:
        # The saved path had every link resolved, so any difference is a new link.
        if path_key(real_path(parent)) != path_key(parent):
            raise VaultError("A folder on the way is now a link to another place.")
    except FileNotFoundError as error:
        raise VaultError("The folder that held it is missing too.") from error
    entries = vault.entries(before_id)
    for sha256 in {entry.sha256 for entry in entries.values()}:
        assert sha256 is not None
        vault.check(sha256)

    make_folder(top, vault.folder_rules(before_id).get("") or "")
    try:
        empty = vault.snapshot(Path(top), EMPTY_NOTE)
        unknown = compare(vault, before_id, empty).unknown
        report = apply(vault, plan(vault, before_id, empty))
    except Exception:
        # `apply` raises only before the first write. This removes the folder only if it
        # is empty, so that the caller can try again.
        with suppress(OSError):
            os.rmdir(top)
        raise
    named = {result.path for result in report.results}
    left = [
        FileResult(path, "failed", unknown.get(path, "It could not be put back"))
        for path in sorted(entries)
        if path not in named
    ]
    return replace(report, results=[*report.results, *left])


def _open_root(vault: Vault, snapshot_id: int) -> str:
    top = long_path(vault.root(snapshot_id))
    if path_key(real_path(top)) != path_key(top):
        raise VaultError("The protected folder is now a link to another place.")
    return top


def _wanted(vault: Vault, before_id: int, after_id: int) -> list[_Want]:
    """Every write and then every removal, each sorted by path.

    Moves become a write and a removal, exactly as if they hadn't been matched. A name
    that changed only in letter case is one file on Windows, so it gets a write alone:
    removing the new name would delete the file that was just put back.
    """
    writes: list[_Want] = []
    removals: list[_Want] = []
    changes = compare(vault, before_id, after_id).changes
    lost = UNSAVED_REASON if _lost_sight_of(vault, before_id, after_id) else ""
    started_ns, note = vault.about(before_id)
    saved_files = {entry.file_id for entry in vault.entries(before_id).values()}

    def is_older(after: Entry) -> bool:
        # A file that is older than the task but new in this place was moved here from a
        # place that isn't saved, unless its ID shows that it was saved under another
        # name. Files that a restore put back don't count: Windows gives a file the old
        # date if one with its name was there seconds before.
        older = after.born_ns is not None and after.born_ns < started_ns
        return older and after.file_id not in saved_files and note != BEFORE_NOTE

    for change in changes:
        before, after = change.before, change.after
        same_file = before and after and path_key(before.path) == path_key(after.path)
        if before:
            in_place, moved_to = (after, None) if same_file else (None, after)
            # Another file may have been moved over this one. Many programs also save by
            # putting a new file in place, and Windows can give that one the old file's
            # creation date. But then its content was written during the task.
            replaced = same_file and after.file_id != before.file_id
            saved_by_program = after and (
                after.mtime_ns >= started_ns and after.born_ns == before.born_ns
            )
            foreign = replaced and not saved_by_program and is_older(after)
            reason = OLDER_REASON if foreign else ""
            swapped = replaced and after.file_id in saved_files
            writes.append(_Want("write", before, in_place, reason, moved_to, swapped))
        if after and not same_file:
            foreign = before is None and is_older(after)
            removals.append(_Want("remove", after, after, OLDER_REASON if foreign else lost))
    return [
        *sorted(writes, key=lambda want: want.entry.path),
        *sorted(removals, key=lambda want: want.entry.path),
    ]


def _lost_sight_of(vault: Vault, before_id: int, after_id: int) -> bool:
    """Whether something that couldn't be compared was there before and isn't after.

    If the task moved it, it now looks like a file that the task created, although it is
    the user's own and there is no old place to put it back in.
    """
    _, same_name = by_key(vault.entries(before_id).values())
    after = vault.entries(after_id)
    left_out = {path_key(path): why for path, why in vault.skipped(after_id).items()}
    # Two such files share one key, so each must be there under its exact name.
    if any(path not in after and not why_left_out(path_key(path), left_out) for path in same_name):
        return True
    there = {path_key(path) for path in after} | left_out.keys()
    there |= _on_the_way_to(there)
    return any(
        key not in there and not why_left_out(key, left_out)
        for key in map(path_key, vault.skipped(before_id))
    )


def _judge(want: _Want, now: Entry | None) -> tuple[State, str]:
    """Compare what is at a path now with both snapshots. Dates don't count."""
    entry, after = want.entry, want.after
    if want.action == "remove":
        if now is None:
            return "done", "It is already gone"
        if now.sha256 != entry.sha256:
            return "conflict", "It was changed after the task"
        if want.unsure:
            return "conflict", want.unsure
        return "ready", ""

    if now is not None and now.sha256 == entry.sha256:
        renamed = after is not None and _name(after.path) != _name(entry.path)
        if renamed and _name(now.path) != _name(entry.path):
            return "ready", ""  # only the letter case of its name is left to put back
        if after is not None and not renamed and after.path != entry.path:
            return "done", (
                "The file is as it was. Only the letter case of a folder's name differs, "
                "and that is left alone"
            )
        return "done", "It is already as it was"
    if now is None:
        if after is None:
            return "ready", ""
        return "conflict", "It was deleted after the task"
    if after is None:
        return "conflict", "Another file was put in its place after the task"
    if now.sha256 != after.sha256:
        return "conflict", "It was changed after the task"
    if want.unsure:
        return "conflict", want.unsure
    return "ready", ""


def _judge_all(
    vault: Vault,
    point: int,
    wants: list[_Want],
    seen: dict[_Want, str | None],
    overwrite: set[str],
    results: dict[_Want, FileResult],
) -> dict[str, Entry]:
    """Judge every step by the restore point, and return its files by key.

    Steps that need no change, or may not be carried out, get their result here.
    """
    saved, same_name = by_key(vault.entries(point).values())
    reasons = vault.skipped(point) | dict.fromkeys(same_name, SAME_NAME_REASON)
    not_saved = {path_key(path): reason for path, reason in reasons.items()}
    for want in wants:
        path = want.entry.path
        if why := why_left_out(want.key, not_saved):
            results[want] = FileResult(path, "failed", f"It could not be saved first. {why}")
            continue
        now = saved.get(want.key)
        state, reason = _judge(want, now)
        if state == "done":
            results[want] = FileResult(path, "already", reason)
        elif state == "conflict" and want.key not in overwrite:
            results[want] = FileResult(path, "skipped", reason)
        elif state == "conflict" and seen[want] != (now.sha256 if now else None):
            # The user said yes to another version than this one.
            results[want] = FileResult(path, "skipped", CHANGED_REASON)
    return saved


def _on_the_way_to(keys: Iterable[str]) -> set[str]:
    return {above for key in keys for above in folders_above(key)}


def _in_the_way(key: str, others: set[str], above_others: set[str]) -> bool:
    """Whether `key` is above or below one of `others`, as when a file has become a
    folder. `above_others` is their `_on_the_way_to`."""
    return key in above_others or any(above in others for above in folders_above(key))


def _any_holds(top: str, paths: list[str], sha256: str | None) -> bool:
    """Whether at least one of the files at `paths` holds this content right now."""
    for path in paths:
        with suppress(*FILE_TROUBLE):
            now = _look(top, path)
            if now is not None and now.sha256 == sha256:
                return True
    return False


def _rules_for(want: _Want, saved: Mapping[str, Entry]) -> str | None:
    """The access rules for a file that is put back, or None if they are unknown. Rules
    that somebody gave the file itself after the task are newer work, so they stay. In
    every other case the file never gets more open than it was saved."""
    if want.moved_to:
        moved = saved.get(path_key(want.moved_to.path))
        if moved and moved.rules is not None and moved.rules != want.moved_to.rules:
            if _rules_set_by_hand(moved, want.moved_to) or _no_more_open(moved, want.entry):
                return moved.rules
    here = saved.get(want.key)
    if here is None or here.rules is None:
        return want.entry.rules
    if want.after is None:  # the task had left no file here, so this one is newer
        newer = os.name == "nt" and has_own_rules(here.rules)
    else:
        # Somebody may have made it private during the task. If the task made it more
        # open, that is undone.
        newer = _rules_set_by_hand(here, want.after) or (
            not want.swapped and _no_more_open(here, want.entry)
        )
    return here.rules if newer else want.entry.rules


def _rules_set_by_hand(now: Entry, then: Entry) -> bool:
    """Whether somebody gave this file other rules since. A program that saves by putting
    a new file in place loses the old file's rules, but nobody chose that. If the new file
    has rules of its own, somebody did."""
    assert now.rules is not None
    if then.rules is None or not own_rules_differ(now.rules, then.rules):
        return False
    return now.file_id == then.file_id or (os.name == "nt" and has_own_rules(now.rules))


def _no_more_open(now: Entry, wanted: Entry) -> bool:
    if now.rules is None or wanted.rules is None:
        return False
    return not lets_in_more(now.rules, wanted.rules)


def _put_back(
    vault: Vault,
    top: str,
    want: _Want,
    saved: Mapping[str, Entry],
    folder_rules: Mapping[str, str | None],
) -> str:
    """Write one file and return a remark for the user, usually "".

    Until the last moment only a temporary file is written, so any failure before that
    leaves the user's file as it was.
    """
    entry = want.entry
    assert entry.sha256 is not None
    goal = _walk(top, entry.path)
    remark = _make_folders(top, entry.path, folder_rules)
    temp = os.path.join(os.path.dirname(goal), f".revocamen-{uuid4().hex}.tmp")
    try:
        # The file may have been open to fewer people than its folder is.
        vault.copy_to(
            entry.sha256, Path(temp), rules_from=Path(goal), rules=_rules_for(want, saved)
        )
        # An odd date must not keep the content from coming back. It is checked below.
        with suppress(OSError, OverflowError):
            os.utime(temp, ns=(time.time_ns(), entry.mtime_ns))
        if read_once(temp)[0] != entry.sha256:
            raise _LeftAlone("The new copy did not read back correctly, so it was not used")
        _place(top, entry.path, temp, saved.get(want.key))
    finally:
        with suppress(OSError):
            os.unlink(temp)

    # The file has changed by now, so no message from here on may sound as if it hadn't.
    try:
        now = _look(top, entry.path)
        if now is not None and _name(now.path) != _name(entry.path):
            os.rename(goal, goal)  # on Windows this sets the letter case that is given
            now = _look(top, entry.path)
    except FILE_TROUBLE as error:
        raise _LeftAlone(
            "The saved version was put in place, but could not be read back to check it. "
            + _reason(error)
        ) from error
    if now is None or now.sha256 != entry.sha256:
        raise _LeftAlone("It was written, but did not read back correctly")
    if _name(now.path) != _name(entry.path):
        return "The content is back, but not the letter case of its name"
    if now.mtime_ns != entry.mtime_ns:
        return "The content is back, but its old date could not be set"
    if entry.rules is None:
        return "The content is back, but its own access rules were never saved"
    return remark


def _place(top: str, path: str, temp: str, saved: Entry | None) -> None:
    """Move a finished temporary file to its place, if that still holds `saved`."""
    goal = _walk(top, path)
    for attempt in range(TRIES):
        _check_unchanged(top, path, saved)
        try:
            if saved is None:
                # On Windows this refuses to replace a file that appeared just now.
                os.rename(temp, goal)
            else:
                os.replace(temp, goal)
            return
        except FileExistsError as error:
            raise _LeftAlone(CHANGED_REASON, "skipped") from error
        except PermissionError:
            # Often a virus scanner that is done a moment later.
            if attempt == TRIES - 1:
                raise
        time.sleep(RETRY_DELAY)


def _take_away(top: str, path: str, saved: Entry | None) -> None:
    """Remove one file, if it still holds `saved`, which the vault has a copy of."""
    if saved is None:
        raise _LeftAlone("It was not saved first")
    goal = _walk(top, path)
    for attempt in range(TRIES):
        _check_unchanged(top, path, saved)
        try:
            os.unlink(goal)
            break
        except PermissionError:
            if attempt == TRIES - 1:
                raise
        time.sleep(RETRY_DELAY)
    if os.path.lexists(goal):
        raise _LeftAlone("It could not be removed")


def _take_away_folders(
    vault: Vault,
    plan: Plan,
    point: int,
    made_until: int | None,
    top: str,
    gone: Iterable[str],
    removed: list[str],
) -> None:
    """Remove the folders that held the files in `gone`, if the task made them and nothing
    is left in them. Adds the path of each to `removed`.

    A folder stays if it was there before the task, or if its creation date doesn't show
    that it was made during it. Older snapshots don't list empty folders, and a new one can
    be missing if it was made while the snapshot ran.
    """
    listed = vault.folder_rules(plan.before_id)
    if "" not in listed.values() and os.name == "nt":
        return  # from before version 1.0, so an empty folder may be missing in it
    before, _ = vault.about(plan.before_id)
    after, _ = vault.about(plan.after_id)
    if made_until is not None:
        after = min(after, made_until)
    # Taking this undo back couldn't give such a folder its rules again.
    unreadable = {path_key(p) for p, rules in vault.folder_rules(point).items() if rules is None}
    known = {path_key(path) for path in vault.entries(plan.before_id)}
    known |= {path_key(path) for path in vault.skipped(plan.before_id)}
    known |= {path_key(path) for path in listed}
    known |= _on_the_way_to(known)

    above: dict[str, str] = {}  # key -> path
    for path in gone:
        while path := path.rpartition("/")[0]:
            above[path_key(path)] = path
    # The longest first, so that a folder is empty before the one that holds it is tried.
    for key, path in sorted(above.items(), key=lambda item: len(item[0]), reverse=True):
        if key in known or key in unreadable:
            continue
        with suppress(*FILE_TROUBLE):
            folder = _walk(top, path)  # checks every folder above it
            info = os.lstat(folder)
            if is_link(info) or not stat.S_ISDIR(info.st_mode):
                continue
            if path_key(os.path.realpath(folder, strict=True)) != path_key(folder):
                continue
            born = getattr(info, "st_birthtime_ns", None)
            if born is None or not before <= born <= after:
                continue
            os.rmdir(folder)  # refuses if anything at all is in it
            removed.append(path)


def _check_unchanged(top: str, path: str, saved: Entry | None) -> None:
    now = _look(top, path)
    if (now and now.sha256) != (saved and saved.sha256):
        raise _LeftAlone(CHANGED_REASON, "skipped")
    # Windows refuses to replace such a file. Other systems don't, so ask first.
    if now is not None and not os.lstat(_walk(top, path)).st_mode & stat.S_IWRITE:
        raise _LeftAlone("It is read-only")


def _look(top: str, path: str) -> Entry | None:
    """Read the file at `path` as it is now, or return None if there is none.

    The path in the answer has the letter case that is on the disk. Raises one of
    FILE_TROUBLE for anything that isn't a readable, normal file inside the folder.
    """
    goal = _walk(top, path)
    try:
        info = os.lstat(goal)
    except FileNotFoundError:
        return None
    if is_link(info):
        raise _LeftAlone(LINK_REASON)
    if stat.S_ISDIR(info.st_mode):
        raise _Swapped("A folder has taken its place")
    if not stat.S_ISREG(info.st_mode):
        raise _LeftAlone("It is not a normal file")
    if is_cloud_only(info):
        raise _LeftAlone(CLOUD_REASON)
    real = os.path.realpath(goal, strict=True)
    if path_key(real) != path_key(goal):
        # "LONGNA~1.TXT" also opens "Long name.txt", which is somebody else's file.
        raise _LeftAlone("Its name leads to another file")
    sha256, info = read_once(goal)
    folder = path.rpartition("/")[0]
    name = os.path.basename(real)
    return Entry(
        f"{folder}/{name}" if folder else name, info.st_size, info.st_mtime_ns, sha256
    )


def _walk(top: str, path: str) -> str:
    """Return the full path after checking every folder on the way that exists.

    Raises _LeftAlone if one is a link or the path leads out of the folder.
    """
    parts = path.split("/")
    # A colon would reach another drive or a hidden stream, a backslash another folder.
    forbidden = "\\:" if os.name == "nt" else ""
    if any(part in ("", ".", "..") or set(part) & set(forbidden) for part in parts):
        raise _LeftAlone("Its path is not one inside the protected folder")
    folder = top
    for part in parts[:-1]:
        below = os.path.join(folder, part)
        try:
            info = os.lstat(below)
        except FileNotFoundError:
            break
        if is_link(info):
            raise _LeftAlone("A folder on the way to it is a link to another place")
        if not stat.S_ISDIR(info.st_mode):
            raise _Swapped("A file has taken the place of its folder")
        folder = below
    if path_key(os.path.realpath(folder, strict=True)) != path_key(folder):
        raise _LeftAlone("Its folder leads to another place")
    return os.path.join(top, *parts)


def _make_folders(top: str, path: str, rules: Mapping[str, str | None]) -> str:
    """Create the missing folders on the way to `path` with their saved access rules, then
    check the way again. Returns a remark for the user, usually ""."""
    remark = ""
    done = ""
    for part in path.split("/")[:-1]:
        done = f"{done}/{part}" if done else part
        folder = os.path.join(top, *done.split("/"))
        if os.path.lexists(folder):
            continue
        own = rules.get(path_key(done), "")
        if own is None:
            remark = FOLDER_RULES_REASON
        with suppress(FileExistsError):
            make_folder(folder, own or "")
    _walk(top, path)
    return remark


def make_folder(folder: str, rules: str) -> None:
    """Create one folder and give it its rules while it is still empty. If that fails, the
    folder is taken away again: files put into it later would be open to too many."""
    os.mkdir(folder)
    try:
        if rules:
            set_rules(folder, rules)
    except Exception:
        with suppress(OSError):
            os.rmdir(folder)
        raise


def _name(path: str) -> str:
    return path.rpartition("/")[2]


def _is_disk_full(error: OSError) -> bool:
    return error.errno in FULL_ERRNO or getattr(error, "winerror", None) in FULL_WINERROR


def _reason(error: Exception) -> str:
    """A plain reason. System messages are left out, because they hold full paths."""
    if isinstance(error, FileChanged):
        return CHANGING_REASON
    if not isinstance(error, OSError):
        return str(error)
    if _is_disk_full(error):
        return "The disk is full"
    if isinstance(error, PermissionError):
        return "Another program has it open, or you don't have permission to change it"
    if isinstance(error, FileNotFoundError):
        return "It or its folder disappeared while it was being checked"
    return f"It could not be read or changed (error {error.errno})"
