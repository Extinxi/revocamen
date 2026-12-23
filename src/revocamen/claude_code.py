"""Adds our hooks to a Claude Code settings file, and takes them out again.

It must never change or lose any other setting, write to a file it doesn't fully
understand, or leave a half-written one.
"""

import json
import os
import re
import sys
import time
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from revocamen.hook import LIMITS
from revocamen.vault import keep_rules

# An entry is ours if this is one of its arguments.
MARK = "revocamen.hook"
HOOK_PROGRAM = "revocamen-hook.exe"
COPY_ENDING = ".before-revocamen"
EXTRA_SECONDS = 10  # how much later than the hook itself Claude Code gives up


class SettingsError(Exception):
    """The settings file was left alone. The message is safe to show."""


def hook_command(vault: Path) -> list[str]:
    """Return the command that runs our hook with this Python and the vault in `vault`, or
    with the installed program if this is that.

    See `revocamen.hook` for why -P is needed. Never fails.
    """
    if getattr(sys, "frozen", False):
        # The program ignores MARK. It is there so that the entry is known as ours.
        return [str(Path(sys.executable).with_name(HOOK_PROGRAM)), MARK, str(vault)]
    return [sys.executable, "-P", "-m", MARK, str(vault)]


def add_hooks(settings: Path, command: list[str]) -> bool:
    """Make Claude Code run `command` at both ends of a turn. Return whether the file
    was changed.

    `command` is a program and its arguments, normally from `hook_command`. An older
    entry of ours is replaced. The file is created if it is missing. Otherwise the old
    one is kept beside it, with COPY_ENDING added to its name.

    Raises SettingsError if the file isn't valid or changed meanwhile, VaultError if its
    access rules can't be kept, OSError if it can't be read or written, and ValueError if
    `command` lacks MARK. The settings are unchanged in all of these cases.
    """
    if MARK not in command[1:]:
        raise ValueError(f"The command must have {MARK} as one of its arguments.")
    file = os.path.realpath(settings)  # a link to the file stays a link
    raw = _read(file)
    data = _parse(raw or b"")
    hooks = dict(data.get("hooks", {}))
    for event in dict.fromkeys([*hooks, *LIMITS]):
        groups = hooks.get(event, [])
        wanted = [_group(event, command)] if event in LIMITS else []
        if [group for group in groups if _has_ours(group)] == wanted:
            continue
        hooks[event] = _others(groups) + wanted
        if not hooks[event]:
            del hooks[event]
    new = data | {"hooks": hooks}
    if new == data:
        return False
    if raw is None:
        os.makedirs(os.path.dirname(file), exist_ok=True)
    else:
        _replace(file + COPY_ENDING, raw, rules_from=file)
    _replace(file, _format(new, raw or b""), rules_from=file, expected=raw)
    return True


def connected(settings: Path, command: list[str]) -> bool:
    """Return whether the file has our entry for every event, with exactly `command`.

    Raises SettingsError if the file isn't valid and OSError if it can't be read.
    """
    hooks = _parse(_read(os.path.realpath(settings)) or b"").get("hooks", {})
    return all(_group(event, command) in hooks.get(event, []) for event in LIMITS)


def remove_hooks(settings: Path) -> bool:
    """Take our entries out again. Return whether the file was changed.

    If nothing else has changed since `add_hooks`, the file becomes exactly what it was,
    and the kept copy is removed. A file that only held our hooks is deleted.

    Raises SettingsError if the file isn't valid or changed meanwhile, VaultError if its
    access rules can't be kept, and OSError if it can't be read or written. The settings
    are unchanged in all of these cases.
    """
    file = os.path.realpath(settings)
    raw = _read(file)
    if raw is None:
        return False
    data = _parse(raw)
    if not any(_has_ours(group) for groups in data.get("hooks", {}).values() for group in groups):
        return False

    copy = _read(file + COPY_ENDING)
    old = None
    if copy is not None:
        with suppress(SettingsError):
            old = _parse(copy)
    left = _without_ours(data, _without_ours(old or {}, {}))
    if copy is not None and old is not None and _same(left, old):
        _replace(file, copy, rules_from=file, expected=raw)
        with suppress(OSError):
            os.unlink(file + COPY_ENDING)
    elif copy is None and not left:
        if _read(file) != raw:
            raise _changed_meanwhile()
        os.unlink(file)
    else:
        _replace(file, _format(left, raw), rules_from=file, expected=raw)
    return True


def _group(event: str, command: list[str]) -> dict:
    # With "args", Claude Code starts the program itself, so no shell has to read a path
    # with spaces in it.
    entry = {
        "type": "command",
        "command": command[0],
        "args": command[1:],
        "timeout": LIMITS[event] + EXTRA_SECONDS,
    }
    if event == "SessionStart":
        return {"matcher": "resume", "hooks": [entry]}
    return {"hooks": [entry]}


def _is_ours(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    arguments = entry.get("args")
    return isinstance(arguments, list) and MARK in arguments


def _has_ours(group: object) -> bool:
    if not isinstance(group, dict):
        return False
    entries = group.get("hooks")
    return isinstance(entries, list) and any(map(_is_ours, entries))


def _others(groups: list) -> list:
    """The groups without our entries. A group that held nothing else is dropped."""
    kept = []
    for group in groups:
        if _has_ours(group):
            entries = [entry for entry in group["hooks"] if not _is_ours(entry)]
            if not entries:
                continue
            group = group | {"hooks": entries}
        kept.append(group)
    return kept


def _without_ours(data: dict, before: dict) -> dict:
    """The settings without our entries. A list that becomes empty is dropped, unless it
    was already there in `before`."""
    if "hooks" not in data:
        return data
    hooks = {}
    for event, groups in data["hooks"].items():
        others = _others(groups)
        if others or not groups or event in before.get("hooks", {}):
            hooks[event] = others
    if not hooks and data["hooks"] and "hooks" not in before:
        return {name: value for name, value in data.items() if name != "hooks"}
    return data | {"hooks": hooks}


def _same(one: dict, other: dict) -> bool:
    return json.dumps(one) == json.dumps(other)  # unlike "==", this sees the order


def _read(file: str) -> bytes | None:
    try:
        with open(file, "rb") as source:
            return source.read()
    except FileNotFoundError:
        return None


def _parse(raw: bytes) -> dict:
    """Read the settings, or raise SettingsError. An empty file counts as no settings."""
    if not raw.strip():
        return {}
    try:
        data = json.loads(
            raw.decode("utf-8-sig"), object_pairs_hook=_once_each, parse_constant=_refuse
        )
    except (ValueError, RecursionError) as error:
        raise SettingsError(
            "The settings file is not valid JSON, or has a setting twice. "
            "It was left alone."
        ) from error
    hooks = data.get("hooks", {}) if isinstance(data, dict) else None
    if not isinstance(hooks, dict) or not all(isinstance(g, list) for g in hooks.values()):
        raise SettingsError(
            "The settings file is not built the way Claude Code expects. It was left alone."
        )
    return data


def _once_each(pairs: list[tuple[str, object]]) -> dict:
    # Python would keep only the last of two settings with the same name.
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a name is used twice")
    return found


def _refuse(constant: str) -> None:
    raise ValueError(f"{constant} is not JSON")


def _format(data: dict, like: bytes) -> bytes:
    """Write the settings with the indentation, line ends and so on of the file `like`."""
    found = re.search(rb'\n([ \t]+)"', like)
    indent: str | None = found[1].decode("ascii") if found else "  "
    if like.strip() not in (b"", b"{}") and b"\n" not in like.strip():
        indent = None  # it was all on one line
    text = json.dumps(data, indent=indent, ensure_ascii=like.isascii() and bool(like.strip()))
    if not like.strip() or like.endswith(b"\n"):
        text += "\n"
    if b"\r\n" in like:
        text = text.replace("\n", "\r\n")
    mark = b"\xef\xbb\xbf" if like.startswith(b"\xef\xbb\xbf") else b""
    try:
        return mark + text.encode("utf-8")
    except UnicodeEncodeError as error:
        # Half a character, written as "\ud800". JSON allows it, but UTF-8 doesn't.
        raise SettingsError(
            "The settings file holds a character that can't be saved. It was left alone."
        ) from error


_ANYTHING = object()


def _replace(
    file: str, content: bytes, rules_from: str, expected: object = _ANYTHING
) -> None:
    """Put a finished file in place in one step, if the old one is still `expected`."""
    temp = f"{file}.{uuid4().hex}.tmp"
    try:
        with open(temp, "xb") as out:
            # Settings can hold keys, so the new file gets the old one's access rules.
            keep_rules(rules_from, temp)
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        for attempt in range(5):
            if expected is not _ANYTHING and _read(file) != expected:
                raise _changed_meanwhile()
            try:
                os.replace(temp, file)
                return
            except PermissionError:
                # Windows refuses while another program has the file open.
                if attempt == 4:
                    raise
            time.sleep(0.1)
    finally:
        with suppress(OSError):
            os.unlink(temp)


def _changed_meanwhile() -> SettingsError:
    return SettingsError(
        "Another program changed the settings file just now. It was left alone. Try again."
    )
