"""Compact AI conversation controls for the canvas editor."""

from PyQt6.QtCore import QEvent, QRect, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QCursor, QKeyEvent, QPalette, QTextCursor
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon

from app.i18n import current_language, t
from app.ui import style


class CanvasEditorSurface(QWidget):
    """Full-size canvas with a bottom-center composer overlay."""

    def __init__(self, view, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(view)
        self._view = view
        view.setMouseTracking(True)
        if view.focusProxy() is not None:
            view.focusProxy().setMouseTracking(True)
            view.focusProxy().installEventFilter(self)
        view.installEventFilter(self)

        # The composer is sized independently of the canvas viewport.
        self.panel = CanvasAIPanel(self)
        self.panel.hide()
        self._marker = QPushButton(self)
        self._marker.setObjectName("canvasAIActivator")
        self._marker.setFixedSize(36, 36)
        self._marker.setCursor(Qt.CursorShape.PointingHandCursor)
        self._marker.setToolTip(t("canvas.ai.open"))
        self._marker.setAccessibleName(t("canvas.ai.open"))
        self._marker.clicked.connect(self.focus_composer)
        self._apply_marker_palette(QApplication.palette())
        self._marker.show()
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(180)
        self._hide_timer.timeout.connect(self._hide_if_idle)
        self.panel.retentionChanged.connect(self._update_retention)
        app = QApplication.instance()
        app.focusChanged.connect(self._schedule_hide)
        app.paletteChanged.connect(self._apply_marker_palette)
        app.installEventFilter(self)

    def _activation_rect(self) -> QRect:
        width = min(260, self.width())
        return QRect((self.width() - width) // 2, self.height() - 48, width, 48)

    def _place_marker(self) -> None:
        size = self._marker.width()
        self._marker.setGeometry(
            (self.width() - size) // 2,
            max(0, self.height() - size - 8),
            size,
            size,
        )

    def _apply_marker_palette(self, _palette: QPalette) -> None:
        theme = style.get_current_theme()
        surface = theme["surface_raised"]
        border = theme["border_solid"]
        accent = theme["accent"]
        self._marker.setStyleSheet(
            f"QPushButton#canvasAIActivator {{ background: {surface}; border: 1px solid {border}; "
            f"border-radius: 18px; }} QPushButton#canvasAIActivator:hover {{ border-color: {accent}; }}"
        )
        self._marker.setIcon(FluentIcon.CHAT.icon(color=QColor(style.contrasting_text(surface))))
        self._place_marker()
        self._marker.raise_()

    def _sync_marker(self) -> None:
        self._marker.setVisible(self.panel.isHidden())
        if self._marker.isVisible():
            self._place_marker()

    def _hide_panel(self) -> None:
        self._hide_timer.stop()
        if self.panel.isVisible():
            self.panel.hide()
        self._sync_marker()

    def _is_canvas_widget(self, watched) -> bool:
        if not isinstance(watched, QWidget):
            return False
        proxy = self._view.focusProxy()
        return (
            watched is self._view
            or self._view.isAncestorOf(watched)
            or watched is proxy
            or (proxy is not None and proxy.isAncestorOf(watched))
        )

    def _place_panel(self) -> None:
        width = min(500, max(0, self.width() - 24))
        height = self.panel.sizeHint().height()
        self.panel.setGeometry((self.width() - width) // 2, self.height() - height - 16, width, height)

    def _reveal(self) -> None:
        self._hide_timer.stop()
        if self.panel.isHidden():
            self._place_panel()
            self.panel.show()
            self.panel.raise_()
        self._marker.hide()

    def focus_composer(self) -> None:
        self._reveal()
        self.panel.focus_input()

    def _update_retention(self) -> None:
        if self.panel.has_active_content():
            self._reveal()
        else:
            self._schedule_hide()

    def _schedule_hide(self) -> None:
        if self.panel.isVisible() and not self._hide_timer.isActive():
            self._hide_timer.start()

    def _hide_if_idle(self) -> None:
        cursor = self.mapFromGlobal(QCursor.pos())
        focus = QApplication.focusWidget()
        if (
            self.panel.has_active_content()
            or (focus is not None and self.panel.isAncestorOf(focus))
            or self.panel.geometry().contains(cursor)
            or self._activation_rect().contains(cursor)
        ):
            return
        self._hide_panel()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_panel()
        self._place_marker()

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.LayoutRequest and watched is self.panel:
            self._place_panel()
        elif kind == QEvent.Type.MouseButtonPress and self._is_canvas_widget(watched):
            self._hide_panel()
        elif kind == QEvent.Type.MouseMove and self.isVisible() and isinstance(watched, QWidget):
            if watched is self._marker:
                self._reveal()
            elif self._is_canvas_widget(watched):
                cursor = self.mapFromGlobal(event.globalPosition().toPoint())
                if self._activation_rect().contains(cursor) and not event.buttons():
                    self._reveal()
                else:
                    self._schedule_hide()
        elif kind == QEvent.Type.Leave and watched in (self, self.panel, self._marker):
            self._schedule_hide()
        elif kind == QEvent.Type.Hide and watched is self.panel:
            self._sync_marker()
        return False


class _PromptEdit(QPlainTextEdit):
    submitted = pyqtSignal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.submitted.emit()
            return
        super().keyPressEvent(event)


class CanvasAIPanel(QWidget):
    """Bottom-pinned prompt composer with opt-in conversation history."""

    promptSubmitted = pyqtSignal(str)
    cancelRequested = pyqtSignal()
    retentionChanged = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("canvasAIPanel")
        self._running = False
        self._applying = False
        self._stream_buffer = ""
        self._stream_start_position: int | None = None
        self._english = current_language() == "en"
        self._build()
        self._apply_palette(QApplication.palette())
        QApplication.instance().paletteChanged.connect(self._apply_palette)

    def _apply_palette(self, palette: QPalette) -> None:
        for edit in (self._prompt, self._history):
            edit.setPalette(palette)
        self._status.setPalette(palette)
        theme = style.get_current_theme()
        surface = theme["surface_solid"]
        card = theme["surface_raised"]
        border = theme["border_solid"]
        accent = theme["accent"]
        card_ink = style.theme_text_color("accent", theme, background=card)
        field_ink = style.theme_text_color("text_secondary", theme, background=surface)
        action_bg = style.readable_color(accent, surface, minimum=3)
        self.setStyleSheet(f"""
            QWidget#canvasAICard {{
                background: {card}; border: 1px solid {border}; border-radius: 14px;
            }}
            QLabel#canvasAIHeading, QLabel#canvasAIStatus {{
                background: transparent; color: {theme['text']};
            }}
            QLabel#canvasAIHeading {{ font-weight: bold; }}
            QWidget#canvasAIComposer, QPlainTextEdit#canvasConversationHistory {{
                background: {surface}; border: 1px solid {border}; border-radius: 9px;
            }}
            QPlainTextEdit#canvasConversationHistory {{ color: {theme['text']}; }}
            QPlainTextEdit#canvasAIPrompt {{
                color: {theme['text']}; placeholder-text-color: {field_ink}; background: {surface};
                border: 1px solid transparent; border-radius: 5px;
            }}
            QPlainTextEdit#canvasAIPrompt:focus {{ border-color: {action_bg}; }}
            QPushButton#canvasHistoryToggle {{
                color: {card_ink}; background: transparent; border: 1px solid transparent;
                border-radius: 5px; padding: 3px 7px;
            }}
            QPushButton#canvasHistoryToggle:hover, QPushButton#canvasHistoryToggle:checked {{
                background: {theme['accent_light']};
            }}
            QPushButton#canvasHistoryToggle:pressed {{
                border-color: {border};
            }}
            QPushButton#canvasHistoryToggle:focus {{
                border-color: {action_bg};
            }}
            QPushButton#canvasAISend {{
                background: {action_bg}; border: 2px solid transparent; border-radius: 7px;
            }}
            QPushButton#canvasAISend:hover {{ border-color: {surface}; }}
            QPushButton#canvasAISend:focus, QPushButton#canvasAISend:pressed {{
                border-color: {style.contrasting_text(action_bg)};
            }}
            QPushButton#canvasAISend:disabled {{ background: {card}; border-color: {border}; }}
        """)
        self._action_color = QColor(style.contrasting_text(action_bg))
        self._disabled_action_color = QColor(style.theme_text_color("text_secondary", theme, background=card))
        self._update_send_icon()

    def _text(self, english: str, chinese: str) -> str:
        return english if self._english else chinese

    def _build(self) -> None:
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._card = QWidget(self)
        self._card.setObjectName("canvasAICard")
        self._card.setMaximumWidth(500)
        self._card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        outer.addStretch(0)
        outer.addWidget(self._card, 1)
        outer.addStretch(0)

        root = QVBoxLayout(self._card)
        root.setContentsMargins(10, 8, 10, 10)
        root.setSpacing(6)

        history_bar = QHBoxLayout()
        history_bar.setContentsMargins(4, 0, 0, 0)
        heading = QLabel(t("canvas.ai.heading"), self._card)
        heading.setObjectName("canvasAIHeading")
        history_bar.addWidget(heading)
        history_bar.addStretch(1)
        self._history_toggle = QPushButton(t("canvas.ai.history"), self._card)
        self._history_toggle.setCheckable(True)
        self._history_toggle.setObjectName("canvasHistoryToggle")
        self._update_history_button(False)
        history_bar.addWidget(self._history_toggle)
        root.addLayout(history_bar)

        self._history = QPlainTextEdit(self)
        self._history.setObjectName("canvasConversationHistory")
        self._history.setReadOnly(True)
        self._history.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self._history.setMaximumHeight(136)
        self._history.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._history.hide()
        root.addWidget(self._history)
        self._history_toggle.toggled.connect(self._history.setVisible)
        self._history_toggle.toggled.connect(self._update_history_button)
        self._history_toggle.toggled.connect(self.retentionChanged)

        self._status = QLabel(self)
        self._status.setObjectName("canvasAIStatus")
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setWordWrap(True)
        self._status.hide()
        root.addWidget(self._status)

        self._composer = QWidget(self._card)
        self._composer.setObjectName("canvasAIComposer")
        self._composer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        composer = QVBoxLayout(self._composer)
        composer.setContentsMargins(8, 5, 7, 6)
        composer.setSpacing(2)
        self._prompt = _PromptEdit(self._composer)
        self._prompt.setObjectName("canvasAIPrompt")
        self._prompt.setPlaceholderText(t("canvas.ai.promptPlaceholder"))
        self._prompt.setAccessibleName(t("canvas.ai.heading"))
        self._prompt.setMinimumHeight(36)
        self._prompt.setMaximumHeight(42)
        self._prompt.setTabChangesFocus(True)
        self._prompt.submitted.connect(self._submit)
        self._prompt.textChanged.connect(self._update_send_enabled)
        composer.addWidget(self._prompt)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addStretch(1)

        self._send = QPushButton(self._composer)
        self._send.setObjectName("canvasAISend")
        self._send.setFixedSize(31, 28)
        self._send.setIconSize(QSize(14, 14))
        self._send.clicked.connect(self._on_action_clicked)
        actions.addWidget(self._send)
        composer.addLayout(actions)
        root.addWidget(self._composer)
        self._send_icon = FluentIcon.UP
        self._send.setToolTip(t("canvas.ai.send"))
        self._send.setAccessibleName(t("canvas.ai.send"))
        self._send.setEnabled(False)

    def focus_input(self) -> None:
        target = self._prompt if self._prompt.isEnabled() else self._history_toggle
        target.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def has_active_content(self) -> bool:
        return self._running or self._history_toggle.isChecked() or not self._status.isHidden()

    def _submit(self) -> None:
        if self._running:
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
        self._send.setEnabled(
            not self._applying and (self._running or bool(self._prompt.toPlainText().strip()))
        )
        self._update_send_icon()

    def _update_send_icon(self) -> None:
        color = self._action_color if self._send.isEnabled() else self._disabled_action_color
        self._send.setIcon(self._send_icon.icon(color=color))

    def append_message(self, role: str, content: str) -> None:
        if role not in {"user", "assistant"}:
            raise ValueError("role must be 'user' or 'assistant'")
        if self._stream_buffer and role == "assistant":
            cursor = self._history.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            stream_end = cursor.position()
            cursor.setPosition(self._stream_start_position)
            cursor.setPosition(stream_end, QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText(self._assistant_prefix() + content.rstrip() + "\n")
            self._history.setTextCursor(cursor)
            self._stream_buffer = ""
            self._stream_start_position = None
            return

        label = self._user_prefix() if role == "user" else self._assistant_prefix()
        cursor = self._history.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(label + content.rstrip() + "\n")
        self._history.setTextCursor(cursor)
        self._history.ensureCursorVisible()

    def append_delta(self, text: str) -> None:
        if not text:
            return
        cursor = self._history.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if not self._stream_buffer:
            self._stream_start_position = cursor.position()
            cursor.insertText(self._assistant_prefix())
        cursor.insertText(text)
        self._history.setTextCursor(cursor)
        self._history.ensureCursorVisible()
        self._stream_buffer += text

    def discard_streamed_response(self) -> None:
        if self._stream_start_position is None:
            return
        cursor = self._history.textCursor()
        cursor.setPosition(self._stream_start_position)
        cursor.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
        cursor.removeSelectedText()
        self._history.setTextCursor(cursor)
        self._stream_buffer = ""
        self._stream_start_position = None

    def _update_history_button(self, visible: bool) -> None:
        action = self._text("Hide history", "收起记录") if visible else self._text("Show history", "显示记录")
        self._history_toggle.setToolTip(action)
        self._history_toggle.setAccessibleName(action)

    def set_running(self, running: bool) -> None:
        self._set_request_state(bool(running), applying=False)

    def set_applying(self) -> None:
        self._set_request_state(True, applying=True)

    def _set_request_state(self, running: bool, *, applying: bool) -> None:
        self._running = running
        self._applying = applying
        if running:
            self.set_status("")
        if applying:
            icon, action = FluentIcon.SYNC, t("canvas.ai.applying")
        elif running:
            icon, action = FluentIcon.CLOSE, t("canvas.ai.cancel")
        else:
            icon, action = FluentIcon.UP, t("canvas.ai.send")
        self._send_icon = icon
        self._send.setToolTip(action)
        self._send.setAccessibleName(action)
        placeholder = t("canvas.ai.promptPlaceholder")
        if applying:
            placeholder = t("canvas.ai.applying")
        elif running:
            placeholder = t("canvas.ai.working")
        self._prompt.setPlaceholderText(placeholder)
        self._prompt.setEnabled(not running)
        self._update_send_enabled()
        self.retentionChanged.emit()

    def set_status(self, message: str) -> None:
        self._status.setText(message)
        self._status.setVisible(bool(message))
        self.retentionChanged.emit()

    def clear_prompt(self) -> None:
        self._prompt.clear()

    def set_history_visible(self, visible: bool) -> None:
        self._history_toggle.setChecked(bool(visible))

    def _user_prefix(self) -> str:
        return self._text("You: ", "你：")

    def _assistant_prefix(self) -> str:
        return self._text("AI: ", "AI：")

