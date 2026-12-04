#!/usr/bin/env python3
"""Generate the PWA icons as real PNGs, with no image library.

The console runs in a browser that has no Python, but the icons must exist as
files: a manifest that points at a missing icon is not installable, and shipping
a placeholder would be the lie this project avoids elsewhere.

The mark is the product's own: a dark field, a purple grid (the "grid" in
MtaaGrid) and three ascending bars for the engines. Everything is drawn from
pixel arithmetic and written with ``zlib`` + ``struct``.

Usage::

    python scripts/make_pwa_icons.py              # writes into frontend/public/
    python scripts/make_pwa_icons.py --out DIR
"""

from __future__ import annotations

import argparse
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BACKGROUND = (11, 15, 26)      # #0B0F1A, the console's field
GRID = (124, 92, 255)          # #7C5CFF, the accent
GRID_DIM = (40, 33, 66)
BARS = (52, 211, 153)          # #34D399, the "running" colour
BAR_DIM = (20, 60, 52)


def _blank(size: int, colour: tuple[int, int, int]) -> list[list[tuple[int, int, int]]]:
    return [[colour for _ in range(size)] for _ in range(size)]


def _fill(
    canvas: list[list[tuple[int, int, int]]],
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    colour: tuple[int, int, int],
) -> None:
    height = len(canvas)
    width = len(canvas[0])
    for y in range(max(0, y0), min(height, y1)):
        row = canvas[y]
        for x in range(max(0, x0), min(width, x1)):
            row[x] = colour


def draw(size: int, *, padding: float = 0.0) -> list[list[tuple[int, int, int]]]:
    """Render the mark.  ``padding`` keeps a maskable icon inside the safe zone."""

    canvas = _blank(size, BACKGROUND)
    inset = int(size * padding)
    inner = size - 2 * inset
    if inner <= 0:
        return canvas

    # A grid of four cells: two thin lines each way.
    line = max(2, inner // 40)
    for fraction in (0.5,):
        offset = inset + int(inner * fraction)
        _fill(canvas, inset, offset, inset + inner, offset + line, GRID_DIM)
        _fill(canvas, offset, inset, offset + line, inset + inner, GRID_DIM)

    # Three ascending bars, left to right, anchored on the lower half.
    bar_width = max(3, inner // 12)
    gap = max(3, inner // 10)
    baseline = inset + int(inner * 0.82)
    heights = (0.24, 0.38, 0.54)
    total = 3 * bar_width + 2 * gap
    start = inset + (inner - total) // 2
    for index, ratio in enumerate(heights):
        x0 = start + index * (bar_width + gap)
        top = baseline - int(inner * ratio)
        _fill(canvas, x0, top, x0 + bar_width, baseline, BARS)
        # A dim shadow line under each bar keeps the mark readable on dark UI.
        _fill(canvas, x0, baseline, x0 + bar_width, baseline + max(2, line), BAR_DIM)

    # The frame: a single accent line down the left edge, like the console's rail.
    _fill(canvas, inset, inset, inset + line, inset + inner, GRID)
    return canvas


def write_png(path: Path, canvas: list[list[tuple[int, int, int]]]) -> int:
    """Write an 8-bit RGB PNG.  Returns the file size in bytes."""

    height = len(canvas)
    width = len(canvas[0])
    raw = bytearray()
    for row in canvas:
        raw.append(0)  # filter type: none
        for pixel in row:
            raw.extend(pixel)

    def chunk(tag: bytes, payload: bytes) -> bytes:
        body = tag + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(
            ">I", zlib.crc32(body) & 0xFFFFFFFF
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    return len(png)


#: (filename, size, padding).  ``padding`` keeps the mark inside the maskable
#: safe zone, which is what Android crops to a circle.
ICONS = (
    ("icon-192.png", 192, 0.0),
    ("icon-512.png", 512, 0.0),
    ("icon-maskable-512.png", 512, 0.14),
    ("apple-touch-icon.png", 180, 0.08),
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", default=str(ROOT / "frontend" / "public"), help="output directory"
    )
    args = parser.parse_args()
    target = Path(args.out)
    for name, size, padding in ICONS:
        written = write_png(target / name, draw(size, padding=padding))
        print(f"{name:<26} {size}x{size}  {written} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
