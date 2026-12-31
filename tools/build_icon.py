"""Run python -m tools.build_icon to regenerate the Windows application assets."""

from pathlib import Path
from struct import pack

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor

from app.icons import emblem
from app.style import THEMES


def build():
    assets = Path(__file__).resolve().parents[1] / "assets"
    accent = QColor(THEMES["Green Phosphor"])
    sizes = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
    directory = bytearray(pack("<HHH", 0, 1, len(sizes)))
    pixels = bytearray()
    for size in sizes:
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        if not emblem(accent, size).save(buf, "PNG"):
            raise OSError("Cannot encode emblem")
        data = bytes(buf.data())
        offset = 6 + 16 * len(sizes) + len(pixels)
        directory.extend(
            pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        )
        pixels.extend(data)
    (assets / "brain-vault.ico").write_bytes(directory + pixels)
    if not emblem(accent, 1024).save(str(assets / "brain-vault.png")):
        raise OSError("Cannot save emblem")


if __name__ == "__main__":
    build()
