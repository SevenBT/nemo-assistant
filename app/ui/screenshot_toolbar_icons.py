"""Icons for the screenshot toolbar and its annotation properties."""

from functools import lru_cache

from PyQt6.QtCore import QByteArray, QRectF, Qt
from PyQt6.QtGui import QIcon, QImage, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer

from app.config.runtime_paths import ASSETS_DIR

# The full reference shows a 24–27 physical-pixel outline at 150% scaling.
TOOLBAR_ICON_SIZE = 24
_REFERENCE_SIZE = 54
_RASTER_ICONS = (
    "shape", "arrow", "pen", "highlighter", "text", "number", "undo", "redo",
    "pin", "copy", "save", "close", "undo_disabled", "redo_disabled",
)
_OUTLINES = {
    "ocr": '<path d="M3.2 7.8V3.7h4.1m9.4 0h4.1v4.1m0 8.4v4.1h-4.1m-9.4 0H3.2v-4.1M8.3 8.3h7.4M12 8.3v7.4"/>',
    "text_select": '<path d="M3 6h8M3 12h6m-6 6h8m3-13h1a3 3 0 0 1 3 3v8a3 3 0 0 0 3 3h1m0-14h-1a3 3 0 0 0-3 3v8a3 3 0 0 1-3 3h-1"/>',
    "ai": '<path d="M10.5 3.5c.9 4.4 2.5 6.1 6.8 7.1-4.3 1-5.9 2.7-6.8 7.1-1-4.4-2.6-6.1-6.9-7.1 4.3-1 5.9-2.7 6.9-7.1ZM18.8 14v6.8m-3.4-3.4h6.8"/>',
    "rectangle": '<rect x="3" y="5" width="18" height="14"/>',
    "ellipse": '<ellipse cx="12" cy="12" rx="8.9" ry="7.5"/>',
}


@lru_cache(maxsize=1)
def _reference_sheet() -> QImage:
    return QImage(str(ASSETS_DIR / "screenshot-toolbar.png"))


def _reference_icon(name: str) -> QImage:
    column = _RASTER_ICONS.index(name)
    return _reference_sheet().copy(column * _REFERENCE_SIZE, 0, _REFERENCE_SIZE, _REFERENCE_SIZE)


def _outline_icon(name: str, size: int) -> QPixmap:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        '<g fill="none" stroke="#F1F0EB" stroke-width="1.55" '
        'stroke-linecap="square" stroke-linejoin="miter">'
        f'{_OUTLINES[name]}</g></svg>'
    )
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    margin = size * (54 - 43) / (2 * 54)
    side = size - 2 * margin
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    renderer.render(painter, QRectF(margin, margin, side, side))
    painter.end()
    return pixmap


@lru_cache(maxsize=len(_RASTER_ICONS) + len(_OUTLINES))
def toolbar_icon(name: str) -> QIcon:
    icon = QIcon()
    raster = _reference_icon(name) if name in _RASTER_ICONS else None
    disabled = _reference_icon(f"{name}_disabled") if name in ("undo", "redo") else None
    for dpr in (1, 1.25, 1.5, 1.75, 2, 2.5, 3):
        size = round(TOOLBAR_ICON_SIZE * dpr)
        if raster is None:
            pixmap = _outline_icon(name, size)
        else:
            pixmap = QPixmap.fromImage(raster.scaled(size, size, transformMode=Qt.TransformationMode.SmoothTransformation))
        pixmap.setDevicePixelRatio(dpr)
        icon.addPixmap(pixmap, QIcon.Mode.Normal)
        if disabled is not None:
            dimmed = QPixmap.fromImage(disabled.scaled(size, size, transformMode=Qt.TransformationMode.SmoothTransformation))
            dimmed.setDevicePixelRatio(dpr)
            icon.addPixmap(dimmed, QIcon.Mode.Disabled)
    return icon
