"""How much room the saved copies take, and removing old ones.

This is the only part of Revocamen that deletes copies. It must never run by itself,
remove more than the person was shown, or remove a content that a snapshot still uses.
The list is changed first and the files afterwards, so being stopped leaves files too
many and never too few.
"""

import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass

from revocamen.changes import path_key
from revocamen.restore import EMPTY_NOTE, RESTORE_NOTES
from revocamen.tasks import Tasks
from revocamen.vault import Vault, VaultError

DAY_NS = 24 * 3600 * 1_000_000_000
KEEP_NEWEST = 2  # snapshots of each folder that always stay
KEEP_RESTORES_NS = 30 * DAY_NS  # so that an undo can be undone for this long

TOO_RECENT = "Copies from the last 24 hours always stay. Choose an earlier date."


@dataclass(frozen=True)
class CleanUp:
    """What a clean-up would remove. Nothing has happened yet."""

    before_ns: int
    snapshots: tuple[int, ...]
    frees: int  # bytes
    kept: int  # snapshots from before the date that stay all the same
    newest_ns: int | None  # date of the newest one that would go, so that a wrong clock shows


def plan_clean_up(vault: Vault, tasks: Tasks, before_ns: int) -> CleanUp:
    """Return what would go if everything from before `before_ns` was removed.

    These stay whatever their date: the two newest snapshots of each folder, the two newest
    that weren't made by a restore, those of a
    task that hasn't ended or that ran past the date, and those of a restore from the
    last 30 days.

    Raises VaultError if the date is less than 24 hours ago.
    """
    going, kept = _choose(vault, tasks, before_ns)
    dates = [started_ns for snapshot_id, _, started_ns, _ in vault.snapshots()
             if snapshot_id in going]  # fmt: skip
    return CleanUp(
        before_ns, tuple(sorted(going)), vault.only_used_by(going), kept, max(dates, default=None)
    )


def clean_up(
    vault: Vault,
    tasks: Tasks,
    plan: CleanUp,
    progress: Callable[[int], object] = lambda _: None,
) -> int:
    """Remove what `plan` lists for good, and return how many bytes came free.

    What must stay is worked out again first, so a snapshot that is needed by now stays.
    Contents that nothing uses, such as those of a snapshot that was stopped, go too.
    `progress` gets the number of bytes so far. What it raises passes through, and stops
    the work at a safe point. The next clean-up then removes the rest.

    Raises VaultError if a restore or snapshot runs for more than a minute.
    """
    with vault.hold_all():
        going, _ = _choose(vault, tasks, plan.before_ns)
        vault.forget(going & set(plan.snapshots))
    freed = 0
    for step in vault.sweep():
        freed += step
        progress(freed)
    return freed


def remove_everything(vault: Vault) -> None:
    """Delete every saved copy and list, for good. Only for when Revocamen is removed.

    Files in the folder that the vault didn't make stay, and so does the folder then.

    Raises VaultError if a restore or snapshot runs for more than a minute, or a copy is in
    use by another program, and OSError if a list is. It can then be run again.
    """
    with vault.hold_all():
        vault.delete_all()


def _choose(vault: Vault, tasks: Tasks, before_ns: int) -> tuple[set[int], int]:
    now = time.time_ns()
    # A snapshot can be used again by a new task, which then gives it a new date. So one
    # that is older than this isn't being picked up at this moment.
    if before_ns > now - DAY_NS:
        raise VaultError(TOO_RECENT)
    needed = tasks.snapshots_in_use(before_ns)
    by_folder = defaultdict(list)
    by_tasks = defaultdict(list)
    latest: dict[bytes, int] = defaultdict(int)
    old: set[int] = set()
    for snapshot_id, root, started_ns, note in vault.snapshots():
        folder = path_key(str(root))
        by_folder[folder].append(snapshot_id)
        if note not in RESTORE_NOTES:
            by_tasks[folder].append(snapshot_id)
        # A later snapshot can't be older than an earlier one, so then the clock was slow.
        # A date in the future says nothing about the ones after it.
        if started_ns <= now:
            started_ns = latest[folder] = max(started_ns, latest[folder])
        if note in RESTORE_NOTES and started_ns > now - KEEP_RESTORES_NS:
            needed.add(snapshot_id)
            if note == EMPTY_NOTE:
                # The copy that a folder was brought back from, which is the one before this,
                # and the last from a task. Bringing it back may have stopped halfway, and
                # tasks may have made newer copies of the half folder since.
                needed.update(by_folder[folder][-2:-1] + by_tasks[folder][-1:])
        if started_ns < before_ns:
            old.add(snapshot_id)
    # A restore that stopped halfway leaves copies of a folder that isn't whole. Those must
    # not push out the last whole one.
    for snapshot_ids in [*by_folder.values(), *by_tasks.values()]:
        needed.update(snapshot_ids[-KEEP_NEWEST:])
    return old - needed, len(old & needed)
