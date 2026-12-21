"""Right-side Agent conversation panel for the notes workspace."""

from __future__ import annotations

import html

from PyQt6.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QKeyEvent, QPalette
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
from qfluentwidgets import FluentIcon

from app.i18n import current_language
from app.ui import style

try:
    import markdown as _markdown
except ImportError:
    _markdown = None


def _render_message(text: str) -> str:
    if _markdown is None:
        return f"<pre>{html.escape(text)}</pre>"
    return _markdown.markdown(text, extensions=["fenced_code", "tables", "nl2br"])


class _PromptEdit(QPlainTextEdit):
    submitted = pyqtSignal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            self.submitted.emit()
            return
        super().keyPressEvent(event)


class _HistoryMessage(QFrame):
    _BODY_STYLE = """
        body { margin: 0; }
        p { margin: 2px 0 7px; line-height: 150%; }
        h1, h2, h3, h4 { margin: 9px 0 5px; }
        ul, ol { margin-top: 3px; margin-bottom: 6px; }
        blockquote { margin: 5px 0; padding-left: 9px; border-left: 2px solid #888; }
        pre { white-space: pre-wrap; overflow-wrap: anywhere; padding: 8px; border-radius: 5px; }
        code { font-family: Consolas, "Cascadia Code", monospace; }
        table { border-collapse: collapse; }
        th, td { border: 1px solid #888; padding: 3px 6px; }
    """

    def __init__(self, role: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._role = role
        self.setObjectName("noteAIUserMessage" if role == "user" else "noteAIAssistantMessage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 7, 9, 6)
        layout.setSpacing(3)

        self._speaker = QLabel(self._speaker_name(), self)
        self._speaker.setObjectName("noteAIMessageSpeaker")
        layout.addWidget(self._speaker)

        self._content = QTextBrowser(self)
        self._content.setObjectName("noteAIMessageContent")
        self._content.setReadOnly(True)
        self._content.setOpenLinks(False)
        self._content.setOpenExternalLinks(False)
        self._content.setFrameShape(QFrame.Shape.NoFrame)
        self._content.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._content.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._content.document().setDocumentMargin(2)
        layout.addWidget(self._content)

    def _speaker_name(self) -> str:
        if current_language() == "en":
            return "You" if self._role == "user" else "Assistant"
        return "你" if self._role == "user" else "助手"

    def set_markdown(self, text: str) -> None:
        self._content.setHtml(_render_message(text))
        self._fit_content()

    def _fit_content(self) -> None:
        width = max(80, self._content.viewport().width())
        self._content.document().setTextWidth(width)
        height = int(self._content.document().documentLayout().documentSize().height()) + 6
        self._content.setFixedHeight(max(24, height))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_content()

    def apply_theme(self, text_color: str, muted_color: str, code_background: str) -> None:
        self._speaker.setStyleSheet(f"color: {muted_color}; font-weight: 600;")
        body_style = self._BODY_STYLE.replace(
            "pre {", f"pre {{ background: {code_background};"
        ).replace("code {", f"code {{ background: {code_background};")
        self._content.document().setDefaultStyleSheet(body_style)
        self._content.setStyleSheet(f"QTextBrowser {{ background: transparent; color: {text_color}; }}")
        self._content.setFont(self.font())


class NoteAIPanel(QWidget):
    """Scrollable note conversation with a fixed composer and run status."""

    promptSubmitted = pyqtSignal(str)
    cancelRequested = pyqtSignal()
    collapseRequested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("noteAIPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._running = False
        self._note_available = True
        self._english = current_language() == "en"
        self._stream_message: _HistoryMessage | None = None
        self._stream_text = ""
        self._pending_stream_text: str | None = None
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(40)
        self._render_timer.timeout.connect(self._flush_stream)
        self._build()
        self._apply_palette(QApplication.palette())
        app = QApplication.instance()
        if app is not None:
            app.paletteChanged.connect(self._apply_palette)

    def _text(self, english: str, chinese: str) -> str:
        return english if self._english else chinese

    def _apply_palette(self, _palette: QPalette) -> None:
        theme = style.get_current_theme()
        surface = theme["surface_solid"]
        card = theme["surface_raised"]
        border = theme["border_solid"]
        ink = style.theme_text_color("text", theme, background=surface)
        muted = style.theme_text_color("text_secondary", theme, background=surface)
        field_ink = style.theme_text_color("text_secondary", theme, background=card)
        action_bg = style.readable_color(theme["accent"], surface, minimum=3)
        self.setStyleSheet(f"""
            QWidget#noteAIPanel {{ background: {surface}; }}
            QWidget#noteAIHeader {{ background: {card}; border-bottom: 1px solid {border}; }}
            QLabel#noteAIHeading {{ background: transparent; color: {ink}; font-weight: bold; }}
            QLabel#noteAIStatus {{ background: transparent; color: {muted}; }}
            QScrollArea#noteAIHistory {{ background: {surface}; border: none; }}
            QFrame#noteAIUserMessage {{ background: {card}; border: 1px solid {border}; border-radius: 8px; }}
            QFrame#noteAIAssistantMessage {{ background: transparent; border: none; }}
            QTextBrowser#noteAIMessageContent {{ border: none; }}
            QWidget#noteAIComposer {{ background: {card}; border: 1px solid {border}; border-radius: 9px; }}
            QPlainTextEdit#noteAIPrompt {{
                color: {ink}; background: {surface}; placeholder-text-color: {field_ink};
                border: 1px solid transparent; border-radius: 5px;
            }}
            QPlainTextEdit#noteAIPrompt:focus {{ border-color: {action_bg}; }}
            QPushButton#noteAICollapse, QPushButton#noteAISend {{
                background: transparent; border: 1px solid transparent; border-radius: 6px;
            }}
            QPushButton#noteAICollapse:hover {{ background: {theme['accent_light']}; }}
            QPushButton#noteAICollapse:focus {{ border-color: {action_bg}; }}
            QPushButton#noteAISend {{ background: {action_bg}; border-radius: 7px; }}
            QPushButton#noteAISend:hover {{ border: 2px solid {surface}; }}
            QPushButton#noteAISend:focus, QPushButton#noteAISend:pressed {{
                border: 2px solid {style.contrasting_text(action_bg)};
            }}
            QPushButton#noteAISend:disabled {{ background: {card}; border: 1px solid {border}; }}
        """)
        for message in self._history_widget.findChildren(_HistoryMessage):
            message.apply_theme(ink, muted, card)
        self._action_color = QColor(style.contrasting_text(action_bg))
        self._disabled_action_color = QColor(muted)
        self._update_send_icon()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QWidget(self)
        header.setObjectName("noteAIHeader")
        header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(14, 8, 10, 8)
        heading = QLabel(self._text("Notes assistant", "笔记助手"), header)
        heading.setObjectName("noteAIHeading")
        header_layout.addWidget(heading)
        header_layout.addStretch(1)
        self._collapse = QPushButton(header)
        self._collapse.setObjectName("noteAICollapse")
        self._collapse.setFixedSize(28, 28)
        self._collapse.setIconSize(QSize(12, 12))
        collapse_label = self._text("Collapse assistant", "收起助手")
        self._collapse.setToolTip(collapse_label)
        self._collapse.setAccessibleName(collapse_label)
        self._collapse.clicked.connect(self.collapseRequested)
        header_layout.addWidget(self._collapse)
        root.addWidget(header)

        body = QVBoxLayout()
        body.setContentsMargins(10, 8, 10, 10)
        body.setSpacing(6)

        self._history = QScrollArea(self)
        self._history.setObjectName("noteAIHistory")
        self._history.setWidgetResizable(True)
        self._history.setFrameShape(QFrame.Shape.NoFrame)
        self._history.setAccessibleName(self._text("Conversation history", "对话记录"))
        self._history_widget = QWidget(self._history)
        self._history_layout = QVBoxLayout(self._history_widget)
        self._history_layout.setContentsMargins(2, 2, 4, 2)
        self._history_layout.setSpacing(8)
        self._history.setWidget(self._history_widget)
        body.addWidget(self._history, 1)

        self._status = QLabel(self)
        self._status.setObjectName("noteAIStatus")
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setWordWrap(True)
        self._status.setAccessibleName(self._text("Assistant status", "助手状态"))
        self._status.hide()
        body.addWidget(self._status)

        self._composer = QWidget(self)
        self._composer.setObjectName("noteAIComposer")
        self._composer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        composer = QVBoxLayout(self._composer)
        composer.setContentsMargins(8, 5, 7, 6)
        composer.setSpacing(2)
        self._prompt = _PromptEdit(self._composer)
        self._prompt.setObjectName("noteAIPrompt")
        placeholder = self._text(
            "Ask about this note or your notes…",
            "询问这条笔记或笔记库…",
        )
        self._prompt.setPlaceholderText(placeholder)
        self._prompt.setAccessibleName(placeholder)
        self._prompt.setMinimumHeight(54)
        self._prompt.setMaximumHeight(100)
        self._prompt.setTabChangesFocus(True)
        self._prompt.submitted.connect(self._submit)
        self._prompt.textChanged.connect(self._update_send_enabled)
        composer.addWidget(self._prompt)

        actions = QHBoxLayout()
        actions.addStretch(1)
        self._send = QPushButton(self._composer)
        self._send.setObjectName("noteAISend")
        self._send.setFixedSize(31, 28)
        self._send.setIconSize(QSize(14, 14))
        self._send.clicked.connect(self._on_action_clicked)
        actions.addWidget(self._send)
        composer.addLayout(actions)
        body.addWidget(self._composer)
        root.addLayout(body, 1)

        send_label = self._text("Send", "发送")
        self._send.setToolTip(send_label)
        self._send.setAccessibleName(send_label)
        self._send.setEnabled(False)

    def _scroll_state(self) -> tuple[bool, int]:
        bar = self._history.verticalScrollBar()
        follows = bar.value() >= bar.maximum() - 2
        return follows, bar.value()

    def _restore_scroll(self, state: tuple[bool, int]) -> None:
        follows, value = state
        bar = self._history.verticalScrollBar()
        bar.setValue(bar.maximum() if follows else value)

    def _schedule_scroll_restore(self, state: tuple[bool, int]) -> None:
        QTimer.singleShot(0, lambda: self._restore_scroll(state))

    def _append_history_message(self, role: str) -> _HistoryMessage:
        state = self._scroll_state()
        message = _HistoryMessage(role, self._history_widget)
        theme = style.get_current_theme()
        message.apply_theme(
            style.theme_text_color("text", theme, background=theme["surface_solid"]),
            style.theme_text_color("text_secondary", theme, background=theme["surface_solid"]),
            theme["surface_raised"],
        )
        self._history_layout.addWidget(message)
        self._schedule_scroll_restore(state)
        return message

    def append_message(self, role: str, text: str) -> None:
        if role not in {"user", "assistant"}:
            raise ValueError("role must be 'user' or 'assistant'")
        if role == "assistant" and self._stream_message is not None:
            self._render_timer.stop()
            self._pending_stream_text = None
            state = self._scroll_state()
            self._stream_message.set_markdown(text)
            self._stream_message = None
            self._stream_text = ""
            self._schedule_scroll_restore(state)
            return
        self._append_history_message(role).set_markdown(text)

    def clear_history(self) -> None:
        self._render_timer.stop()
        self._pending_stream_text = None
        self._stream_message = None
        self._stream_text = ""
        while self._history_layout.count():
            item = self._history_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def append_delta(self, text: str) -> None:
        if not text:
            return
        if self._stream_message is None:
            self._stream_message = self._append_history_message("assistant")
            self._stream_text = ""
        self._stream_text += text
        self._pending_stream_text = self._stream_text
        if not self._render_timer.isActive():
            self._render_timer.start()

    def _flush_stream(self) -> None:
        if self._pending_stream_text is None or self._stream_message is None:
            return
        state = self._scroll_state()
        text = self._pending_stream_text
        self._pending_stream_text = None
        self._stream_message.set_markdown(text)
        self._schedule_scroll_restore(state)

    def discard_streamed_response(self) -> None:
        self._render_timer.stop()
        self._pending_stream_text = None
        if self._stream_message is None:
            self._stream_text = ""
            return
        state = self._scroll_state()
        self._history_layout.removeWidget(self._stream_message)
        self._stream_message.deleteLater()
        self._stream_message = None
        self._stream_text = ""
        self._schedule_scroll_restore(state)

    def set_running(self, running: bool) -> None:
        self._running = bool(running)
        self._prompt.setEnabled(self._note_available and not self._running)
        action = self._text("Cancel request", "取消请求") if self._running else self._text("Send", "发送")
        self._send.setToolTip(action)
        self._send.setAccessibleName(action)
        self._update_send_enabled()
        if self._running and not self._status.text():
            self.set_status(self._text("Working…", "处理中…"))

    def set_note_available(self, available: bool) -> None:
        self._note_available = available
        self._prompt.setEnabled(available and not self._running)
        self._update_send_enabled()

    def set_status(self, text: str) -> None:
        self._status.setText(text)
        self._status.setVisible(bool(text))

    def focus_input(self) -> None:
        target = self._prompt if self._prompt.isEnabled() else self._history
        target.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def clear_prompt(self) -> None:
        self._prompt.clear()

    def set_prompt(self, text: str) -> None:
        self._prompt.setPlainText(text)

    def current_prompt(self) -> str:
        return self._prompt.toPlainText()

    def _submit(self) -> None:
        if self._running or not self._note_available:
            return
        prompt = self._prompt.toPlainText().strip()
        if prompt:
            self.promptSubmitted.emit(prompt)

    def _on_action_clicked(self) -> None:
        if self._running:
            self.cancelRequested.emit()
        else:
            self._submit()

    def _update_send_enabled(self) -> None:
        has_prompt = self._note_available and bool(self._prompt.toPlainText().strip())
        self._send.setEnabled(self._running or has_prompt)
        self._update_send_icon()

    def _update_send_icon(self) -> None:
        if not hasattr(self, "_action_color"):
            return
        color = self._action_color if self._send.isEnabled() else self._disabled_action_color
        icon = FluentIcon.CLOSE if self._running else FluentIcon.UP
        self._send.setIcon(icon.icon(color=color))
