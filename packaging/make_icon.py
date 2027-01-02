"""Writes packaging/charon.ico from the drawing in charon/hud.py.

Run it from the repository root after changing the emblem:

    python packaging/make_icon.py

The drawing is code, so the icon has no other source. Sizes below 256
are stored as plain bitmaps, which every Windows dialog can read.
"""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def _bitmap(image) -> bytes:
    """One picture as a 32 bit bitmap with an empty mask, bottom up."""
    size = image.width()
    lines = bytes(image.constBits())
    step = image.bytesPerLine()
    rows = b"".join(
        lines[y * step : y * step + size * 4] for y in range(size - 1, -1, -1)
    )
    mask = bytes(((size + 31) // 32) * 4 * size)
    header = struct.pack(
        "<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, len(rows) + len(mask),
        0, 0, 0, 0,
    )
    return header + rows + mask


def _png(image) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray

    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QBuffer.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data)


def build() -> bytes:
    from PySide6.QtGui import QGuiApplication, QImage

    from charon.hud import icon_pixmap

    _app = QGuiApplication.instance() or QGuiApplication([])
    pictures = []
    for size in SIZES:
        image = icon_pixmap(size).toImage()
        image = image.convertToFormat(QImage.Format.Format_ARGB32)
        pictures.append(_png(image) if size == 256 else _bitmap(image))
    offset = 6 + 16 * len(SIZES)
    table = struct.pack("<HHH", 0, 1, len(SIZES))
    for size, data in zip(SIZES, pictures):
        table += struct.pack(
            "<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset
        )
        offset += len(data)
    return table + b"".join(pictures)


if __name__ == "__main__":
    target = ROOT / "packaging" / "charon.ico"
    target.write_bytes(build())
    print(f"{target} written")
