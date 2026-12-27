"""TitleBar widget for the frameless floating window.

Uses Fluent Design components for search and utility buttons.
Plain QWidget injected into FluentWindow via setTitleBar().
"""
from __future__ import annotations

import ctypes
import sys
from enum import Enum, auto
from typing import TYPE_CHECKING

from PyQt6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPainterPath, QPalette, QPen
from PyQt6.QtWidgets import (
    QApplication, QButtonGroup, QGridLayout, QHBoxLayout, QMenu, QSizePolicy,
    QToolButton, QVBoxLayout, QWidget, QWidgetAction,
)
from qfluentwidgets import (
    FluentIcon,
    SearchLineEdit,
    TransparentToggleToolButton,
    TransparentToolButton,
    ToolTipFilter,
    ToolTipPosition,
    Action,
)
from app.ui.components.context_menu import ContextMenu
from app.i18n import t
from app.ui.style import get_current_theme, theme_text_color

if TYPE_CHECKING:
    from app.ui.main_window import MainWindow


def _remove_tooltip_border(widget):
    """Remove Windows 11 DWM border from a tooltip window."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return
        dwmapi = ctypes.windll.dwmapi
        color_none = ctypes.c_uint(0xFFFFFFFE)
        dwmapi.DwmSetWindowAttribute(
            hwnd, 34, ctypes.byref(color_none), ctypes.sizeof(color_none)
        )
        corner_pref = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(
            hwnd, 33, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref)
        )
    except Exception:
        pass


class _BorderlessToolTipFilter(ToolTipFilter):
    """ToolTipFilter that removes the Windows 11 DWM border on the tooltip."""

    def showToolTip(self):
        super().showToolTip()
        if self._tooltip and self._tooltip.isVisible():
            _remove_tooltip_border(self._tooltip)


class _DummyBtn(QWidget):
    """Invisible zero-size placeholder satisfying FluentWindow's titleBar.minBtn/maxBtn/closeBtn contract."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(0, 0)
        super().hide()

    def setState(self, state):
        pass

    def hide(self):
        pass


class _CaptionGlyph(Enum):
    MINIMIZE = auto()
    MAXIMIZE = auto()
    RESTORE = auto()
    CLOSE = auto()


class _CaptionButton(QToolButton):
    """Draw the caption glyph in logical pixels so it scales with the screen."""

    def __init__(self, glyph: _CaptionGlyph):
        super().__init__()
        self._glyph = glyph
        self.setProperty("windowCaptionButton", True)
        self.setAutoRaise(True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedSize(46, 36)

    def set_caption(self, glyph: _CaptionGlyph, label: str) -> None:
        self._glyph = glyph
        self.setToolTip(label)
        self.setAccessibleName(label)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(self.width() / 2, self.height() / 2)
        painter.setPen(QPen(
            self.palette().color(QPalette.ColorRole.ButtonText),
            1.25, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap,
        ))

        if self._glyph is _CaptionGlyph.MINIMIZE:
            painter.drawLine(QPointF(-5, 0), QPointF(5, 0))
        elif self._glyph is _CaptionGlyph.MAXIMIZE:
            painter.drawRoundedRect(QRectF(-4.4, -4.4, 8.8, 8.8), 1.3, 1.3)
        elif self._glyph is _CaptionGlyph.RESTORE:
            back = QPainterPath(QPointF(-2.3, -4.6))
            back.lineTo(2.8, -4.6)
            back.quadTo(4.6, -4.6, 4.6, -2.8)
            back.lineTo(4.6, 2.3)
            painter.drawPath(back)
            painter.drawRoundedRect(QRectF(-4.6, -2.5, 7.1, 7.1), 1.3, 1.3)
        else:
            painter.drawLine(QPointF(-4.6, -4.6), QPointF(4.6, 4.6))
            painter.drawLine(QPointF(4.6, -4.6), QPointF(-4.6, 4.6))


class _PanelToggleButton(TransparentToolButton):
    """Draw a right-side panel glyph that reflects the panel state."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._panel_visible = True
        self._labels = ("", "")
        self.setFixedSize(32, 32)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def set_labels(self, hide_label: str, show_label: str) -> None:
        self._labels = (hide_label, show_label)
        self.set_panel_visible(self._panel_visible)

    def set_panel_visible(self, visible: bool) -> None:
        self._panel_visible = bool(visible)
        label = self._labels[0] if self._panel_visible else self._labels[1]
        self.setToolTip(label)
        self.setAccessibleName(label)
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(self.width() / 2, self.height() / 2)
        theme = get_current_theme()
        painter.setPen(QPen(
            QColor(theme_text_color("text", theme, background=theme["surface_solid"])),
            1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin,
        ))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(-7.5, -6.0, 15.0, 12.0), 2.6, 2.6)
        if self._panel_visible:
            painter.drawLine(QPointF(2.6, -4.6), QPointF(2.6, 4.6))
        else:
            painter.drawLine(QPointF(2.6, -2.6), QPointF(2.6, 2.6))


class TitleBar(QWidget):
    _NAV_KEYS = ("chat", "notes", "canvas")
    _COMPACT_SEARCH_WIDTH = 560
    _NARROW_WINDOW_WIDTH = 375

    session_search_changed = pyqtSignal(str)   # 聊天视图搜索
    notes_search_changed = pyqtSignal(str)     # 笔记视图搜索
    canvas_search_changed = pyqtSignal(str)    # 画布库搜索

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self._win = window
        self._active_view = 0
        self._notes_assistant_shown = True
        self._canvas_ai_shown = True
        self._canvas_ai_available = False
        self.setObjectName("titleBar")
        self.setFixedHeight(76)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._build()

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Row 1: Title / drag area + window controls ────────────────
        top_row = QWidget()
        top_row.setObjectName("titleBarTop")
        top_layout = QHBoxLayout(top_row)
        top_layout.setContentsMargins(8, 0, 0, 0)
        top_layout.setSpacing(0)
        top_layout.addStretch()

        self._min_btn = self._make_caption_btn(
            _CaptionGlyph.MINIMIZE, t("titlebar.minimize"), self._win._minimize
        )
        self._max_btn = self._make_caption_btn(
            _CaptionGlyph.MAXIMIZE, t("titlebar.maximize"), self._win._toggle_maximize
        )
        self._close_btn = self._make_caption_btn(
            _CaptionGlyph.CLOSE, t("titlebar.closeToTray"), self._win._hide_to_tray
        )
        for button in (self._min_btn, self._max_btn, self._close_btn):
            top_layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignTop)

        root.addWidget(top_row)

        # ── Row 2: Navigation bar ─────────────────────────────────────
        nav_row = QWidget()
        nav_row.setObjectName("titleBarNav")
        nav_row.setFixedHeight(40)
        nav_layout = QGridLayout(nav_row)
        self._nav_layout = nav_layout
        nav_layout.setContentsMargins(6, 0, 6, 0)
        nav_layout.setSpacing(0)
        nav_layout.setHorizontalSpacing(2)
        # Equal side columns center the module buttons even when the search is hidden.
        nav_layout.setColumnStretch(0, 1)
        nav_layout.setColumnStretch(2, 1)

        leading = QWidget(nav_row)
        self._leading = leading
        leading.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        leading_layout = QHBoxLayout(leading)
        leading_layout.setContentsMargins(0, 0, 0, 0)
        leading_layout.setSpacing(2)
        self._chat_toggle = self._make_tool_btn(
            FluentIcon.MENU, t("titlebar.toggleSessionList"), self._win._toggle_session_panel
        )
        self._notes_toggle = self._make_tool_btn(
            FluentIcon.MENU, t("titlebar.toggleNotesList"), lambda: self._win._toggle_notes_list()
        )
        self._canvas_toggle = self._make_tool_btn(
            FluentIcon.MENU, t("titlebar.toggleCanvasList"), lambda: self._win._toggle_canvas_list()
        )
        self._chat_search = self._make_search(t("titlebar.searchSessions"), self.session_search_changed)
        self._notes_search = self._make_search(t("titlebar.searchNotes"), self.notes_search_changed)
        self._canvas_search = self._make_search(t("canvas.library.search"), self.canvas_search_changed)
        self._search_fields = (self._chat_search, self._notes_search, self._canvas_search)
        self._search_button = self._make_tool_btn(
            FluentIcon.SEARCH, self._chat_search.placeholderText(), self._open_compact_search,
        )
        for control in (
            self._chat_toggle, self._notes_toggle, self._canvas_toggle,
            *self._search_fields, self._search_button,
        ):
            leading_layout.addWidget(control)
        leading_layout.addStretch()
        nav_layout.addWidget(leading, 0, 0, Qt.AlignmentFlag.AlignLeft)
        self._build_compact_search()

        self._module_nav = QWidget(nav_row)
        self._module_nav.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        module_layout = QHBoxLayout(self._module_nav)
        module_layout.setContentsMargins(0, 0, 0, 0)
        module_layout.setSpacing(6)
        self._module_group = QButtonGroup(self)
        self._module_group.setExclusive(True)
        self._module_buttons: dict[str, QToolButton] = {}
        font = QFont(QApplication.font())
        font.setPixelSize(16)
        font.setBold(True)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2)
        for index, key in enumerate(self._NAV_KEYS):
            button = QToolButton(self._module_nav)
            button.setProperty("mainModule", True)
            label = t(f"nav.{key}")
            button.setText(label)
            button.setFont(font)
            button.setCheckable(True)
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            self._module_group.addButton(button, index)
            self._module_buttons[key] = button
            module_layout.addWidget(button)
        self._module_group.idToggled.connect(self._on_module_toggled)
        nav_layout.addWidget(self._module_nav, 0, 1)

        tools = QWidget(nav_row)
        self._tools = tools
        tools.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        tools_layout = QHBoxLayout(tools)
        tools_layout.setContentsMargins(0, 0, 0, 0)
        tools_layout.setSpacing(2)
        tools_layout.addStretch()
        self._notes_assistant_button = _PanelToggleButton(tools)
        self._notes_assistant_button.setProperty("titlePanelToggle", True)
        self._notes_assistant_button.set_labels(
            t("titlebar.hideNotesAssistant"), t("titlebar.showNotesAssistant")
        )
        self._configure_button(
            self._notes_assistant_button, t("titlebar.hideNotesAssistant"),
            self._toggle_notes_assistant,
        )
        tools_layout.addWidget(self._notes_assistant_button)
        self._canvas_ai_button = _PanelToggleButton(tools)
        self._canvas_ai_button.setProperty("titlePanelToggle", True)
        self._canvas_ai_button.set_labels(
            t("titlebar.hideCanvasAI"), t("titlebar.showCanvasAI")
        )
        self._configure_button(
            self._canvas_ai_button, t("titlebar.hideCanvasAI"),
            self._toggle_canvas_ai,
        )
        tools_layout.addWidget(self._canvas_ai_button)
        self._sticky_button = TransparentToggleToolButton(FluentIcon.QUICK_NOTE)
        self._sticky_button.setAccessibleName(t("sticky.manager"))
        self._configure_button(
            self._sticky_button, t("sticky.manager"), lambda: self._win._toggle_sticky_manager(),
        )
        tools_layout.addWidget(self._sticky_button)
        self._screenshot_btn = self._make_tool_btn(
            FluentIcon.CLIPPING_TOOL, t("titlebar.screenshot"), self._win._start_screenshot
        )
        tools_layout.addWidget(self._screenshot_btn)
        nav_layout.addWidget(tools, 0, 2, Qt.AlignmentFlag.AlignRight)

        root.addWidget(nav_row)
        self.set_active_view(0)
        self._resize_navigation()

        # Aliases required by FluentWindow's nativeEvent and setTitleBar internals.
        self.minBtn = _DummyBtn(self)
        self.maxBtn = _DummyBtn(self)
        self.closeBtn = _DummyBtn(self)

    def _configure_button(self, btn: QToolButton, tooltip: str, slot) -> None:
        btn.setToolTip(tooltip)
        btn.installEventFilter(
            _BorderlessToolTipFilter(btn, showDelay=400, position=ToolTipPosition.BOTTOM)
        )
        btn.clicked.connect(slot)

    def _make_caption_btn(self, glyph: _CaptionGlyph, tooltip: str, slot) -> _CaptionButton:
        btn = _CaptionButton(glyph)
        btn.setAccessibleName(tooltip)
        self._configure_button(btn, tooltip, slot)
        return btn

    def _make_tool_btn(self, icon: FluentIcon, tooltip: str, slot) -> TransparentToolButton:
        btn = TransparentToolButton(icon)
        btn.setFixedSize(32, 32)
        btn.setAccessibleName(tooltip)
        self._configure_button(btn, tooltip, slot)
        return btn

    def _make_search(self, placeholder: str, signal: pyqtSignal) -> SearchLineEdit:
        """Create a debounced SearchLineEdit wired to the given signal."""
        edit = SearchLineEdit()
        edit.setPlaceholderText(placeholder)
        edit.setAccessibleName(placeholder)
        edit.setFixedHeight(28)
        edit.setFixedWidth(180)

        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(300)
        timer.timeout.connect(lambda: signal.emit(edit.text().strip()))

        edit.textChanged.connect(lambda _: timer.start())
        edit.searchSignal.connect(lambda t: (timer.stop(), signal.emit(t.strip())))
        edit.clearSignal.connect(lambda: (timer.stop(), signal.emit("")))
        return edit

    def _build_compact_search(self) -> None:
        self._search_menu = QMenu(self)
        self._compact_search = SearchLineEdit()
        self._compact_search.setFixedWidth(210)
        action = QWidgetAction(self._search_menu)
        action.setDefaultWidget(self._compact_search)
        self._search_menu.addAction(action)
        self._compact_search.textChanged.connect(self._set_compact_search_text)
        self._compact_search.searchButton.clicked.connect(self._submit_compact_search)
        self._compact_search.returnPressed.connect(self._submit_compact_search)

    def _open_compact_search(self) -> None:
        field = self._search_fields[self._active_view]
        with QSignalBlocker(self._compact_search):
            self._compact_search.setText(field.text())
            self._compact_search.setPlaceholderText(field.placeholderText())
            self._compact_search.setAccessibleName(field.accessibleName())
        pos = self._search_button.rect().bottomLeft()
        self._search_menu.popup(self._search_button.mapToGlobal(pos))
        self._compact_search.setFocus(Qt.FocusReason.PopupFocusReason)
        self._compact_search.selectAll()

    def _set_compact_search_text(self, value: str) -> None:
        self._search_fields[self._active_view].setText(value)

    def _submit_compact_search(self) -> None:
        self._search_fields[self._active_view].search()
        self._search_menu.close()

    # ── Navigation ────────────────────────────────────────────────────

    def notes_search_text(self) -> str:
        return self._notes_search.text().strip()

    def canvas_search_text(self) -> str:
        return self._canvas_search.text().strip()

    def set_canvas_search_text(self, value: str) -> None:
        if self._canvas_search.text() != value:
            self._canvas_search.setText(value)

    def _on_module_toggled(self, index: int, checked: bool) -> None:
        if checked:
            self._win._switch_view(index)

    def set_sticky_manager_open(self, opened: bool) -> None:
        self._sticky_button.setChecked(opened)

    def _toggle_notes_assistant(self) -> None:
        handler = getattr(self._win, "_toggle_notes_assistant", None)
        if callable(handler):
            handler()

    def _toggle_canvas_ai(self) -> None:
        handler = getattr(self._win, "_toggle_canvas_ai", None)
        if callable(handler):
            handler()

    def set_notes_assistant_visible(self, visible: bool) -> None:
        self._notes_assistant_shown = bool(visible)
        self._notes_assistant_button.set_panel_visible(self._notes_assistant_shown)

    def set_canvas_ai_available(self, available: bool) -> None:
        self._canvas_ai_available = bool(available)
        self._sync_canvas_ai_button()

    def set_canvas_ai_visible(self, visible: bool) -> None:
        self._canvas_ai_shown = bool(visible)
        self._canvas_ai_button.set_panel_visible(self._canvas_ai_shown)

    def _sync_canvas_ai_button(self) -> None:
        show = self._canvas_ai_available and self._active_view == 2
        if self._canvas_ai_button.isHidden() == show:
            self._canvas_ai_button.setVisible(show)
            self._resize_navigation()

    def set_active_view(self, index: int):
        if not 0 <= index < len(self._NAV_KEYS):
            return
        if index != self._active_view:
            self._search_menu.close()
        self._active_view = index
        with QSignalBlocker(self._module_group):
            self._module_group.button(index).setChecked(True)
        self._chat_toggle.setVisible(index == 0)
        self._notes_toggle.setVisible(index == 1)
        self._canvas_toggle.setVisible(index == 2)
        self._notes_assistant_button.setVisible(index == 1)
        self._canvas_ai_button.setVisible(index == 2 and self._canvas_ai_available)
        self._update_search_visibility()
        self._resize_navigation()

    def _update_search_visibility(self) -> None:
        compact = self.width() <= self._COMPACT_SEARCH_WIDTH
        for index, field in enumerate(self._search_fields):
            field.setVisible(index == self._active_view and not compact)
        show_search_button = compact and self._active_view < len(self._search_fields)
        if show_search_button:
            label = self._search_fields[self._active_view].placeholderText()
            self._search_button.setToolTip(label)
            self._search_button.setAccessibleName(label)
        else:
            self._search_menu.close()
        self._search_button.setVisible(show_search_button)

    def _resize_navigation(self) -> None:
        self._update_search_visibility()
        narrow = self.width() <= self._NARROW_WINDOW_WIDTH
        min_width = 49 if narrow else 70
        for button in self._module_buttons.values():
            # Longer localized labels still fit at the minimum window size.
            width = max(min_width, button.fontMetrics().horizontalAdvance(button.text()) + 4)
            button.setFixedSize(width, 32)
        for button in (self._chat_toggle, self._notes_toggle, self._canvas_toggle, self._search_button,
                       self._notes_assistant_button, self._canvas_ai_button,
                       self._sticky_button, self._screenshot_btn):
            button.setFixedSize(28 if narrow else 32, 32)
        compact_search = self.width() <= self._COMPACT_SEARCH_WIDTH
        leading_button = (
            self._chat_toggle,
            self._notes_toggle,
            self._canvas_toggle,
        )[self._active_view]
        search_width = self._search_button.width() if compact_search else self._search_fields[self._active_view].width()
        leading_width = leading_button.width() + search_width + 2
        tool_buttons = [
            button
            for button in (
                self._notes_assistant_button, self._canvas_ai_button,
                self._sticky_button, self._screenshot_btn,
            )
            if not button.isHidden()
        ]
        tools_width = sum(button.width() for button in tool_buttons) + max(0, len(tool_buttons) - 1) * 2
        module_width = sum(button.width() for button in self._module_buttons.values()) + 12
        side_width = max(leading_width, tools_width)
        self._leading.setFixedWidth(leading_width)
        self._tools.setFixedWidth(tools_width)
        self._module_nav.setFixedWidth(module_width)
        self._nav_layout.setColumnMinimumWidth(0, side_width)
        self._nav_layout.setColumnMinimumWidth(2, side_width)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_navigation()

    # ── Drag + right-click ────────────────────────────────────────────
    def mousePressEvent(self, e: QMouseEvent):
        if e.button() == Qt.MouseButton.RightButton:
            self._show_context_menu(e.globalPosition().toPoint())
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton:
            if not self._win.is_maximized:
                if self._win._snap_mgr is not None:
                    self._win._snap_mgr.cancel_animation()
                handle = self._win.windowHandle()
                if handle:
                    handle.startSystemMove()

    def _show_context_menu(self, global_pos):
        menu = ContextMenu(parent=self)

        menu.addAction(Action(FluentIcon.CLIPPING_TOOL, t("titlebar.menu.screenshot"), triggered=self._win._start_screenshot))
        menu.addAction(Action(FluentIcon.SETTING, t("titlebar.menu.settings"), triggered=self._win._open_settings))
        menu.addSeparator()

        menu.addAction(Action(FluentIcon.MINIMIZE, t("titlebar.menu.minimizeToTray"), triggered=self._win._hide_to_tray))
        menu.addSeparator()
        menu.addAction(Action(FluentIcon.CLOSE, t("titlebar.menu.quit"), triggered=self._win._on_quit))

        menu.exec(global_pos)

    def update_max_btn(self, is_maximized: bool):
        """Update the maximize/restore button icon and tooltip."""
        if is_maximized:
            self._max_btn.set_caption(_CaptionGlyph.RESTORE, t("titlebar.restore"))
        else:
            self._max_btn.set_caption(_CaptionGlyph.MAXIMIZE, t("titlebar.maximize"))

    def mouseDoubleClickEvent(self, e: QMouseEvent):
        """双击标题栏切换最大化/还原"""
        if e.button() == Qt.MouseButton.LeftButton:
            self._win._toggle_maximize()
            e.accept()
