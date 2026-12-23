import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Loaded by its path: "packaging" is also the name of a well-known package.
_spec = importlib.util.spec_from_file_location("make_guide", ROOT / "packaging" / "make_guide.py")
assert _spec and _spec.loader
make_guide = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(make_guide)
body = make_guide.body


def test_the_real_guide(tmp_path: Path) -> None:
    text = make_guide.make(tmp_path / "new" / "guide.html").read_text(encoding="utf-8")
    assert "<h1>Guide</h1>" in text and "<table>" in text and "<ol>" in text
    main = text.partition("<main>")[2].partition("</main>")[0]
    assert "**" not in main and "`" not in main and "](" not in main and "<script" not in text


def test_all_that_the_guide_uses() -> None:
    assert body("# One\n\n## Two") == "<h1>One</h1>\n<h2>Two</h2>"
    assert body("a\nb\n\nc") == "<p>a b</p>\n<p>c</p>"
    assert body("1. a\n2. **b** `c`") == (
        "<ol>\n<li>a</li>\n<li><strong>b</strong> <code>c</code></li>\n</ol>"
    )
    assert body("- a\n  goes on\n- b") == "<ul>\n<li>a goes on</li>\n<li>b</li>\n</ul>"
    table = body("| A | B |\n| --- | --- |\n| 1 | **2** |")
    assert '<th scope="col">A</th>' in table and "<td><strong>2</strong></td>" in table
    assert body("[x](https://a.example/?b=1&c=2)") == (
        '<p><a href="https://a.example/?b=1&amp;c=2">x</a></p>'
    )


@pytest.mark.parametrize(
    "text",
    [
        "<script>alert(1)</script>",
        "# <img src=x onerror=alert(1)>",
        "- **<b>x</b>**",
        "`<i>` & <i>",
        "| <u>a</u> |\n| --- |\n| <u>b</u> |",
        "[<i>x</i>](https://a.example)",
    ],
)
def test_nothing_in_the_text_becomes_html(text: str) -> None:
    made = body(text)
    for tag in ("<script", "<img", "<b>", "<i>", "<u>"):
        assert tag not in made
    assert "&lt;" in made


def test_links() -> None:
    assert 'href="https://a.example/&quot;onclick=x"' in body('[x](https://a.example/"onclick=x)')
    for address in ("javascript:alert", "http://a.example", "DESIGN.md", "file:///C:/x"):
        assert body(f"[x]({address})") == "<p>x</p>"


@pytest.mark.parametrize("text", ["```\ncode\n```", "> quote", "![x](y.png)", "* item", "| a |"])
def test_unknown_markdown_stops_the_build(text: str) -> None:
    with pytest.raises(ValueError, match="doesn't know"):
        body(text)
