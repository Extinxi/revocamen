# Builds dist/Revocamen, with the app and the small program that Claude Code starts:
#     python -m PyInstaller packaging/revocamen.spec
# Two programs share one folder, and nothing is unpacked at start, so the hook starts fast.
import sys
from pathlib import Path

sys.path.insert(0, SPECPATH)
from make_guide import make
from make_licenses import make as make_licenses

ROOT = Path(SPECPATH).parent
SOURCE = ROOT / "src"
DATA = [
    (str(SOURCE / "revocamen" / "ui"), "revocamen/ui"),
    (str(SOURCE / "revocamen" / "prompts"), "revocamen/prompts"),
    # The ravens that the app picks from by itself. ICON is the program's own.
    (str(ROOT / "docs" / "assets" / "raven-white.ico"), "revocamen"),
    (str(ROOT / "docs" / "assets" / "raven-black.ico"), "revocamen"),
    (str(make()), "revocamen"),  # guide.html
    (str(make_licenses()), "."),  # licenses.txt
]
ICON = str(ROOT / "docs" / "assets" / "raven.ico")


def program(script, name, data, console):
    parts = Analysis(
        [str(ROOT / "packaging" / script)], pathex=[str(SOURCE)], datas=data,
        excludes=["setuptools", "pkg_resources"],  # a tool of cffi that the app never uses
    )
    exe = EXE(
        PYZ(parts.pure), parts.scripts, exclude_binaries=True, name=name, icon=ICON,
        console=console, upx=False, version=str(ROOT / "packaging" / "version.txt"),
    )
    return [exe, parts.binaries, parts.datas]


COLLECT(
    *program("app.py", "Revocamen", DATA, console=False),
    *program("hook.py", "revocamen-hook", [], console=True),
    name="Revocamen", upx=False,
)
