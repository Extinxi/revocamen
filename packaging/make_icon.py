"""Draws docs/assets/raven.ico from raven.svg: the black raven on a white tile, so that it
shows on light and dark taskbars.

    python packaging/make_icon.py

Needs nothing but Python. It reads only the few path commands that the logo uses.
"""

import re
import struct
import zlib
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "docs" / "assets"
SIZES = (16, 24, 32, 48, 64, 256)
BOX = 512  # the logo's own size
FINE = 6  # points per pixel, in each direction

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


def draw(shapes: list[list[Point]], size: int) -> bytes:
    """One picture as PNG."""
    corner, edge = 0.2 * BOX, BOX
    scale, move = 0.8, 0.1 * BOX  # the raven inside the tile
    points = size * FINE
    rows = []
    for row in range(size):
        ink, tile = [0] * size, [0] * size
        for part in range(FINE):
            y = (row * FINE + part + 0.5) * BOX / points
            over = max(corner - y, y - (edge - corner), 0)
            side = corner - (corner**2 - over**2) ** 0.5
            across = crossings(shapes, (y - move) / scale)
            for column in range(points):
                x = (column + 0.5) * BOX / points
                if side <= x <= edge - side:
                    tile[column // FINE] += 1
                    inside = sum(edge_x < (x - move) / scale for edge_x in across) % 2
                    ink[column // FINE] += inside
        line = bytearray([0])
        for black, white in zip(ink, tile):
            grey = round(255 - (255 - 17) * black / white) if white else 255
            line += bytes([grey, grey, grey, round(255 * white / FINE**2)])
        rows.append(bytes(line))
    head = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    parts = ((b"IHDR", head), (b"IDAT", zlib.compress(b"".join(rows), 9)), (b"IEND", b""))
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
        for name, data in parts
    )


def main() -> None:
    svg = (ASSETS / "raven.svg").read_text(encoding="utf-8")
    found = re.search(r' d="([^"]+)"', svg)
    assert found
    pictures = [draw(outlines(found[1]), size) for size in SIZES]
    place = 6 + 16 * len(SIZES)
    head = struct.pack("<HHH", 0, 1, len(SIZES))
    for size, picture in zip(SIZES, pictures):
        head += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(picture), place)
        place += len(picture)
    (ASSETS / "raven.ico").write_bytes(head + b"".join(pictures))
    (ASSETS.parent.parent / "build").mkdir(exist_ok=True)
    (ASSETS.parent.parent / "build" / "icon.png").write_bytes(pictures[-1])


if __name__ == "__main__":
    main()
