import time
import zipfile
from collections.abc import Callable
from io import BytesIO
from pathlib import Path

import pytest
from conftest import write

from revocamen import describe as module
from revocamen.changes import compare
from revocamen.describe import Description, clean_line, describe, hide_secrets, holds_secret
from revocamen.vault import Vault

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'

# Put together here, so that no scanner takes this file for a leak.
FAKE_KEY = "sk-" + "abcd1234" * 3

Describe = Callable[..., Description]


@pytest.fixture
def one(tmp_path: Path) -> Describe:
    """Describe the only change between two versions of a file. None means no file."""
    vault = Vault(tmp_path / "vault")
    root = tmp_path / "root"
    root.mkdir()

    def run(name: str, before: bytes | None, after: bytes | None) -> Description:
        path = root / name
        if before is not None:
            write(path, before)
        first = vault.snapshot(root)
        if after is not None:
            write(path, after)
        else:
            assert path.resolve().is_relative_to(tmp_path.resolve())
            path.unlink()
        second = vault.snapshot(root)
        (change,) = compare(vault, first, second).changes
        return describe(vault, change)

    return run


def package(parts: dict[str, str | bytes]) -> bytes:
    target = BytesIO()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as file:
        for name, content in parts.items():
            file.writestr(name, content)
    return target.getvalue()


def word(*paragraphs: str, **more: str | bytes) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    parts: dict[str, str | bytes] = {
        "word/document.xml": f"<w:document {W}><w:body>{body}</w:body></w:document>"
    }
    return package(parts | {name.replace("__", "/"): data for name, data in more.items()})


def excel(rows: str, strings: str = "") -> bytes:
    """`rows` is the XML of the rows, `strings` that of the shared texts."""
    return package(
        {
            "xl/workbook.xml": f'<workbook {S} {R}><sheets><sheet name="Budget" sheetId="1" '
            'r:id="rId1"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": '<Relationships><Relationship Id="rId1" '
            'Target="worksheets/sheet1.xml"/></Relationships>',
            "xl/sharedStrings.xml": f"<sst {S}>{strings}</sst>",
            "xl/worksheets/sheet1.xml": f"<worksheet {S}><sheetData>{rows}</sheetData></worksheet>",
        }
    )


# --- Text


def test_edited_text(one: Describe) -> None:
    found = one("a.css", b"body {\n  size: 20px;\n}\n", b"body {\n  size: 28px;\n}\n")
    assert found.facts == ("1 line added, 1 line removed",)
    assert found.excerpt == "  body {\n- size: 20px;\n+ size: 28px;"


def test_created_and_deleted_text(one: Describe) -> None:
    assert one("a.txt", None, b"one\ntwo") == Description(
        "a.txt", "created", ("New file with 2 lines",), "+ one\n+ two"
    )
    found = one("a.txt", b"one", None)
    assert (found.kind, found.facts, found.excerpt) == ("deleted", ("It had 1 line",), "- one")


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1252"])
def test_encodings(one: Describe, encoding: str) -> None:
    found = one("a.txt", "blå\nx\n".encode(encoding), "grønn\nx\n".encode(encoding))
    assert found.excerpt == "- blå\n+ grønn"


def test_only_encoding_or_line_endings(one: Describe) -> None:
    assert one("a.txt", b"a\nb\n", b"a\r\nb\r\n").facts == (module.SAME_TEXT,)


def test_only_spacing(one: Describe) -> None:
    found = one("a.py", b"if x:\n  y\n", b"if x:\n    y\n\n")
    assert module.ONLY_SPACING in found.facts
    assert found.excerpt == ""


def test_emptied_file_says_so_and_shows_what_is_gone(one: Describe) -> None:
    found = one("a.txt", b"my notes\n", b"")
    assert found.facts[0] == module.EMPTIED
    assert found.excerpt == "- my notes"


def test_empty_file(one: Describe) -> None:
    assert one("a.txt", None, b"").facts == ("Empty file",)


def test_long_change_says_how_much_is_left_out(one: Describe) -> None:
    found = one("a.txt", None, "\n".join(f"line {n}" for n in range(500)).encode())
    shown = found.excerpt.count("\n") + 1
    assert shown <= module.EXCERPT_LINES
    assert f"{500 - shown} more changed lines not shown" in found.facts


def test_long_change_does_not_hide_a_small_one_below_it(one: Describe) -> None:
    old = [f"line {n}" for n in range(300)]
    new = [f"new {n}" for n in range(200)] + old[100:290] + ["the small one"] + old[291:]
    found = one("a.txt", "\n".join(old).encode(), "\n".join(new).encode())
    assert "+ the small one" in found.excerpt


def test_one_word_in_a_long_paragraph(one: Describe) -> None:
    text = " ".join(f"word{n}" for n in range(200))
    found = one("a.txt", text.encode(), text.replace("word150", "changed").encode())
    assert "- word147 word148 word149 word150 word151 word152 word153" in found.excerpt
    assert "+ word147 word148 word149 changed word151" in found.excerpt


def test_large_files_do_not_take_long(one: Describe) -> None:
    old = "\n".join(f"{n % 97} a" for n in range(100_000))
    new = "\n".join(f"{n % 89} b" for n in range(100_000))
    started = time.monotonic()
    found = one("a.txt", old.encode(), new.encode())
    assert module.MANY_LINES in found.facts
    assert len(found.excerpt) < 2 * module.EXCERPT_CHARS
    assert time.monotonic() - started < 30


def test_too_large(one: Describe, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "TEXT_LIMIT", 10)
    found = one("a.txt", b"short", b"longer than ten")
    assert found.facts == ("File of type .txt, 5 bytes before, 15 bytes after", module.TOO_LARGE)


# --- Other files


def test_binary_files_only_have_type_and_size(one: Describe) -> None:
    found = one("photo.jpg", b"readable text", b"readable text too")
    assert found.facts == ("JPEG picture, 13 bytes before, 17 bytes after",)
    assert found.excerpt == ""


def test_unknown_binary_file(one: Describe) -> None:
    found = one("a.xyz", None, bytes(range(256)))
    assert (found.facts, found.excerpt) == (("File of type .xyz, 256 bytes",), "")


def test_moved(tmp_path: Path) -> None:
    vault, root = Vault(tmp_path / "vault"), tmp_path / "root"
    write(root / "in" / "a.txt", b"text")
    first = vault.snapshot(root)
    (root / "out").mkdir()
    (root / "in" / "a.txt").rename(root / "out" / "b.txt")
    (change,) = compare(vault, first, vault.snapshot(root)).changes
    found = describe(vault, change)
    assert (found.path, found.old_path) == ("out/b.txt", "in/a.txt")
    assert found.facts[0] == "Moved and renamed, content unchanged"


def test_damaged_saved_copy_is_a_fact(tmp_path: Path) -> None:
    vault, root = Vault(tmp_path / "vault"), tmp_path / "root"
    root.mkdir()
    first = vault.snapshot(root)
    write(root / "a.txt", b"text")
    (change,) = compare(vault, first, vault.snapshot(root)).changes
    assert change.after and change.after.sha256
    sha256 = change.after.sha256
    (tmp_path / "vault" / "objects" / sha256[:2] / sha256).write_bytes(b"else")
    assert module.NO_COPY in describe(vault, change).facts


# --- Word and Excel


def test_word(one: Describe) -> None:
    found = one("a.docx", word("Title", "I recieve it"), word("Title", "I receive it"))
    assert found.facts == ("1 paragraph added, 1 paragraph removed",)
    assert found.excerpt == "  Title\n- I recieve it\n+ I receive it"


def test_word_with_same_text(one: Describe) -> None:
    before = word("Text", word__styles="1", word__media__a="1")
    after = word("Text", word__styles="2", word__media__b="2")
    assert one("a.docx", before, after).facts == (
        module.SAME_OFFICE_TEXT,
        "1 picture added",
        "1 picture removed",
    )


def test_new_macros_are_mentioned(one: Describe) -> None:
    after = package(
        {
            "word/document.xml": f"<w:document {W}><w:p><w:t>Text</w:t></w:p></w:document>",
            "word/vbaProject.bin": b"code",
        }
    )
    assert "Macros (small programs inside the file) added" in one(
        "a.docm", word("Text"), after
    ).facts


def test_excel_cells_and_formulas(one: Describe) -> None:
    strings = "<si><t>Rent</t></si><si><r><t>To</t></r><r><t>tal</t></r></si>"
    before = excel(
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1"><v>100</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>1</v></c><c r="B2"><f>SUM(B1:B1)</f><v>100</v></c></row>',
        strings,
    )
    after = excel(
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1"><v>120</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>1</v></c><c r="B2"><f>B1*2</f><v>240</v></c></row>',
        strings,
    )
    found = one("a.xlsx", before, after)
    assert found.facts == ("Sheet 'Budget': 2 cells changed",)
    assert found.excerpt == (
        "- 'Budget' B1: 100\n+ 'Budget' B1: 120\n"
        "- 'Budget' B2: =SUM(B1:B1)\n+ 'Budget' B2: =B1*2"
    )


def test_excel_new_row_and_new_result(one: Describe) -> None:
    rent = '<row r="1"><c r="B1"><f>C1</f><v>{}</v></c></row>'
    power = '<row r="2"><c r="A2" t="inlineStr"><is><t>Power</t></is></c></row>'
    found = one("a.xlsx", excel(rent.format(1)), excel(rent.format(2) + power))
    assert found.facts == ("Sheet 'Budget': 1 row added",)
    assert found.excerpt == "+ 'Budget' row 2: A: Power"


def test_excel_with_only_other_results(one: Describe) -> None:
    row = '<row r="1"><c r="B1"><f>TODAY()</f><v>{}</v></c></row>'
    found = one("a.xlsx", excel(row.format(1)), excel(row.format(2)))
    assert found.facts == (module.SAME_CELLS,)


BOMB = '<!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><x>&b;</x>'


@pytest.mark.parametrize(
    "data",
    [
        b"not a zip",
        b"PK\x03\x04 cut off",
        package({}),
        package({"word/document.xml": "<w:p", "xl/workbook.xml": "<x"}),
        package({"word/document.xml": BOMB, "xl/_rels/workbook.xml.rels": BOMB}),
        package({"word/document.xml": BOMB.encode("utf-16")}),
        word("Text")[:-30],
    ],
)
@pytest.mark.parametrize("name", ["a.docx", "a.xlsx"])
def test_broken_and_hostile_office_files(one: Describe, name: str, data: bytes) -> None:
    found = one(name, None, data)
    assert module.BROKEN in found.facts
    assert found.excerpt == ""


@pytest.mark.parametrize("data", [b"\xff\xfe\x00", b"\xff\xfe\x00\xd8", b"\0", b"\xef\xbb\xbf\xff"])
def test_broken_text_files(one: Describe, data: bytes) -> None:
    found = one("a.txt", None, data)
    assert found.excerpt == ""
    assert found.facts


def test_file_that_unpacks_to_too_much(one: Describe, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "UNPACKED_LIMIT", 10_000)
    data = word("a" * 1_000_000)
    assert len(data) < 10_000
    assert module.BROKEN in one("a.docx", None, data).facts


# --- Secrets and hidden characters


@pytest.mark.parametrize(
    "line",
    [
        'password = "hunter2"',
        '"apiKey": "abc",',
        "DB_PASS=letmein",
        "Passord: sommer",
        "the password is hunter2",
        FAKE_KEY,
        "postgres://me:hunter2@host/db",
        "Authorization: Bearer abcdefgh1234",
        "-----BEGIN RSA PRIVATE KEY-----",
        "0123456789abcdef" * 2,
    ],
)
def test_lines_with_secrets(line: str) -> None:
    assert holds_secret(line)


@pytest.mark.parametrize(
    "line",
    [
        "minPasswordLength = 12",
        "password: str",
        "const token = getToken();",
        "add a forgot password link",
        "the secretary: Kari",
        "src/components/AVeryLongNameForOneComponent.tsx",
        "passenger = Kari",
    ],
)
def test_lines_without_secrets(line: str) -> None:
    assert not holds_secret(line)
    assert hide_secrets(line) == line


def test_hide_secrets_keeps_the_rest() -> None:
    assert hide_secrets("set the password to hunter2 and restart") == (
        "set the password to (hidden) and restart"
    )


def test_secret_in_text_is_never_shown(one: Describe) -> None:
    before = b"a = 1\npassword = 'old-one'\nb = 1\n"
    after = b"a = 1\npassword = 'new-one'\nb = 1\n"
    found = one("config.py", before, after)
    assert "-one" not in str(found)
    assert found.excerpt == f"  a = 1\n- {module.HIDDEN}\n+ {module.HIDDEN}"


@pytest.mark.parametrize(
    ("name", "data"),
    [
        (".env", b"NAME=hunter2"),
        ("server.pem", b"hunter2"),
        ("users.csv", b"name,password\nkari,hunter2\n"),
        ("notes.txt", b"password:\nhunter2\n"),
        ("a.docx", word("Password", "hunter2")),
        ("a.xlsx", excel('<row r="1"><c r="A1" t="inlineStr"><is><t>Password</t></is></c>'
                         '<c r="B1" t="inlineStr"><is><t>hunter2</t></is></c></row>')),
        ("b.xlsx", excel('<row r="1"><c r="B1" t="inlineStr"><is><t>PIN</t></is></c></row>'
                         '<row r="2"><c r="B2" t="inlineStr"><is><t>hunter2</t></is></c></row>')),
    ],
)  # fmt: skip
def test_files_with_secrets(one: Describe, name: str, data: bytes) -> None:
    found = one(name, None, data)
    assert "hunter2" not in str(found)
    assert found.facts


def test_clean_line() -> None:
    assert clean_line("a\x00\tb\u202e\u200bc\U000e0041\r\n d\ud800") == "a bc d"
