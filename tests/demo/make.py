"""Makes a copy of the app's page that works in a browser, with invented tasks.

    python tests/demo/make.py

It writes to build/demo. Open index.html there, or index.html#welcome for the first start.
"""

import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent.parent
TARGET = PROJECT / "build" / "demo"

if __name__ == "__main__":
    shutil.copytree(PROJECT / "src" / "revocamen" / "ui", TARGET, dirs_exist_ok=True)
    shutil.copy(HERE / "demo.js", TARGET)
    page = (TARGET / "index.html").read_text(encoding="utf-8")
    script = '<script src="app.js"></script>'
    assert page.count(script) == 1
    page = page.replace(script, f'<script src="demo.js"></script>\n{script}')
    (TARGET / "index.html").write_text(page, encoding="utf-8")
    print(TARGET / "index.html")
