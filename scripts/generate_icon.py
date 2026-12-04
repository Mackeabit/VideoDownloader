"""Render the original SVG into transparent PNG and multi-size Windows ICO.

Uses the existing PySide6 build environment; no extra image package is needed.
The application loads the generated ICO and does not require QtSvg at runtime.
"""
from pathlib import Path
import struct

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parents[1]
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def main():
    assets = ROOT / 'assets'
    renderer = QSvgRenderer(str(assets / 'app.svg'))
    if not renderer.isValid():
        raise ValueError('Invalid application SVG')
    original = QImage(1024, 1024, QImage.Format.Format_ARGB32)
    original.fill(Qt.GlobalColor.transparent)
    painter = QPainter(original)
    renderer.render(painter)
    painter.end()
    frames = []
    for size in SIZES:
        frame = original.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                                Qt.TransformationMode.SmoothTransformation)
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not frame.save(buffer, 'PNG'):
            raise RuntimeError('PNG encoding failed')
        frames.append(bytes(data))
    offset = 6 + 16 * len(frames)
    directory = bytearray(struct.pack('<HHH', 0, 1, len(frames)))
    for size, frame in zip(SIZES, frames):
        dimension = size if size < 256 else 0
        directory.extend(struct.pack('<BBBBHHII', dimension, dimension, 0, 0, 1, 32, len(frame), offset))
        offset += len(frame)
    (assets / 'app.ico').write_bytes(bytes(directory) + b''.join(frames))
    preview = original.scaled(256, 256, Qt.AspectRatioMode.KeepAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
    if not preview.save(str(assets / 'app.png')):
        raise RuntimeError('Preview encoding failed')
    print('Created app.ico and app.png from app.svg; sizes: ' + ', '.join(map(str, SIZES)))


if __name__ == '__main__':
    main()
