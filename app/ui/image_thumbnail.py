"""Bounded thumbnail loading shared by chat attachment widgets.

Inline previews request a scaled read from ``QImageReader`` instead of
decoding the full image with ``QPixmap(path)``.  The requested decode size
accounts for the display box in logical pixels, the screen device pixel
ratio and the image's orientation metadata, so thumbnails stay sharp on high
DPI screens without keeping full-resolution bitmaps alive for every bubble.
"""

from __future__ import annotations

import math

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QImageIOHandler, QImageReader, QPixmap
from PyQt6.QtWidgets import QApplication


def _resolve_device_pixel_ratio(device_pixel_ratio: float | None) -> float:
    if device_pixel_ratio is not None:
        try:
            value = float(device_pixel_ratio)
        except (TypeError, ValueError):
            value = 0.0
        if math.isfinite(value) and value > 0:
            return value
    app = QApplication.instance()
    screen = app.primaryScreen() if app is not None else None
    if screen is not None:
        value = float(screen.devicePixelRatio())
        if math.isfinite(value) and value > 0:
            return value
    return 1.0


def _physical_target(max_width: int, max_height: int, dpr: float) -> QSize:
    width = max(1, int(round(max(1, max_width) * dpr)))
    height = max(1, int(round(max(1, max_height) * dpr)))
    return QSize(width, height)


def _fit_size(source: QSize, target: QSize) -> QSize:
    if source.width() <= 0 or source.height() <= 0:
        return QSize()
    return source.scaled(target, Qt.AspectRatioMode.KeepAspectRatio)


def _flag_value(flag) -> int:
    value = getattr(flag, "value", None)
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _rotates_quarter_turn(reader: QImageReader) -> bool:
    rotation = reader.transformation()
    if rotation is None:
        return False
    transformations = getattr(QImageIOHandler, "Transformation", None)
    rotate_90 = _flag_value(
        getattr(transformations, "TransformationRotate90", 0)
    )
    rotate_270 = _flag_value(
        getattr(transformations, "TransformationRotate270", 0)
    )
    return bool(_flag_value(rotation) & (rotate_90 | rotate_270))


def _pixmap_from_reader(file_path: str, target: QSize, dpr: float) -> QPixmap:
    reader = QImageReader(file_path)
    reader.setAutoTransform(True)
    source_size = reader.size()
    request_box = target
    if _rotates_quarter_turn(reader):
        # scaledSize is applied before the auto-transform rotates the pixels.
        request_box = QSize(target.height(), target.width())
    requested = _fit_size(source_size, request_box)
    if requested.isValid() and not requested.isEmpty():
        reader.setScaledSize(requested)
    image = reader.read()
    if image.isNull():
        return QPixmap()
    final_size = _fit_size(image.size(), target)
    if final_size.isValid() and not final_size.isEmpty() and image.size() != final_size:
        image = image.scaled(
            final_size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    if image.isNull():
        return QPixmap()
    pixmap = QPixmap.fromImage(image)
    if pixmap.isNull():
        return QPixmap()
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


def _pixmap_from_full_read(file_path: str, target: QSize, dpr: float) -> QPixmap:
    pixmap = QPixmap(file_path)
    if pixmap.isNull():
        return QPixmap()
    final_size = _fit_size(pixmap.size(), target)
    if final_size.isValid() and not final_size.isEmpty() and pixmap.size() != final_size:
        pixmap = pixmap.scaled(
            final_size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    if pixmap.isNull():
        return QPixmap()
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


def load_thumbnail_pixmap(
    file_path: str,
    max_width: int,
    max_height: int,
    *,
    device_pixel_ratio: float | None = None,
) -> QPixmap:
    """Load ``file_path`` as a thumbnail fitted inside the logical box.

    Returns a null ``QPixmap`` when the file is missing, corrupt or in a format
    this Qt build cannot decode.  No decoded thumbnail is cached in memory.
    """
    if not file_path:
        return QPixmap()
    dpr = _resolve_device_pixel_ratio(device_pixel_ratio)
    target = _physical_target(max_width, max_height, dpr)
    pixmap = _pixmap_from_reader(str(file_path), target, dpr)
    if not pixmap.isNull():
        return pixmap
    # Format plugins that cannot scale inside QImageReader still get one
    # fallback attempt through QPixmap's decoder.
    return _pixmap_from_full_read(str(file_path), target, dpr)


def logical_pixmap_size(pixmap: QPixmap) -> QSize:
    """Return the logical (device-independent) size of ``pixmap``."""
    if pixmap.isNull():
        return QSize()
    dpr = pixmap.devicePixelRatio() or 1.0
    return QSize(
        max(1, int(round(pixmap.width() / dpr))),
        max(1, int(round(pixmap.height() / dpr))),
    )
