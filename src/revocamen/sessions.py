"""Reads Claude Code's own logs, to tell which task changed a file and what a short request
such as "continue" points back to.

It must never write to a log, keep or pass on what is in one beyond what its functions
return, or fail because of one. The form of the logs is Claude Code's own business and can
change. What isn't understood counts as not known, and a change whose origin isn't known
is judged as usual.
"""

import json
import os
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from revocamen.asked import assignment
from revocamen.changes import Change
from revocamen.check import may_start_by_itself
from revocamen.describe import cut, is_secret_file
from revocamen.scan import plain_path, real_path

BLOCK = 1 << 20
MOST_BYTES = 150_000_000  # of one log; more than that is not known
SLACK_NS = 3600 * 1_000_000_000  # lines can be out of order, in real logs by some minutes
SHORT = 400  # characters; a longer request says enough by itself
EARLIER_CHARS = 1_200  # of one earlier message
LOOK_BACK_BYTES = 5_000_000

# Around a path that ends here. Without the first, any sentence with the word would count.
_BEFORE_A_NAME = (
    r"""(?:["'`=]|(?:\b(?:cd|pushd|rm|rmdir|del|mv|move|cp|copy|git|remove-item|move-item"""
    r"""|copy-item)|\s--?[a-z][\w-]*)(?:\s+--?[\w-]+)*\s+)"""
)
_AFTER_A_PATH = r"""(?=[\\/]?(?:["'`\s;&|)*,]|$))"""

# Reports from Claude's own helpers and other sessions, and automatic events. If they counted
# as requests, a helper could excuse what nobody asked for by telling about it.
_NOT_A_REQUEST = re.compile(
    r"\s*(?:<(?:agent-message|ci-monitor-event|cross-session-message|side-sessions-event"
    r"|system-reminder|task-notification|teammate-message)[\s>]|\[SYSTEM NOTIFICATION)"
)

_ID = re.compile(r"[\w-]{1,100}")
_EDITS = {"Edit": "file_path", "MultiEdit": "file_path", "Write": "file_path",
          "NotebookEdit": "notebook_path"}  # fmt: skip
# Tools that change no file on the PC. Any other one may have changed anything.
_HARMLESS = {
    "Read", "Grep", "Glob", "LS", "WebSearch", "WebFetch", "TodoWrite", "TodoRead", "TaskCreate",
    "TaskGet", "TaskList", "TaskUpdate", "ToolSearch", "AskUserQuestion", "EnterPlanMode",
    "ExitPlanMode", "BashOutput", "TaskOutput",
}  # fmt: skip

BY_ANOTHER = "Another Claude task that ran at the same time changed this file."
PROBABLY_ANOTHER = (
    "It is probably from another Claude task that ran at the same time and worked in this folder."
)
NOT_BY_CLAUDE = "Claude didn't change this in the task. It came from you or another program."


@dataclass
class Work:
    """What one session did during a time, as far as its log says."""

    changed: set[str] = field(default_factory=set)  # keys of files it certainly wrote
    deleted: set[str] = field(default_factory=set)
    words: set[str] = field(default_factory=set)  # names in its commands and folders
    text: str = ""  # the same as one text, for names with a space
    # Whether it used something that can change files without saying which.
    anything: bool = False
    # What the person sent while it was working, in order. No hook reports these.
    added: list[str] = field(default_factory=list)
    _whole: dict[tuple[str, str], bool] = field(default_factory=dict)  # answers of `took_whole`

    def names(self, name: str) -> bool:
        """Whether its commands, folders or files name this file or folder."""
        return name in (self.text if " " in name else self.words)

    def took_whole(self, name: str, above: str) -> bool:
        """Whether it named this folder for itself and not only on the way to something in
        it. A command such as `git -C shop pull` can change anything in there. `above` is
        the folder that it is in, so that another one with the same name doesn't count."""
        if (name, above) not in self._whole:
            before = rf"(?:{_BEFORE_A_NAME}|(?<![\w.\-]){re.escape(above)}[\\/]+)"
            found = re.search(f"{before}{re.escape(name)}{_AFTER_A_PATH}", self.text)
            self._whole[name, above] = found is not None
        return self._whole[name, above]


def read_work(
    logs: Path, session: str, since_ns: int, until_ns: int, keys: Iterable[str] = ()
) -> Work | None:
    """Return what a session did between two moments, or None if that isn't known.

    `logs` is Claude Code's "projects" folder. With `keys`, the log must hold those
    requests, or it isn't the right one or not complete.
    """
    log = _find(logs, session)
    if log is None:
        return None
    work, missing = Work(), set(keys)
    texts: list[str] = []
    added: list[str] = []
    try:
        files = [log, *(log.with_suffix("") / "subagents").rglob("*.jsonl")]
        for file in files:
            if file != log and file.stat().st_mtime_ns < since_ns:
                continue
            for line in _lines(file, since_ns - SLACK_NS, MOST_BYTES):
                if line.get("type") == "user" and _said(line):  # not the answer to a tool
                    missing.discard(line.get("promptId"))
                if since_ns <= _time(line) <= until_ns:
                    _add(work, texts, line)
                    if file == log and (text := _sent_meanwhile(line)):
                        added.append(text)
    except (OSError, ValueError):
        return None
    if missing:
        return None
    work.added = list(dict.fromkeys(reversed(added)))  # the log was read from its end
    work.text = "\n".join(texts)
    work.words = _words(work.text)
    # Protected folders are known by their real place, and a log can name a way there.
    work.changed |= {_real_key(path) for path in work.changed}
    work.deleted |= {_real_key(path) for path in work.deleted}
    return work


def _words(text: str) -> set[str]:
    found = set(re.findall(r"[\w.\-]+", text))
    return found | {word.rstrip(".") for word in found}  # at the end of a sentence


def from_elsewhere(
    changes: Sequence[tuple[Path, Change]], own: Work | None, others: Sequence[Work]
) -> list[str]:
    """Return for each change why it isn't from the task that did `own`, or "" if it may be.

    A change comes with its protected folder. `others` did the tasks at the same time.
    A deletion, or a file that can start by itself, is only ever put down to somebody else
    if a log says so.
    """
    if own is None:
        return ["" for _ in changes]
    return [_elsewhere(folder, change, own, others) for folder, change in changes]


def _elsewhere(folder: Path, change: Change, own: Work, others: Sequence[Work]) -> str:
    keys = {_key(folder / path) for path in (change.path, change.old_path) if path}
    if keys & (own.changed | own.deleted):
        return ""
    names = change.path.lower().split("/")
    mine = _closest(own, names)
    if any(keys & (o.deleted if change.kind == "deleted" else o.changed) for o in others):
        # If a command of this task names the same file, both may have changed it.
        return "" if own.anything and mine == len(names) else BY_ANOTHER
    emptied = change.after is not None and change.after.size == 0
    if change.kind in ("deleted", "moved") or emptied:
        return ""
    if is_secret_file(change.path) or may_start_by_itself(change.path):
        return ""
    if not own.anything:
        return NOT_BY_CLAUDE
    # Who has named a folder or file closest to this one? The task itself wins a draw, and
    # also if it worked on a whole folder around it.
    above = [folder.name.lower(), *names]
    if any(own.took_whole(name, above[n]) for n, name in enumerate(names[:mine])):
        return ""
    if any(_closest(other, names) > mine for other in others):
        return PROBABLY_ANOTHER
    return ""


def _closest(work: Work, names: Sequence[str]) -> int:
    """How many parts of a path a session named, from the top. A common name such as
    index.html says nothing without the folders above it."""
    for n, name in enumerate(names):
        if not work.names(name):
            return n
    return len(names)


def earlier(logs: Path, session: str, key: str, request: str) -> str:
    """Return the messages that a short request may point back to, or "".

    These are the last answer before it and the request before that. Never raises.
    """
    if len(request) > SHORT or not key or (log := _find(logs, session)) is None:
        return ""
    found, answer = False, ""
    try:
        for line in _lines(log, 0, LOOK_BACK_BYTES, partly=True):
            if any(line.get(mark) for mark in ("isSidechain", "isMeta", "isCompactSummary")):
                continue
            if line.get("promptId") == key:
                found = True
            elif not found:
                continue
            elif line.get("type") == "assistant":
                answer = answer or _said(line)
            elif line.get("type") == "user" and (before := _said(line)):
                parts = [("The person said:", assignment([before])), ("The assistant answered:", answer)]
                return "\n\n".join(
                    f"{who}\n{_ends(text)}" for who, text in parts if text
                )
    except (OSError, ValueError):
        pass
    return ""


def _ends(text: str) -> str:
    """The end of an answer usually holds the question or the plan, so it stays."""
    if len(text) <= EARLIER_CHARS:
        return text
    return f"{cut(text, EARLIER_CHARS // 3)}\n{text[-EARLIER_CHARS * 2 // 3 :]}"


# --- Reading a log


def _find(logs: Path, session: str) -> Path | None:
    if not _ID.fullmatch(session):  # it becomes part of a path
        return None
    try:
        return next(logs.glob(f"*/{session}.jsonl"), None)
    except OSError:
        return None


def _lines(
    file: Path, since_ns: int, most: int, partly: bool = False
) -> Iterator[dict[str, Any]]:
    """Yield the lines of a log from the last one back, until one from before `since_ns`.

    Logs can be very large, and what is needed is near the end. Raises ValueError if
    that takes more than `most` bytes, unless `partly` allows it.
    """
    with open(file, "rb") as log:
        place = log.seek(0, os.SEEK_END)
        read, pieces = 0, []  # of a line whose start hasn't been read yet, last one first
        while place > 0:
            size = min(BLOCK, place)
            place -= size
            read += size
            if read > most:
                if partly:
                    return
                raise ValueError("The log is too long.")
            log.seek(place)
            first, *rest = log.read(size).split(b"\n")
            if rest:
                pieces.append(rest.pop())
                yielded = [b"".join(reversed(pieces)), *reversed(rest)]
                pieces = [first]
            else:
                pieces.append(first)
                yielded = []
            if place == 0:
                yielded.append(b"".join(reversed(pieces)))
            for raw in yielded:
                line = _parsed(raw)
                if line is None:
                    continue
                if 0 < _time(line) < since_ns:
                    return
                yield line


def _parsed(raw: bytes) -> dict[str, Any] | None:
    try:
        line = json.loads(raw)
    except (ValueError, RecursionError):
        return None  # empty, or still being written
    return line if isinstance(line, dict) else None


def _time(line: dict[str, Any]) -> int:
    """When a line was written, or 0 if it doesn't say."""
    try:
        moment = datetime.fromisoformat(line["timestamp"])
    except (KeyError, TypeError, ValueError):
        return 0
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return int(moment.timestamp() * 1000) * 1_000_000


def _blocks(line: dict[str, Any]) -> list[dict[str, Any]]:
    message = line.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict)]


def _said(line: dict[str, Any]) -> str:
    """The words of a line. Empty for what tools were asked and answered."""
    texts = [block.get("text") for block in _blocks(line) if block.get("type") == "text"]
    return "\n".join(text for text in texts if isinstance(text, str)).strip()


def _sent_meanwhile(line: dict[str, Any]) -> str:
    """A message that reached the session while it was working, or "".

    Reports from helpers and background work come the same way, and ask for nothing.
    """
    sent = line.get("attachment")
    if not isinstance(sent, dict) or sent.get("type") != "queued_command":
        return ""
    if sent.get("commandMode") not in (None, "prompt"):
        return ""
    text = _said({"message": {"content": sent.get("prompt")}})
    return "" if _NOT_A_REQUEST.match(text) else text


def _add(work: Work, texts: list[str], line: dict[str, Any]) -> None:
    if isinstance(cwd := line.get("cwd"), str):
        if not texts or texts[-1] != cwd.lower():
            texts.append(cwd.lower())
    for block in _blocks(line):
        if block.get("type") != "tool_use":
            continue
        name = block.get("name")
        given = block.get("input")
        given = given if isinstance(given, dict) else {}
        if name in _EDITS:
            if isinstance(path := given.get(_EDITS[name]), str) and path:
                path = _from_folder(line, path)
                work.changed.add(_key(path))
                texts.append(path.lower())
            else:
                work.anything = True
        elif name not in _HARMLESS:
            work.anything = True
            # What a command or another tool was told, which can name files.
            texts += [text.lower() for text in given.values() if isinstance(text, str)]
    result = line.get("toolUseResult")
    written = result.get("bashEditDiff") if isinstance(result, dict) else None
    if isinstance(written, dict):
        # Only a part of what commands write is noted here, so its absence says nothing.
        for name, paths in (
            ("files", work.changed),
            ("changedFiles", work.changed),
            ("createdFiles", work.changed),
            ("deletedFiles", work.deleted),
        ):
            entries = written.get(name)
            for entry in entries if isinstance(entries, list) else []:
                path = entry.get("filePath") if isinstance(entry, dict) else entry
                if isinstance(path, str) and path:
                    paths.add(_key(_from_folder(line, path)))


def _from_folder(line: dict[str, Any], path: str) -> str:
    """The whole path. A few are relative to the folder that the session was in."""
    cwd = line.get("cwd")
    if re.match(r"[\\/]|[A-Za-z]:", path) or not isinstance(cwd, str):
        return path
    return f"{cwd}/{path}"


def _real_key(key: str) -> str:
    """The same place with links resolved, as far as it can be found."""
    if not re.match(r"[a-z]:/", key):
        return key  # not on a disk of this PC, and asking the network could take long
    folder, _, name = key.rpartition("/")
    try:
        return f"{_key(plain_path(real_path(f'{folder}/')))}/{name}".replace("//", "/")
    except (OSError, ValueError):
        return key


def _key(path: Path | str) -> str:
    text = str(path).replace("\\", "/").lower()
    text = text.removeprefix("//?/")
    # Git Bash writes C:\ as /c/.
    return re.sub(r"^/([a-z])/", r"\1:/", text)
