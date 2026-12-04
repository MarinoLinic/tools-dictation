"""Generate the Windows multi-size icon from the shared vector mark."""
from pathlib import Path
import struct
import sys

from PySide6 import QtSvg  # Load Qt's vector image plugin.
from PySide6.QtCore import QBuffer, QIODevice, QSize
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dictation.brand import app_icon

application = QApplication(sys.argv[:1])
icon = app_icon()
sizes = (16, 20, 24, 32, 40, 48, 64, 128, 256)
directory = bytearray(struct.pack('<HHH', 0, 1, len(sizes)))
images = bytearray()
offset = len(directory) + 16 * len(sizes)
for size in sizes:
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not icon.pixmap(QSize(size, size)).save(buffer, 'PNG'):
        raise SystemExit(f'Could not render icon at {size}px')
    image = bytes(buffer.data())
    dimension = size % 256
    directory += struct.pack('<BBBBHHII', dimension, dimension, 0, 0, 1, 32, len(image), offset)
    images += image
    offset += len(image)
(ROOT / 'assets' / 'dictation.ico').write_bytes(directory + images)
