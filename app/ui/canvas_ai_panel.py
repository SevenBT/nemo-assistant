"""Right-side AI conversation for the canvas editor."""

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPalette, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon

from app.config.config import cfg
from app.i18n import current_language, t
from app.ui import style
from app.ui.assistant_chat import (
    ComposerAttachButton,
    NewConversationConfirm,
    PromptEdit,
    attachment_display_names,
    new_conversation_confirm_qss,
    new_conversation_icon,
)
from app.ui.message_boxes import show_message
from app.ui.pending_attachment_bar import PendingAttachmentBar

_AI_PANEL_BREAKPOINT = 650


class CanvasEditorSurface(QWidget):
    """Give the canvas and conversation their own adjustable space."""

    sidebarVisibilityChanged = pyqtSignal(bool)

    def __init__(
        self, view: QWidget, parent: QWidget | None = None, *, responsive: bool = False,
        header: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._sidebar_width = 320
        self._initial_sidebar_size = True
        self._responsive = responsive
        self._auto_collapsed = False
        self._ai_visible = cfg.get(cfg.canvasAiVisible) is not False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self._splitter.setObjectName("canvasEditorSplitter")
        self._splitter.setHandleWidth(5)
        self._splitter.setChildrenCollapsible(False)
        view.setMinimumWidth(0 if responsive else 320)
        if header is not None:
            main_pane = QWidget(self._splitter)
            main_pane.setObjectName("canvasEditorMainPane")
            main_layout = QVBoxLayout(main_pane)
            main_layout.setContentsMargins(0, 0, 0, 0)
            main_layout.setSpacing(0)
            main_layout.addWidget(header)
            main_layout.addWidget(view, 1)
            self._splitter.addWidget(main_pane)
            self._main_pane = main_pane
        else:
            self._splitter.addWidget(view)
            self._main_pane = None
        self.panel = CanvasAIPanel(self._splitter)
        self.panel.setMinimumWidth(250)
        self.panel.setMaximumWidth(560)
        self._splitter.addWidget(self.panel)
        self._splitter.setStretchFactor(0, 1)
        self._splitter.setStretchFactor(1, 0)
        self._splitter.splitterMoved.connect(self._remember_sidebar_width)
        layout.addWidget(self._splitter, 1)

        self._apply_palette(QApplication.palette())
        QApplication.instance().paletteChanged.connect(self._apply_palette)
        if not self._ai_visible:
            self.panel.hide()

    def _apply_palette(self, _palette: QPalette) -> None:
        theme = style.get_current_theme()
        surface = theme["surface_raised"]
        border = theme["border_solid"]
        accent = style.readable_color(theme["accent"], surface, minimum=3)
        self.setStyleSheet(f"""
            QSplitter#canvasEditorSplitter::handle {{ background: {border}; }}
            QSplitter#canvasEditorSplitter::handle:hover {{ background: {accent}; }}
        """)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._initial_sidebar_size:
            self._initial_sidebar_size = False
            if not self._ai_visible:
                self._apply_sidebar_visibility(False)
            self._update_responsive_layout()
            if not self.panel.isHidden():
                self._restore_sidebar_width()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_responsive_layout()

    def _update_responsive_layout(self) -> None:
        if not self._responsive:
            return
        if self.width() < _AI_PANEL_BREAKPOINT:
            if not self.panel.isHidden():
                self._auto_collapsed = True
                self._apply_sidebar_visibility(False)
            return

        if self._auto_collapsed:
            self._auto_collapsed = False
            self._apply_sidebar_visibility(True)

    def _restore_sidebar_width(self) -> None:
        canvas_width = max(0, self.width() - self._splitter.handleWidth() - self._sidebar_width)
        self._splitter.setSizes([canvas_width, self._sidebar_width])

    def _remember_sidebar_width(self) -> None:
        if not self.panel.isHidden():
            self._sidebar_width = self._splitter.sizes()[1]

    def set_sidebar_visible(self, visible: bool) -> None:
        if visible and self._responsive and self.width() < _AI_PANEL_BREAKPOINT:
            return
        self._auto_collapsed = False
        self._ai_visible = bool(visible)
        try:
            cfg.set(cfg.canvasAiVisible, bool(visible))
            cfg.save()
        except OSError:
            pass
        self._apply_sidebar_visibility(visible)

    def is_ai_visible(self) -> bool:
        return not self.panel.isHidden()

    def _apply_sidebar_visibility(self, visible: bool) -> None:
        if visible == (not self.panel.isHidden()):
            return
        if visible:
            self.panel.show()
            self._restore_sidebar_width()
        else:
            self._remember_sidebar_width()
            self.panel.hide()
        self.sidebarVisibilityChanged.emit(visible)

    def focus_composer(self) -> None:
        if self._responsive and self.width() < _AI_PANEL_BREAKPOINT:
            return
        self.set_sidebar_visible(True)
        self.panel.focus_input()


class CanvasAIPanel(QWidget):
    """Scrollable conversation with a fixed composer and separate run status."""

    promptSubmitted = pyqtSignal(str)
    cancelRequested = pyqtSignal()
    newConversationRequested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("canvasAIPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._running = False
        self._applying = False
        self._stream_start_position: int | None = None
        self._english = current_language() == "en"
        self._speaker_format = QTextCharFormat()
        self._speaker_format.setFontWeight(QFont.Weight.DemiBold)
        self._body_format = QTextCharFormat()
        self._body_format.setFontWeight(QFont.Weight.Normal)
        self._build()
        self._apply_palette(QApplication.palette())
        QApplication.instance().paletteChanged.connect(self._apply_palette)

    def _apply_palette(self, palette: QPalette) -> None:
        theme = style.get_current_theme()
        surface = theme["surface_solid"]
        card = theme["surface_raised"]
        border = theme["border_solid"]
        card_ink = style.theme_text_color("text", theme, background=card)
        action_bg = style.readable_color(theme["accent"], surface, minimum=3)
        field_ink = style.theme_text_color("text_secondary", theme, background=surface)
        send_hover = QColor(action_bg).lighter(108).name()
        send_pressed = QColor(action_bg).darker(108).name()
        self.setStyleSheet(f"""
            QWidget#canvasAIPanel {{ background: {surface}; }}
            QWidget#canvasAIHeader {{
                background: {card}; border-bottom: 1px solid {border};
            }}
            QLabel#canvasAIHeading, QLabel#canvasAIStatus {{
                background: transparent; color: {card_ink};
            }}
            QLabel#canvasAIHeading {{ font-weight: bold; }}
            QLabel#canvasAIStatus {{ color: {theme['text']}; }}
            QPushButton#canvasAINewConversationButton {{
                background: transparent; color: {card_ink};
                border: 1px solid transparent; border-radius: 7px;
            }}
            QPushButton#canvasAINewConversationButton:hover {{
                background: {theme['accent_light']};
            }}
            QPushButton#canvasAINewConversationButton:focus {{
                border-color: {action_bg};
            }}
            QPushButton#canvasAINewConversationButton:disabled {{
                background: transparent; border-color: transparent;
            }}
            QPlainTextEdit#canvasConversationHistory {{
                background: {surface}; color: {theme['text']}; border: none;
            }}
            QWidget#canvasAIComposer {{
                background: {surface}; border: 1px solid {theme['border']}; border-radius: 18px;
            }}
            QPlainTextEdit#canvasAIPrompt {{
                color: {theme['text']}; placeholder-text-color: {field_ink}; background: {surface};
                border: none; border-radius: 0; padding: 0;
            }}
            QToolButton#canvasAIAttach {{
                background: transparent; border: none;
            }}
            QPushButton#canvasAISend {{
                background: {action_bg}; border: none; border-radius: 15px;
            }}
            QPushButton#canvasAISend:hover {{ background: {send_hover}; }}
            QPushButton#canvasAISend:pressed {{ background: {send_pressed}; }}
            QPushButton#canvasAISend:focus {{ border: 2px solid {surface}; }}
            QPushButton#canvasAISend:disabled {{ background: {card}; border: none; }}
            {new_conversation_confirm_qss(theme)}
        """)
        for edit in (self._prompt, self._history):
            edit.setPalette(palette)
        self._action_color = QColor(style.contrasting_text(action_bg))
        self._disabled_action_color = QColor(theme["text_muted"])
        self._update_send_icon()
        self._attach_button.update()
        self._new_conversation_button.setIcon(
            new_conversation_icon(QColor(card_ink), QColor(theme["text_muted"]))
        )

    def _text(self, english: str, chinese: str) -> str:
        return english if self._english else chinese

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QWidget(self)
        self._header = header
        header.setObjectName("canvasAIHeader")
        header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(14, 8, 10, 8)
        heading = QLabel(t("canvas.ai.heading"), header)
        heading.setObjectName("canvasAIHeading")
        header_layout.addWidget(heading)
        header_layout.addStretch(1)
        self._new_conversation_button = QPushButton(header)
        self._new_conversation_button.setObjectName("canvasAINewConversationButton")
        self._new_conversation_button.setFixedSize(30, 30)
        self._new_conversation_button.setIconSize(QSize(16, 16))
        self._new_conversation_button.setToolTip(t("session.new"))
        self._new_conversation_button.setAccessibleName(t("session.new"))
        self._new_conversation_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._new_conversation_button.clicked.connect(self._request_new_conversation)
        header_layout.addWidget(self._new_conversation_button)
        root.addWidget(header)

        body = QVBoxLayout()
        body.setContentsMargins(10, 8, 10, 12)
        body.setSpacing(6)
        self._history = QPlainTextEdit(self)
        self._history.setObjectName("canvasConversationHistory")
        self._history.setAccessibleName(t("canvas.ai.history"))
        self._history.setReadOnly(True)
        self._history.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self._history.setTabChangesFocus(True)
        self._history.document().setDocumentMargin(5)
        body.addWidget(self._history, 1)

        self._status = QLabel(self)
        self._status.setObjectName("canvasAIStatus")
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setWordWrap(True)
        self._status.hide()
        body.addWidget(self._status)

        self._composer = QWidget(self)
        self._composer.setObjectName("canvasAIComposer")
        self._composer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        composer = QVBoxLayout(self._composer)
        composer.setContentsMargins(13, 10, 13, 10)
        composer.setSpacing(4)
        self._pending_bar = PendingAttachmentBar(self._composer, compact=True)
        composer.addWidget(self._pending_bar, 0, Qt.AlignmentFlag.AlignLeft)
        self._prompt = PromptEdit(self._composer)
        self._prompt.setObjectName("canvasAIPrompt")
        self._prompt.setPlaceholderText(t("canvas.ai.promptPlaceholder"))
        self._prompt.setAccessibleName(t("canvas.ai.promptPlaceholder"))
        self._prompt.setFixedHeight(44)
        self._prompt.setTabChangesFocus(True)
        self._prompt.submitted.connect(self._submit)
        self._prompt.attachmentsDropped.connect(self.add_pending_attachments)
        self._prompt.textChanged.connect(self._update_send_enabled)
        composer.addWidget(self._prompt)
        actions = QHBoxLayout()
        self._attach_button = ComposerAttachButton(self._composer)
        self._attach_button.setObjectName("canvasAIAttach")
        self._attach_button.setToolTip(t("input.addFiles"))
        self._attach_button.setAccessibleName(t("input.addFiles"))
        self._attach_button.clicked.connect(self._choose_files)
        actions.addWidget(self._attach_button)
        actions.addStretch(1)
        self._send = QPushButton(self._composer)
        self._send.setObjectName("canvasAISend")
        self._send.setFixedSize(30, 30)
        self._send.setIconSize(QSize(14, 14))
        self._send.clicked.connect(self._on_action_clicked)
        actions.addWidget(self._send)
        composer.addLayout(actions)
        body.addWidget(self._composer)
        root.addLayout(body, 1)
        composer_shadow = QGraphicsDropShadowEffect(self._composer)
        composer_shadow.setBlurRadius(18)
        composer_shadow.setOffset(0, 3)
        composer_shadow.setColor(QColor(0, 0, 0, 30))
        self._composer.setGraphicsEffect(composer_shadow)
        self._send_icon = FluentIcon.UP
        self._send.setToolTip(t("canvas.ai.send"))
        self._send.setAccessibleName(t("canvas.ai.send"))
        self._send.setEnabled(False)
        self._pending_bar.changed.connect(self._update_send_enabled)

        self._reset_confirm = NewConversationConfirm(
            self, anchor=self._new_conversation_button,
        )
        self._reset_confirm.confirmed.connect(self._confirm_new_conversation)

    def is_new_conversation_confirm_visible(self) -> bool:
        return self._reset_confirm.isVisible()

    def hide_new_conversation_confirm(self) -> None:
        self._reset_confirm.hide()

    def _request_new_conversation(self) -> None:
        if self._running or self._applying:
            return
        if self._reset_confirm.isVisible():
            self.hide_new_conversation_confirm()
            return
        if self._history.toPlainText().strip():
            self._show_new_conversation_confirm()
            return
        self.hide_new_conversation_confirm()
        self.clear_prompt()
        self._pending_bar.clear()
        self.newConversationRequested.emit()
        self.focus_input()

    def _show_new_conversation_confirm(self) -> None:
        self._reset_confirm.set_content(
            title=t("session.newConversation.title"),
            body=t("session.newConversation.canvasBody"),
        )
        self._position_new_conversation_confirm()
        self._reset_confirm.show()
        self._reset_confirm.raise_()
        self._reset_confirm.focus_accept()

    def _position_new_conversation_confirm(self) -> None:
        width = min(306, max(80, self.width() - 20))
        height = self._reset_confirm.preferred_height(width)
        header_bottom = self._header.geometry().bottom() + 1
        top = header_bottom + 8
        y = min(top, max(top, self.height() - height - 10))
        x = max(0, self.width() - 10 - width)
        self._reset_confirm.setGeometry(x, y, width, height)

    def _confirm_new_conversation(self) -> None:
        self.hide_new_conversation_confirm()
        self.newConversationRequested.emit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._reset_confirm.isVisible():
            self._position_new_conversation_confirm()

    def hideEvent(self, event) -> None:
        self.hide_new_conversation_confirm()
        super().hideEvent(event)

    def focus_input(self) -> None:
        target = self._prompt if self._prompt.isEnabled() else self._history
        target.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _submit(self) -> None:
        if self._running:
            return
        prompt = self._prompt.toPlainText().strip()
        if prompt or self.has_pending_attachments():
            self.promptSubmitted.emit(prompt)

    def _on_action_clicked(self) -> None:
        if self._running:
            self.cancelRequested.emit()
        else:
            self._submit()

    def _update_send_enabled(self) -> None:
        self._send.setEnabled(
            not self._applying
            and (
                self._running
                or bool(self._prompt.toPlainText().strip())
                or self.has_pending_attachments()
            )
        )
        self._update_send_icon()

    def _update_send_icon(self) -> None:
        color = self._action_color if self._send.isEnabled() else self._disabled_action_color
        self._send.setIcon(self._send_icon.icon(color=color))

    def append_message(self, role: str, content: str, attachments=None) -> None:
        if role not in {"user", "assistant"}:
            raise ValueError("role must be 'user' or 'assistant'")
        label = self._user_prefix() if role == "user" else self._assistant_prefix()
        cursor, scroll_position = self._history_end()
        if self._stream_start_position is not None and role == "assistant":
            cursor.setPosition(self._stream_start_position, QTextCursor.MoveMode.KeepAnchor)
            if cursor.selectedText().replace("\u2029", "\n") == label + content.rstrip():
                cursor.clearSelection()
                cursor.movePosition(QTextCursor.MoveOperation.End)
            else:
                cursor.removeSelectedText()
                self._insert_message(cursor, label, content.rstrip())
            self._stream_start_position = None
        else:
            self._insert_message(cursor, label, content.rstrip())
            names = attachment_display_names(attachments)
            if names:
                cursor.insertText(
                    "\n" + "  ".join(f"📎 {name}" for name in names),
                    self._body_format,
                )
        cursor.insertText("\n\n", self._body_format)
        self._update_history_view(cursor, scroll_position)

    def clear_history(self) -> None:
        self._stream_start_position = None
        self._history.clear()

    def append_delta(self, text: str) -> None:
        if not text:
            return
        cursor, scroll_position = self._history_end()
        if self._stream_start_position is None:
            self._stream_start_position = cursor.position()
            self._insert_message(cursor, self._assistant_prefix(), text)
        else:
            cursor.insertText(text, self._body_format)
        self._update_history_view(cursor, scroll_position)

    def discard_streamed_response(self) -> None:
        if self._stream_start_position is None:
            return
        cursor, scroll_position = self._history_end()
        cursor.setPosition(self._stream_start_position, QTextCursor.MoveMode.KeepAnchor)
        cursor.removeSelectedText()
        self._stream_start_position = None
        self._update_history_view(cursor, scroll_position)

    def _history_end(self) -> tuple[QTextCursor, int | None]:
        scrollbar = self._history.verticalScrollBar()
        following = scrollbar.value() == scrollbar.maximum() and not self._history.textCursor().hasSelection()
        cursor = QTextCursor(self._history.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        return cursor, None if following else scrollbar.value()

    def _update_history_view(self, cursor: QTextCursor, scroll_position: int | None) -> None:
        if scroll_position is None:
            self._history.setTextCursor(cursor)
            self._history.ensureCursorVisible()
            scrollbar = self._history.verticalScrollBar()
            scrollbar.setValue(scrollbar.maximum())
        else:
            self._history.verticalScrollBar().setValue(scroll_position)

    def _insert_message(self, cursor: QTextCursor, label: str, text: str) -> None:
        cursor.insertText(label, self._speaker_format)
        cursor.insertText(text, self._body_format)

    def set_running(self, running: bool) -> None:
        self._set_request_state(bool(running), applying=False)

    def set_applying(self) -> None:
        self._set_request_state(True, applying=True)

    def _set_request_state(self, running: bool, *, applying: bool) -> None:
        self._running = running
        self._applying = applying
        if applying:
            icon, action = FluentIcon.SYNC, t("canvas.ai.applying")
        elif running:
            icon, action = FluentIcon.CLOSE, t("canvas.ai.cancel")
        else:
            icon, action = FluentIcon.UP, t("canvas.ai.send")
        self._send_icon = icon
        self._send.setToolTip(action)
        self._send.setAccessibleName(action)
        if running:
            self.set_status(t("canvas.ai.applying" if applying else "canvas.ai.working"))
            self.hide_new_conversation_confirm()
        self._prompt.setEnabled(not running)
        self._attach_button.setEnabled(not running)
        self._new_conversation_button.setEnabled(not running)
        self._update_send_enabled()

    def set_status(self, message: str) -> None:
        self._status.setText(message)
        self._status.setVisible(bool(message))

    def clear_prompt(self) -> None:
        self._prompt.clear()

    def _choose_files(self) -> None:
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
        errors: list[str] = []
        self.add_pending_attachments(attachments_from_paths(paths, errors=errors))
        if errors:
            show_message(
                self,
                t("input.attachFailed"),
                "\n".join(errors),
                icon=QMessageBox.Icon.Warning,
            )
        self.focus_input()

    def add_pending_attachments(self, attachments: list) -> None:
        if not attachments:
            return
        self._pending_bar.add(list(attachments))

    def take_pending_attachments(self) -> list:
        return self._pending_bar.take_all()

    def has_pending_attachments(self) -> bool:
        return self._pending_bar.has_items()

    def _user_prefix(self) -> str:
        return self._text("You: ", "你：")

    def _assistant_prefix(self) -> str:
        return self._text("AI: ", "AI：")
