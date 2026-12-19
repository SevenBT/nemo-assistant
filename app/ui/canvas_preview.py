"""Display only stored Canvas previews in the native document library."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QLabel, QSizePolicy

from app.i18n import t
from app.storage.canvas_store import CanvasDocument, CanvasDocumentStore


class CanvasPreview(QLabel):
    def __init__(self, store: CanvasDocumentStore, parent=None):
        super().__init__(parent)
        self._store = store
        self._image = QPixmap()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.set_document(None)

    def set_document(self, document: CanvasDocument | None) -> None:
        self._image = QPixmap()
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
        if not self._image.isNull() and not self.size().isEmpty():
            self.setPixmap(self._image.scaled(
                self.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
            ))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_image()
