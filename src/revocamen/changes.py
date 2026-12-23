"""Compares two snapshots of a folder: what was created, edited, deleted or moved.

It must never call a file deleted, or changed in any other way, when one of the
snapshots doesn't say what happened to it. It only reads the vault's lists, never the
folder itself.
"""

import os
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Literal

from revocamen.scan import Entry
from revocamen.vault import Vault, VaultError

SAME_NAME_REASON = "Another file here has the same name apart from letter case"


@dataclass(frozen=True)
class Change:
    """One difference between two snapshots."""

    kind: Literal["created", "edited", "deleted", "moved"]
    path: str  # where the file is now, or where it was if deleted
    old_path: str | None  # only for "moved"
    before: Entry | None
    after: Entry | None


@dataclass(frozen=True)
class ChangeSet:
    """All differences, sorted by path, and the paths that can't be compared."""

    changes: list[Change]
    unknown: dict[str, str]  # path -> why we can't tell


def compare(vault: Vault, before_id: int, after_id: int) -> ChangeSet:
    """Return what changed from one snapshot to the other.

    A path that either snapshot skipped, or that lies below a skipped folder, is listed
    under `unknown` and nowhere else. A file whose content is the same and only its date
    differs is not a change. A new name that differs only in letter case is a move, or
    an edit if the content changed too.

    Raises VaultError if a snapshot doesn't exist or they are of different folders.
    """
    if path_key(str(vault.root(before_id))) != path_key(str(vault.root(after_id))):
        raise VaultError("The two snapshots are of different folders.")

    unknown: dict[str, str] = {}
    left_out: dict[str, str] = {}
    sides: list[dict[str, Entry]] = []
    for snapshot_id in (before_id, after_id):
        entries, same_name = by_key(vault.entries(snapshot_id).values())
        sides.append(entries)
        reasons = vault.skipped(snapshot_id) | dict.fromkeys(same_name, SAME_NAME_REASON)
        unknown |= reasons
        left_out |= {path_key(path): reason for path, reason in reasons.items()}
    for entries in sides:
        for key, entry in list(entries.items()):
            if reason := why_left_out(key, left_out):
                unknown.setdefault(entry.path, reason)
                del entries[key]

    before, after = sides
    changes: list[Change] = []
    deleted: list[Entry] = []
    created: list[Entry] = []
    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if old is None:
            assert new is not None
            created.append(new)
        elif new is None:
            deleted.append(old)
        elif old.sha256 != new.sha256:
            changes.append(Change("edited", new.path, None, old, new))
        elif old.path != new.path:
            changes.append(Change("moved", new.path, old.path, old, new))

    pairs = _pair_moves(deleted, created)
    changes += [Change("moved", new.path, old.path, old, new) for old, new in pairs]
    moved = {entry.path for pair in pairs for entry in pair}
    changes += [
        Change("deleted", old.path, None, old, None) for old in deleted if old.path not in moved
    ]
    changes += [
        Change("created", new.path, None, None, new) for new in created if new.path not in moved
    ]
    changes.sort(key=lambda change: change.path)
    return ChangeSet(changes, unknown)


def path_key(path: str) -> str:
    """Return a form of `path` that is equal for two names of the same file.

    On Windows, letter case and the direction of slashes don't matter. Never fails.
    """
    return os.path.normcase(path)


def folders_above(key: str) -> Iterator[str]:
    """Yield the key of each folder above `key`, nearest first. Never fails."""
    while (cut := key.rfind(os.sep)) > 0:
        key = key[:cut]
        yield key


def by_key(entries: Iterable[Entry]) -> tuple[dict[str, Entry], list[str]]:
    """Return the entries by key, and every path that shares its key with another.

    Windows can hold such files, for example in folders made by WSL. Nothing that
    changes files may pick one of them. Never fails.
    """
    groups: dict[str, list[Entry]] = {}
    for entry in entries:
        groups.setdefault(path_key(entry.path), []).append(entry)
    same_name = [e.path for group in groups.values() if len(group) > 1 for e in group]
    return {key: group[0] for key, group in groups.items()}, same_name


def why_left_out(key: str, left_out: Mapping[str, str]) -> str:
    """Return why `key` or a folder above it was left out, or "" if it wasn't.

    `left_out` holds reasons by key. Never fails.
    """
    for place in (key, *folders_above(key)):
        if place in left_out:
            return left_out[place]
    return ""


def _pair_moves(deleted: list[Entry], created: list[Entry]) -> list[tuple[Entry, Entry]]:
    """Match files that disappeared with files that appeared with the same content.

    Files that kept their name are matched first, then the rest in order of path, so
    the answer is always the same. A wrong match only affects the wording: `restore`
    treats both paths the same way whether or not they are matched.
    """
    old_left = sorted(deleted, key=lambda entry: entry.path)
    new_left = sorted(created, key=lambda entry: entry.path)
    pairs: list[tuple[Entry, Entry]] = []
    for need_same_name in (True, False):
        waiting: dict[tuple[str | None, str], list[Entry]] = {}

        def label(entry: Entry, named: bool = need_same_name) -> tuple[str | None, str]:
            return entry.sha256, path_key(entry.path.rpartition("/")[2]) if named else ""

        for new in reversed(new_left):  # reversed, because pop() takes the last one
            waiting.setdefault(label(new), []).append(new)
        for old in old_left:
            # All empty files are alike, so another name says nothing about a move.
            if not need_same_name and old.size == 0:
                continue
            if found := waiting.get(label(old)):
                pairs.append((old, found.pop()))
        taken = {entry.path for pair in pairs for entry in pair}
        old_left = [entry for entry in old_left if entry.path not in taken]
        new_left = [entry for entry in new_left if entry.path not in taken]
    return pairs
