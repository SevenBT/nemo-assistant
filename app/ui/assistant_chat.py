"""Shared chat-style history widgets used by the note and canvas assistants."""

from __future__ import annotations

import html
import math

from PyQt6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QIcon,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon, TransparentToolButton

from app.conversation.attachment_content import coerce_attachment
from app.i18n import current_language, t
from app.ui import style

try:
    import markdown as _markdown
except ImportError:
    _markdown = None


def _new_conversation_pixmap(
    size: int, device_pixel_ratio: float, color: QColor,
) -> QPixmap:
    pixel_size = max(1, round(size * device_pixel_ratio))
    pixmap = QPixmap(pixel_size, pixel_size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(pixel_size / 24.0, pixel_size / 24.0)
    pen = QPen(color, 1.9)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    bubble = QPainterPath()
    bubble.moveTo(20.5, 11.5)
    bubble.lineTo(20.5, 17.5)
    bubble.cubicTo(20.5, 18.61, 19.61, 19.5, 18.5, 19.5)
    bubble.lineTo(9.0, 19.5)
    bubble.lineTo(4.0, 22.0)
    bubble.lineTo(4.0, 6.5)
    bubble.cubicTo(4.0, 5.39, 4.89, 4.5, 6.0, 4.5)
    bubble.lineTo(13.5, 4.5)
    painter.drawPath(bubble)
    painter.drawLine(QPointF(18.5, 3.5), QPointF(18.5, 9.5))
    painter.drawLine(QPointF(15.5, 6.5), QPointF(21.5, 6.5))
    painter.end()
    pixmap.setDevicePixelRatio(device_pixel_ratio)
    return pixmap


def new_conversation_icon(normal: QColor, disabled: QColor, size: int = 16) -> QIcon:
    """Return the compact message-plus icon used by both assistant headers."""
    icon = QIcon()
    for ratio in (1.0, 1.5, 2.0):
        normal_pixmap = _new_conversation_pixmap(size, ratio, normal)
        disabled_pixmap = _new_conversation_pixmap(size, ratio, disabled)
        for mode in (QIcon.Mode.Normal, QIcon.Mode.Active, QIcon.Mode.Selected):
            icon.addPixmap(normal_pixmap, mode, QIcon.State.Off)
        icon.addPixmap(disabled_pixmap, QIcon.Mode.Disabled, QIcon.State.Off)
    return icon


def new_conversation_confirm_qss(theme: dict) -> str:
    surface = theme["surface_solid"]
    ink = style.theme_text_color("text", theme, background=surface)
    muted = style.theme_text_color("text_secondary", theme, background=surface)
    border = theme["border_solid"]
    accent = style.readable_color(theme["accent"], surface, minimum=3)
    accent_ink = style.contrasting_text(accent)
    accent_hover = QColor(accent).lighter(108).name()
    accent_pressed = QColor(accent).darker(108).name()
    hover = theme.get("selected", theme.get("accent_light", "#eeeeee"))
    return f"""
        QFrame#assistantNewConversationConfirm {{
            background: {surface};
            border: 1px solid {border};
            border-radius: 12px;
        }}
        QLabel#assistantNewConversationTitle {{
            background: transparent; color: {ink}; font-weight: bold;
        }}
        QLabel#assistantNewConversationBody {{
            background: transparent; color: {muted};
        }}
        QPushButton#assistantNewConversationCancel {{
            background: {surface}; color: {ink}; border: 1px solid {border};
            border-radius: 7px; padding: 0 10px;
        }}
        QPushButton#assistantNewConversationCancel:hover {{ background: {hover}; }}
        QPushButton#assistantNewConversationCancel:focus {{ border-color: {accent}; }}
        QPushButton#assistantNewConversationAccept {{
            background: {accent}; color: {accent_ink}; border: 1px solid transparent;
            border-radius: 7px; font-weight: bold; padding: 0 12px;
        }}
        QPushButton#assistantNewConversationAccept:hover {{ background: {accent_hover}; }}
        QPushButton#assistantNewConversationAccept:pressed {{ background: {accent_pressed}; }}
        QPushButton#assistantNewConversationAccept:focus {{ border: 2px solid {surface}; }}
    """


class NewConversationConfirm(QFrame):
    """Embedded confirmation popover shared by the note and canvas panels."""

    confirmed = pyqtSignal()
    cancelled = pyqtSignal()

    def __init__(self, parent: QWidget, *, anchor: QWidget):
        super().__init__(parent)
        self._anchor = anchor
        self.setObjectName("assistantNewConversationConfirm")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 14, 15, 14)
        layout.setSpacing(8)

        self._title = QLabel(self)
        self._title.setObjectName("assistantNewConversationTitle")
        self._title.setWordWrap(True)
        layout.addWidget(self._title)

        self._body = QLabel(self)
        self._body.setObjectName("assistantNewConversationBody")
        self._body.setWordWrap(True)
        self._body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self._body)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 5, 0, 0)
        actions.setSpacing(8)
        actions.addStretch(1)
        self._cancel = QPushButton(t("common.cancel"), self)
        self._cancel.setObjectName("assistantNewConversationCancel")
        self._cancel.setFixedHeight(30)
        self._cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cancel.setAutoDefault(False)
        self._cancel.clicked.connect(lambda: self._dismiss(restore_focus=True))
        actions.addWidget(self._cancel)
        self._accept = QPushButton(t("session.newConversation.confirm"), self)
        self._accept.setObjectName("assistantNewConversationAccept")
        self._accept.setFixedHeight(30)
        self._accept.setCursor(Qt.CursorShape.PointingHandCursor)
        self._accept.setAutoDefault(False)
        self._accept.clicked.connect(self._on_accept)
        actions.addWidget(self._accept)
        layout.addLayout(actions)
        self.hide()

    def set_content(self, *, title: str, body: str) -> None:
        self._title.setText(title)
        self._body.setText(body)
        self.setAccessibleName(title)
        self._title.setAccessibleName(title)
        self._body.setAccessibleName(body)

    def preferred_height(self, width: int) -> int:
        self.setFixedWidth(width)
        layout = self.layout()
        layout.invalidate()
        layout.activate()
        if layout.hasHeightForWidth():
            return layout.heightForWidth(width)
        return layout.sizeHint().height()

    def focus_accept(self) -> None:
        if self.isVisible():
            self._accept.setFocus(Qt.FocusReason.PopupFocusReason)

    def _dismiss(self, *, restore_focus: bool = False) -> None:
        self.hide()
        if (
            restore_focus
            and self._anchor.isVisible()
            and self._anchor.isEnabled()
        ):
            self._anchor.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.cancelled.emit()

    def _on_accept(self) -> None:
        self.hide()
        self.confirmed.emit()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def hideEvent(self, event) -> None:
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        super().hideEvent(event)

    def eventFilter(self, watched, event) -> bool:
        if not self.isVisible():
            return super().eventFilter(watched, event)
        event_type = event.type()
        if event_type in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            point = event.globalPosition().toPoint()
            in_popup = self.rect().contains(self.mapFromGlobal(point))
            in_anchor = self._anchor.isVisible() and self._anchor.rect().contains(
                self._anchor.mapFromGlobal(point)
            )
            if not in_popup and not in_anchor:
                self._dismiss()
        elif event_type == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self._dismiss(restore_focus=True)
            return True
        elif event_type == QEvent.Type.WindowDeactivate and watched is self.window():
            self._dismiss()
        return super().eventFilter(watched, event)


class PromptEdit(QPlainTextEdit):
    """Plain-text composer with Enter submission and file drops/pastes."""

    submitted = pyqtSignal()
    attachmentsDropped = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        modifiers = event.modifiers()
        shortcut_modifiers = (
            Qt.KeyboardModifier.ShiftModifier
            | Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.MetaModifier
        )
        if (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not (modifiers & shortcut_modifiers)
        ):
            self.submitted.emit()
            return
        super().keyPressEvent(event)

    def canInsertFromMimeData(self, source) -> bool:
        if source.hasUrls() or source.hasImage():
            return True
        return super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source) -> None:
        if self._try_attach(source):
            return
        super().insertFromMimeData(source)

    def dragEnterEvent(self, event) -> None:
        mime = event.mimeData()
        if mime.hasUrls() or mime.hasImage():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        mime = event.mimeData()
        if mime.hasUrls() or mime.hasImage():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        if self._try_attach(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def _try_attach(self, mime) -> bool:
        from app.ui.attachment_intake import attachments_from_mime

        attachments = attachments_from_mime(mime)
        if attachments:
            self.attachmentsDropped.emit(attachments)
            return True
        return False


class ComposerAttachButton(TransparentToolButton):
    """Soft circular attach button used by the note and canvas composers."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setIcon(FluentIcon.ADD)
        self.setFixedSize(30, 30)
        self.setIconSize(QSize(16, 16))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        theme = style.get_current_theme()
        light = QColor(theme["surface_solid"]).lightness() >= 128
        base = QColor(theme["surface_raised"])
        if not light:
            base = base.lighter(118)
        if not self.isEnabled():
            fill = QColor(base)
            fill.setAlphaF(0.55 if light else 0.42)
        elif self.isDown():
            fill = base.darker(110) if light else base.lighter(125)
        elif getattr(self, "isHover", False):
            fill = base.darker(104) if light else base.lighter(112)
        else:
            fill = base

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawEllipse(rect)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(theme["border_solid"]), 1))
            painter.drawEllipse(rect)

        if self._icon is None:
            return
        if not self.isEnabled():
            painter.setOpacity(0.36)
        elif self.isDown():
            painter.setOpacity(0.63)
        width, height = self.iconSize().width(), self.iconSize().height()
        x = (self.width() - width) / 2
        y = (self.height() - height) / 2
        self._drawIcon(self._icon, painter, QRectF(x, y, width, height))


def attachment_display_names(attachments) -> list[str]:
    names = []
    for item in attachments or ():
        attachment = coerce_attachment(item)
        if attachment is not None:
            names.append(attachment.file_name)
    return names


class _AttachmentChip(QFrame):
    """Compact filename chip rendered under a conversation message."""

    def __init__(self, attachment, parent: QWidget | None = None):
        super().__init__(parent)
        self._attachment = attachment
        self._max_width = 260
        self.setObjectName("assistantAttachmentChip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)
        self._icon = QLabel("🖼️" if attachment.is_image() else "📄", self)
        self._icon.setObjectName("assistantAttachmentIcon")
        self._name = QLabel(self)
        self._name.setObjectName("assistantAttachmentName")
        self._name.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self._icon)
        layout.addWidget(self._name)
        self.setToolTip(f"{attachment.file_name} · {attachment.format_size()}")

    def set_max_width(self, width: int) -> None:
        self._max_width = max(80, int(width))
        self._name.setMaximumWidth(max(40, self._max_width - 42))
        self._elide()

    def _elide(self) -> None:
        width = max(40, self._max_width - 42)
        text = self._name.fontMetrics().elidedText(
            self._attachment.file_name, Qt.TextElideMode.ElideMiddle, width
        )
        self._name.setText(text)

    def apply_theme(self, *, text_color: str, background: str) -> None:
        self.setStyleSheet(
            "QFrame#assistantAttachmentChip {"
            f" background: {background}; border: 1px solid transparent; border-radius: 8px;"
            "}"
            f"QLabel {{ color: {text_color}; background: transparent; }}"
        )


def _render_markdown(text: str) -> str:
    if _markdown is None:
        return f"<p>{html.escape(text).replace(chr(10), '<br>')}</p>"
    return _markdown.markdown(text, extensions=["fenced_code", "tables", "nl2br"])


class _ConversationMessage(QFrame):
    """One visible message with a real rounded user bubble."""

    _BODY_STYLE = """
        body { margin: 0; }
        p { margin: 2px 0 7px; line-height: 150%; }
        h1, h2, h3, h4 { margin: 9px 0 5px; }
        ul, ol { margin-top: 3px; margin-bottom: 6px; }
        blockquote { margin: 5px 0; padding-left: 9px; border-left: 2px solid #888; }
        pre { white-space: pre-wrap; overflow-wrap: anywhere; padding: 8px; border-radius: 6px; }
        code { font-family: Consolas, "Cascadia Code", monospace; }
        table { border-collapse: collapse; }
        th, td { border: 1px solid #888; padding: 3px 6px; }
    """

    def __init__(self, role: str, parent: QWidget | None = None, attachments=None):
        super().__init__(parent)
        self._is_user = role == "user"
        self._attachments = [
            attachment
            for item in (attachments or ())
            if (attachment := coerce_attachment(item)) is not None
        ]
        self.setObjectName("assistantUserMessage" if self._is_user else "assistantMessage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._bubble = QFrame(self)
        self._bubble.setObjectName("assistantUserBubble" if self._is_user else "assistantTextBlock")
        self._bubble.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._bubble.setSizePolicy(
            QSizePolicy.Policy.Maximum if self._is_user else QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        bubble_layout = QVBoxLayout(self._bubble)
        bubble_layout.setContentsMargins(14 if self._is_user else 0, 10 if self._is_user else 0,
                                         14 if self._is_user else 0, 10 if self._is_user else 0)
        bubble_layout.setSpacing(0)
        self._content = QTextBrowser(self._bubble)
        self._content.setReadOnly(True)
        self._content.setOpenLinks(False)
        self._content.setOpenExternalLinks(False)
        self._content.setFrameShape(QFrame.Shape.NoFrame)
        self._content.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._content.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._content.document().setDocumentMargin(0)
        bubble_layout.addWidget(self._content)
        self._attachment_box = QWidget(self._bubble)
        self._attachment_layout = QVBoxLayout(self._attachment_box)
        self._attachment_layout.setContentsMargins(0, 6, 0, 0)
        self._attachment_layout.setSpacing(4)
        self._chips: list[_AttachmentChip] = []
        for attachment in self._attachments:
            chip = _AttachmentChip(attachment, self._attachment_box)
            self._attachment_layout.addWidget(chip)
            self._chips.append(chip)
        self._attachment_box.setVisible(bool(self._chips))
        bubble_layout.addWidget(self._attachment_box)
        if self._is_user:
            outer.addStretch(1)
            outer.addWidget(self._bubble)
        else:
            outer.addWidget(self._bubble)

    def set_content(self, text: str) -> None:
        self._content.setHtml(_render_markdown(text))
        self._fit_content()

    def apply_theme(
        self,
        *,
        text_color: str,
        surface_color: str,
        user_bubble: str,
        code_background: str,
    ) -> None:
        if self._is_user:
            self._bubble.setStyleSheet(
                f"QFrame#assistantUserBubble {{ background: {user_bubble}; border: none; border-radius: 18px; }}"
            )
        else:
            self._bubble.setStyleSheet("QFrame#assistantTextBlock { background: transparent; border: none; }")
        body_style = f"body {{ color: {text_color}; }} " + self._BODY_STYLE.replace(
            "pre {", f"pre {{ background: {code_background};"
        ).replace("code {", f"code {{ background: {code_background};")
        self._content.document().setDefaultStyleSheet(body_style)
        palette = self._content.palette()
        palette.setColor(QPalette.ColorRole.Text, QColor(text_color))
        self._content.setPalette(palette)
        self._content.setStyleSheet(
            f"QTextBrowser {{ background: transparent; color: {text_color}; border: none; }}"
        )
        for chip in self._chips:
            chip.apply_theme(text_color=text_color, background=code_background)
        self._fit_content()

    def _fit_content(self, container_width: int | None = None) -> None:
        if container_width is None:
            parent = self.parentWidget()
            parent_width = parent.width() if parent is not None else 0
            layout = parent.layout() if parent is not None else None
            if layout is not None:
                margins = layout.contentsMargins()
                parent_width -= margins.left() + margins.right()
            container_width = parent_width
        # User bubbles inset their content by the 14px bubble padding on both
        # sides; assistant text blocks use the full column width.
        inset = 28 if self._is_user else 0
        available = max(100, container_width - inset)
        for chip in self._chips:
            chip.set_max_width(available)
        if self._is_user:
            self._content.document().setTextWidth(-1)
            content_width = min(max(60, int(self._content.document().idealWidth()) + 4), available)
            chip_width = max(
                (min(available, chip.sizeHint().width()) for chip in self._chips),
                default=0,
            )
            width = max(content_width, chip_width)
        else:
            width = available
        for chip in self._chips:
            chip.set_max_width(width)
        self._content.setFixedWidth(width)
        self._content.document().setTextWidth(width)
        document = self._content.document()
        document_layout = document.documentLayout()
        bottom = 0.0
        block = document.begin()
        while block.isValid():
            rect = document_layout.blockBoundingRect(block)
            if rect.isValid():
                bottom = max(bottom, rect.bottom())
            block = block.next()
        height = math.ceil(bottom + document.documentMargin()) if bottom > 0 else 0
        content_height = height if height > 0 else 20
        self._content.setFixedHeight(content_height)
        if self._chips:
            self._attachment_box.setFixedWidth(width)
            self._attachment_box.adjustSize()
        bubble_layout = self._bubble.layout()
        bubble_layout.invalidate()
        bubble_layout.activate()
        layout = self.layout()
        layout.invalidate()
        layout.activate()
        self.setMinimumHeight(max(20 if height == 0 else 1, layout.sizeHint().height()))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_content()


class AssistantConversationHistory(QScrollArea):
    """Scrollable conversation made from ordinary child widgets.

    Keeping message widgets inside a QScrollArea avoids putting native text
    controls on top of a QTextEdit viewport. That combination can leave the
    Windows GUI thread stuck during focus changes and repaints.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameStyle(QFrame.Shape.NoFrame)
        # The message column has its own height. Let the scroll area keep that
        # height so a long conversation gets a real scrollbar.
        self.setWidgetResizable(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._messages: list[dict[str, object]] = []
        self._streaming = False
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(40)
        self._render_timer.timeout.connect(self._flush_stream)
        self._visual_content = QWidget(self)
        self._visual_content.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed,
        )
        self._visual_layout = QVBoxLayout(self._visual_content)
        self._visual_layout.setContentsMargins(12, 8, 12, 12)
        self._visual_layout.setSpacing(16)
        self._visual_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(self._visual_content)
        self._relayout_pending = False
        self._visual_messages: list[_ConversationMessage] = []
        self._text_color = "#263449"
        self._surface_color = "#f7f9fc"
        self._user_bubble = "#eeeeee"
        self._code_background = "#eef2f7"

    def apply_theme(
        self,
        *,
        text_color: str,
        muted_color: str,
        surface_color: str,
        user_bubble: str,
        user_bubble_border: str,
        code_background: str,
    ) -> None:
        del muted_color, user_bubble_border
        self._text_color = text_color
        self._surface_color = surface_color
        self._user_bubble = user_bubble
        self._code_background = code_background
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        for message in self._visual_messages:
            message.apply_theme(
                text_color=self._text_color,
                surface_color=self._surface_color,
                user_bubble=self._user_bubble,
                code_background=self._code_background,
            )
        self._refresh_layout()

    def clear_history(self) -> None:
        self._render_timer.stop()
        self._messages.clear()
        self._streaming = False
        self._remove_visual_messages()
        self._refresh_layout()

    def has_messages(self) -> bool:
        return bool(self._messages)

    def isReadOnly(self) -> bool:
        """Keep the read-only query used by the existing panel tests."""
        return True

    def toPlainText(self) -> str:
        """Return the stable text representation used by existing callers."""
        rendered = []
        for message in self._messages:
            line = f"{self._speaker(message['role'])}: {message['content']}"
            names = attachment_display_names(message.get("attachments"))
            if names:
                line += "\n\n" + "  ".join(f"📎 {name}" for name in names)
            rendered.append(line)
        return "\n\n".join(rendered)

    def append_message(self, role: str, content: str, attachments=None) -> None:
        if role not in {"user", "assistant"}:
            raise ValueError("role must be 'user' or 'assistant'")
        if role == "assistant" and self._streaming and self._messages:
            self._render_timer.stop()
            self._messages[-1]["content"] = content
            self._streaming = False
            self._set_visual_content(-1, content)
        else:
            coerced = [
                attachment
                for item in (attachments or ())
                if (attachment := coerce_attachment(item)) is not None
            ]
            self._messages.append({"role": role, "content": content, "attachments": coerced})
            self._add_visual_message(role, content, coerced)
        self._refresh_layout()

    def append_delta(self, text: str) -> None:
        if not text:
            return
        if not self._streaming:
            self._messages.append({"role": "assistant", "content": "", "attachments": []})
            self._add_visual_message("assistant", "", [])
            self._streaming = True
        self._messages[-1]["content"] += text
        if not self._render_timer.isActive():
            self._render_timer.start()

    def discard_streamed_response(self) -> None:
        self._render_timer.stop()
        if self._streaming and self._messages and self._messages[-1]["role"] == "assistant":
            self._messages.pop()
            self._remove_visual_message(-1)
        self._streaming = False
        self._refresh_layout()

    def _flush_stream(self) -> None:
        if self._streaming:
            self._set_visual_content(-1, self._messages[-1]["content"])
            self._refresh_layout()

    def _speaker(self, role: str) -> str:
        if current_language() == "en":
            return "You" if role == "user" else "AI"
        return "你" if role == "user" else "助手"

    def _add_visual_message(self, role: str, content: str, attachments=None) -> None:
        message = _ConversationMessage(role, self._visual_content, attachments=attachments)
        message.apply_theme(
            text_color=self._text_color,
            surface_color=self._surface_color,
            user_bubble=self._user_bubble,
            code_background=self._code_background,
        )
        message.set_content(content)
        self._visual_layout.addWidget(message)
        self._visual_messages.append(message)

    def _set_visual_content(self, index: int, content: str) -> None:
        if self._visual_messages:
            self._visual_messages[index].set_content(content)

    def _remove_visual_message(self, index: int) -> None:
        if not self._visual_messages:
            return
        message = self._visual_messages.pop(index)
        self._visual_layout.removeWidget(message)
        message.deleteLater()

    def _remove_visual_messages(self) -> None:
        while self._visual_messages:
            self._remove_visual_message(-1)

    def _refresh_layout(self) -> None:
        scrollbar = self.verticalScrollBar()
        follows = scrollbar.value() >= scrollbar.maximum() - 2
        viewport_width = self.viewport().width()
        if self._visual_content.width() != viewport_width:
            self._visual_content.resize(viewport_width, self._visual_content.height())
            self._fit_messages_to_width(viewport_width)
        content_height = self._message_column_height()
        self._visual_content.setMinimumHeight(content_height)
        self._visual_content.resize(viewport_width, content_height)
        self._visual_layout.setGeometry(QRect(0, 0, viewport_width, content_height))
        scrollbar.setRange(0, max(0, content_height - self.viewport().height()))
        if follows:
            scrollbar.setValue(scrollbar.maximum())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._schedule_relayout()

    def _schedule_relayout(self) -> None:
        if self._relayout_pending:
            return
        self._relayout_pending = True
        QTimer.singleShot(0, self._relayout_messages)

    def _relayout_messages(self) -> None:
        self._relayout_pending = False
        viewport_width = self.viewport().width()
        self._fit_messages_to_width(viewport_width)
        height = self._message_column_height()
        self._visual_content.setMinimumHeight(height)
        self._visual_content.resize(viewport_width, height)
        self._visual_layout.setGeometry(QRect(0, 0, viewport_width, height))
        self.verticalScrollBar().setRange(0, max(0, height - self.viewport().height()))

    def _fit_messages_to_width(self, viewport_width: int) -> None:
        margins = self._visual_layout.contentsMargins()
        column_width = max(100, viewport_width - margins.left() - margins.right())
        for message in self._visual_messages:
            message._fit_content(column_width)

    def _message_column_height(self) -> int:
        layout = self._visual_layout
        margins = layout.contentsMargins()
        heights = [
            max(20, item.widget().minimumHeight(), item.widget().sizeHint().height())
            for index in range(layout.count())
            if (item := layout.itemAt(index)).widget() is not None
        ]
        total = sum(heights)
        if len(heights) > 1:
            total += layout.spacing() * (len(heights) - 1)
        total += margins.top() + margins.bottom()
        return max(self.viewport().height(), total)

