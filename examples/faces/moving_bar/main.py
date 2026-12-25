"""Example face: a bright bar that moves one step to the right every second."""

from __future__ import annotations

import os
import struct
import time
import zlib

WIDTH, HEIGHT = 64, 54
BAR_WIDTH = 8
BACKGROUND = bytes((0, 0, 32))
BAR = bytes((255, 160, 0))


def make_png(rows: list[bytes]) -> bytes:
    """Build a PNG from rows of RGB pixels, using only the standard library."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        checksum = struct.pack(">I", zlib.crc32(kind + body))
        return struct.pack(">I", len(body)) + kind + body + checksum

    header = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"".join(b"\0" + row for row in rows))
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    )


def show(picture: bytes) -> None:
    """Hand a picture over: write it next to the output file, then rename it."""
    output = os.environ["JSAUX_FACE_OUTPUT"]
    with open(output + ".tmp", "wb") as handle:
        handle.write(picture)
    os.replace(output + ".tmp", output)


def main() -> None:
    position = 0
    while True:
        row = [BACKGROUND] * WIDTH
        for offset in range(BAR_WIDTH):
            row[(position + offset) % WIDTH] = BAR
        show(make_png([b"".join(row)] * HEIGHT))
        position = (position + 1) % WIDTH
        time.sleep(1)


if __name__ == "__main__":
    main()
