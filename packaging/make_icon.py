"""Draws the icons in docs/assets from raven.svg. None of them has anything behind the raven.

- raven.ico is the program's own: white with a thin dark edge. On a dark taskbar only the
  raven is seen, and on a light one the edge shows its shape. A pinned program has one icon
  for both, so it can't be two pictures.
- raven-white.ico and raven-black.ico are for the places where the app picks one itself.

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
FINE = 12  # lines per row of pixels
WHITE, DARK = 255, 19

Point = tuple[float, float]
Span = tuple[float, float]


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


def near(shapes: list[list[Point]], y: float, reach: float) -> list[Span]:
    """Where a line at `y` comes closer to an outline than `reach`."""
    spans = []
    for shape in shapes:
        for (x0, y0), (x1, y1) in zip(shape, shape[1:] + shape[:1]):
            steps = 1 + int(((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5 / 2)
            for step in range(steps):
                off = y - y0 - (y1 - y0) * step / steps
                if abs(off) < reach:
                    x, half = x0 + (x1 - x0) * step / steps, (reach**2 - off**2) ** 0.5
                    spans.append((x - half, x + half))
    return spans


def fill(row: list[float], spans: list[Span]) -> None:
    """Add how much of each pixel the spans cover. Where they overlap counts once."""
    done = 0.0
    for start, end in sorted(spans):
        start, end = max(start, done), min(end, len(row))
        for column in range(int(start), min(int(end) + 1, len(row))):
            row[column] += max(0.0, min(end, column + 1) - max(start, column)) / FINE
        done = max(done, end)


def draw(shapes: list[list[Point]], size: int, shade: int, has_edge: bool) -> bytes:
    """One picture as PNG, with the raven in one shade of grey."""
    edge = max(0.9, size / 36)  # in pixels
    xs, ys = zip(*(point for shape in shapes for point in shape))
    scale = (size - 2 * edge) / (max(xs) - min(xs))
    left = size / 2 - scale * (min(xs) + max(xs)) / 2
    top = size / 2 - scale * (min(ys) + max(ys)) / 2
    shapes = [[(left + x * scale, top + y * scale) for x, y in shape] for shape in shapes]
    rows = []
    for row in range(size):
        raven, both = [0.0] * size, [0.0] * size
        for part in range(FINE):
            y = row + (part + 0.5) / FINE
            across = crossings(shapes, y)
            fill(raven, list(zip(across[::2], across[1::2])))
            if not has_edge:
                continue
            # The eye is filled too, so that it is dark on every background.
            spans = near(shapes, y, edge)
            for shape in shapes:
                across = crossings([shape], y)
                spans += zip(across[::2], across[1::2])
            fill(both, spans)
        line = bytearray([0])
        for inside, all_of_it in zip(raven, both if has_edge else raven):
            grey = round(DARK + (shade - DARK) * min(1, inside / all_of_it)) if all_of_it else DARK
            line += bytes([grey, grey, grey, round(255 * min(1, all_of_it))])
        rows.append(bytes(line))
    head = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    parts = ((b"IHDR", head), (b"IDAT", zlib.compress(b"".join(rows), 9)), (b"IEND", b""))
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
        for name, data in parts
    )


def icon(shapes: list[list[Point]], shade: int, has_edge: bool = False) -> bytes:
    """All sizes in one icon file."""
    pictures = [draw(shapes, size, shade, has_edge) for size in SIZES]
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
    (ASSETS / "raven.ico").write_bytes(icon(shapes, WHITE, has_edge=True))
    (ASSETS / "raven-white.ico").write_bytes(icon(shapes, WHITE))
    (ASSETS / "raven-black.ico").write_bytes(icon(shapes, DARK))


if __name__ == "__main__":
    main()
