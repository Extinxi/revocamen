import os
import struct
import zlib
from pathlib import Path

import pytest

from revocamen import icons

ASSETS = Path(__file__).resolve().parents[1] / "docs" / "assets"


def largest(path: Path) -> list[bytes]:
    """The rows of the largest picture in an icon, with four bytes for each pixel."""
    data = path.read_bytes()
    count = struct.unpack_from("<H", data, 4)[0]
    length, start = struct.unpack_from("<II", data, 6 + 16 * (count - 1) + 8)
    picture = data[start : start + length]
    begin = picture.index(b"IDAT") + 4
    size = struct.unpack(">I", picture[begin - 8 : begin - 4])[0]
    raw = zlib.decompress(picture[begin : begin + size])
    return [raw[row * 1025 + 1 : (row + 1) * 1025] for row in range(256)]


@pytest.mark.parametrize("name", ["raven.ico", "raven-white.ico", "raven-black.ico"])
def test_nothing_is_behind_the_raven(name: str) -> None:
    rows = largest(ASSETS / name)
    for row in (rows[0], rows[-1]):
        assert not any(row[3::4])  # all of it can be seen through
    solid = sum(alpha == 255 for row in rows for alpha in row[3::4])
    assert 0.2 < solid / 256**2 < 0.7


def test_the_raven_is_light_for_dark_places_and_dark_for_light_ones() -> None:
    def shade(light: bool) -> int:
        rows = largest(icons.icon_file(light))
        return next(row[i] for row in rows for i in range(0, 1024, 4) if row[i + 3] == 255)

    assert shade(light=False) > 200 > 60 > shade(light=True)


@pytest.mark.skipif(os.name != "nt", reason="reads the registry")
def test_reads_the_theme_and_knows_what_windows_does_without_it() -> None:
    import winreg

    key = rf"Software\RevocamenTest-{os.getpid()}"
    assert not icons.is_light(icons.TASKBAR, key) and icons.is_light(icons.WINDOWS, key)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as theme:
        try:
            winreg.SetValueEx(theme, icons.TASKBAR, 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(theme, icons.WINDOWS, 0, winreg.REG_DWORD, 0)
            assert icons.is_light(icons.TASKBAR, key) and not icons.is_light(icons.WINDOWS, key)
        finally:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
