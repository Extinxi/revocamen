"""Draws the icons in docs/assets from raven.svg. None of them has anything behind the raven.

    python packaging/make_icon.py

- raven.ico is the program's own, for the taskbar, the Start menu and folders. Windows can't
  change it with the theme, so it is white with a thin dark edge. The edge can't be seen on
  a dark taskbar, and keeps the raven visible on a light one.
- raven-white.ico and raven-black.ico are for the places where the app picks one itself.

Needs nothing but Python. It reads only the few path commands that the logo uses.
"""

import re
import struct
import zlib
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "docs" / "assets"
SIZES = (16, 20, 24, 32, 40, 48, 64, 256)
BOX = 512  # the logo's own size
FINE = 6  # points per pixel, in each direction
EDGE = 18  # how thick the line around the raven is, in the logo's own size
BLACK, WHITE = 0x11, 0xF5  # as in the two logos

Point = tuple[float, float]


def outlines(path: str) -> list[list[Point]]:
    """The shapes of an SVG path with M, C, Z and small half circles (a), as points."""
    tokens = re.findall(r"[MCZa]|-?[\d.]+", path)
    shapes: list[list[Point]] = []
    command = ""
    while tokens:
        if tokens[0].isalpha():
            command = tokens.pop(0)
            if command == "Z":
                continue
        take = lambda n: [float(tokens.pop(0)) for _ in range(n)]  # noqa: E731
        if command == "M":
            shapes.append([tuple(take(2))])
        elif command == "C":
            (x0, y0), (x1, y1, x2, y2, x3, y3) = shapes[-1][-1], take(6)
            for step in range(1, 33):
                t, u = step / 32, 1 - step / 32
                a, b, c, d = u**3, 3 * u * u * t, 3 * u * t * t, t**3
                shapes[-1].append(
                    (a * x0 + b * x1 + c * x2 + d * x3, a * y0 + b * y1 + c * y2 + d * y3)
                )
        elif command == "a":
            # The eye: two half circles, so a full circle between the two ends.
            radius, *_, dx, dy = take(7)
            assert dy == 0 and abs(dx) == 2 * radius
            x, y = shapes[-1][-1]
            sign = 1 if dx > 0 else -1
            for step in range(1, 17):
                turn = 1 - 2 * step / 16
                height = radius * (1 - turn * turn) ** 0.5
                shapes[-1].append((x + radius * sign * (1 - turn), y - sign * height))
    return shapes


def crossings(shapes: list[list[Point]], y: float) -> list[float]:
    found = []
    for shape in shapes:
        for (x0, y0), (x1, y1) in zip(shape, shape[1:] + shape[:1]):
            if (y0 <= y) != (y1 <= y):
                found.append(x0 + (y - y0) * (x1 - x0) / (y1 - y0))
    return sorted(found)


def mask(shapes: list[list[Point]], points: int) -> list[int]:
    """The raven on a square of points x points, one number for each row and one bit for
    each point. It is made as large as fits, with room for the edge."""
    xs, ys = zip(*(point for shape in shapes for point in shape))
    room = BOX - 2 * EDGE
    scale = room / max(max(xs) - min(xs), max(ys) - min(ys))
    left = (BOX - scale * (min(xs) + max(xs))) / 2
    top = (BOX - scale * (min(ys) + max(ys))) / 2
    rows = []
    for row in range(points):
        across = crossings(shapes, ((row + 0.5) * BOX / points - top) / scale)
        bits = 0
        for start, end in zip(across[::2], across[1::2]):
            first, last = (round((x * scale + left) * points / BOX) for x in (start, end))
            bits |= (1 << last) - (1 << first)
        rows.append(bits)
    return rows


def widen(rows: list[int], by: int) -> list[int]:
    """The same picture with everything `by` points thicker on all sides."""
    whole = (1 << len(rows)) - 1
    wide = [0] * len(rows)
    for down in range(-by, by + 1):
        across = int((by * by - down * down) ** 0.5)
        for row, bits in enumerate(rows):
            if bits and 0 <= row + down < len(rows):
                for step in range(across + 1):
                    wide[row + down] |= (bits << step | bits >> step) & whole
    return wide


def draw(shapes: list[list[Point]], size: int, grey: int, edge: int | None) -> bytes:
    """One picture as PNG: the raven in one shade of grey, with nothing behind it, and a
    thin line in the shade `edge` around it if that isn't None."""
    raven = mask(shapes, size * FINE)
    whole = raven if edge is None else widen(raven, round(EDGE * size * FINE / BOX))
    one = (1 << FINE) - 1
    rows = []
    for row in range(0, size * FINE, FINE):
        line = bytearray([0])
        for column in range(0, size * FINE, FINE):
            inside = sum((bits >> column & one).bit_count() for bits in raven[row : row + FINE])
            covered = sum((bits >> column & one).bit_count() for bits in whole[row : row + FINE])
            around = covered - inside
            shade = round((grey * inside + (edge or 0) * around) / covered) if covered else 0
            line += bytes([shade, shade, shade, round(255 * covered / FINE**2)])
        rows.append(bytes(line))
    head = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    parts = ((b"IHDR", head), (b"IDAT", zlib.compress(b"".join(rows), 9)), (b"IEND", b""))
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
        for name, data in parts
    )


def icon(shapes: list[list[Point]], grey: int, edge: int | None = None) -> bytes:
    """All sizes in one icon file."""
    pictures = [draw(shapes, size, grey, edge) for size in SIZES]
    place = 6 + 16 * len(SIZES)
    head = struct.pack("<HHH", 0, 1, len(SIZES))
    for size, picture in zip(SIZES, pictures):
        head += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(picture), place)
        place += len(picture)
    return head + b"".join(pictures)


def main() -> None:
    svg = (ASSETS / "raven.svg").read_text(encoding="utf-8")
    found = re.search(r' d="([^"]+)"', svg)
    assert found
    shapes = outlines(found[1])
    (ASSETS / "raven.ico").write_bytes(icon(shapes, WHITE, edge=BLACK))
    (ASSETS / "raven-white.ico").write_bytes(icon(shapes, WHITE))
    (ASSETS / "raven-black.ico").write_bytes(icon(shapes, BLACK))


if __name__ == "__main__":
    main()
