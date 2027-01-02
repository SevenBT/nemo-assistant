"""Single-line label that elides its text by pixel width and keeps the full text in a tooltip."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QSize, Qt
from PyQt6.QtWidgets import QLabel, QSizePolicy, QWidget


class ElidedLabel(QLabel):
    """A QLabel that stays one line, elides overflow, and shows the full text on hover.

    The label deliberately reports an ignored horizontal size policy so a long
    value cannot force its parent list/card wider than the viewport. The
    displayed text is recomputed from the pixel width whenever the label is
    resized or its font changes.
    """

    def __init__(
        self,
        text: str = "",
        parent: QWidget | None = None,
        *,
        mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight,
    ) -> None:
        super().__init__(parent)
        self._full_text = ""
        self._elide_mode = mode
        self._updating = False
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(False)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def fullText(self) -> str:
        return self._full_text

    def minimumSizeHint(self):  # noqa: N802 - Qt API name
        # Allow layouts to shrink below the currently displayed text; the
        # elided text is recomputed on resize instead of forcing parents wider.
        base = super().minimumSizeHint()
        return QSize(0, base.height())

    def setText(self, text: str) -> None:  # noqa: N802 - Qt API name
        self._full_text = text or ""
        self._update_elided_text()
        if self._full_text:
            self.setToolTip(self._full_text)
        else:
            self.setToolTip("")

    def _update_elided_text(self) -> None:
        if self._updating:
            return
        self._updating = True
        try:
            if not self.isVisible():
                shown = self._full_text
            else:
                width = max(0, self.contentsRect().width())
                shown = self.fontMetrics().elidedText(
                    self._full_text, self._elide_mode, width
                )
            super().setText(shown)
        finally:
            self._updating = False

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event)
        self._update_elided_text()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().resizeEvent(event)
        self._update_elided_text()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._update_elided_text()
