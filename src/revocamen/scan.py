"""Lists a protected folder, hashing only files that look changed.

It must never change a file, follow a link out of the folder, download a file from the
cloud, or leave something out without listing it under `skipped`.
"""

import hashlib
import os
import stat
import time
from collections.abc import Callable, Collection, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

CHUNK = 1024 * 1024
TRIES = 3
RETRY_DELAY = 0.1  # seconds
WORKERS = 8

# Windows sets this bit in the tag of every reparse point that stands for another
# place (symlink, junction, mount point, WSL link). OneDrive's tags don't have it.
LEADS_ELSEWHERE = 0x20000000

# Offline, recall on open, recall on data access: reading would download the file.
CLOUD_ONLY = 0x1000 | 0x40000 | 0x400000

LINK_REASON = "It is a link to another place"
LEFT_OUT_REASON = "It is on the list of things to leave out"
CLOUD_REASON = "It exists only in the cloud"
CHANGING_REASON = "It kept changing while it was being read"


@dataclass(frozen=True)
class Entry:
    """One file as it was when it was read."""

    path: str  # relative to the root, with forward slashes
    size: int
    mtime_ns: int
    sha256: str | None
    # The disk's own number for the file. It only helps to notice that another file has
    # taken this name. A restored file gets a new one, so it doesn't count in "==".
    file_id: int | None = field(default=None, compare=False)
    # The file's access rules as text, with those it inherited, or None if nobody read
    # them. They don't count in "==" either: undo is about content,
    # and a change to the rules alone is not shown as a change.
    rules: str | None = field(default=None, compare=False)
    # When the file was made. Windows keeps this when a file is moved or renamed, so it
    # shows that a file with a new name is an old one. None on systems without it.
    born_ns: int | None = field(default=None, compare=False)


@dataclass(frozen=True)
class ScanResult:
    """The files found, and what was left out. A skipped folder stands for everything
    in it."""

    entries: dict[str, Entry]
    skipped: dict[str, str]  # path -> plain reason
    folders: list[str]  # those that could be listed; "" is the root itself


class CannotRead(Exception):
    """The protected file can't be read. The message is the plain reason."""


class FileChanged(Exception):
    """The file changed while it was being read."""


# Reads one file once and returns its hash, its size and date, and its access rules as
# in `Entry.rules`.
Reader = Callable[[str], tuple[str, os.stat_result, str | None]]


def scan(
    root: Path,
    previous: Mapping[str, Entry] | None = None,
    excluded: Collection[str] = (),
    max_file_bytes: int | None = None,
) -> ScanResult:
    """Return the files under `root` with their hashes, and what was skipped.

    A file whose size, date and file ID match its entry in `previous` keeps that entry
    and isn't read. `excluded` holds paths relative to `root`. Access rules are not
    read; only the vault does that.

    Raises OSError if `root` is missing or can't be listed. Any other file or folder
    that can't be read is skipped with a reason, and the scan goes on.
    """
    return scan_with(
        lambda path: (*read_once(path), None), root, previous, excluded, max_file_bytes
    )


def scan_with(
    read: Reader,
    root: Path | str,
    previous: Mapping[str, Entry] | None = None,
    excluded: Collection[str] = (),
    max_file_bytes: int | None = None,
) -> ScanResult:
    """Do the same as `scan`, using `read` for new and changed files.

    The vault passes a `read` that also copies. It runs in several threads at once.
    CannotRead and FileChanged from it lead to a skipped file. Any other error stops
    the scan and is raised.
    """
    previous = previous or {}
    left_out = {os.path.normcase(path.strip("/\\")) for path in excluded}
    entries: dict[str, Entry] = {}
    skipped: dict[str, str] = {}
    to_read: list[tuple[str, str]] = []  # relative path, full path
    listed_folders: list[str] = []

    folders = [("", real_path(root))]
    while folders:
        prefix, folder = folders.pop()
        try:
            with os.scandir(folder) as listing:
                children = list(listing)
            # It may have been swapped for a link since it was found.
            if is_link(os.lstat(folder)):
                raise CannotRead(LINK_REASON)
        except (OSError, CannotRead) as error:
            if not prefix:
                raise  # an unreadable root must never look like an empty one
            skipped[prefix[:-1]] = (
                _plain_reason(error) if isinstance(error, OSError) else str(error)
            )
            continue
        listed_folders.append(prefix[:-1])

        for child in children:
            path = prefix + child.name
            if os.path.normcase(path) in left_out:
                skipped[path] = LEFT_OUT_REASON
                continue
            try:
                # The listing can hold an old size and date for hard links and for
                # files that are open, so ask the file itself.
                info = os.lstat(child.path)
                listed = child.stat(follow_symlinks=False)
            except OSError as error:
                skipped[path] = _plain_reason(error)
                continue

            if is_link(info) or is_link(listed):
                skipped[path] = LINK_REASON
            elif stat.S_ISDIR(info.st_mode):
                folders.append((path + "/", child.path))
            elif not stat.S_ISREG(info.st_mode):
                skipped[path] = "It is not a normal file"
            elif is_cloud_only(info) or is_cloud_only(listed):
                skipped[path] = CLOUD_REASON
            elif max_file_bytes is not None and info.st_size > max_file_bytes:
                skipped[path] = "It is over the size limit"
            else:
                known = previous.get(path)
                # Files from one archive often share size and date. If two of them swap
                # names, only the ID shows it.
                if (
                    known is not None
                    and known.sha256 is not None
                    and (known.file_id, known.size, known.mtime_ns) == identity(info)
                ):
                    entries[path] = known
                else:
                    to_read.append((path, child.path))

    with ThreadPoolExecutor(WORKERS) as pool:
        results = pool.map(lambda item: read_with_retries(read, item[1]), to_read)
        for (path, _), result in zip(to_read, results):
            if isinstance(result, str):
                skipped[path] = result
            else:
                entries[path] = make_entry(path, *result)
    return ScanResult(entries, skipped, listed_folders)


def read_once(
    path: str, write: Callable[[bytes], object] = lambda chunk: None
) -> tuple[str, os.stat_result]:
    """Return a file's hash and its size and date, passing each chunk to `write`.

    Raises CannotRead if the file can't be read and FileChanged if it changed meanwhile.
    What `write` received must then be thrown away. Errors from `write` pass through
    unchanged, so a full vault disk is never taken for a bad file.
    """
    digest = hashlib.sha256()
    size = 0
    with _source_errors():
        source = open(path, "rb", buffering=0)
    with source:
        with _source_errors():
            before = os.fstat(source.fileno())
            named = os.lstat(path)
        # If a link took the file's place, the open file isn't the one with this name.
        if is_link(named) or identity(named) != identity(before):
            raise FileChanged
        if is_cloud_only(before):
            raise CannotRead(CLOUD_REASON)
        while True:
            with _source_errors():
                chunk = source.read(CHUNK)
            if not chunk:
                break
            size += len(chunk)
            if size > before.st_size:
                raise FileChanged  # also stops on a file that never stops growing
            digest.update(chunk)
            write(chunk)
        with _source_errors():
            after = os.fstat(source.fileno())
    if size != after.st_size or identity(before) != identity(after):
        raise FileChanged
    return digest.hexdigest(), after


def long_path(path: Path | str) -> str:
    """Return the full path, in the form Windows accepts beyond 260 characters.

    Links are not resolved, and the path doesn't have to exist.
    """
    # Not abspath: on Windows it drops dots and spaces at the end of a name.
    full = os.path.normpath(os.path.join(os.getcwd(), path))
    if os.name != "nt" or full.startswith("\\\\?\\"):
        return full
    if full.startswith("\\\\"):
        return "\\\\?\\UNC\\" + full[2:]
    return "\\\\?\\" + full


def plain_path(path: str) -> str:
    """Return a path from `long_path` or `real_path` in the form people know.

    Good for showing and for tools that don't take the long form. Those may read a name
    that ends in a dot or space as another one. Never fails.
    """
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\") and path[5:6] == ":":
        return path[4:]
    return path


def real_path(path: Path | str) -> str:
    """Return the long path with every link resolved. Raises OSError if it is missing."""
    return os.path.realpath(long_path(path), strict=True)


def is_link(info: os.stat_result) -> bool:
    """Return whether `info`, from `os.lstat`, is of something that stands for another
    place: a symlink, junction, mount point or WSL link. Never fails."""
    tag = getattr(info, "st_reparse_tag", 0)
    return stat.S_ISLNK(info.st_mode) or bool(tag & LEADS_ELSEWHERE)


def is_cloud_only(info: os.stat_result) -> bool:
    """Return whether reading the file that `info` is of would download it. Never
    fails."""
    return bool(getattr(info, "st_file_attributes", 0) & CLOUD_ONLY)


def make_entry(path: str, sha256: str, info: os.stat_result, rules: str | None) -> Entry:
    """What a Reader found, as an entry for the list."""
    born_ns = getattr(info, "st_birthtime_ns", None)
    return Entry(path, info.st_size, info.st_mtime_ns, sha256, info.st_ino, rules, born_ns)


def read_with_retries(
    read: Reader, path: str
) -> tuple[str, os.stat_result, str | None] | str:
    """The result of `read`, or the reason the file was skipped."""
    for attempt in range(TRIES):
        if attempt:
            time.sleep(RETRY_DELAY)
        try:
            return read(path)
        except FileChanged:
            continue
        except CannotRead as error:
            return str(error)
    return CHANGING_REASON


def identity(info: os.stat_result) -> tuple[int, int, int]:
    """What stays the same as long as nobody touches a file."""
    return info.st_ino, info.st_size, info.st_mtime_ns


@contextmanager
def _source_errors() -> Iterator[None]:
    try:
        yield
    except OSError as error:
        raise CannotRead(_plain_reason(error)) from error


def _plain_reason(error: OSError) -> str:
    if isinstance(error, FileNotFoundError):
        return "It disappeared during the scan"
    if isinstance(error, PermissionError):
        # Python's open() reports a lock and a missing permission the same way.
        return "Another program has it locked, or you don't have permission to read it"
    return f"It could not be read (error {error.errno})"
