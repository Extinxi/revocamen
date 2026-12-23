"""Checks that the package can be imported and that links between the project's documents work."""

import re
from pathlib import Path

import revocamen

ROOT = Path(__file__).resolve().parents[1]


def test_package_describes_itself() -> None:
    assert revocamen.__doc__


def test_links_between_documents_exist() -> None:
    missing = []
    for page in [*ROOT.glob("*.md"), *ROOT.glob("docs/*.md")]:
        text = page.read_text(encoding="utf-8")
        for link in re.findall(r"\]\((?!https?:|mailto:|#)([^)#]+)", text):
            if not (page.parent / link).exists():
                missing.append(f"{page.name}: {link}")
    assert missing == []
