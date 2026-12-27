"""Right-side AI conversation for the canvas editor."""

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPalette, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon, TransparentToolButton

from app.config.config import cfg
from app.i18n import current_language, t
from app.ui import style
from app.ui.assistant_chat import PromptEdit, attachment_display_names
from app.ui.message_boxes import show_message
from app.ui.pending_attachment_bar import PendingAttachmentBar

_AI_PANEL_BREAKPOINT = 650


class CanvasEditorSurface(QWidget):
    """Give the canvas and conversation their own adjustable space."""

    sidebarVisibilityChanged = pyqtSignal(bool)

    def __init__(self, view: QWidget, parent: QWidget | None = None, *, responsive: bool = False):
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
        self._splitter.addWidget(view)
        self.panel = CanvasAIPanel(self._splitter)
        self.panel.setMinimumWidth(250)
        self.panel.setMaximumWidth(560)
        self.panel.collapseRequested.connect(lambda: self.set_sidebar_visible(False))
        self._splitter.addWidget(self.panel)
        self._splitter.setStretchFactor(0, 1)
        self._splitter.setStretchFactor(1, 0)
        self._splitter.splitterMoved.connect(self._remember_sidebar_width)
        layout.addWidget(self._splitter, 1)

        self._rail = QWidget(self)
        self._rail.setObjectName("canvasAIRail")
        self._rail.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        rail = QVBoxLayout(self._rail)
        rail.setContentsMargins(5, 9, 5, 0)
        self._reopen = QPushButton(self._rail)
        self._reopen.setObjectName("canvasAIReopen")
        self._reopen.setFixedSize(30, 30)
        self._reopen.setIconSize(QSize(16, 16))
        self._reopen.setToolTip(t("canvas.ai.open"))
        self._reopen.setAccessibleName(t("canvas.ai.open"))
        self._reopen.clicked.connect(self.focus_composer)
        rail.addWidget(self._reopen)
        rail.addStretch(1)
        layout.addWidget(self._rail)
        self._rail.hide()

        self._apply_palette(QApplication.palette())
        QApplication.instance().paletteChanged.connect(self._apply_palette)
        if not self._ai_visible:
            self.panel.hide()
            self._rail.show()

    def _apply_palette(self, _palette: QPalette) -> None:
        theme = style.get_current_theme()
        surface = theme["surface_raised"]
        border = theme["border_solid"]
        accent = style.readable_color(theme["accent"], surface, minimum=3)
        ink = style.theme_text_color("text", theme, background=surface)
        self._reopen.setIcon(FluentIcon.CHAT.icon(color=QColor(ink)))
        self.setStyleSheet(f"""
            QWidget#canvasAIRail {{ background: {surface}; border-left: 1px solid {border}; }}
            QSplitter#canvasEditorSplitter::handle {{ background: {border}; }}
            QSplitter#canvasEditorSplitter::handle:hover {{ background: {accent}; }}
            QPushButton#canvasAIReopen {{
                background: transparent; border: 1px solid transparent; border-radius: 6px;
            }}
            QPushButton#canvasAIReopen:hover {{ background: {theme['accent_light']}; }}
            QPushButton#canvasAIReopen:focus {{ border-color: {accent}; }}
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
        if not self._responsive or not hasattr(self, "_reopen"):
            return
        if self.width() < _AI_PANEL_BREAKPOINT:
            self._reopen.setEnabled(False)
            self._reopen.setToolTip(t("canvas.ai.expandWindow"))
            if not self.panel.isHidden():
                self._auto_collapsed = True
                self._apply_sidebar_visibility(False)
            return

        self._reopen.setEnabled(True)
        self._reopen.setToolTip(t("canvas.ai.open"))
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
            self._rail.hide()
            self.panel.show()
            self._restore_sidebar_width()
        else:
            self._remember_sidebar_width()
            self.panel.hide()
            self._rail.show()
            self._reopen.setFocus(Qt.FocusReason.ShortcutFocusReason)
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
    collapseRequested = pyqtSignal()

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
        for edit in (self._prompt, self._history):
            edit.setPalette(palette)
        theme = style.get_current_theme()
        surface = theme["surface_solid"]
        card = theme["surface_raised"]
        border = theme["border_solid"]
        field_ink = style.theme_text_color("text_secondary", theme, background=surface)
        card_ink = style.theme_text_color("text", theme, background=card)
        action_bg = style.readable_color(theme["accent"], surface, minimum=3)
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
            QPlainTextEdit#canvasConversationHistory {{
                background: {surface}; color: {theme['text']}; border: none;
            }}
            QWidget#canvasAIComposer {{
                background: {card}; border: 1px solid {border}; border-radius: 9px;
            }}
            QPlainTextEdit#canvasAIPrompt {{
                color: {theme['text']}; placeholder-text-color: {field_ink}; background: {surface};
                border: 1px solid transparent; border-radius: 5px;
            }}
            QPlainTextEdit#canvasAIPrompt:focus {{ border-color: {action_bg}; }}
            QPushButton#canvasAICollapse {{
                background: transparent; border: 1px solid transparent; border-radius: 6px;
            }}
            QPushButton#canvasAICollapse:hover {{ background: {theme['accent_light']}; }}
            QPushButton#canvasAICollapse:focus {{ border-color: {action_bg}; }}
            QToolButton#canvasAIAttach {{
                background: transparent; border: 1px solid transparent; border-radius: 6px;
            }}
            QToolButton#canvasAIAttach:hover {{ background: {theme['accent_light']}; }}
            QToolButton#canvasAIAttach:focus {{ border-color: {action_bg}; }}
            QToolButton#canvasAIAttach:disabled {{ background: transparent; }}
            QPushButton#canvasAISend {{
                background: {action_bg}; border: 2px solid transparent; border-radius: 7px;
            }}
            QPushButton#canvasAISend:hover {{ border-color: {surface}; }}
            QPushButton#canvasAISend:focus, QPushButton#canvasAISend:pressed {{
                border-color: {style.contrasting_text(action_bg)};
            }}
            QPushButton#canvasAISend:disabled {{ background: {card}; border-color: {border}; }}
        """)
        self._collapse.setIcon(FluentIcon.CHEVRON_RIGHT.icon(color=QColor(card_ink)))
        self._action_color = QColor(style.contrasting_text(action_bg))
        self._disabled_action_color = QColor(style.theme_text_color("text_secondary", theme, background=card))
        self._update_send_icon()

    def _text(self, english: str, chinese: str) -> str:
        return english if self._english else chinese

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QWidget(self)
        header.setObjectName("canvasAIHeader")
        header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(14, 8, 10, 8)
        heading = QLabel(t("canvas.ai.heading"), header)
        heading.setObjectName("canvasAIHeading")
        header_layout.addWidget(heading)
        header_layout.addStretch(1)
        self._collapse = QPushButton(header)
        self._collapse.setObjectName("canvasAICollapse")
        self._collapse.setFixedSize(28, 28)
        self._collapse.setIconSize(QSize(12, 12))
        action = self._text("Collapse Canvas AI", "收起画布 AI")
        self._collapse.setToolTip(action)
        self._collapse.setAccessibleName(action)
        self._collapse.clicked.connect(self.collapseRequested)
        header_layout.addWidget(self._collapse)
        root.addWidget(header)

        body = QVBoxLayout()
        body.setContentsMargins(10, 8, 10, 10)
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

        self._pending_bar = PendingAttachmentBar(self)
        pending_row = QHBoxLayout()
        pending_row.setContentsMargins(0, 0, 0, 0)
        pending_row.setSpacing(0)
        pending_row.addWidget(self._pending_bar)
        pending_row.addStretch(1)
        body.addLayout(pending_row)

        self._composer = QWidget(self)
        self._composer.setObjectName("canvasAIComposer")
        self._composer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        composer = QVBoxLayout(self._composer)
        composer.setContentsMargins(8, 5, 7, 6)
        composer.setSpacing(2)
        self._prompt = PromptEdit(self._composer)
        self._prompt.setObjectName("canvasAIPrompt")
        self._prompt.setPlaceholderText(t("canvas.ai.promptPlaceholder"))
        self._prompt.setAccessibleName(t("canvas.ai.promptPlaceholder"))
        self._prompt.setMinimumHeight(54)
        self._prompt.setMaximumHeight(68)
        self._prompt.setTabChangesFocus(True)
        self._prompt.submitted.connect(self._submit)
        self._prompt.attachmentsDropped.connect(self.add_pending_attachments)
        self._prompt.textChanged.connect(self._update_send_enabled)
        composer.addWidget(self._prompt)
        actions = QHBoxLayout()
        self._attach_button = TransparentToolButton(FluentIcon.ADD, self._composer)
        self._attach_button.setObjectName("canvasAIAttach")
        self._attach_button.setFixedSize(28, 28)
        self._attach_button.setIconSize(QSize(15, 15))
        self._attach_button.setToolTip(t("input.addFiles"))
        self._attach_button.setAccessibleName(t("input.addFiles"))
        self._attach_button.clicked.connect(self._choose_files)
        actions.addWidget(self._attach_button)
        actions.addStretch(1)
        self._send = QPushButton(self._composer)
        self._send.setObjectName("canvasAISend")
        self._send.setFixedSize(31, 28)
        self._send.setIconSize(QSize(14, 14))
        self._send.clicked.connect(self._on_action_clicked)
        actions.addWidget(self._send)
        composer.addLayout(actions)
        body.addWidget(self._composer)
        root.addLayout(body, 1)
        self._send_icon = FluentIcon.UP
        self._send.setToolTip(t("canvas.ai.send"))
        self._send.setAccessibleName(t("canvas.ai.send"))
        self._send.setEnabled(False)
        self._pending_bar.changed.connect(self._update_send_enabled)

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
        self._prompt.setEnabled(not running)
        self._attach_button.setEnabled(not running)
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
