"""Title bar and window controls for the standalone Drawnix editor."""

from __future__ import annotations

from enum import Enum
from functools import partial
from html import escape
import sys

from PyQt6.QtCore import QEvent, QPoint, QSize, Qt
from PyQt6.QtGui import QAction, QFontMetrics, QIcon
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel,
    QToolButton, QWidget,
)
from qfluentwidgets import FluentIcon
from qfluentwidgets.common.icon import FluentIconEngine, SvgIconEngine

from app.i18n import t
from app.ui.style import contrasting_text, get_current_theme, theme_text_color
from app.ui.title_bar import _CaptionButton, _CaptionGlyph

if sys.platform == "win32":
    from ctypes import cast
    from ctypes.wintypes import LPRECT, MSG

    import win32con
    import win32gui
    from qframelesswindow.utils.win32_utils import Taskbar, getMonitorInfo, isMaximized
    from qframelesswindow.windows.c_structures import LPNCCALCSIZE_PARAMS


class _DocumentTitle(QLabel):
    def set_title(self, title: str) -> None:
        self.setToolTip(f"<span>{escape(title)}</span>")
        self.setAccessibleName(title)
        self._elide()

    def _elide(self) -> None:
        title = QFontMetrics(self.font()).elidedText(
            self.accessibleName(), Qt.TextElideMode.ElideMiddle, self.contentsRect().width()
        )
        self.setText(title)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()


class _HistoryIcon(Enum):
    UNDO = ""
    REDO = 'transform="translate(24 0) scale(-1 1)"'

    def icon(self, *, color: str) -> QIcon:
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
            f'<path {self.value} fill="none" stroke="{color}" stroke-width="1.6" '
            'stroke-linecap="round" stroke-linejoin="round" '
            'd="M9 4l-5 5 5 5M4 9h10a5 5 0 0 1 0 10h-4"/></svg>'
        )
        return QIcon(FluentIconEngine(QIcon(SvgIconEngine(svg))))


class CanvasTitleBar(QFrame):
    def __init__(self, window, *, native_frame: bool, embedded: bool = False):
        super().__init__(window)
        self.setObjectName("canvasTitleBar")
        self.setFixedHeight(48)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._brand_icon = QLabel()
        self._brand_icon.setObjectName("canvasBrandIcon")
        self._brand_icon.setFixedSize(26, 26)
        self._brand_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand = QLabel(t("canvas.brand"))
        brand.setObjectName("canvasBrand")
        separator = QFrame()
        separator.setObjectName("canvasTitleSeparator")
        separator.setFixedSize(1, 18)

        self.file_actions: list[QAction] = []
        self._file_action_icons = {}
        leading = QWidget(self)
        self._leading_layout = QHBoxLayout(leading)
        self._leading_layout.setContentsMargins(12, 0, 0, 0)
        self._leading_layout.setSpacing(6)
        for widget in (self._brand_icon, brand, separator):
            self._leading_layout.addWidget(widget)

        self._editor_actions = QWidget(self)
        self._editor_actions_layout = QHBoxLayout(self._editor_actions)
        self._editor_actions_layout.setContentsMargins(0, 0, 0, 0)
        self._editor_actions_layout.setSpacing(6)
        self._editor_actions.hide()
        self._editor_view = None

        controls = QWidget(self)
        controls_layout = QHBoxLayout(controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(0)
        self._minimize_button = self._make_button(
            _CaptionGlyph.MINIMIZE, t("titlebar.minimize"), window.showMinimized
        )
        self._maximize_button = self._make_button(
            _CaptionGlyph.MAXIMIZE, t("titlebar.maximize"), self._toggle_maximize
        )
        self._close_button = self._make_button(
            _CaptionGlyph.CLOSE, t("canvas.action.close"), window.close
        )
        self._close_button.setObjectName("canvasCloseButton")
        for button in (self._minimize_button, self._maximize_button, self._close_button):
            controls_layout.addWidget(button)
        controls.setVisible(native_frame)
        separator.setVisible(native_frame)
        self._brand_icon.setVisible(native_frame)
        brand.setVisible(native_frame)

        self.document_title = _DocumentTitle(self)
        self.document_title.setObjectName("canvasDocumentTitle")
        self.document_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.document_title.setTextFormat(Qt.TextFormat.PlainText)
        self.document_title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.document_title.setVisible(native_frame or embedded)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 1)
        layout.addWidget(leading)
        layout.addStretch()
        layout.addWidget(self._editor_actions)
        layout.addWidget(controls)
        window.windowTitleChanged.connect(self.document_title.set_title)
        self.document_title.set_title(window.windowTitle())
        window.installEventFilter(self)
        self._leading = leading
        self._controls = controls
        self._apply_theme()
        QApplication.instance().paletteChanged.connect(self._apply_theme)

    def add_file_action(self, label: str, slot, *, icon=None) -> QAction:
        action = self._add_action(self._leading_layout, label, slot, icon)
        self.file_actions.append(action)
        return action

    def add_editor_actions(self, show_export_menu, confirm_clear, change_history) -> tuple[QAction, ...]:
        layout = self._editor_actions_layout
        export = self._add_action(layout, t("canvas.action.exportImage"), show_export_menu, FluentIcon.IMAGE_EXPORT)
        clear = self._add_action(layout, t("canvas.action.clear"), confirm_clear, FluentIcon.DELETE)
        separator = QFrame(self._editor_actions)
        separator.setObjectName("canvasTitleSeparator")
        separator.setFixedSize(1, 18)
        layout.addWidget(separator)
        undo = self._add_action(layout, t("canvas.action.undo"), partial(change_history, "undo"), _HistoryIcon.UNDO)
        redo = self._add_action(layout, t("canvas.action.redo"), partial(change_history, "redo"), _HistoryIcon.REDO)
        return export, clear, undo, redo

    def align_editor_actions(self, view: QWidget) -> None:
        self._editor_view = view
        view.installEventFilter(self)

    def set_editor_actions_visible(self, visible: bool) -> None:
        if visible and self._editor_actions.isHidden():
            self._editor_actions.show()
            self._position_editor_actions(self._editor_view.width())
        elif not visible:
            self._editor_actions.hide()

    def _position_editor_actions(self, view_width: int) -> None:
        # Align the buttons above the drawing surface as the AI pane is resized.
        layout = self._editor_actions_layout
        buttons_width = layout.sizeHint().width() - layout.contentsMargins().right()
        available = self.width() - self._leading.sizeHint().width() - buttons_width
        inset = max(0, min(self.width() - view_width + 36, available))
        layout.setContentsMargins(0, 0, inset, 0)

    def _add_action(self, layout: QHBoxLayout, label: str, slot, icon) -> QAction:
        action = QAction(label, self)
        if icon is not None:
            theme = get_current_theme()
            color = theme_text_color("text", theme, background=theme["surface_solid"])
            action.setIcon(icon.icon(color=color))
        action.triggered.connect(slot)
        action.setEnabled(False)
        button = QToolButton()
        button.setProperty("canvasFileAction", True)
        button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly if icon is not None
            else Qt.ToolButtonStyle.ToolButtonTextOnly
        )
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        button.setDefaultAction(action)
        button.setToolTip(label)
        button.setAccessibleName(label)
        layout.addWidget(button)
        if icon is not None:
            self._file_action_icons[action] = icon
        return action

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position_document_title()

    def event(self, event) -> bool:
        result = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest:
            self._position_document_title()
        return result

    def _position_document_title(self) -> None:
        left = self._leading.sizeHint().width() + 8
        right = self.width() - self._controls.sizeHint().width() - 8
        if not self._editor_actions.isHidden():
            right -= self._editor_actions.sizeHint().width()
        center = self.width() // 2
        available = max(0, 2 * min(center - left, right - center))
        width = min(available, max(0, right - left))
        x = center - width // 2
        self.document_title.setGeometry(x, 0, width, self.height() - 1)

    def _make_button(self, glyph, label, slot):
        button = _CaptionButton(glyph)
        button.setFixedSize(44, 47)
        button.set_caption(glyph, label)
        button.clicked.connect(slot)
        return button

    def _toggle_maximize(self) -> None:
        window = self.window()
        if window.isMaximized():
            window.showNormal()
        else:
            window.showMaximized()

    def eventFilter(self, obj, event) -> bool:
        if obj is self._editor_view and event.type() == QEvent.Type.Resize and not self._editor_actions.isHidden():
            self._position_editor_actions(event.size().width())
        if obj is self.parentWidget() and event.type() == QEvent.Type.WindowStateChange:
            if obj.isMaximized():
                self._maximize_button.set_caption(_CaptionGlyph.RESTORE, t("titlebar.restore"))
            else:
                self._maximize_button.set_caption(_CaptionGlyph.MAXIMIZE, t("titlebar.maximize"))
        return False

    def is_caption_at(self, position: QPoint) -> bool:
        widget = self.childAt(self.mapFrom(self.window(), position))
        return not isinstance(widget, QToolButton)

    def _apply_theme(self, _palette=None) -> None:
        theme = get_current_theme()
        background = theme["bg_solid"]
        surface = theme["surface_solid"]
        hover = theme["surface_raised"]
        border = theme["border_solid"]
        accent = theme["accent"]
        accent_ink = theme_text_color("accent", theme, background=background)
        normal_ink = theme_text_color("text", theme, background=background)
        file_ink = theme_text_color("text", theme, background=surface)
        for action, icon in self._file_action_icons.items():
            action.setIcon(icon.icon(color=file_ink))
        hover_ink = theme_text_color("text", theme, background=hover)
        self._brand_icon.setPixmap(
            FluentIcon.SHARE.icon(color=contrasting_text(accent)).pixmap(QSize(16, 16))
        )
        self.setStyleSheet(f"""
            QFrame#canvasTitleBar {{ background: {background}; border-bottom: 1px solid {border}; }}
            QLabel#canvasBrandIcon {{ background: {accent}; border-radius: 8px; }}
            QLabel#canvasBrand, QLabel#canvasDocumentTitle {{
                color: {normal_ink}; font-weight: 600;
            }}
            QFrame#canvasTitleSeparator {{ background: {border}; }}
            QToolButton[windowCaptionButton="true"] {{
                color: {normal_ink}; background: transparent; border: 1px solid transparent;
            }}
            QToolButton[windowCaptionButton="true"]:hover {{
                color: {hover_ink}; background: {hover};
            }}
            QToolButton#canvasCloseButton:hover {{
                color: {contrasting_text(theme['error'])};
                background: {theme['error']};
            }}
            QToolButton[windowCaptionButton="true"]:focus {{ border-color: {accent_ink}; }}
            QToolButton[canvasFileAction="true"] {{
                color: {file_ink}; background: {surface}; border: 1px solid {border};
                border-radius: 6px; padding: 5px 6px;
            }}
            QToolButton[canvasFileAction="true"]:hover, QToolButton[canvasFileAction="true"]:pressed {{
                color: {hover_ink}; background: {hover};
            }}
            QToolButton[canvasFileAction="true"]:focus {{
                border-color: {accent_ink};
            }}
            QToolButton[canvasFileAction="true"]:disabled {{
                color: {theme_text_color("text_secondary", theme, background=surface)};
            }}
        """)


def enable_windows_frame(hwnd: int) -> None:
    style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
    style |= (
        win32con.WS_THICKFRAME | win32con.WS_SYSMENU
        | win32con.WS_MAXIMIZEBOX | win32con.WS_MINIMIZEBOX
    )
    win32gui.SetWindowLong(hwnd, win32con.GWL_STYLE, style)
    win32gui.SetWindowPos(
        hwnd, None, 0, 0, 0, 0,
        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE
        | win32con.SWP_NOZORDER | win32con.SWP_FRAMECHANGED,
    )


def handle_windows_frame_event(window, title_bar: CanvasTitleBar | None, message):
    """Keep Windows in charge of sizing, dragging and the system commands."""
    msg = MSG.from_address(int(message))
    if not msg.hWnd:
        return False, 0
    if msg.message == win32con.WM_NCCALCSIZE:
        rect = (
            cast(msg.lParam, LPNCCALCSIZE_PARAMS).contents.rgrc[0]
            if msg.wParam
            else cast(msg.lParam, LPRECT).contents
        )
        if isMaximized(msg.hWnd):
            monitor = getMonitorInfo(msg.hWnd, win32con.MONITOR_DEFAULTTONEAREST)
            if monitor:
                rect.left, rect.top, rect.right, rect.bottom = monitor["Work"]
            if Taskbar.isAutoHide():
                edge = Taskbar.getPosition(msg.hWnd)
                if edge == Taskbar.LEFT:
                    rect.left += Taskbar.AUTO_HIDE_THICKNESS
                elif edge == Taskbar.RIGHT:
                    rect.right -= Taskbar.AUTO_HIDE_THICKNESS
                elif edge == Taskbar.TOP:
                    rect.top += Taskbar.AUTO_HIDE_THICKNESS
                elif edge == Taskbar.BOTTOM:
                    rect.bottom -= Taskbar.AUTO_HIDE_THICKNESS
        return True, 0
    if msg.message != win32con.WM_NCHITTEST:
        return False, 0

    # WM_NCHITTEST reports signed physical screen coordinates, including on
    # monitors to the left or above the primary monitor.
    screen_position = (msg.lParam & 0xFFFF, (msg.lParam >> 16) & 0xFFFF)
    screen_position = tuple(value - 0x10000 if value >= 0x8000 else value for value in screen_position)
    x, y = win32gui.ScreenToClient(msg.hWnd, screen_position)
    scale = window.devicePixelRatioF()
    position = QPoint(int(x / scale), int(y / scale))
    if not window.isMaximized() and not window.isFullScreen():
        edge_width = 4 if isinstance(window.childAt(position), QToolButton) else 6
        left, right = position.x() < edge_width, position.x() >= window.width() - edge_width
        top, bottom = position.y() < edge_width, position.y() >= window.height() - edge_width
        if top:
            return True, win32con.HTTOPLEFT if left else win32con.HTTOPRIGHT if right else win32con.HTTOP
        if bottom:
            return True, win32con.HTBOTTOMLEFT if left else win32con.HTBOTTOMRIGHT if right else win32con.HTBOTTOM
        if left or right:
            return True, win32con.HTLEFT if left else win32con.HTRIGHT

    if title_bar and title_bar.geometry().contains(position) and title_bar.is_caption_at(position):
        return True, win32con.HTCAPTION
    return True, win32con.HTCLIENT
