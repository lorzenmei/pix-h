"""从 assets/pix.svg 生成多尺寸 assets/pix.ico 与 assets/pix.png。

用法:  python scripts/make_icon.py
依赖:  PySide6(离屏渲染 SVG) + Pillow(组装 .ico)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
SVG = ROOT / "assets" / "pix.svg"
ICO = ROOT / "assets" / "pix.ico"
PNG = ROOT / "assets" / "pix.png"
SIZES = [16, 24, 32, 48, 64, 128, 256]


def rasterize() -> dict[int, "object"]:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QByteArray, Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    renderer = QSvgRenderer(QByteArray(SVG.read_bytes()))
    if not renderer.isValid():
        raise RuntimeError(f"SVG 无效: {SVG}")
    # Render at the reference's native resolution, then use nearest-neighbor
    # scaling: QSvgRenderer antialiases fractional edges even for crispEdges SVGs.
    source = QImage(renderer.viewBoxF().size().toSize(), QImage.Format_ARGB32)
    source.fill(0)
    painter = QPainter(source)
    renderer.render(painter)
    painter.end()
    return {
        size: source.scaled(size, size, Qt.IgnoreAspectRatio, Qt.FastTransformation)
        for size in SIZES
    }


def build_ico(images) -> None:
    from PIL import Image

    frames = []
    for size, img in images.items():
        ptr = img.constBits()
        bytes_per_line = img.bytesPerLine()
        data = bytes(ptr.asarray() if hasattr(ptr, "asarray") else ptr)
        pil = Image.frombytes("RGBA", (size, size), data, "raw", "BGRA", bytes_per_line)
        frames.append(pil)
    base = frames[-1]
    base.save(ICO, format="ICO", sizes=[(f.width, f.height) for f in frames],
              append_images=frames[:-1])
    print(f"✓ 写出 {ICO} ({ICO.stat().st_size} bytes, {len(frames)} 个尺寸)")


def build_png(images) -> None:
    from PIL import Image

    img = images[256]
    ptr = img.constBits()
    data = bytes(ptr.asarray() if hasattr(ptr, "asarray") else ptr)
    pil = Image.frombytes("RGBA", (256, 256), data, "raw", "BGRA", img.bytesPerLine())
    pil.save(PNG, format="PNG")
    print(f"✓ 写出 {PNG}")


def main() -> int:
    images = rasterize()
    build_ico(images)
    build_png(images)
    return 0


if __name__ == "__main__":
    sys.exit(main())
