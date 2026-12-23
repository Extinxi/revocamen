"""Makes licenses.txt: our own license, and those of everything that the installer holds.

    python packaging/make_licenses.py [target file]

Run it with the Python that builds the package. Most of these licenses ask that their text
goes along with the program. A part without a text stops the build, so that nobody gets an
installer without it.
"""

import re
import sys
from importlib.metadata import Distribution, distribution
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "build" / "licenses.txt"
EXTRA = Path(__file__).resolve().parent / "licenses"  # for parts that don't bring their own

# What PyInstaller puts in the package. Its own license covers the small starter program.
PACKAGES = (
    "pywebview", "pythonnet", "clr_loader", "cffi", "pycparser", "bottle", "proxy_tools",
    "typing_extensions", "pyinstaller",
)  # fmt: skip
LICENSE_FILE = re.compile(r"(licen[cs]e|copying|notice)[^/]*", re.IGNORECASE)


def text_of(package: Distribution) -> str:
    """The license texts of an installed package. Raises LookupError if there is none."""
    found = [
        Path(str(package.locate_file(file))).read_text(encoding="utf-8")
        for file in package.files or []
        if ".dist-info/" in file.as_posix() and LICENSE_FILE.fullmatch(file.name)
    ]
    ours = EXTRA / f"{package.name}.txt"
    if not found and ours.is_file():
        found = [ours.read_text(encoding="utf-8")]
    if not found:
        raise LookupError(f"No license text for {package.name}.")
    return "\n\n".join(found)


def python_license() -> str:
    """The license of Python itself."""
    for name in ("LICENSE.txt", "LICENSE"):
        for folder in (Path(sys.base_prefix), Path(sys.base_prefix) / "Lib"):
            if (folder / name).is_file():
                return (folder / name).read_text(encoding="utf-8")
    raise LookupError("No license text for Python.")


def make(target: Path = TARGET) -> Path:
    """Write the file and return its path."""
    parts = [
        ("Revocamen", (ROOT / "LICENSE.md").read_text(encoding="utf-8")),
        (f"Python {sys.version.split()[0]}", python_license()),
        (
            "Libraries inside Python, such as OpenSSL",
            (EXTRA / "Python libraries.txt").read_text(encoding="utf-8"),
        ),
        ("Microsoft WebView2", (EXTRA / "WebView2.txt").read_text(encoding="utf-8")),
    ]
    for name in PACKAGES:
        package = distribution(name)
        parts.append((f"{package.name} {package.version}", text_of(package)))
    line = "=" * 80
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "\n\n".join(f"{line}\n{name}\n{line}\n\n{text.strip()}" for name, text in parts) + "\n",
        encoding="utf-8",
    )
    return target


if __name__ == "__main__":
    print(make(*map(Path, sys.argv[1:2])))
