"""TitleBar widget for the frameless floating window.

Uses Fluent Design components for navigation and compact window controls.
Plain QWidget injected into FluentWindow via setTitleBar().
"""
from __future__ import annotations

import ctypes
import sys
from enum import Enum, auto
from typing import TYPE_CHECKING

from PyQt6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QMouseEvent, QPainter, QPainterPath, QPalette, QPen
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QSizePolicy, QToolButton, QVBoxLayout, QWidget
from qfluentwidgets import (
    FluentIcon,
    SearchLineEdit,
    SegmentedToolWidget,
    SegmentedWidget,
    TransparentToggleToolButton,
    TransparentToolButton,
    ToolTipFilter,
    ToolTipPosition,
    Action,
)
from app.ui.components.context_menu import ContextMenu
from app.i18n import t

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


class TitleBar(QWidget):
    session_search_changed = pyqtSignal(str)   # 聊天视图搜索
    notes_search_changed = pyqtSignal(str)     # 笔记视图搜索

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self._win = window
        self.setObjectName("titleBar")
        self.setFixedHeight(76)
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
        nav_layout = QHBoxLayout(nav_row)
        nav_layout.setContentsMargins(8, 0, 8, 0)
        nav_layout.setSpacing(0)

        # ── Left: toggle + search (view-specific) ─────────────────────
        # Chat controls
        self._chat_toggle = self._make_tool_btn(
            FluentIcon.MENU, t("titlebar.toggleSessionList"), self._win._toggle_session_panel
        )
        nav_layout.addWidget(self._chat_toggle)
        nav_layout.addSpacing(4)

        self._chat_search = self._make_search(t("titlebar.searchSessions"), self.session_search_changed)
        self._chat_search.setMaximumWidth(180)
        self._chat_search.setMinimumWidth(80)
        nav_layout.addWidget(self._chat_search)

        # Notes controls
        self._notes_toggle = self._make_tool_btn(
            FluentIcon.MENU, t("titlebar.toggleNotesList"), lambda: self._win._toggle_notes_list()
        )
        self._notes_toggle.hide()
        nav_layout.addWidget(self._notes_toggle)
        nav_layout.addSpacing(4)

        self._notes_search = self._make_search(t("titlebar.searchNotes"), self.notes_search_changed)
        self._notes_search.setMaximumWidth(180)
        self._notes_search.setMinimumWidth(80)
        self._notes_search.hide()
        nav_layout.addWidget(self._notes_search)

        # ── Right: navigation and global actions ─────────────────────
        nav_layout.addStretch()

        self._nav = SegmentedWidget()
        self._compact_nav = SegmentedToolWidget()
        self._nav.setFont(QApplication.font())
        for key, icon in (("chat", FluentIcon.CHAT), ("notes", FluentIcon.EDIT), ("canvas", FluentIcon.PENCIL_INK)):
            label = t(f"nav.{key}")
            for item in (self._nav.addItem(key, label, icon=icon), self._compact_nav.addItem(key, icon)):
                item.setAccessibleName(label)
                item.setToolTip(label)
        for nav in (self._nav, self._compact_nav):
            nav.setFixedHeight(32)
            nav.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            nav.setCurrentItem("chat")
            nav.currentItemChanged.connect(self._on_nav_changed)
            nav_layout.addWidget(nav)
        self._compact_nav.hide()

        nav_layout.addSpacing(8)
        self._sticky_button = TransparentToggleToolButton(FluentIcon.QUICK_NOTE)
        self._sticky_button.setFixedSize(32, 32)
        self._sticky_button.setAccessibleName(t("sticky.manager"))
        self._configure_button(
            self._sticky_button, t("sticky.manager"), lambda: self._win._toggle_sticky_manager(),
        )
        nav_layout.addWidget(self._sticky_button)
        self._screenshot_btn = self._make_tool_btn(
            FluentIcon.CLIPPING_TOOL, t("titlebar.screenshot"), self._win._start_screenshot
        )
        nav_layout.addWidget(self._screenshot_btn)

        root.addWidget(nav_row)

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
        self._configure_button(btn, tooltip, slot)
        return btn

    def _make_search(self, placeholder: str, signal: pyqtSignal) -> SearchLineEdit:
        """Create a debounced SearchLineEdit wired to the given signal."""
        edit = SearchLineEdit()
        edit.setPlaceholderText(placeholder)
        edit.setFixedHeight(28)

        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(300)
        timer.timeout.connect(lambda: signal.emit(edit.text().strip()))

        edit.textChanged.connect(lambda _: timer.start())
        edit.searchSignal.connect(lambda t: (timer.stop(), signal.emit(t.strip())))
        edit.clearSignal.connect(lambda: (timer.stop(), signal.emit("")))
        return edit

    # ── Navigation ────────────────────────────────────────────────────
    _NAV_KEYS = ("chat", "notes", "canvas")

    def notes_search_text(self) -> str:
        return self._notes_search.text().strip()

    def _on_nav_changed(self, key: str):
        if key in self._NAV_KEYS:
            self._win._switch_view(self._NAV_KEYS.index(key))

    def set_sticky_manager_open(self, opened: bool) -> None:
        self._sticky_button.setChecked(opened)

    def set_active_view(self, index: int):
        if not 0 <= index < len(self._NAV_KEYS):
            return
        for nav in (self._nav, self._compact_nav):
            with QSignalBlocker(nav):
                nav.setCurrentItem(self._NAV_KEYS[index])
        self._chat_toggle.setVisible(index == 0)
        self._chat_search.setVisible(index == 0)
        self._notes_toggle.setVisible(index == 1)
        self._notes_search.setVisible(index == 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Leave space for the sidebar toggle and search, plus both global actions.
        compact = event.size().width() < self._nav.minimumSizeHint().width() + 208
        self._nav.setVisible(not compact)
        self._compact_nav.setVisible(compact)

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
