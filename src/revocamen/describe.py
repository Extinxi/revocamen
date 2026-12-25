"""Describes a change in short plain facts, for the person and for the checker.

It must never guess what is in a file it can't read, leave something out without saying
so, show what looks like a key or password, or fail because of what a file contains. It
reads the vault only, never the protected folder.

File contents are untrusted. Everything here has a size limit, and nothing in a file is
run, unpacked to disk or looked up elsewhere.
"""

import codecs
import os
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from io import BytesIO
from itertools import chain
from typing import Literal

from revocamen.changes import Change
from revocamen.scan import Entry
from revocamen.vault import Vault, VaultError

TEXT_LIMIT = 2_000_000  # bytes; larger text files are not compared
OFFICE_LIMIT = 20_000_000  # bytes, as stored
UNPACKED_LIMIT = 20_000_000  # bytes of XML read from one Word or Excel file
PARTS_LIMIT = 5_000  # files inside one Word or Excel file
DIFF_LIMIT = 3_000  # lines on both sides together; matching takes much longer above this
WORDS_LIMIT = 1_200  # the same for the words of one long line

EXCERPT_CHARS = 1_200
EXCERPT_LINES = 30
LINE_CHARS = 200
LONGEST_LINE = 20_000  # characters; a longer line is mentioned but never shown

HIDDEN = "(a line with what looks like a key or password)"
HIDDEN_VALUE = "(hidden)"
VERY_LONG = "(a very long line)"

EMPTIED = "The file is now empty"
TOO_LARGE = "It is too large to compare its contents here"
NO_COPY = "The saved copy could not be read, so its contents are not described"
BROKEN = "Its contents could not be read, so they are not described"
KEEPS_SECRETS = "Its contents are not shown, because it seems to hold keys or passwords"
SAME_TEXT = "The text is the same. Only line breaks or the way letters are stored changed"
ONLY_SPACING = "Only spaces or blank lines changed"
SAME_OFFICE_TEXT = "The text is the same. Its formatting, pictures or settings changed"
SAME_CELLS = "No cell or formula changed. Its formatting, charts or settings changed"
MANY_LINES = "Too many lines to match them up, so the numbers can be too high"


@dataclass(frozen=True)
class Description:
    """What is known about one change."""

    path: str  # as in the Change, not cleaned
    kind: Literal["created", "edited", "deleted", "moved"]
    facts: tuple[str, ...]  # short plain lines
    excerpt: str  # lines that start with "- ", "+ " or, for context, two spaces; or ""
    old_path: str | None = None  # only for "moved"


def describe(vault: Vault, change: Change) -> Description:
    """Return the facts about a change, with an excerpt if its contents are text.

    Whatever the file contains, this returns. A saved copy that is missing or damaged,
    or contents that can't be read, become one of the facts.
    """
    if change.kind == "moved":
        facts = [f"{_how_moved(change)}, content unchanged", _about(change)]
        return Description(change.path, "moved", tuple(facts), "", change.old_path)
    facts, excerpt = _contents(vault, change)
    return Description(change.path, change.kind, tuple(facts), excerpt)


# --- Cleaning text. `check` uses these too.

# Invisible characters can hide text from the person that the model still reads.
_INVISIBLE = re.compile(
    "[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufe00-\ufe0f\ufeff"
    "\ufff9-\ufffb\U000e0000-\U000e01ef]"
)
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")

_NAME = (
    r"password|passwd|passphrase|passcode|passord|\bpwd|secret(?!ar)|token"
    r"|(?:api|access|private|client)[_ -]?key|credential|authorization|\bpin\b"
)
_SECRET_NAME = re.compile(_NAME, re.IGNORECASE)
_VALUE = r"""(?P<value>"[^"]*"?|'[^']*'?|\S+)"""
_SECRETS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"(?:{_NAME}|(?:_|\b)pass(?![a-z]))[\w.-]{{0,40}}[\"'`]?\s*(?:=>|:=|={{1,3}}|:)\s*{_VALUE}",
        r"(?:password|passord|passphrase|passcode|\bpin(?: code)?|api key|token)"
        r"\s+(?:is|er|to|til)\s+"
        r"""(?P<value>"[^"]+"|'[^']+'|[^\s\d]{0,60}\d\S*)""",
        r"\bbearer\s+(?P<value>[\w.~+/=-]{8,})",
        r"://[^\s/:@]{1,100}:(?P<value>[^\s/@]{1,200})@",
        r"\b(?P<value>(?:sk-|[spr]k_(?:live|test)_|gh[opsu]_|github_pat_|glpat-|xox[a-z]-"
        r"|hf_|npm_|pypi-)[\w-]{10,})",
        r"\b(?P<value>A[KS]IA[0-9A-Z]{16}|AIza[\w-]{30,})",
        r"\b(?P<value>eyJ[\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?)",
        r"(?<![a-z0-9+])(?P<value>(?=[a-z+]*\d)(?=[\d+]*[a-z])[a-z0-9+]{32,}={0,2})",
    )
]
# Values after a name such as "password" that say nothing secret.
_HARMLESS = re.compile(
    r"""["'`()\[\]{}<>,;.]*"""
    r"""|(?:true|false|null|none|nil|undefined|str|string|text|bool|boolean|int|number|any"""
    r"""|new|await|async|function|required|optional|\d{1,3})[\])},;|?"'>]*"""
    r"""|</?[a-z]\w*/?>?"""  # a piece of a web page
    r"""|[a-z_][\w.]*\([^"'`]*"""  # a call without any text in it
    r"""|process\.env\.\w+[,;)]*|os\.environ\[["']\w+["']\][,;)]*""",
    re.IGNORECASE,
)
# A line that ends just before the value, which is then on the next line.
_VALUE_FOLLOWS = re.compile(
    rf"(?:{_NAME})[\w.-]{{0,40}}[\"'`]?\s*(?:=>|:=|=|:)[\s|>(\[{{]*$|^\W*(?:{_NAME})\w{{0,3}}\W*$",
    re.IGNORECASE,
)

_SECRET_FILE = re.compile(
    # An example that is made to be shared holds no real ones.
    r"\.env(\.(?!(example|sample|template|dist)$).+)?|.+\.env"
    r"|.+\.(pem|key|pfx|p12|ppk|jks|keystore|kdbx)"
    r"|id_(rsa|dsa|ecdsa|ed25519)(\..+)?|authorized_keys"
    r"|[._]netrc|\.(npmrc|pypirc|git-credentials|pgpass|htpasswd)"
    # Only with these endings, because ResetPassword.tsx is program code.
    r"|\.?(credentials?|secrets?)(\.(json|ya?ml|toml|ini|txt|xml|csv))?"
    r"|.*(passwords?|passord)\.(txt|csv|tsv|md|rtf|docx|xlsx)"
)


def clean_line(text: str) -> str:
    """Return `text` on one line, without control characters or invisible ones, and with
    single spaces. Never fails."""
    return " ".join(_CONTROL.sub(" ", _INVISIBLE.sub("", text)).split())


def cut(text: str, limit: int) -> str:
    """Return at most `limit` characters of `text`, with "…" at the end if it was cut."""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def hide_secrets(text: str) -> str:
    """Return `text` with each value that looks like a key, token or password replaced.

    For requests and paths, where the rest of the line matters. It finds common forms
    only, so it is a help and not a guarantee.
    """
    parts: list[str] = []
    end = 0
    for start, stop in sorted(_secret_spans(text)):
        if stop <= end:
            continue
        if start >= end:
            parts += [text[end:start], HIDDEN_VALUE]
        end = stop
    return "".join(parts) + text[end:]


def holds_secret(line: str, line_before: str = "") -> bool:
    """Return whether a line seems to hold a key, token or password. `line_before` helps
    to find a value that stands on the line below its name."""
    return (
        "PRIVATE KEY-----" in line
        or next(_secret_spans(line), None) is not None
        or bool(line and _VALUE_FOLLOWS.search(line_before[-300:]))
    )


def is_secret_file(path: str) -> bool:
    """Return whether a file with this name usually holds keys or passwords."""
    folders, _, name = path.lower().replace("\\", "/").rpartition("/")
    return ".ssh" in folders.split("/") or _SECRET_FILE.fullmatch(name) is not None


def _secret_spans(text: str) -> Iterator[tuple[int, int]]:
    for pattern in _SECRETS:
        for match in pattern.finditer(text):
            if not _HARMLESS.fullmatch(match["value"]):
                yield match.span("value")


# --- Type and size

_BINARY_TYPES = {
    "JPEG picture": "jpg jpeg",
    "PNG picture": "png",
    "GIF picture": "gif",
    "Picture": "bmp webp heic tif tiff ico psd raw cr2 nef",
    "Video": "mp4 mov avi mkv webm wmv",
    "Sound file": "mp3 wav flac m4a ogg wma",
    "PDF document": "pdf",
    "Old Word document": "doc",
    "Old Excel workbook": "xls xlsb",
    "PowerPoint presentation": "ppt pptx pptm",
    "Archive": "zip 7z rar gz tar tgz bz2 xz iso",
    "Windows program file": "exe dll sys scr com",
    "Windows installer package": "msi msix appx",
    "Font": "ttf otf woff woff2",
    "Database": "db sqlite sqlite3 mdb accdb",
}
_TYPES = {ending: name for name, endings in _BINARY_TYPES.items() for ending in endings.split()}
_WORD = {"docx", "docm"}
_EXCEL = {"xlsx", "xlsm"}


def _about(change: Change) -> str:
    """The type and size, such as "PDF document, 41 KB before, 43 KB after"."""
    ending = _ending(change.path)
    if ending in _WORD:
        name = "Word document"
    elif ending in _EXCEL:
        name = "Excel workbook"
    elif ending in _TYPES:
        name = _TYPES[ending]
    else:
        name = f"File of type .{clean_line(ending)[:20]}" if ending else "File without a type"
    if change.kind == "edited" and change.before and change.after:
        return f"{name}, {_size(change.before.size)} before, {_size(change.after.size)} after"
    entry = change.after or change.before
    return f"{name}, {_size(entry.size)}" if entry else name


def _ending(path: str) -> str:
    return os.path.splitext(path.rpartition("/")[2])[1][1:].lower()


def _size(size: int) -> str:
    if size < 1024:
        return _count(size, "byte")
    if size < 1024**2:
        return f"{size / 1024:.0f} KB"
    if size < 1024**3:
        return f"{size / 1024**2:.1f} MB"
    return f"{size / 1024**3:.1f} GB"


def _count(number: int, thing: str) -> str:
    return f"{number} {thing}" if number == 1 else f"{number} {thing}s"


def _how_moved(change: Change) -> str:
    old_folder, _, old_name = (change.old_path or "").rpartition("/")
    folder, _, name = change.path.rpartition("/")
    if folder == old_folder:
        return "Renamed"
    return "Moved" if name == old_name else "Moved and renamed"


# --- Contents


def _contents(vault: Vault, change: Change) -> tuple[list[str], str]:
    about = _about(change)
    ending = _ending(change.path)
    if ending in _TYPES:
        return [about], ""
    office = ending in _WORD | _EXCEL
    limit = OFFICE_LIMIT if office else TEXT_LIMIT
    if any(entry and entry.size > limit for entry in (change.before, change.after)):
        return [about, TOO_LARGE], ""
    try:
        old, new = _saved(vault, change.before), _saved(vault, change.after)
    except (VaultError, OSError):
        return [about, NO_COPY], ""
    if not old and not new:
        return ["Empty file"], ""

    try:
        if ending in _WORD:
            facts, excerpt = _word_file(change, old, new)
        elif ending in _EXCEL:
            facts, excerpt = _excel_file(change, old, new)
        else:
            facts, excerpt = _text_file(change, old, new)
    except Exception:  # noqa: BLE001
        # The file is broken, or made to break its reader, and the libraries raise many
        # kinds of errors for that. The error isn't passed on: it can quote the file.
        facts, excerpt = [about, BROKEN], ""
    if change.kind == "edited" and not new:
        facts.insert(0, EMPTIED)
    return facts, excerpt


def _saved(vault: Vault, entry: Entry | None) -> bytes:
    if entry is None:
        return b""
    if entry.sha256 is None:
        raise VaultError("There is no saved copy.")
    return vault.read(entry.sha256)


def _text_file(change: Change, old: bytes, new: bytes) -> tuple[list[str], str]:
    before, after = _decode(old), _decode(new)
    if before is None or after is None:
        return [_about(change)], ""
    old_lines, new_lines = _lines(before), _lines(after)
    table = _ending(change.path) in {"csv", "tsv"}
    secret = (
        is_secret_file(change.path)
        or any("PRIVATE KEY-----" in text for text in (before, after))
        # The name is in the first line and the values are far below it.
        or any(table and _SECRET_NAME.search(lines[0]) for lines in (old_lines, new_lines) if lines)
    )
    facts, excerpt = _compare_lines(change.kind, old_lines, new_lines, "line", secret)
    if not facts:
        facts = [SAME_TEXT if change.kind == "edited" else "Empty file"]
    return facts, excerpt


def _decode(data: bytes) -> str | None:
    """The text, or None if this isn't a text file."""
    marks = (
        (codecs.BOM_UTF8, "utf-8-sig"),
        (codecs.BOM_UTF32_LE, "utf-32"),  # before UTF-16, whose mark it starts with
        (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
    )
    for mark, encoding in marks:
        if data.startswith(mark):
            try:
                return data.decode(encoding)
            except UnicodeDecodeError:
                return None
    odd = len(re.findall(rb"[\x00-\x08\x0e-\x1a\x1c-\x1f]", data))
    if b"\0" in data or odd > len(data) // 200:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        # Western Europe's code page, on every PC, so that the answer is always the same.
        return data.decode("cp1252", "replace")


def _lines(text: str) -> list[str]:
    # Not splitlines(), which also splits at characters that editors don't.
    lines = re.split(r"\r\n|\r|\n", text)
    if lines[-1] == "":
        lines.pop()
    return lines


# --- Comparing lines

# Part of an excerpt: each line, and how many changed lines it stands for.
Run = Iterable[tuple[str, int]]
Hunk = tuple[int, int, int, int]  # old lines from, to; new lines from, to


def _compare_lines(
    kind: str, old: Sequence[str], new: Sequence[str], unit: str, secret: bool
) -> tuple[list[str], str]:
    """Facts and an excerpt, or no facts if all lines are the same."""
    hunks, exact = _hunks(old, new)
    if not hunks:
        return [], ""
    removed = sum(i2 - i1 for i1, i2, _, _ in hunks)
    added = sum(j2 - j1 for _, _, j1, j2 in hunks)
    if kind == "created":
        facts = [f"New file with {_count(added, unit)}"]
    elif kind == "deleted":
        facts = [f"It had {_count(removed, unit)}"]
    else:
        facts = [_added_and_removed(added, removed, unit)]
        if not exact:
            facts.append(MANY_LINES)
        if _without_spaces(old) == _without_spaces(new):
            return [*facts, ONLY_SPACING], ""
    if secret:
        return [*facts, KEEPS_SECRETS], ""
    excerpt, left_out = _fit(_runs(old, new, hunks), added + removed, f"changed {unit}")
    return facts + left_out, excerpt


def _added_and_removed(added: int, removed: int, unit: str) -> str:
    parts = [
        f"{_count(number, unit)} {word}"
        for number, word in ((added, "added"), (removed, "removed"))
        if number
    ]
    return ", ".join(parts)


def _without_spaces(lines: Sequence[str]) -> str:
    return "".join("".join(line.split()) for line in lines)


def _hunks(old: Sequence[str], new: Sequence[str]) -> tuple[list[Hunk], bool]:
    """Where the two differ, and whether the lines in between were matched up."""
    shortest = min(len(old), len(new))
    start = 0
    while start < shortest and old[start] == new[start]:
        start += 1
    end = 0
    while end < shortest - start and old[-1 - end] == new[-1 - end]:
        end += 1
    a, b = old[start : len(old) - end], new[start : len(new) - end]
    if not a and not b:
        return [], True
    everything = [(start, start + len(a), start, start + len(b))]
    if not a or not b:
        return everything, True
    if len(a) + len(b) > DIFF_LIMIT:
        return everything, False
    return [
        (start + i1, start + i2, start + j1, start + j2)
        for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b).get_opcodes()
        if tag != "equal"
    ], True


def _runs(old: Sequence[str], new: Sequence[str], hunks: Sequence[Hunk]) -> list[Run]:
    runs: list[Run] = []
    for i1, i2, j1, j2 in hunks:
        context = _signed("  ", old, i1 - 1, i1, counts=0) if i1 else ()
        if i2 - i1 == j2 - j1:
            runs.append(chain(context, _pairs(old, new, i1, j1, i2 - i1)))
            continue
        if i2 > i1:
            runs.append(chain(context, _signed("- ", old, i1, i2)))
            context = ()
        if j2 > j1:
            runs.append(chain(context, _signed("+ ", new, j1, j2)))
    return runs


def _signed(sign: str, lines: Sequence[str], start: int, stop: int, counts: int = 1) -> Run:
    for index in range(start, stop):
        text = _shown(lines, index)
        yield (sign + cut(text, LINE_CHARS) if text else ""), counts


def _pairs(old: Sequence[str], new: Sequence[str], i: int, j: int, number: int) -> Run:
    """Lines that were replaced one for one. Of long ones, only the words that differ."""
    for step in range(number):
        before, after = _shown(old, i + step), _shown(new, j + step)
        if max(len(before), len(after)) <= LINE_CHARS:
            segments = [(before, after)]
        else:
            segments = _different_words(before, after)
        for index, (gone, come) in enumerate(segments):
            counts = 1 if index == 0 else 0
            yield (f"- {gone}" if gone else ""), counts
            yield (f"+ {come}" if come else ""), counts


def _shown(lines: Sequence[str], index: int) -> str:
    if len(lines[index]) > LONGEST_LINE:
        return VERY_LONG
    line = clean_line(lines[index])
    before = clean_line(lines[index - 1][-300:]) if index else ""
    return HIDDEN if holds_secret(line, before) else line


def _different_words(old: str, new: str) -> list[tuple[str, str]]:
    a, b = old.split(), new.split()
    if len(a) + len(b) > WORDS_LIMIT:
        pairs = [(old, new)]
    else:
        pairs = [
            (" ".join(a[group[0][1] : group[-1][2]]), " ".join(b[group[0][3] : group[-1][4]]))
            for group in SequenceMatcher(None, a, b).get_grouped_opcodes(3)
        ] or [(old, new)]
    return [_from_first_difference(gone, come) for gone, come in pairs]


def _from_first_difference(old: str, new: str) -> tuple[str, str]:
    limit = 2 * LINE_CHARS
    if max(len(old), len(new)) > limit:
        same = max(0, len(os.path.commonprefix([old, new])) - 30)
        if same:
            old, new = "…" + old[same:], "…" + new[same:]
    return cut(old, limit), cut(new, limit)


def _fit(runs: Sequence[Run], changed: int, unit: str) -> tuple[str, list[str]]:
    """An excerpt within the limits, and a fact if something was left out.

    Every place in the file gets a share, so that a long change at the top doesn't hide
    a small one below it.
    """
    most_lines = max(4, EXCERPT_LINES // max(1, len(runs)))
    most_chars = max(LINE_CHARS + 40, EXCERPT_CHARS // max(1, len(runs)))
    lines: list[str] = []
    used = shown = 0
    shortened = False
    for run in runs:
        if used >= EXCERPT_CHARS:
            shortened = True
            break
        here = 0
        for number, (text, counts) in enumerate(run):
            if number >= most_lines or (here and here + len(text) > most_chars):
                shortened = True
                break
            shown += counts
            shortened = shortened or text.endswith("…")
            if text:
                lines.append(text)
                here += len(text)
        used += here
    if changed > shown:
        left_out = [f"{_count(changed - shown, f'more {unit}')} not shown"]
    else:
        left_out = ["Only a part of the change is shown"] if shortened else []
    return "\n".join(lines), left_out


# --- Word and Excel


class _Refused(Exception):
    """The file is larger inside than allowed, or uses something normal files don't."""


class _Package:
    """A Word or Excel file, which is a zip of XML files. Nothing is written to disk."""

    def __init__(self, data: bytes) -> None:
        self._zip = zipfile.ZipFile(BytesIO(data))
        self.checks = {info.filename: info.CRC for info in self._zip.infolist()}
        if len(self._zip.infolist()) > PARTS_LIMIT:
            raise _Refused
        self._left = UNPACKED_LIMIT

    def xml(self, name: str) -> ET.Element:
        info = self._zip.getinfo(name)
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise _Refused
        # The size stated in the file can be false, so what comes out is counted.
        with self._zip.open(info) as source:
            data = source.read(self._left + 1)
        if len(data) > self._left:
            raise _Refused
        self._left -= len(data)
        wide = data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
        text = data.decode("utf-16" if wide else "utf-8-sig")
        # Declarations can define entities that grow without end or point to other files.
        # Text is checked and parsed, not bytes, so another encoding can't hide them.
        if re.search(r"<!(?!--|\[CDATA\[)", text):
            raise _Refused
        return ET.fromstring(text)

    def media(self) -> dict[str, int]:
        return {name: crc for name, crc in self.checks.items() if "/media/" in name}

    def macros(self) -> int | None:
        found = [crc for name, crc in self.checks.items() if name.endswith("vbaProject.bin")]
        return found[0] if found else None


def _local(element: ET.Element) -> str:
    """The name without its namespace. Files saved as "strict" use other namespaces."""
    return element.tag.rpartition("}")[2]


def _word_file(change: Change, old: bytes, new: bytes) -> tuple[list[str], str]:
    before, after = (_Package(data) if data else None for data in (old, new))
    facts, excerpt = _compare_lines(
        change.kind,
        _paragraphs(before) if before else [],
        _paragraphs(after) if after else [],
        "paragraph",
        is_secret_file(change.path),
    )
    if not facts:
        facts = [SAME_OFFICE_TEXT if change.kind == "edited" else "Word document without text"]
    return facts + _pictures_and_macros(before, after), excerpt


_WORD_PARTS = re.compile(r"word/(document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml")


def _paragraphs(package: _Package) -> list[str]:
    names = [name for name in package.checks if _WORD_PARTS.fullmatch(name)]
    if "word/document.xml" not in names:
        raise _Refused
    found: list[list[str]] = []
    for name in sorted(names, key=lambda name: (name != "word/document.xml", name)):
        found.append([])
        for element in package.xml(name).iter():
            match _local(element):
                case "p":
                    found.append([])
                case "t":
                    found[-1].append(element.text or "")
                case "tab" | "br" | "cr":
                    found[-1].append(" ")
    paragraphs = ("".join(pieces) for pieces in found)
    return [text for text in paragraphs if text.strip()]


def _pictures_and_macros(before: _Package | None, after: _Package | None) -> list[str]:
    old, new = (package.media() if package else {} for package in (before, after))
    facts: list[str] = []
    for number, word in (
        (len(new.keys() - old.keys()), "added"),
        (len(old.keys() - new.keys()), "removed"),
        (sum(old[name] != new[name] for name in old.keys() & new.keys()), "changed"),
    ):
        if number:
            facts.append(f"{_count(number, 'picture')} {word}")
    was, now = (package.macros() if package else None for package in (before, after))
    if was != now:
        word = "added" if was is None else "removed" if now is None else "changed"
        facts.append(f"Macros (small programs inside the file) {word}")
    return facts


Cells = dict[str, str]  # column letters -> formula or value
Rows = dict[int, Cells]


def _excel_file(change: Change, old: bytes, new: bytes) -> tuple[list[str], str]:
    before, after = (_Package(data) if data else None for data in (old, new))
    old_sheets = _sheets(before) if before else {}
    new_sheets = _sheets(after) if after else {}
    secret = is_secret_file(change.path)
    facts: list[str] = []
    runs: list[Run] = []
    changed = 0
    for name in [*old_sheets, *(name for name in new_sheets if name not in old_sheets)]:
        title = f"'{cut(clean_line(name), 40)}'"
        fact, sheet_runs, number = _compare_sheets(
            title, old_sheets.get(name), new_sheets.get(name)
        )
        if fact:
            facts.append(fact)
            runs += sheet_runs
            changed += number
    if not facts:
        facts = [SAME_CELLS]
    if len(facts) > 6:
        facts = [*facts[:5], f"{len(facts) - 5} more sheets changed"]
    facts += _pictures_and_macros(before, after)
    if secret:
        return [*facts, KEEPS_SECRETS], ""
    excerpt, left_out = _fit(runs, changed, "change")
    return facts + left_out, excerpt


def _compare_sheets(
    title: str, old: Rows | None, new: Rows | None
) -> tuple[str, list[Run], int]:
    """A fact, parts for the excerpt and the number of changes, or "" if it is the same."""
    before, after = old or {}, new or {}
    old_numbers, new_numbers = sorted(before), sorted(after)
    # Row numbers aren't compared, so a row put in at the top doesn't change all others.
    hunks, exact = _hunks(
        [_row(before[number]) for number in old_numbers],
        [_row(after[number]) for number in new_numbers],
    )
    added = removed = cells = 0
    runs: list[Run] = []
    for i1, i2, j1, j2 in hunks:
        gone, come = old_numbers[i1:i2], new_numbers[j1:j2]
        if len(gone) == len(come):
            different = [
                (number, other, column)
                for number, other in zip(gone, come)
                for column in sorted(
                    before[number].keys() | after[other].keys(), key=lambda c: (len(c), c)
                )
                if before[number].get(column) != after[other].get(column)
            ]
            cells += len(different)
            runs.append(_cell_run(title, before, after, different))
        else:
            removed += len(gone)
            added += len(come)
            runs += [_row_run("- ", title, before, gone), _row_run("+ ", title, after, come)]
    if old is None:
        fact = f"New sheet {title} with {_count(len(after), 'row')}"
    elif new is None:
        fact = f"Sheet {title} with {_count(len(before), 'row')} removed"
    elif not hunks:
        return "", [], 0
    else:
        parts = [_added_and_removed(added, removed, "row")] if added or removed else []
        parts += [f"{_count(cells, 'cell')} changed"] if cells else []
        fact = f"Sheet {title}: {', '.join(parts)}"
        if not exact:
            fact += f". {MANY_LINES}"
    return fact, runs, added + removed + cells


def _row(cells: Mapping[str, str]) -> str:
    return "; ".join(f"{column}: {value}" for column, value in cells.items())


def _row_run(sign: str, title: str, rows: Rows, numbers: Sequence[int]) -> Run:
    for number in numbers:
        text = _row(rows[number])
        hidden = _secret_row(rows, number) or any(
            _secret_column(rows, number, column) for column in rows[number]
        )
        shown = HIDDEN if hidden else clean_line(text[:LONGEST_LINE])
        yield sign + cut(f"{title} row {number}: {shown}", LINE_CHARS), 1


def _cell_run(
    title: str, before: Rows, after: Rows, different: Sequence[tuple[int, int, str]]
) -> Run:
    for number, other, column in different:
        for sign, rows, row, counts in (("- ", before, number, 1), ("+ ", after, other, 0)):
            value = clean_line(rows[row].get(column, "")[:LONGEST_LINE]) or "(empty)"
            if _secret_row(rows, row) or _secret_column(rows, row, column):
                value = HIDDEN
            yield sign + cut(f"{title} {column}{row}: {value}", LINE_CHARS), counts


def _secret_row(rows: Rows, number: int) -> bool:
    """Whether a cell in the row holds a secret, or a name such as "password" that says
    what the cell beside it holds."""
    values = [clean_line(value[:LONGEST_LINE]) for value in rows[number].values()]
    return any(holds_secret(value) or _SECRET_NAME.search(value) for value in values)


def _secret_column(rows: Rows, number: int, column: str) -> bool:
    first = min(rows)
    return number != first and bool(_SECRET_NAME.search(rows[first].get(column, "")[:300]))


def _sheets(package: _Package) -> dict[str, Rows]:
    targets = {
        element.get("Id"): element.get("Target", "")
        for element in package.xml("xl/_rels/workbook.xml.rels").iter()
        if _local(element) == "Relationship"
    }
    texts: list[str] = []
    if "xl/sharedStrings.xml" in package.checks:
        root = package.xml("xl/sharedStrings.xml")
        texts = [_cell_text(item) for item in root if _local(item) == "si"]
    sheets: dict[str, Rows] = {}
    for element in package.xml("xl/workbook.xml").iter():
        if _local(element) != "sheet":
            continue
        link = next((v for k, v in element.attrib.items() if k.endswith("}id")), None)
        # An absolute target starts at the top of the zip, where names have no "/".
        name = posixpath.normpath(posixpath.join("/xl", targets[link])).lstrip("/")
        sheets[element.get("name", "")] = _rows(package.xml(name), texts)
    return sheets


def _rows(sheet: ET.Element, texts: Sequence[str]) -> Rows:
    rows: Rows = {}
    number = 0
    for row in sheet.iter():
        if _local(row) != "row":
            continue
        number = int(row.get("r", number + 1))
        cells: Cells = {}
        for position, cell in enumerate(row, 1):
            value = _cell_value(cell, texts)
            if value:
                column = re.sub(r"[^A-Z]", "", cell.get("r", "")) or f"column {position} "
                cells[column] = value
        if cells:
            rows[number] = cells
    return rows


def _cell_value(cell: ET.Element, texts: Sequence[str]) -> str:
    """The formula if there is one, or else the value. A new result of the same formula
    isn't a change that somebody made."""
    parts = {_local(part): part for part in cell}
    if "f" in parts:
        return "=" + (parts["f"].text or "(the formula of a cell near it)")
    if "is" in parts:
        return _cell_text(parts["is"])
    value = parts["v"].text or "" if "v" in parts else ""
    match cell.get("t"):
        case "s":
            return texts[int(value)] if value else ""
        case "b":
            return "TRUE" if value == "1" else "FALSE"
    return value


def _cell_text(item: ET.Element) -> str:
    """Plain or formatted text, without the reading aids of Japanese text (`rPh`)."""
    pieces: list[str] = []
    for part in item:
        if _local(part) == "t":
            pieces.append(part.text or "")
        elif _local(part) == "r":
            pieces += [piece.text or "" for piece in part if _local(piece) == "t"]
    return "".join(pieces)
