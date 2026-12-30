"""Shared chat-style history widgets used by the note and canvas assistants."""

from __future__ import annotations

import html
import math

from PyQt6.QtCore import QRect, QRectF, QSize, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QKeyEvent, QPainter, QPalette, QPen
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon, TransparentToolButton

from app.conversation.attachment_content import coerce_attachment
from app.i18n import current_language
from app.ui.style import get_current_theme

try:
    import markdown as _markdown
except ImportError:
    _markdown = None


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
        theme = get_current_theme()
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
        parent_width = container_width if container_width is not None else self.parentWidget().width()
        available = max(100, parent_width - 28)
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
        for message in self._visual_messages:
            message._fit_content(viewport_width)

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

