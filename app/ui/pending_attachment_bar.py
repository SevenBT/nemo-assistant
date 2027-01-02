"""Pending attachment preview strip shown above the input box.

Displays attachments the user has dropped/pasted but not yet sent, each
as a small thumbnail (images) or chip (files) with a remove button —
mirroring the preview row in web chat UIs. The strip hugs its content
width (it is not as wide as the input box) and stays compact so the text
box does not jump when attachments appear.
"""
from PyQt6.QtCore import QPoint, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QSizePolicy,
    QWidget,
)
from qfluentwidgets import FluentIcon

from app.models.attachment import Attachment
from app.ui import style
from app.ui.image_thumbnail import load_thumbnail_pixmap

_THUMB = 52
_REMOVE = 16


def _remove_qss() -> str:
    """构造移除按钮 QSS。

    按钮悬浮在缩略图角上，底色保持半透明深色以保证在任意图片上可见，
    hover 用主题的 error 色表达「删除」语义。
    """
    error = style.get_current_theme()["error"]
    return f"""
QPushButton#pendingRemove {{
    background: rgba(0, 0, 0, 0.65);
    color: #FFFFFF;
    border: 1px solid rgba(255, 255, 255, 0.7);
    border-radius: 8px;
    font-size: 11px;
    font-weight: bold;
    padding: 0;
}}
QPushButton#pendingRemove:hover {{
    background: {error};
    border-color: {error};
}}
"""


class _PendingItem(QWidget):
    """One pending attachment: thumbnail/chip + remove button overlay."""

    remove_requested = pyqtSignal(object)  # emits the Attachment

    def __init__(self, attachment: Attachment, parent=None):
        super().__init__(parent)
        self._attachment = attachment
        self.setObjectName("pendingItem")
        # Hug exactly the thumbnail; leave a sliver of top/right room so the
        # remove button can sit on the corner without being clipped.
        self.setFixedSize(_THUMB + 6, _THUMB + 6)
        self._build()

    def _build(self):
        thumb = QLabel(self)
        thumb.setObjectName("pendingThumb")
        thumb.setFixedSize(_THUMB, _THUMB)
        thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb.move(0, 6)

        if self._attachment.is_image():
            pixmap = load_thumbnail_pixmap(
                self._attachment.file_path,
                _THUMB,
                _THUMB,
                device_pixel_ratio=self.devicePixelRatioF(),
            )
            if not pixmap.isNull():
                thumb.setPixmap(pixmap)
            else:
                thumb.setText("🖼️")
        else:
            thumb.setText("📄")
        thumb.setToolTip(
            f"{self._attachment.file_name} · {self._attachment.format_size()}"
        )

        remove = QPushButton("✕", self)
        remove.setObjectName("pendingRemove")
        remove.setStyleSheet(_remove_qss())
        remove.setFixedSize(_REMOVE, _REMOVE)
        remove.setCursor(Qt.CursorShape.PointingHandCursor)
        remove.clicked.connect(
            lambda: self.remove_requested.emit(self._attachment)
        )
        # Top-right corner of the item.
        remove.move(self.width() - _REMOVE, 0)
        remove.raise_()


class _CompactPendingChip(QFrame):
    """Compact removable attachment pill used inside assistant composers."""

    remove_requested = pyqtSignal(object)

    def __init__(self, attachment: Attachment, parent=None):
        super().__init__(parent)
        self._attachment = attachment
        self.setObjectName("pendingCompactChip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(24)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(7, 0, 4, 0)
        layout.setSpacing(4)

        self._icon = QLabel(self)
        self._icon.setObjectName("pendingCompactIcon")
        self._icon.setFixedSize(12, 12)
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._icon)

        name = attachment.file_name or attachment.file_type or "attachment"
        self._full_name = name
        self._name = QLabel(self)
        self._name.setObjectName("pendingCompactName")
        self._name.setTextFormat(Qt.TextFormat.PlainText)
        self._apply_name_elide(118)
        layout.addWidget(self._name)

        remove = QPushButton("×", self)
        remove.setObjectName("pendingCompactRemove")
        remove.setFixedSize(16, 16)
        remove.setCursor(Qt.CursorShape.PointingHandCursor)
        remove.clicked.connect(lambda: self.remove_requested.emit(self._attachment))
        layout.addWidget(remove)

        self.setToolTip(f"{attachment.file_name} · {attachment.format_size()}")
        self.apply_theme(style.get_current_theme())

    def set_available_width(self, width: int) -> None:
        """Shrink the filename so the chip and its remove button stay on screen."""
        max_name_width = max(24, min(118, int(width) - 47))
        self._apply_name_elide(max_name_width)

    def _apply_name_elide(self, width: int) -> None:
        self._name.setMaximumWidth(width)
        self._name.setText(self.fontMetrics().elidedText(
            self._full_name, Qt.TextElideMode.ElideRight, width,
        ))

    def apply_theme(self, theme: dict) -> None:
        background = theme["surface_raised"]
        ink = style.theme_text_color("text_secondary", theme, background=background)
        icon = FluentIcon.PHOTO if self._attachment.is_image() else FluentIcon.DOCUMENT
        self._icon.setPixmap(icon.icon(color=QColor(ink)).pixmap(QSize(12, 12)))


class _FlowLayout(QLayout):
    """Left-aligned wrapping layout that keeps pending items reachable when narrow."""

    def __init__(self, parent=None, spacing: int = 6):
        super().__init__(parent)
        self._items: list = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self._wrap_size()

    def minimumSize(self) -> QSize:
        height = max((item.sizeHint().height() for item in self._items), default=0)
        return QSize(0, height)

    def _wrap_size(self) -> QSize:
        width = sum(item.sizeHint().width() for item in self._items)
        if len(self._items) > 1:
            width += self._spacing * (len(self._items) - 1)
        height = max((item.sizeHint().height() for item in self._items), default=0)
        margins = self.contentsMargins()
        return QSize(
            width + margins.left() + margins.right(),
            height + margins.top() + margins.bottom(),
        )

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        margins = self.contentsMargins()
        left = rect.x() + margins.left()
        top = rect.y() + margins.top()
        right = rect.right() - margins.right()
        available = max(0, right - left + 1)
        x = left
        y = top
        line_height = 0
        for item in self._items:
            widget = item.widget()
            if widget is not None and hasattr(widget, "set_available_width"):
                widget.set_available_width(available)
            hint = item.sizeHint()
            if x > left and x + hint.width() > right + 1:
                x = left
                y += line_height + self._spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            line_height = max(line_height, hint.height())
        if not self._items:
            return margins.top() + margins.bottom()
        bottom = y + line_height + margins.bottom() - rect.y()
        return bottom


class PendingAttachmentBar(QWidget):
    """Compact, content-width strip of pending attachments above the input."""

    changed = pyqtSignal()  # emitted whenever the pending set changes

    def __init__(self, parent=None, *, compact: bool = False):
        super().__init__(parent)
        self._compact = compact
        self._attachments: list[Attachment] = []
        self.setObjectName("pendingBar")
        # Fill the available row width so the flow layout can wrap onto extra
        # lines when the window is too narrow; items stay left-aligned.
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        self._row = _FlowLayout(self, spacing=4 if compact else 6)
        self.setVisible(False)
        if compact:
            self._apply_compact_style()
            app = QApplication.instance()
            if app is not None:
                app.paletteChanged.connect(self._apply_compact_style)

    def add(self, attachments: list[Attachment]):
        for att in attachments:
            self._attachments.append(att)
            item = _CompactPendingChip(att) if self._compact else _PendingItem(att)
            item.remove_requested.connect(self._on_remove)
            self._row.addWidget(item)
        self._sync_visibility()
        self.changed.emit()

    def take_all(self) -> list[Attachment]:
        """Return the pending attachments and clear the bar."""
        items = self._attachments.copy()
        self.clear()
        return items

    def clear(self):
        self._attachments.clear()
        while self._row.count():
            item = self._row.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        self._sync_visibility()
        self.changed.emit()

    def has_items(self) -> bool:
        return bool(self._attachments)

    def _on_remove(self, attachment: Attachment):
        for i in range(self._row.count()):
            widget = self._row.itemAt(i).widget()
            if (
                isinstance(widget, (_PendingItem, _CompactPendingChip))
                and widget._attachment is attachment
            ):
                widget.deleteLater()
                self._row.takeAt(i)
                break
        try:
            self._attachments.remove(attachment)
        except ValueError:
            pass
        self._sync_visibility()
        self.changed.emit()

    def _sync_visibility(self):
        self.setVisible(bool(self._attachments))

    def _apply_compact_style(self, *_args) -> None:
        if not self._compact:
            return
        theme = style.get_current_theme()
        background = theme["surface_raised"]
        ink = style.theme_text_color("text_secondary", theme, background=background)
        hover = theme["selected"]
        self.setStyleSheet(f"""
            QFrame#pendingCompactChip {{
                background: {background}; border: none; border-radius: 12px;
            }}
            QLabel#pendingCompactIcon, QLabel#pendingCompactName {{
                background: transparent; color: {ink}; font-size: 11px;
            }}
            QPushButton#pendingCompactRemove {{
                background: transparent; border: none; border-radius: 8px;
                color: {ink}; font-size: 13px; font-weight: 600; padding: 0;
            }}
            QPushButton#pendingCompactRemove:hover {{
                background: {hover}; color: {theme['text']};
            }}
        """)
        for index in range(self._row.count()):
            widget = self._row.itemAt(index).widget()
            if isinstance(widget, _CompactPendingChip):
                widget.apply_theme(theme)
