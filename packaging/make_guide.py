"""Makes guide.html from docs/GUIDE.md, for the "Read the guide" button in the app.

    python packaging/make_guide.py [target file]

Needs nothing but Python. It knows only the Markdown that the guide uses: headings,
paragraphs, simple lists, tables, bold, code and links. All text is escaped, so nothing in
the guide can become HTML. Markdown that it doesn't know stops the build, so that nobody
gets a guide with stray marks in it.
"""

import re
import sys
from base64 import b64encode
from html import escape
from itertools import groupby
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "docs" / "GUIDE.md"
TARGET = ROOT / "build" / "guide.html"
ASSETS = ROOT / "docs" / "assets"

# The colours and letters of src/revocamen/ui/style.css.
STYLE = """
:root {
  color-scheme: light dark;
  --paper: #ffffff; --ink: #131313; --soft: #5f5f5f; --line: #e6e6e4; --raised: #f5f5f4;
}
@media (prefers-color-scheme: dark) {
  :root { --paper: #1b1b1b; --ink: #f1f1f1; --soft: #a6a6a6; --line: #2e2e2e; --raised: #111111; }
}
* { box-sizing: border-box; }
body {
  max-width: 760px; margin: 0 auto; padding: 40px 24px 80px; background: var(--paper);
  color: var(--ink); font: 16px/1.6 "Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif;
}
header { display: flex; align-items: center; gap: 10px; font-weight: 600; margin-bottom: 28px; }
h1 { font-size: 28px; line-height: 1.25; font-weight: 600; letter-spacing: -.01em; margin: 0 0 12px; }
h2 { font-size: 19px; font-weight: 600; margin: 36px 0 8px; }
h3 { font-size: 16px; font-weight: 600; margin: 24px 0 6px; }
p { margin: 0 0 12px; }
ol, ul { margin: 0 0 12px; padding-left: 24px; }
li { margin: 6px 0; }
a { color: inherit; text-underline-offset: 3px; }
code {
  font: 14px "Cascadia Mono", Consolas, monospace; background: var(--raised);
  border: 1px solid var(--line); border-radius: 6px; padding: 1px 5px; overflow-wrap: anywhere;
}
table { width: 100%; border-collapse: collapse; margin: 12px 0; }
th, td { text-align: left; vertical-align: top; padding: 10px 12px 10px 0; border-bottom: 1px solid var(--line); }
th { color: var(--soft); font-size: 14px; font-weight: 600; }
:focus-visible { outline: 2px solid var(--ink); outline-offset: 2px; }
"""

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Revocamen guide</title>
<style>{style}</style>
</head>
<body>
<header><picture><source srcset="{dark}" media="(prefers-color-scheme: dark)"><img src="{light}" alt="" width="34" height="34"></picture>Revocamen</header>
<main>
{body}
</main>
</body>
</html>
"""

KINDS = (
    ("unknown", re.compile(r"```|~~~|>|!\[|[*+] |#{4}|---+$")),
    ("heading", re.compile(r"(#{1,3}) +")),
    ("ol", re.compile(r"\d+\. +")),
    ("ul", re.compile(r"- +")),
    ("table", re.compile(r"\|")),
)
PIECE = re.compile(r"`([^`]+)`|\*\*(.+?)\*\*|\[([^\]]+)\]\(([^)\s]+)\)")


def inline(text: str) -> str:
    """One line of text as HTML, with its bold words, code and links."""
    parts, place = [], 0
    for found in PIECE.finditer(text):
        parts.append(escape(text[place : found.start()]))
        code, bold, label, address = found.groups()
        if code:
            parts.append(f"<code>{escape(code)}</code>")
        elif bold:
            parts.append(f"<strong>{inline(bold)}</strong>")
        elif address.startswith("https://"):
            parts.append(f'<a href="{escape(address)}">{inline(label)}</a>')
        else:
            parts.append(inline(label))  # a file of the project, which isn't installed
        place = found.end()
    return "".join(parts) + escape(text[place:])


def body(markdown: str) -> str:
    """The guide as HTML, without the page around it. Raises ValueError for Markdown that
    this doesn't know."""
    # A line that starts with spaces goes on with the one above it.
    lines = re.sub(r"\n[ \t]+(?=\S)", " ", markdown.strip()).splitlines()
    parts: list[str] = []
    for kind, group in groupby(lines, _kind):
        found = list(group)
        if kind == "unknown":
            raise ValueError(f"make_guide.py doesn't know this Markdown: {found[0]!r}")
        if kind == "heading":
            for line in found:
                marks, _, text = line.partition(" ")
                parts.append(f"<h{len(marks)}>{inline(text.strip())}</h{len(marks)}>")
        elif kind in ("ol", "ul"):
            items = [f"<li>{inline(_without_mark(line))}</li>" for line in found]
            parts.append("\n".join([f"<{kind}>", *items, f"</{kind}>"]))
        elif kind == "table":
            parts.append(_table(found))
        elif kind == "text":
            parts.append(f"<p>{inline(' '.join(found))}</p>")
    return "\n".join(parts)


def _kind(line: str) -> str:
    if not line.strip():
        return "nothing"
    return next((kind for kind, start in KINDS if start.match(line)), "text")


def _without_mark(line: str) -> str:
    return line.partition(" ")[2].strip()


def _table(lines: list[str]) -> str:
    rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in lines]
    if len(rows) < 2 or not all(re.fullmatch(r":?-+:?", cell) for cell in rows[1]):
        raise ValueError(f"make_guide.py doesn't know this table: {lines[0]!r}")
    head = "".join(f'<th scope="col">{inline(cell)}</th>' for cell in rows[0])
    rest = ["".join(f"<td>{inline(cell)}</td>" for cell in row) for row in rows[2:]]
    return "\n".join(
        [f"<table>\n<thead><tr>{head}</tr></thead>\n<tbody>"]
        + [f"<tr>{row}</tr>" for row in rest]
        + ["</tbody>\n</table>"]
    )


def _picture(name: str) -> str:
    return "data:image/svg+xml;base64," + b64encode((ASSETS / name).read_bytes()).decode()


def make(target: Path = TARGET) -> Path:
    """Write the whole page, and return where it is."""
    page = PAGE.format(
        style=STYLE,
        light=_picture("raven.svg"),
        dark=_picture("raven-dark.svg"),
        body=body(SOURCE.read_text(encoding="utf-8")),
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(page, encoding="utf-8")
    return target


if __name__ == "__main__":
    print(make(Path(sys.argv[1]) if len(sys.argv) > 1 else TARGET))
