"""Single-row TitleBar widget for the frameless floating window.

Hosts the sidebar toggle, centered module tabs, utility tools, assistant-panel
toggles and caption buttons; views own their search fields in left sidebars.
Plain QWidget injected into FluentWindow via setTitleBar().
"""
from __future__ import annotations

import ctypes
import sys
from enum import Enum, auto
from typing import TYPE_CHECKING

from PyQt6.QtCore import QEvent, QPointF, QRectF, QSize, QSignalBlocker, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QMouseEvent, QPainter, QPainterPath, QPalette, QPen
from PyQt6.QtWidgets import (
    QApplication, QButtonGroup, QGraphicsDropShadowEffect, QHBoxLayout, QToolButton,
    QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    FluentIcon,
    TransparentToolButton,
    ToolTipFilter,
    ToolTipPosition,
)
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


class _SidebarToggleButton(TransparentToolButton):
    """Draw the left-sidebar panel glyph used by the view list toggles."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(32, 32)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._panel_visible = True

    def set_panel_visible(self, visible: bool) -> None:
        visible = bool(visible)
        if self._panel_visible == visible:
            return
        self._panel_visible = visible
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
            painter.drawLine(QPointF(-2.6, -4.6), QPointF(-2.6, 4.6))
        else:
            painter.drawLine(QPointF(-2.6, -2.6), QPointF(-2.6, 2.6))


class _CapsuleToolButton(TransparentToolButton):
    """Tool button with a rounded, theme-aware surface for the title capsule."""

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        theme = get_current_theme()
        light = QColor(theme["surface_solid"]).lightness() >= 128
        radius = min(self.width(), self.height()) / 2
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        if self.isChecked():
            fill = QColor(theme["accent"])
            if self.isDown():
                fill.setAlphaF(0.18 if light else 0.24)
            else:
                fill.setAlphaF(0.10 if light else 0.18)
        elif self.isDown():
            fill = QColor(theme["text"])
            fill.setAlphaF(0.10 if light else 0.14)
        elif getattr(self, "isHover", False):
            fill = QColor(theme["text"])
            fill.setAlphaF(0.055 if light else 0.08)
        else:
            fill = QColor(0, 0, 0, 0)

        if fill.alpha() > 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, radius, radius)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(theme["border_solid"]), 1))
            painter.drawRoundedRect(rect, radius, radius)

        if self._icon is None:
            return
        if not self.isEnabled():
            painter.setOpacity(0.43)
        elif self.isDown():
            painter.setOpacity(0.63)
        width, height = self.iconSize().width(), self.iconSize().height()
        x = (self.width() - width) / 2
        y = (self.height() - height) / 2
        self._drawIcon(self._icon, painter, QRectF(x, y, width, height))


class TitleBar(QWidget):
    _NAV_KEYS = ("chat", "notes", "canvas")
    _HEIGHT = 48
    _MODULE_NAV_HEIGHT = 36
    _MODULE_NAV_PADDING = 8
    _COMPACT_WIDTH = 560

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self._win = window
        self._active_view = 0
        self._list_visible = {0: True, 1: True, 2: True}
        self._notes_assistant_shown = True
        self._canvas_ai_shown = True
        self._canvas_ai_available = False
        self._resize_signature = None
        self._module_layout_cache: dict[tuple, tuple] = {}
        self.setObjectName("titleBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(self._HEIGHT)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._build()
        window.installEventFilter(self)

    def eventFilter(self, watched, event):
        if watched is self._win and event.type() == QEvent.Type.Resize:
            width = self._win.width()
            if width > 0 and self.width() != width:
                self.setGeometry(0, 0, width, self._HEIGHT)
            else:
                self._resize_navigation()
        return super().eventFilter(watched, event)

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Single-row navigation bar shared with the window caption controls.
        nav_row = QWidget(self)
        self._nav_row = nav_row
        nav_row.setObjectName("titleBarNav")
        nav_row.setFixedHeight(self._HEIGHT)
        root.addWidget(nav_row)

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
            button.setParent(nav_row)
            button.show()

        leading = QWidget(nav_row)
        self._leading = leading
        leading_layout = QHBoxLayout(leading)
        leading_layout.setContentsMargins(0, 0, 0, 0)
        leading_layout.setSpacing(2)
        self._chat_toggle = self._make_sidebar_toggle(
            t("titlebar.toggleSessionList"), self._win._toggle_session_panel
        )
        self._notes_toggle = self._make_sidebar_toggle(
            t("titlebar.toggleNotesList"), lambda: self._win._toggle_notes_list()
        )
        self._canvas_toggle = self._make_sidebar_toggle(
            t("titlebar.toggleCanvasList"), lambda: self._win._toggle_canvas_list()
        )
        for control in (
            self._chat_toggle, self._notes_toggle, self._canvas_toggle,
        ):
            leading_layout.addWidget(control)

        self._module_nav = QWidget(nav_row)
        self._module_nav.setObjectName("moduleNav")
        module_layout = QHBoxLayout(self._module_nav)
        module_layout.setContentsMargins(4, 4, 4, 4)
        module_layout.setSpacing(2)
        self._module_group = QButtonGroup(self)
        self._module_group.setExclusive(True)
        self._module_buttons: dict[str, QToolButton] = {}
        font = QFont(QApplication.font())
        font.setPixelSize(17)
        font.setBold(True)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2)
        self._module_font = font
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

        tools = QWidget(nav_row)
        self._tools = tools
        tools_layout = QHBoxLayout(tools)
        tools_layout.setContentsMargins(0, 0, 0, 0)
        tools_layout.setSpacing(2)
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
        settings_label = t("tray.settings")
        self._settings_button = self._make_tool_btn(
            FluentIcon.SETTING,
            settings_label,
            getattr(self._win, "_open_settings", lambda: None),
        )
        self._settings_button.setProperty("titleSettingsButton", True)
        tools_layout.addWidget(self._settings_button)
        tools_layout.setAlignment(Qt.AlignmentFlag.AlignRight)

        # Keep sticky notes and screenshot in a right-aligned capsule. The
        # assistant-panel slot and settings button stay reserved in every view,
        # so the capsule remains stable when the assistant toggle changes.
        self._utility_tools = QWidget(nav_row)
        self._utility_tools.setObjectName("titleUtilityCapsule")
        self._utility_tools.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        utility_layout = QHBoxLayout(self._utility_tools)
        utility_layout.setContentsMargins(2, 2, 2, 2)
        utility_layout.setSpacing(2)
        utility_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._sticky_button = _CapsuleToolButton(FluentIcon.QUICK_NOTE)
        self._sticky_button.setCheckable(True)
        self._sticky_button.setAccessibleName(t("sticky.manager"))
        self._sticky_button.setIconSize(QSize(18, 18))
        self._configure_button(
            self._sticky_button, t("sticky.manager"), lambda: self._win._toggle_sticky_manager(),
        )
        utility_layout.addWidget(self._sticky_button)
        self._screenshot_btn = _CapsuleToolButton(FluentIcon.CLIPPING_TOOL)
        self._configure_button(
            self._screenshot_btn, t("titlebar.screenshot"), self._win._start_screenshot,
        )
        self._screenshot_btn.setAccessibleName(t("titlebar.screenshot"))
        self._screenshot_btn.setIconSize(QSize(18, 18))
        utility_layout.addWidget(self._screenshot_btn)
        utility_shadow = QGraphicsDropShadowEffect(self._utility_tools)
        utility_shadow.setBlurRadius(14)
        utility_shadow.setOffset(0, 2)
        utility_shadow.setColor(QColor(0, 0, 0, 36))
        self._utility_tools.setGraphicsEffect(utility_shadow)
        self._utility_tools.setFixedSize(72, 38)
        self._leading.raise_()
        self._module_nav.raise_()
        self._tools.raise_()
        self._utility_tools.raise_()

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

    def _make_sidebar_toggle(self, tooltip: str, slot) -> _SidebarToggleButton:
        button = _SidebarToggleButton()
        button.setAccessibleName(tooltip)
        self._configure_button(button, tooltip, slot)
        return button

    # ── Navigation ────────────────────────────────────────────────────

    def _on_module_toggled(self, index: int, checked: bool) -> None:
        if checked:
            self._win._switch_view(index)

    def set_sticky_manager_open(self, opened: bool) -> None:
        self._sticky_button.setChecked(opened)

    def set_chat_list_visible(self, visible: bool) -> None:
        self._set_list_visible(0, visible)

    def set_notes_list_visible(self, visible: bool) -> None:
        self._set_list_visible(1, visible)

    def set_canvas_list_visible(self, visible: bool) -> None:
        self._set_list_visible(2, visible)

    def _set_list_visible(self, index: int, visible: bool) -> None:
        self._list_visible[index] = bool(visible)
        button = (self._chat_toggle, self._notes_toggle, self._canvas_toggle)[index]
        button.set_panel_visible(self._list_visible[index])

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
        self._active_view = index
        with QSignalBlocker(self._module_group):
            self._module_group.button(index).setChecked(True)
        self._chat_toggle.setVisible(index == 0)
        self._notes_toggle.setVisible(index == 1)
        self._canvas_toggle.setVisible(index == 2)
        active_toggle = (self._chat_toggle, self._notes_toggle, self._canvas_toggle)[index]
        active_toggle.set_panel_visible(self._list_visible[index])
        self._notes_assistant_button.setVisible(index == 1)
        self._canvas_ai_button.setVisible(index == 2 and self._canvas_ai_available)
        self._resize_navigation()

    def _module_font_for_width(self, pixel_size: int) -> QFont:
        font = QFont(self._module_font)
        font.setPixelSize(pixel_size)
        spacing = 2 if pixel_size >= 14 else (1 if pixel_size >= 11 else 0)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
        return font

    @staticmethod
    def _resize_if_needed(widget, width: int, height: int) -> None:
        if widget.width() != width or widget.height() != height:
            widget.setFixedSize(width, height)

    def _resize_navigation(self) -> None:
        width = max(1, self.width())
        labels = tuple(button.text() for button in self._module_buttons.values())
        signature = (width, labels)
        if signature == self._resize_signature:
            return
        self._resize_signature = signature
        compact = width < self._COMPACT_WIDTH
        very_narrow = width < 360
        button_size = 24 if very_narrow else (28 if compact else 32)

        captions = (self._min_btn, self._max_btn, self._close_btn)
        caption_width = 30 if very_narrow else (34 if compact else 46)
        caption_height = 30 if very_narrow else (32 if compact else 36)
        captions_total = caption_width * len(captions)
        caption_x = width - captions_total
        caption_y = (self._HEIGHT - caption_height) // 2
        for offset, button in enumerate(captions):
            self._resize_if_needed(button, caption_width, caption_height)
            target_x = caption_x + offset * caption_width
            if button.x() != target_x or button.y() != caption_y:
                button.move(target_x, caption_y)
            button.raise_()

        button_y = (self._HEIGHT - button_size) // 2
        leading_x = 6
        self._resize_if_needed(self._leading, button_size, button_size)
        if self._leading.x() != leading_x or self._leading.y() != button_y:
            self._leading.move(leading_x, button_y)
        self._leading.raise_()

        tools_width = button_size * 2 + 2
        self._resize_if_needed(self._tools, tools_width, button_size)
        if self._tools.isHidden():
            self._tools.setVisible(True)
        tools_caption_gap = 4 if very_narrow else (0 if width < 720 else 6)
        tools_x = width - captions_total - tools_width - tools_caption_gap
        if self._tools.x() != tools_x or self._tools.y() != button_y:
            self._tools.move(tools_x, button_y)
        self._tools.raise_()

        # Reserve the assistant-toggle slot in every view so module tabs and
        # utility tools keep the same position while switching pages.
        right_edge = tools_x - (8 if very_narrow else 6)
        left_edge = leading_x + button_size + (4 if very_narrow else (6 if compact else 12))
        available_module_width = max(80, right_edge - left_edge)
        module_gap = 1 if very_narrow else 2
        if self._module_nav.layout() is not None:
            self._module_nav.layout().setSpacing(module_gap)
        min_width = 28 if very_narrow else (40 if compact else 70)
        module_padding = self._MODULE_NAV_PADDING

        utility_width = button_size * 2 + 8
        utility_height = button_size + 6
        min_gap = 6 if compact else (8 if width < 720 else 24)
        layout_key = (
            width, button_size, compact, very_narrow, min_width, module_gap,
            module_padding, available_module_width, right_edge, left_edge,
            min_gap, utility_width, labels,
        )
        cached = self._module_layout_cache.get(layout_key)
        if cached is None:
            chosen_font = None
            chosen_widths = None
            budgets = (
                right_edge - min_gap - utility_width - left_edge,
                available_module_width,
            )
            for budget in budgets:
                if budget < 60:
                    continue
                for pixel_size in range(17, 7, -1):
                    candidate = self._module_font_for_width(pixel_size)
                    widths = [
                        max(min_width, QFontMetrics(candidate).horizontalAdvance(button.text()) + 4)
                        for button in self._module_buttons.values()
                    ]
                    total = (
                        sum(widths)
                        + module_gap * max(0, len(widths) - 1)
                        + module_padding
                    )
                    if total <= budget:
                        chosen_font = candidate
                        chosen_widths = widths
                        break
                if chosen_font is not None:
                    break
            if chosen_font is None or chosen_widths is None:
                chosen_font = self._module_font_for_width(8)
                chosen_widths = [
                    max(min_width, QFontMetrics(chosen_font).horizontalAdvance(button.text()) + 4)
                    for button in self._module_buttons.values()
                ]
            cached = (chosen_font, chosen_widths)
            self._module_layout_cache[layout_key] = cached
        chosen_font, chosen_widths = cached
        module_height = self._MODULE_NAV_HEIGHT - module_padding
        for button, button_width in zip(self._module_buttons.values(), chosen_widths):
            if button.font() != chosen_font:
                button.setFont(chosen_font)
            self._resize_if_needed(button, button_width, module_height)
        module_width = (
            sum(chosen_widths)
            + module_gap * max(0, len(chosen_widths) - 1)
            + module_padding
        )
        self._resize_if_needed(self._module_nav, module_width, self._MODULE_NAV_HEIGHT)

        for button in (
            self._chat_toggle, self._notes_toggle, self._canvas_toggle,
            self._notes_assistant_button, self._canvas_ai_button,
            self._sticky_button, self._screenshot_btn,
        ):
            self._resize_if_needed(button, button_size, button_size)

        self._resize_if_needed(self._utility_tools, utility_width, utility_height)
        utility_y = (self._HEIGHT - utility_height) // 2
        ideal_module_x = max(left_edge, (width - module_width) // 2)
        utility_x = right_edge - utility_width
        module_for_tools_x = utility_x - min_gap - module_width

        if module_for_tools_x >= left_edge:
            module_x = min(ideal_module_x, module_for_tools_x)
            module_x = max(left_edge, module_x)
            target_utility_x = int(round(utility_x))
            if (self._utility_tools.x() != target_utility_x
                    or self._utility_tools.y() != utility_y):
                self._utility_tools.move(target_utility_x, utility_y)
            if self._utility_tools.isHidden():
                self._utility_tools.show()
            self._utility_tools.raise_()
        else:
            module_max_x = right_edge - module_width
            module_x = min(max(ideal_module_x, left_edge), max(left_edge, module_max_x))
            if not self._utility_tools.isHidden():
                self._utility_tools.hide()

        module_y = (self._HEIGHT - self._MODULE_NAV_HEIGHT) // 2
        if self._module_nav.x() != module_x or self._module_nav.y() != module_y:
            self._module_nav.move(module_x, module_y)
        self._module_nav.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._nav_row.setGeometry(0, 0, self.width(), self._HEIGHT)
        self._resize_navigation()

    # ── Drag + right-click ────────────────────────────────────────────
    def mousePressEvent(self, e: QMouseEvent):
        if e.button() == Qt.MouseButton.RightButton:
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton:
            if not self._win.is_maximized:
                if self._win._snap_mgr is not None:
                    self._win._snap_mgr.cancel_animation()
                handle = self._win.windowHandle()
                if handle:
                    handle.startSystemMove()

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
