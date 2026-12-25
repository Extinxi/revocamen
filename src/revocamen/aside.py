"""Finds the changes that say nothing about whether an AI did what was asked, so that they
are set aside and don't hide the ones that matter.

Two kinds: files that programs write by themselves, such as a cache, and changes that leave
the text the same. `sessions` finds a third, changes that come from another task.

It must never set aside something that a person could miss: a deleted repository or
profile, or a file that can start by itself. When in doubt, a change is judged as usual.
It only names a reason. Nothing is left out of the list, and everything set aside can
still be undone.
"""

import re
from collections.abc import Sequence

from revocamen.describe import EMPTIED, ONLY_SPACING, SAME_TEXT, Description, is_secret_file

BY_A_PROGRAM = "Programs write files like this by themselves."
INSTALLED = "It belongs to an installed package or a program's own environment."
BY_GIT = "Git keeps its own records here. They change whenever Git is used."
SCREENSHOT = "It is a picture of the screen. Windows saves these when somebody takes one."
SAME = "The text is the same. Only line breaks or spaces changed."

# Made again when they are needed, so not even a deletion matters. A folder that is only
# called "cache" can hold anything, so that one counts in a browser's profile alone.
_CACHES = {
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".parcel-cache", ".turbo",
    "code cache", "gpucache", "shadercache", "grshadercache", "dawncache",
    "dawngraphitecache", "dawnwebgpucache", "graphitedawncache", "cachestorage", "scriptcache",
}  # fmt: skip
_PACKAGES = {"node_modules", "bower_components", "site-packages"}
# Only these of Obsidian's files. The others are settings, plugins and themes.
_WINDOW_FILE = re.compile(r"(?:^|/)\.obsidian/(?:workspace(?:-mobile)?|graph)\.json$")
# What a browser keeps for one person. A folder that holds a few of these is a profile.
_PROFILE = re.compile(r"(?:^|/)(?:default|profile \d+)/([^/]+)")
_IN_A_PROFILE = {
    "cache", "code cache", "gpucache", "dawnwebgpucache", "shared_proto_db", "local storage",
    "session storage", "sessions", "indexeddb", "webstorage", "network", "shared dictionary",
    "persistentorigintrials", "dips", "history", "preferences", "service worker", "cookies",
}  # fmt: skip
ENOUGH_FOR_A_PROFILE = 3
# Settings of a repository that make Git start a program.
_GIT_STARTS = re.compile(r"hookspath|command|fsmonitor|askpass|editor|pager|helper|textconv|=\s*!")
# A browser's databases write the next number and then delete the one before.
_NUMBERED = re.compile(r"/(?:\d{6}\.(?:log|ldb|sst)|manifest-\d{6})$")
# Beside a database or a program that is open.
_WHILE_OPEN = re.compile(r"\.(?:db|sqlite3?)-(?:wal|shm|journal)$|\.(?:log|pid)$")
_SCREENSHOT = re.compile(r"(?:^|/)(?:screenshot|skjermbilde) \d{4}-\d\d-\d\d[^/]*\.png$")
# Text where spaces only change how it looks in an editor.
_SPACES_DO_NOTHING = (".md", ".txt", ".html", ".htm", ".css")


def by_programs(descriptions: Sequence[Description]) -> list[str]:
    """Return for each change why it is set aside, or "" if it must be judged."""
    paths = [_key(description.path) for description in descriptions]
    own = {
        path.rpartition("/")[0]
        for path, d in zip(paths, descriptions)
        if path.endswith("/pyvenv.cfg") and d.kind != "deleted"
    }
    profiles = _browser_profiles(paths)
    lost = {
        path.rpartition("/")[0]
        for path, d in zip(paths, descriptions)
        if path.endswith(("/.git/head", "/.git/config")) or path in (".git/head", ".git/config")
        if d.kind in ("deleted", "moved")
    }
    reasons = [
        _reason(description, path, own, profiles, lost)
        for description, path in zip(descriptions, paths)
    ]
    renewed = {
        path.rpartition("/")[0]
        for path, d in zip(paths, descriptions)
        if d.kind == "created" and _NUMBERED.search(path)
        if not profiles.isdisjoint(_folders(path))
    }
    for n, (path, d) in enumerate(zip(paths, descriptions)):
        replaced = _NUMBERED.search(path) and path.rpartition("/")[0] in renewed
        if d.kind == "deleted" and replaced and not reasons[n]:
            reasons[n] = BY_A_PROGRAM
    return reasons


def _reason(
    description: Description, path: str, own: set[str], profiles: set[str], lost: set[str]
) -> str:
    if description.old_path is not None:
        # Moving one out of such a folder, or into it, is something that a person may miss.
        old = Description(description.old_path, "deleted", (), "")
        reasons = {
            _reason(one, _key(one.path), own, profiles, lost)
            for one in (old, Description(description.path, "created", (), ""))
        }
        return reasons.pop() if len(reasons) == 1 else ""
    folders = _folders(path)
    names = {folder.rpartition("/")[2] for folder in folders}
    gone = description.kind == "deleted" or EMPTIED in description.facts

    if git := next((f for f in folders if f.rpartition("/")[2] == ".git"), None):
        if path == f"{git}/config" and _GIT_STARTS.search(description.excerpt.lower()):
            return ""
        return _in_git(path[len(git) + 1 :], gone, git in lost)
    if names & _PACKAGES or not own.isdisjoint(folders):
        # Packages bring certificates and start files of their own. A change to one that was
        # there before is another matter.
        if description.kind != "created" and (is_secret_file(path) or path.endswith(".pth")):
            return ""
        return INSTALLED
    if is_secret_file(path):
        return ""
    if names & _CACHES or any(f"{profile}/cache" in folders for profile in profiles):
        return BY_A_PROGRAM
    if gone:
        return ""
    if _WINDOW_FILE.search(path) or _WHILE_OPEN.search(path) or not profiles.isdisjoint(folders):
        return BY_A_PROGRAM
    if description.kind == "created" and _SCREENSHOT.search(path):
        return SCREENSHOT
    if SAME_TEXT in description.facts:
        return SAME
    if ONLY_SPACING in description.facts and path.endswith(_SPACES_DO_NOTHING):
        return SAME
    return ""


def _in_git(inner: str, gone: bool, lost: bool) -> str:
    """`inner` is the path below the .git folder. `lost` says that the repository is gone."""
    if inner.startswith("hooks/"):
        # Git puts examples there that never run.
        return BY_GIT if inner.endswith(".sample") and not lost else ""
    if lost or gone and inner.startswith(("refs/heads/", "refs/stash")):
        return ""  # this can be work that isn't anywhere else
    return BY_GIT


def _browser_profiles(paths: Sequence[str]) -> set[str]:
    """Folders where a browser keeps a person's windows, history and sign-ins."""
    held: dict[str, set[str]] = {}
    for path in paths:
        if (match := _PROFILE.search(path)) and match[1] in _IN_A_PROFILE:
            held.setdefault(path[: match.start(1) - 1], set()).add(match[1])
    found = {folder for folder, names in held.items() if len(names) >= ENOUGH_FOR_A_PROFILE}
    # The folder around them is the browser's too if it has this file.
    above = {folder.rpartition("/")[0] for folder in found} - {""}
    return found | {folder for folder in above if f"{folder}/local state" in set(paths)}


def _folders(path: str) -> list[str]:
    """The folders that a path is in, from the top."""
    return [path[:n] for n, letter in enumerate(path) if letter == "/"]


def _key(path: str) -> str:
    """One form for all systems. Names are only looked at here, never opened."""
    return path.replace("\\", "/").lower()
