"""Right-side Agent conversation panel for the notes workspace."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon, TransparentToolButton

from app.i18n import current_language, t
from app.ui.message_boxes import show_message
from app.ui.pending_attachment_bar import PendingAttachmentBar
from app.ui import style
from app.ui.assistant_chat import AssistantConversationHistory, PromptEdit


class NoteAIPanel(QWidget):
    """Chat-style note conversation with a fixed composer and run status."""

    promptSubmitted = pyqtSignal(str)
    cancelRequested = pyqtSignal()
    collapseRequested = pyqtSignal()
    conversationListRequested = pyqtSignal()
    conversationSelected = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("noteAIPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._running = False
        self._note_available = True
        self._english = current_language() == "en"
        self._conversation_filter_installed = False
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
        user_bubble = theme.get("user_bubble", card)
        user_bubble_border = theme.get("user_bubble_border", border)
        self.setStyleSheet(f"""
            QWidget#noteAIPanel {{ background: {surface}; }}
            QWidget#noteAIHeader {{ background: {card}; border-bottom: 1px solid {border}; }}
            QLabel#noteAIHeading {{ background: transparent; color: {ink}; font-weight: bold; }}
            QLabel#noteAIStatus {{ background: transparent; color: {muted}; }}
            QPushButton#noteAIConversationListButton, QPushButton#noteAICollapse,
            QPushButton#noteAISend {{
                background: transparent; border: 1px solid transparent; border-radius: 7px;
            }}
            QPushButton#noteAIConversationListButton {{ color: {ink}; }}
            QPushButton#noteAIConversationListButton:hover, QPushButton#noteAICollapse:hover {{
                background: {theme['accent_light']};
            }}
            QPushButton#noteAIConversationListButton:focus, QPushButton#noteAICollapse:focus {{
                border-color: {action_bg};
            }}
            QToolButton#noteAIAttach {{
                background: transparent; border: 1px solid transparent; border-radius: 6px;
            }}
            QToolButton#noteAIAttach:hover {{ background: {theme['accent_light']}; }}
            QToolButton#noteAIAttach:focus {{ border-color: {action_bg}; }}
            QToolButton#noteAIAttach:disabled {{ background: transparent; }}
            QPushButton#noteAISend {{ background: {action_bg}; border-radius: 7px; }}
            QPushButton#noteAISend:hover {{ border: 2px solid {surface}; }}
            QPushButton#noteAISend:focus, QPushButton#noteAISend:pressed {{
                border: 2px solid {style.contrasting_text(action_bg)};
            }}
            QPushButton#noteAISend:disabled {{ background: {card}; border: 1px solid {border}; }}
            QScrollArea#noteAIHistory {{ background: {surface}; border: none; }}
            QScrollArea#noteAIHistory QScrollBar:vertical {{
                width: 8px; background: transparent; margin: 2px 0;
            }}
            QScrollArea#noteAIHistory QScrollBar::handle:vertical {{
                background: {theme['scrollbar']}; border-radius: 4px; min-height: 28px;
            }}
            QScrollArea#noteAIHistory QScrollBar::handle:vertical:hover {{
                background: {theme['scrollbar_hover']};
            }}
            QFrame#noteAIConversationPanel {{
                background: {surface}; border: 1px solid {border}; border-radius: 10px;
            }}
            QListWidget#noteAIConversationList {{
                background: transparent; color: {ink}; border: none; outline: 0;
            }}
            QListWidget#noteAIConversationList::item {{
                color: {ink}; background: transparent; border-radius: 6px;
                padding: 0 10px;
            }}
            QListWidget#noteAIConversationList::item:hover,
            QListWidget#noteAIConversationList::item:selected {{
                background: {theme['accent_light']}; color: {ink};
            }}
            QListWidget#noteAIConversationList::item:disabled {{ color: {muted}; }}
            QListWidget#noteAIConversationList QScrollBar:vertical {{
                width: 8px; background: transparent; margin: 2px 0;
            }}
            QListWidget#noteAIConversationList QScrollBar::handle:vertical {{
                background: {theme['scrollbar']}; border-radius: 4px; min-height: 28px;
            }}
            QListWidget#noteAIConversationList QScrollBar::handle:vertical:hover {{
                background: {theme['scrollbar_hover']};
            }}
            QWidget#noteAIComposer {{ background: {card}; border: 1px solid {border}; border-radius: 9px; }}
            QPlainTextEdit#noteAIPrompt {{
                color: {ink}; background: {surface}; placeholder-text-color: {field_ink};
                border: 1px solid transparent; border-radius: 5px;
            }}
            QPlainTextEdit#noteAIPrompt:focus {{ border-color: {action_bg}; }}
        """)
        self._history.apply_theme(
            text_color=ink,
            muted_color=muted,
            surface_color=surface,
            user_bubble=user_bubble,
            user_bubble_border=user_bubble_border,
            code_background=card,
        )
        self._conversation_selector.setIcon(FluentIcon.MENU.icon(color=QColor(muted)))
        self._action_color = QColor(style.contrasting_text(action_bg))
        self._disabled_action_color = QColor(muted)
        self._update_send_icon()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QWidget(self)
        self._header = header
        header.setObjectName("noteAIHeader")
        header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(14, 8, 10, 8)
        header_layout.setSpacing(5)
        heading = QLabel(self._text("Notes assistant", "笔记助手"), header)
        heading.setObjectName("noteAIHeading")
        header_layout.addWidget(heading)
        header_layout.addStretch(1)

        self._conversation_selector = QPushButton(header)
        self._conversation_selector.setObjectName("noteAIConversationListButton")
        self._conversation_selector.setFixedSize(30, 30)
        self._conversation_selector.setIconSize(QSize(15, 15))
        self._conversation_selector.clicked.connect(self.conversationListRequested)
        header_layout.addWidget(self._conversation_selector)

        self._collapse = QPushButton(header)
        self._collapse.setObjectName("noteAICollapse")
        self._collapse.setFixedSize(30, 30)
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
        self._history = AssistantConversationHistory(self)
        self._history.setObjectName("noteAIHistory")
        self._history.setAccessibleName(self._text("Conversation history", "对话记录"))
        body.addWidget(self._history, 1)

        self._status = QLabel(self)
        self._status.setObjectName("noteAIStatus")
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setWordWrap(True)
        self._status.setAccessibleName(self._text("Assistant status", "助手状态"))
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
        self._composer.setObjectName("noteAIComposer")
        self._composer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        composer = QVBoxLayout(self._composer)
        composer.setContentsMargins(8, 5, 7, 6)
        composer.setSpacing(2)
        self._prompt = PromptEdit(self._composer)
        self._prompt.setObjectName("noteAIPrompt")
        placeholder = self._text("Ask about this note or your notes…", "询问这条笔记或笔记库…")
        self._prompt.setPlaceholderText(placeholder)
        self._prompt.setAccessibleName(placeholder)
        self._prompt.setMinimumHeight(54)
        self._prompt.setMaximumHeight(100)
        self._prompt.setTabChangesFocus(True)
        self._prompt.submitted.connect(self._submit)
        self._prompt.attachmentsDropped.connect(self.add_pending_attachments)
        self._prompt.textChanged.connect(self._update_send_enabled)
        composer.addWidget(self._prompt)
        actions = QHBoxLayout()
        self._attach_button = TransparentToolButton(FluentIcon.ADD, self._composer)
        self._attach_button.setObjectName("noteAIAttach")
        self._attach_button.setFixedSize(28, 28)
        self._attach_button.setIconSize(QSize(15, 15))
        self._attach_button.setToolTip(t("input.addFiles"))
        self._attach_button.setAccessibleName(t("input.addFiles"))
        self._attach_button.clicked.connect(self._choose_files)
        actions.addWidget(self._attach_button)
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
        self._pending_bar.changed.connect(self._update_send_enabled)

        send_label = self._text("Send", "发送")
        self._send.setToolTip(send_label)
        self._send.setAccessibleName(send_label)
        self._send.setEnabled(False)
        self.set_conversation_title(self._text("Current note", "当前笔记"))

        self._conversation_panel = QFrame(self)
        self._conversation_panel.setObjectName("noteAIConversationPanel")
        self._conversation_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        panel_layout = QVBoxLayout(self._conversation_panel)
        panel_layout.setContentsMargins(4, 4, 4, 4)
        panel_layout.setSpacing(0)
        self._conversation_list = QListWidget(self._conversation_panel)
        self._conversation_list.setObjectName("noteAIConversationList")
        self._conversation_list.setAccessibleName(self._text("Note conversations", "笔记对话列表"))
        self._conversation_list.setUniformItemSizes(True)
        self._conversation_list.setSpacing(2)
        self._conversation_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._conversation_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._conversation_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._conversation_list.setWordWrap(False)
        self._conversation_list.itemClicked.connect(self._on_conversation_item_clicked)
        panel_layout.addWidget(self._conversation_list)
        self._conversation_panel.hide()

    def set_conversation_title(self, title: str) -> None:
        label = title.strip() or self._text("Current note", "当前笔记")
        list_label = self._text("Open note conversations", "打开笔记对话列表")
        self._conversation_selector.setToolTip(f"{list_label} · {label}")
        self._conversation_selector.setAccessibleName(list_label)

    def is_conversation_list_visible(self) -> bool:
        return self._conversation_panel.isVisible()

    def show_conversation_list(
        self,
        entries: list[tuple[int, str, str]],
        *,
        empty_text: str,
    ) -> None:
        self._conversation_list.clear()
        if entries:
            for note_id, label, tooltip in entries:
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, note_id)
                item.setToolTip(tooltip)
                item.setSizeHint(QSize(0, 40))
                self._conversation_list.addItem(item)
        else:
            item = QListWidgetItem(empty_text)
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            item.setSizeHint(QSize(0, 40))
            self._conversation_list.addItem(item)
        self._conversation_panel.show()
        self._conversation_panel.raise_()
        self._position_conversation_list()
        app = QApplication.instance()
        if app is not None and not self._conversation_filter_installed:
            app.installEventFilter(self)
            self._conversation_filter_installed = True

    def hide_conversation_list(self) -> None:
        if self._conversation_filter_installed:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._conversation_filter_installed = False
        if hasattr(self, "_conversation_panel"):
            self._conversation_panel.hide()

    def _position_conversation_list(self) -> None:
        if not self._conversation_panel.isVisible():
            return
        margin = 10
        available_width = max(80, self.width() - margin * 2)
        target_width = int(self.width() * 0.9)
        width = max(min(120, available_width), min(target_width, available_width))
        header_bottom = self._header.geometry().bottom() + 1
        y = header_bottom + 4
        available_height = max(44, self.height() - y - 10)
        count = max(1, self._conversation_list.count())
        preferred_height = 10 + count * 40 + max(0, count - 1) * 2
        height = min(preferred_height, available_height)
        x = max(0, self.width() - margin - width)
        self._conversation_panel.setGeometry(x, y, width, height)

    def _on_conversation_item_clicked(self, item: QListWidgetItem) -> None:
        note_id = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(note_id, bool) or not isinstance(note_id, int):
            return
        self.hide_conversation_list()
        self.conversationSelected.emit(note_id)

    def eventFilter(self, watched, event) -> bool:
        if not self._conversation_panel.isVisible():
            return super().eventFilter(watched, event)
        event_type = event.type()
        if event_type in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            point = event.globalPosition().toPoint()
            in_panel = self._conversation_panel.rect().contains(
                self._conversation_panel.mapFromGlobal(point)
            )
            in_selector = self._conversation_selector.rect().contains(
                self._conversation_selector.mapFromGlobal(point)
            )
            if not in_panel and not in_selector:
                self.hide_conversation_list()
        elif event_type == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.hide_conversation_list()
        elif event_type == QEvent.Type.WindowDeactivate and watched is self.window():
            self.hide_conversation_list()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._conversation_panel.isVisible():
            self._position_conversation_list()

    def hideEvent(self, event) -> None:
        self.hide_conversation_list()
        super().hideEvent(event)

    def append_message(self, role: str, text: str, attachments=None) -> None:
        self._history.append_message(role, text, attachments=attachments)

    def clear_history(self) -> None:
        self._history.clear_history()

    def append_delta(self, text: str) -> None:
        self._history.append_delta(text)

    def discard_streamed_response(self) -> None:
        self._history.discard_streamed_response()

    def set_running(self, running: bool) -> None:
        self._running = bool(running)
        self._prompt.setEnabled(self._note_available and not self._running)
        self._attach_button.setEnabled(self._note_available and not self._running)
        action = self._text("Cancel request", "取消请求") if self._running else self._text("Send", "发送")
        self._send.setToolTip(action)
        self._send.setAccessibleName(action)
        self._update_send_enabled()
        if self._running and not self._status.text():
            self.set_status(self._text("Working…", "处理中…"))

    def set_note_available(self, available: bool) -> None:
        self._note_available = available
        self._prompt.setEnabled(available and not self._running)
        self._attach_button.setEnabled(available and not self._running)
        self._update_send_enabled()

    def set_status(self, text: str) -> None:
        self._status.setText(text)
        self._status.setVisible(bool(text))

    def focus_input(self) -> None:
        target = self._prompt if self._prompt.isEnabled() else self._history
        target.setFocus(Qt.FocusReason.ShortcutFocusReason)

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

    def set_prompt(self, text: str) -> None:
        self._prompt.setPlainText(text)

    def current_prompt(self) -> str:
        return self._prompt.toPlainText()

    def _submit(self) -> None:
        if self._running or not self._note_available:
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
        has_prompt = self._note_available and (
            bool(self._prompt.toPlainText().strip()) or self.has_pending_attachments()
        )
        self._send.setEnabled(self._running or has_prompt)
        self._update_send_icon()

    def _update_send_icon(self) -> None:
        if not hasattr(self, "_action_color"):
            return
        color = self._action_color if self._send.isEnabled() else self._disabled_action_color
        icon = FluentIcon.CLOSE if self._running else FluentIcon.UP
        self._send.setIcon(icon.icon(color=color))
