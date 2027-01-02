import math

from PyQt6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QTextCharFormat,
    QTextCursor,
)
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QMessageBox,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import CaptionLabel, FluentIcon, TransparentToolButton

from app.config.config import cfg
from app.ui.style import composer_colors, get_current_theme, get_text_color
from app.ui.pending_attachment_bar import PendingAttachmentBar
from app.i18n import t
from app.ui.message_boxes import show_message

_MAX_CONTENT_WIDTH = 760  # must match ChatWidget._MAX_CONTENT_WIDTH
_SIDE_MIN = 16
_BOTTOM_MARGIN = 30

# Composer geometry in Qt logical pixels (adapted from the reference mockup).
_PANEL_RADIUS = 20
_PANEL_TOP = 16
_PANEL_BOTTOM = 12
_PANEL_LEFT = 8
_PANEL_RIGHT = 12
_PANEL_SPACING = 12
_EDIT_INSET_LEFT = 12
_EDIT_INSET_RIGHT = 8
_ACTION_SIZE = 40
_SEND_DIAMETER = 36
_FONT_BUMP = 2
_MAX_EDIT_LINES = 6


class _ComposerPanel(QWidget):
    """Single rounded card that hosts the text area and action row."""

    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._colors: dict[str, str] = {}
        self._focused = False
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def set_colors(self, colors: dict) -> None:
        self._colors = dict(colors)
        self.update()

    def set_focused(self, focused: bool) -> None:
        if self._focused != focused:
            self._focused = focused
            self.update()

    def paintEvent(self, event) -> None:
        if not self._colors:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        border = (
            self._colors["border_focus"]
            if self._focused
            else self._colors["border"]
        )
        painter.setPen(QPen(QColor(border), 1.0))
        painter.setBrush(QColor(self._colors["surface"]))
        painter.drawRoundedRect(rect, _PANEL_RADIUS, _PANEL_RADIUS)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class _ComposerButton(QAbstractButton):
    """Custom-painted flat icon button used by the chat composer."""

    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self._kind = kind
        self._colors: dict[str, str] = {}
        self._mode = "send"
        self._hovered = False
        self.setFixedSize(_ACTION_SIZE, _ACTION_SIZE)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def sizeHint(self) -> QSize:
        return QSize(_ACTION_SIZE, _ACTION_SIZE)

    def set_colors(self, colors: dict) -> None:
        self._colors = dict(colors)
        self.update()

    def set_mode(self, mode: str) -> None:
        if self._mode != mode:
            self._mode = mode
            self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def changeEvent(self, event) -> None:
        if event.type() in (
            QEvent.Type.EnabledChange,
            QEvent.Type.PaletteChange,
        ):
            self.update()
        super().changeEvent(event)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, event) -> None:
        if not self._colors:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        enabled = self.isEnabled()
        if self._kind == "send":
            self._paint_send(painter, enabled)
        else:
            self._paint_attach(painter, enabled)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(self._colors["border_focus"]), 1.5))
            painter.drawRoundedRect(
                QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0), 18, 18
            )
        painter.end()

    def _paint_send(self, painter: QPainter, enabled: bool) -> None:
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        radius = min(_SEND_DIAMETER, min(self.width(), self.height()) - 4) / 2.0
        circle = QRectF(cx - radius, cy - radius, radius * 2, radius * 2)
        colors = self._colors
        if not enabled:
            background = colors["send_disabled_bg"]
            ink = colors["send_disabled_ink"]
        elif self.isDown():
            background = colors["send_pressed"]
            ink = colors["send_ink"]
        elif self._hovered:
            background = colors["send_hover"]
            ink = colors["send_ink"]
        else:
            background = colors["send_bg"]
            ink = colors["send_ink"]
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(background))
        painter.drawEllipse(circle)
        ink_color = QColor(ink)
        if self._mode == "stop":
            painter.setBrush(ink_color)
            painter.setPen(Qt.PenStyle.NoPen)
            hole = QRectF(cx - 5.0, cy - 5.0, 10.0, 10.0)
            painter.drawRoundedRect(hole, 2.0, 2.0)
            return
        pen = QPen(ink_color, 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        top = cy - 7.0
        bottom = cy + 7.0
        arrow = QPainterPath()
        arrow.moveTo(cx, bottom)
        arrow.lineTo(cx, top)
        arrow.moveTo(cx - 6.0, cy - 1.0)
        arrow.lineTo(cx, top)
        arrow.lineTo(cx + 6.0, cy - 1.0)
        painter.drawPath(arrow)

    def _paint_attach(self, painter: QPainter, enabled: bool) -> None:
        colors = self._colors
        if not enabled:
            ink = colors["attach_disabled"]
        elif self.isDown():
            ink = colors["attach_ink"]
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(colors["attach_pressed"]))
            painter.drawEllipse(QRectF(2.0, 2.0, 36.0, 36.0))
        elif self._hovered:
            ink = colors["attach_ink"]
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(colors["attach_hover"]))
            painter.drawEllipse(QRectF(2.0, 2.0, 36.0, 36.0))
        else:
            ink = colors["attach_ink"]
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        half = 8.0
        pen = QPen(QColor(ink), 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(cx - half, cy), QPointF(cx + half, cy))
        painter.drawLine(QPointF(cx, cy - half), QPointF(cx, cy + half))


class InputWidget(QWidget):
    submitted = pyqtSignal(str)
    edit_submitted = pyqtSignal(str)
    edit_cancel_requested = pyqtSignal()
    cancel_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("inputWidget")
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._running = False
        self._cancelling = False
        self._editing = False
        self._changing_edit = False
        self._draft_text = ""
        self._draft_attachments: list = []
        self._has_draft_snapshot = False
        self._min_edit_height = 26
        self._max_edit_height = 148
        self._build()
        self.refresh_theme()
        self._apply_editor_font_size()
        self._editor_font_timer = QTimer(self)
        self._editor_font_timer.setSingleShot(True)
        self._editor_font_timer.setInterval(120)
        self._editor_font_timer.timeout.connect(self._apply_editor_font_size)
        cfg.editorFontSize.valueChanged.connect(self._schedule_editor_font_update)

    def _schedule_editor_font_update(self, _size: int) -> None:
        self._editor_font_timer.start()

    def _apply_editor_font_size(self) -> None:
        size = cfg.get(cfg.editorFontSize) + _FONT_BUMP
        if self._edit.font().pixelSize() != size:
            font = QFont()
            font.setPixelSize(size)
            self._edit.setFont(font)
        self._update_editor_metrics()

    def _update_editor_metrics(self) -> None:
        line_height = max(1, self._edit.fontMetrics().lineSpacing())
        self._min_edit_height = max(26, line_height + 2)
        self._max_edit_height = max(
            self._min_edit_height,
            min(line_height * _MAX_EDIT_LINES + 4, 260),
        )
        self._sync_editor_height()

    def _sync_editor_height(self, *_args) -> None:
        document = self._edit.document()
        layout = document.documentLayout()
        doc_height = layout.documentSize().height() if layout is not None else 0
        target = int(math.ceil(max(self._min_edit_height, doc_height + 2)))
        overflow = target > self._max_edit_height
        target = min(target, self._max_edit_height)
        if self._edit.height() != target:
            self._edit.setFixedHeight(target)
            self.updateGeometry()
        policy = (
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if overflow
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        if self._edit.verticalScrollBarPolicy() != policy:
            self._edit.setVerticalScrollBarPolicy(policy)

    def _build(self):
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(_SIDE_MIN, 8, _SIDE_MIN, _BOTTOM_MARGIN)
        self._root.setSpacing(6)

        self._edit_bar = QWidget(self)
        edit_row = QHBoxLayout(self._edit_bar)
        edit_row.setContentsMargins(4, 0, 4, 0)
        edit_row.setSpacing(4)
        edit_row.addWidget(CaptionLabel(t("input.editing"), self._edit_bar))
        edit_row.addStretch()
        self._cancel_edit_btn = TransparentToolButton(
            FluentIcon.CLOSE, self._edit_bar
        )
        self._cancel_edit_btn.setToolTip(t("input.cancelEdit"))
        self._cancel_edit_btn.clicked.connect(self.cancel_edit)
        edit_row.addWidget(self._cancel_edit_btn)
        self._edit_bar.hide()
        self._root.addWidget(self._edit_bar)

        # 待发送附件预览条（拖放/粘贴的图片在发送前显示在这里）。
        # 用左对齐的容器包裹，使预览条只占内容宽度、不与输入框一样宽。
        self._pending_bar = PendingAttachmentBar()
        bar_row = QHBoxLayout()
        bar_row.setContentsMargins(0, 0, 0, 0)
        bar_row.setSpacing(0)
        bar_row.addWidget(self._pending_bar)
        bar_row.addStretch()
        self._root.addLayout(bar_row)

        self._panel = _ComposerPanel(self)
        self._panel.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        panel_layout = QVBoxLayout(self._panel)
        panel_layout.setContentsMargins(
            _PANEL_LEFT, _PANEL_TOP, _PANEL_RIGHT, _PANEL_BOTTOM
        )
        panel_layout.setSpacing(_PANEL_SPACING)

        edit_row_layout = QHBoxLayout()
        edit_row_layout.setContentsMargins(
            _EDIT_INSET_LEFT, 0, _EDIT_INSET_RIGHT, 0
        )
        edit_row_layout.setSpacing(0)
        self._edit = _TextEdit(self._panel)
        self._edit.setPlaceholderText(t("input.placeholder"))
        self._edit.setFrameShape(QFrame.Shape.NoFrame)
        self._edit.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._edit.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._edit.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._edit.document().setDocumentMargin(0)
        self._edit.submitted.connect(self._submit)
        self._edit.textChanged.connect(self._on_text_changed)
        self._edit.textChanged.connect(self._sync_editor_height)
        self._edit.document().documentLayout().documentSizeChanged.connect(
            self._sync_editor_height
        )
        self._edit.files_dropped.connect(self._on_files_dropped)
        self._edit.focus_changed.connect(self._panel.set_focused)
        edit_row_layout.addWidget(self._edit)
        panel_layout.addLayout(edit_row_layout)

        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(0)

        self._attach_btn = _ComposerButton("attach", self._panel)
        self._attach_btn.setToolTip(t("input.addFiles"))
        self._attach_btn.setAccessibleName(t("input.addFiles"))
        self._attach_btn.setAccessibleDescription(t("input.addFiles"))
        self._attach_btn.clicked.connect(self._choose_files)
        action_row.addWidget(self._attach_btn)
        action_row.addStretch(1)

        self._btn = _ComposerButton("send", self._panel)
        self._btn.clicked.connect(self._on_button_clicked)
        action_row.addWidget(self._btn)
        panel_layout.addLayout(action_row)

        self._root.addWidget(self._panel)
        self._panel.clicked.connect(self._edit.setFocus)
        self._sync_button_state()

        self._side = _SIDE_MIN
        self._pending_bar.changed.connect(self._update_margins)
        self._pending_bar.changed.connect(self._on_pending_changed)

        self.setTabOrder(self._edit, self._attach_btn)
        self.setTabOrder(self._attach_btn, self._btn)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._side = max(_SIDE_MIN, (self.width() - _MAX_CONTENT_WIDTH) // 2)
        self._update_margins()

    def _update_margins(self):
        """Keep the text row from jumping when the preview bar appears.

        The bar adds height above the text row; absorb as much of it as
        possible by shrinking the bottom margin so the text field stays
        close to its original position.
        """
        bottom = _BOTTOM_MARGIN
        if self._pending_bar.has_items():
            absorb = self._pending_bar.sizeHint().height() + self._root.spacing()
            bottom = max(4, _BOTTOM_MARGIN - absorb)
        self._root.setContentsMargins(self._side, 8, self._side, bottom)

    def _submit(self):
        if self._running or self._cancelling:
            return
        text = self._edit.toPlainText().strip()
        # 允许仅附件、无文字时发送（如只拖一张图）。
        if text or self.has_pending_attachments():
            is_editing = self._editing
            self._set_editing(False)
            if is_editing:
                self.edit_submitted.emit(text)
                self._discard_draft_snapshot()
            else:
                self.submitted.emit(text)
            self._edit.clear()

    def _on_button_clicked(self):
        if self._cancelling:
            return
        if self._running:
            self.cancel_requested.emit()
        else:
            self._submit()

    def set_running(self, running: bool):
        self._running = running
        self._cancelling = False
        self._edit.setEnabled(True)
        self._btn.setEnabled(True)
        self._sync_button_state()

    def set_cancelling(self, cancelling: bool) -> None:
        """Keep input locked until a cancelled worker actually exits."""
        self._cancelling = cancelling
        self._running = cancelling or self._running
        self._btn.setEnabled(not cancelling)
        self._sync_button_state()

    def _sync_button_state(self) -> None:
        if self._cancelling:
            tooltip = t("input.cancelling")
        elif self._running:
            tooltip = t("input.cancel")
        else:
            tooltip = t("input.send")
        self._btn.setToolTip(tooltip)
        self._btn.setAccessibleName(tooltip)
        self._btn.set_mode("stop" if self._running else "send")

    @property
    def is_editing(self) -> bool:
        return self._editing

    def begin_edit(self, text: str, attachments: list) -> None:
        """Replace the current draft and enter explicit edit mode."""
        self._changing_edit = True
        try:
            if not self._editing:
                self._draft_text = self._edit.toPlainText()
                self._draft_attachments = self._pending_bar.take_all()
                self._has_draft_snapshot = True
            else:
                self._pending_bar.clear()
            self.add_pending_attachments(list(attachments))
            self.set_text(text)
            self._set_editing(True)
        finally:
            self._changing_edit = False

    def end_edit(self, *, clear: bool) -> None:
        self._changing_edit = True
        try:
            self._set_editing(False)
            if clear:
                # clear=True: 清空当前内容并从快照还原（若有快照）
                self._pending_bar.clear()
                if self._has_draft_snapshot:
                    self.set_text(self._draft_text)
                    self.add_pending_attachments(self._draft_attachments)
                else:
                    self._edit.clear()
            else:
                # clear=False: 保留当前内容（文本和附件都不动）
                # 不调用 self._pending_bar.clear()，保留已添加的附件
                pass
            self._draft_text = ""
            self._draft_attachments = []
            self._has_draft_snapshot = False
        finally:
            self._changing_edit = False

    def cancel_edit(self) -> None:
        if not self._editing:
            return
        self.end_edit(clear=True)
        self.edit_cancel_requested.emit()

    def _discard_draft_snapshot(self) -> None:
        self._draft_text = ""
        self._draft_attachments = []
        self._has_draft_snapshot = False

    def _set_editing(self, editing: bool) -> None:
        self._editing = editing
        self._edit_bar.setVisible(editing)
        self._update_margins()

    def _on_text_changed(self) -> None:
        if self._changing_edit or not self._editing:
            return
        if not self._edit.toPlainText() and not self.has_pending_attachments():
            self.end_edit(clear=False)
            self.edit_cancel_requested.emit()

    def _on_pending_changed(self) -> None:
        if self._changing_edit or not self._editing:
            return
        if not self.has_pending_attachments() and not self._edit.toPlainText():
            self.end_edit(clear=False)
            self.edit_cancel_requested.emit()

    def refresh_theme(self):
        """Recompute composer colors after a theme switch."""
        colors = composer_colors(get_current_theme())
        self._panel.set_colors(colors)
        self._edit.set_theme_colors(colors)
        self._attach_btn.set_colors(colors)
        self._btn.set_colors(colors)
        self._sync_button_state()

    def set_enabled(self, enabled: bool):
        self._edit.setEnabled(enabled)
        self._attach_btn.setEnabled(enabled)
        self._btn.setEnabled(enabled)

    def focus(self):
        self._edit.setFocus()

    def set_text(self, text: str):
        """Prefill the input box and place the cursor at the end."""
        self._edit.setPlainText(text)
        self._edit.moveCursor(QTextCursor.MoveOperation.End)
        self._edit.setFocus()
        self._sync_editor_height()

    # -- 待发送附件 -----------------------------------------------------

    def _choose_files(self):
        from app.content.file_parser import FileParser
        from app.ui.attachment_intake import attachments_from_paths

        patterns = " ".join(f"*{suffix}" for suffix in FileParser.SUPPORTED_TYPES)
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            t("input.addFiles"),
            "",
            t("input.supportedFiles", patterns=patterns) + ";;" + t("input.allFiles"),
        )
        if not paths:
            return
        errors = []
        self.add_pending_attachments(attachments_from_paths(paths, errors=errors))
        if errors:
            show_message(
                self,
                t("input.attachFailed"),
                "\n".join(errors),
                icon=QMessageBox.Icon.Warning,
            )
        self.focus()

    def _on_files_dropped(self, attachments: list):
        """拖放/粘贴的附件 → 加入待发预览条。"""
        self.add_pending_attachments(attachments)

    def add_pending_attachments(self, attachments: list):
        """把附件加入待发预览条（截图识图、拖放、粘贴共用，单一来源）。"""
        if not attachments:
            return
        self._pending_bar.add(attachments)

    def take_pending_attachments(self) -> list:
        """取走并清空待发附件（发送时调用）。"""
        return self._pending_bar.take_all()

    def has_pending_attachments(self) -> bool:
        return self._pending_bar.has_items()


class _TextEdit(QTextEdit):
    submitted = pyqtSignal()
    files_dropped = pyqtSignal(list)  # Attachment 列表
    focus_changed = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("inputEdit")
        self.setCursorWidth(2)
        self.setAcceptDrops(True)
        self._colors: dict[str, str] = {}
        self._text_color = QColor(get_text_color())
        self._preedit_active = False

    def set_theme_colors(self, colors: dict) -> None:
        self._colors = dict(colors)
        self._text_color = QColor(colors["text"])
        self.setStyleSheet(self._style_sheet(colors))
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Text, QColor(colors["text"]))
        palette.setColor(
            QPalette.ColorRole.PlaceholderText, QColor(colors["placeholder"])
        )
        palette.setColor(QPalette.ColorRole.Highlight, QColor(colors["selection_bg"]))
        palette.setColor(
            QPalette.ColorRole.HighlightedText, QColor(colors["selection_ink"])
        )
        palette.setColor(
            QPalette.ColorGroup.Disabled,
            QPalette.ColorRole.Text,
            QColor(colors["placeholder"]),
        )
        palette.setColor(
            QPalette.ColorGroup.Disabled,
            QPalette.ColorRole.PlaceholderText,
            QColor(colors["placeholder"]),
        )
        self.setPalette(palette)
        self._recolor_document()
        self._apply_text_color()

    def _recolor_document(self) -> None:
        if self.document().isEmpty():
            return
        self.blockSignals(True)
        try:
            cursor = QTextCursor(self.document())
            cursor.select(QTextCursor.SelectionType.Document)
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(self._text_color))
            cursor.mergeCharFormat(fmt)
        finally:
            self.blockSignals(False)

    @staticmethod
    def _style_sheet(colors: dict) -> str:
        return f"""
QTextEdit#inputEdit {{
    background: transparent;
    border: none;
    padding: 0px;
    margin: 0px;
    selection-background-color: {colors['selection_bg']};
    selection-color: {colors['selection_ink']};
}}
QTextEdit#inputEdit QScrollBar:vertical {{
    width: 6px;
    background: transparent;
    margin: 2px 0px 2px 0px;
}}
QTextEdit#inputEdit QScrollBar::handle:vertical {{
    background: {colors['scrollbar']};
    border-radius: 3px;
    min-height: 24px;
}}
QTextEdit#inputEdit QScrollBar::handle:vertical:hover {{
    background: {colors['scrollbar_hover']};
}}
QTextEdit#inputEdit QScrollBar::add-line:vertical,
QTextEdit#inputEdit QScrollBar::sub-line:vertical {{
    height: 0px;
}}
QTextEdit#inputEdit QScrollBar::add-page:vertical,
QTextEdit#inputEdit QScrollBar::sub-page:vertical {{
    background: transparent;
}}
"""

    def _apply_text_color(self):
        """Force text/cursor color from theme. Called on every focus-in
        to override FluentWindow's stylesheet interference."""
        color = QColor(self._text_color)
        fmt = self.currentCharFormat()
        fmt.setForeground(color)
        self.setCurrentCharFormat(fmt)
        self.setTextColor(color)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._preedit_active = False
        self._apply_text_color()
        self.focus_changed.emit(True)

    def focusOutEvent(self, event):
        self._preedit_active = False
        super().focusOutEvent(event)
        self.focus_changed.emit(False)

    def inputMethodEvent(self, event):
        super().inputMethodEvent(event)
        self._preedit_active = bool(event.preeditString())

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._preedit_active:
                event.accept()
                return
            if not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                self.submitted.emit()
                return
        super().keyPressEvent(event)

    # -- 拖放 / 粘贴：文件和图片走附件管线，不当作文本插入 --------------

    def canInsertFromMimeData(self, source) -> bool:
        # 让带文件 URL 或图片的内容交给 insertFromMimeData 处理（解析为附件），
        # 而不是被 QTextEdit 当作富文本/URL 文本插入。
        if source.hasUrls() or source.hasImage():
            return True
        return super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        if self._try_attach(source):
            return
        super().insertFromMimeData(source)

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        if mime.hasUrls() or mime.hasImage():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        mime = event.mimeData()
        if mime.hasUrls() or mime.hasImage():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if self._try_attach(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def _try_attach(self, mime) -> bool:
        """Parse files/images into attachments. Returns True if handled."""
        from app.ui.attachment_intake import attachments_from_mime

        attachments = attachments_from_mime(mime)
        if attachments:
            self.files_dropped.emit(attachments)
            return True
        return False
