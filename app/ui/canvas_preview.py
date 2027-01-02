"""Display only stored Canvas previews in the native document library."""

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QLabel, QSizePolicy

from app.i18n import t
from app.storage.canvas_store import CanvasDocument, CanvasDocumentStore


_UNSET = object()


class CanvasPreview(QLabel):
    def __init__(self, store: CanvasDocumentStore, parent=None):
        super().__init__(parent)
        self._store = store
        self._image = QPixmap()
        self._scaled = QPixmap()
        self._document_key = _UNSET
        self._fit_key = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.set_document(None)

    def set_document(self, document: CanvasDocument | None) -> None:
        if document is None:
            key = None
        else:
            key = (
                document.document_id,
                document.updated_at,
                len(document.elements),
                self._store.thumbnail_signature(document.document_id),
            )
        if key == self._document_key:
            if not self._image.isNull():
                self._fit_image()
            return
        self._document_key = key
        self._image = QPixmap()
        self._scaled = QPixmap()
        self._fit_key = None
        state = "noSelection"
        if document is not None:
            state = "empty" if not document.elements else "needsEditor"
            if document.elements:
                png = self._store.load_thumbnail(document.document_id)
                if png is not None:
                    self._image.loadFromData(png, "PNG")
        if self._image.isNull():
            self.setText(t(f"canvas.preview.{state}"))
            self.setAccessibleName(self.text())
        else:
            self.setAccessibleName(t("canvas.preview.image"))
            self._fit_image()

    def _fit_image(self) -> None:
        if self._image.isNull() or self.size().isEmpty():
            return
        ratio = self.devicePixelRatioF() or 1.0
        box = QSize(
            max(1, round(self.width() * ratio)),
            max(1, round(self.height() * ratio)),
        )
        fit_key = (self._image.cacheKey(), box.width(), box.height(), ratio)
        if fit_key == self._fit_key:
            return
        self._fit_key = fit_key
        if self._image.width() <= box.width() and self._image.height() <= box.height():
            scaled = self._image.copy()
        else:
            scaled = self._image.scaled(
                box,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        scaled.setDevicePixelRatio(ratio)
        self._scaled = scaled
        self.setPixmap(scaled)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_image()
