import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from revocamen.scan import long_path

windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")

HOUR_NS = 3600 * 1_000_000_000

# Opens a file with no sharing, says so, and holds it until its input closes.
LOCKER = """
import ctypes, sys
from ctypes import wintypes
create = ctypes.WinDLL("kernel32").CreateFileW
create.restype = wintypes.HANDLE
create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
handle = create(sys.argv[1], 0xC0000000, 0, None, 3, 0, None)
print("failed" if handle == wintypes.HANDLE(-1).value else "locked", flush=True)
sys.stdin.read()
"""


def write(path: Path, data: bytes) -> Path:
    """Create a file dated an hour ago, so that its date counts as settled."""
    full = long_path(path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as file:
        file.write(data)
    old = time.time_ns() - HOUR_NS
    os.utime(full, ns=(old, old))
    return path


@contextmanager
def locked(path: Path) -> Iterator[None]:
    process = subprocess.Popen(
        [sys.executable, "-c", LOCKER, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "locked"
        yield
    finally:
        process.communicate()


@pytest.fixture
def junction(tmp_path: Path) -> Iterator[Callable[[Path, Path], None]]:
    base = tmp_path.resolve()
    made: list[Path] = []

    def make(link: Path, target: Path) -> None:
        assert link.parent.resolve().is_relative_to(base)
        assert target.resolve().is_relative_to(base)
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
        )
        made.append(link)

    yield make
    for link in made:
        if os.path.isjunction(link):
            os.rmdir(link)  # removes the junction only, never what it points to


@pytest.fixture
def symlink(tmp_path: Path) -> Callable[[Path, Path], None]:
    base = tmp_path.resolve()

    def make(link: Path, target: Path) -> None:
        assert link.parent.resolve().is_relative_to(base)
        assert target.resolve().is_relative_to(base)
        try:
            os.symlink(target, link, target_is_directory=target.is_dir())
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                pytest.skip("Windows doesn't let this account create symlinks (error 1314)")
            raise

    return make
