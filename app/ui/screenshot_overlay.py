"""
Fullscreen screenshot overlay with region selection and action toolbar.

Actions after selection: pin (贴图), copy (复制), save (保存), ocr (识别文字), cancel.
"""

import threading

from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QFont,
    QIcon,
    QImage,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QScreen,
)
from PyQt6.QtWidgets import (
    QAbstractButton,
    QAbstractScrollArea,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.content.ocr_engine import OcrEngineService, format_ocr_error
from app.desktop.hotkey_actions import get_hotkey_actions, normalize_combo, read_hotkeys
from app.i18n import t
from app.ui import style
from app.ui.screenshot_annotations import ScreenshotAnnotation, ScreenshotTool
from app.ui.screenshot_toolbar_icons import TOOLBAR_ICON_SIZE, toolbar_icon
from app.ui.screenshot_text_selection import (
    SelectableTextBox,
    map_ocr_boxes,
    normalize_ocr_entries,
    reconstruct_ocr_layout as _reconstruct_layout,
    select_text_between,
)

OVERLAY_ALPHA = 80
CAPTURE_WINDOW_FLAGS = (
    Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.Tool
    | Qt.WindowType.WindowStaysOnTopHint
)
BORDER_WIDTH = 2
HANDLE_RADIUS = 6
SELECTION_ACCENT = QColor("#BDBDBD")
ANNOTATION_COLORS = (
    "#FF4D4F",
    "#FFC53D",
    "#3388FF",
    "#52C41A",
    "#FFFFFF",
)
ANNOTATION_WIDTHS = (2.0, 4.0, 7.0)
_SHAPE_TOOLS = (ScreenshotTool.RECTANGLE, ScreenshotTool.ELLIPSE)
RESIZE_MARGIN = 8  # pixels from edge that trigger resize cursor


def _toolbar_style(theme: dict) -> str:
    """根据主题构造工具栏 / OCR 面板 QSS。"""
    return f"""
    {style.menu_stylesheet(_SNIP_CHROME, 'QMenu#snipAiMenu')}
    #snipToolbar, #ocrPanel {{
        background: {theme["surface_solid"]};
        border-radius: 8px;
        border: 1px solid {theme["border_solid"]};
    }}
    #snipToolbar {{
        background: #1B1B1B;
        border: 1px solid #525252;
        border-radius: 5px;
    }}
    #snipToolbarAccent {{
        background: #929292;
        border-top-left-radius: 4px;
        border-bottom-left-radius: 4px;
    }}
    #snipProperties {{
        background: rgba(20, 20, 20, 0.98);
        border: 1px solid #525252;
        border-radius: 4px;
    }}
    #snipToolbar QPushButton, #ocrPanel QPushButton {{
        background: transparent;
        border: none;
        color: {theme["text"]};
        font-size: 13px;
        padding: 8px 14px;
        border-radius: 6px;
    }}
    #snipToolbar QPushButton {{
        padding: 4px 8px;
        color: #F5F5F5;
    }}
    #snipToolbar QToolButton, #snipProperties QToolButton {{
        background: transparent;
        border: none;
        border-radius: 5px;
        color: #F5F5F5;
        padding: 4px;
    }}
    #snipToolbar QToolButton {{ padding: 3px; }}
    #snipToolbar QToolButton:hover, #snipProperties QToolButton:hover {{
        background: rgba(255, 255, 255, 0.10);
    }}
    #snipToolbar QToolButton::menu-indicator {{ image: none; width: 0px; }}
    #snipToolbar QToolButton:checked {{
        background: #3A3A3A;
    }}
    #snipProperties QToolButton:checked {{
        background: rgba(255, 255, 255, 0.14);
        border: 1px solid #929292;
    }}
    #snipToolbar QToolButton:disabled {{
        color: #777777;
    }}
    #snipToolbar QLabel, #snipProperties QLabel {{
        color: #C8C8C8;
        font-size: 12px;
        background: transparent;
    }}
    #snipToolbar QLineEdit, #snipToolbar QSpinBox,
    #snipProperties QLineEdit, #snipProperties QSpinBox {{
        color: #F5F5F5;
        background: #2A2A2A;
        border: 1px solid #555555;
        border-radius: 4px;
        padding: 3px 6px;
    }}
    #snipToolbar QPushButton:hover, #ocrPanel QPushButton:hover {{
        background: {theme["accent_subtle"]};
        color: {style.theme_text_color('accent', theme)};
    }}
    #snipToolbar QPushButton:hover {{
        background: #333333;
        color: #F5F5F5;
    }}
    #snipToolbar QPushButton#snipCloseBtn:hover {{
        background: #555555;
        color: #FFFFFF;
    }}
    #ocrPanel QPushButton#snipCloseBtn:hover {{
        background: {theme["error"]};
        color: {style.contrasting_text(theme['error'])};
    }}
    #ocrPanel QPushButton#ocrConfirmBtn {{
        background: {theme["accent"]};
        color: {style.contrasting_text(theme['accent'])};
        padding: 6px 18px;
    }}
    #ocrPanel QPushButton#ocrConfirmBtn:hover {{
        background: {theme["accent"]};
        color: {style.contrasting_text(theme['accent'])};
        border: 1px solid {theme['text_secondary']};
    }}
    #ocrPanel QPushButton#ocrConfirmBtn:pressed {{
        background: {theme["accent_light"]};
        color: {style.theme_text_color('text', theme, background=theme['accent_light'])};
    }}
    #ocrPanel QPushButton#ocrCloseBtn {{
        background: transparent;
        border: 1px solid {theme["border_solid"]};
        padding: 6px 18px;
    }}
    #ocrPanel QPushButton#ocrCloseBtn:hover {{
        background: {theme["accent_subtle"]};
        color: {style.theme_text_color('accent', theme)};
    }}
"""


# Capture chrome stays dark over arbitrary desktop pixels. Its menus and icons
# must use the same palette, independently of the application's light theme.
_SNIP_CHROME = {
    "surface_solid": "#121212", "surface_raised": "#303030",
    "text": "#F5F5F5", "text_secondary": "#B8B8B8", "border_solid": "#515151",
}


class _PreviewCanvas(QWidget):
    """Paint and handle input in the shared, desktop-wide logical coordinates."""

    def __init__(self, owner: "ScreenshotOverlay", window: QWidget, viewport: QRect):
        super().__init__(window)
        self._owner = owner
        self.viewport = viewport
        self.setGeometry(QRect(-viewport.topLeft(), owner.size()))
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def paintEvent(self, event):
        painter = QPainter(self)
        # Canvas-local coordinates already match the shared desktop layout.
        self._owner._paint_preview(painter, self.viewport, event.rect())

    def _forward_mouse(self, event: QMouseEvent, handler):
        # Use the event's screen position even while another screen owns the mouse grab.
        global_pos = event.globalPosition()
        local_pos = global_pos - QPointF(self._owner.geometry().topLeft())
        mapped = QMouseEvent(
            event.type(), local_pos, global_pos, event.button(),
            event.buttons(), event.modifiers(), event.pointingDevice(),
        )
        handler(mapped)
        event.setAccepted(mapped.isAccepted())

    def mousePressEvent(self, event: QMouseEvent):
        self._forward_mouse(event, self._owner.mousePressEvent)

    def mouseMoveEvent(self, event: QMouseEvent):
        self._forward_mouse(event, self._owner.mouseMoveEvent)

    def mouseReleaseEvent(self, event: QMouseEvent):
        self._forward_mouse(event, self._owner.mouseReleaseEvent)

    def keyPressEvent(self, event: QKeyEvent):
        self._owner.keyPressEvent(event)


class _ScreenPreview(QWidget):
    def __init__(self, owner: "ScreenshotOverlay", screen: QScreen):
        super().__init__(flags=CAPTURE_WINDOW_FLAGS)
        self._owner = owner
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setScreen(screen)
        geometry = screen.geometry()
        self.setGeometry(geometry)
        self.canvas = _PreviewCanvas(
            owner, self, geometry.translated(-owner.geometry().topLeft()),
        )

    def closeEvent(self, event):
        self._owner._cancel_capture()
        super().closeEvent(event)


class ScreenshotOverlay(QWidget):
    """Fullscreen region-selection overlay.

    Emits ``captured(pixmap, action, ocr_text)`` when user picks an action,
    then closes.  *ocr_text* is only set for ``"ocr"`` action.
    """

    captured = pyqtSignal(QPixmap, str, str, QPoint)  # (pixmap, action, ocr_text, capture_pos)
    closed = pyqtSignal()
    _ocr_done = pyqtSignal(int, object, str)

    def __init__(
        self,
        parent=None,
        *,
        ocr_engine_service: OcrEngineService,
    ):
        super().__init__(parent)
        self._previews: list[_ScreenPreview] = []
        self._action_shortcuts = []
        self._ocr_engine_service = ocr_engine_service
        # OCR follows the app theme; capture chrome uses a paired dark palette.
        self._theme = style.get_current_theme()
        self._toolbar_qss = _toolbar_style(self._theme)
        self._start = QPoint()
        self._end = QPoint()
        self._state = "IDLE"
        self._guide_opacity = 0.0
        self._guide_fade = QVariantAnimation(self)
        self._guide_fade.setDuration(160)
        self._guide_fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._guide_fade.valueChanged.connect(self._set_guide_opacity)
        # Frozen full-desktop snapshot. Captured the instant the overlay opens
        # and painted as the background, so selection happens on a still image —
        # transient UI (menus/tooltips/video frames) stays exactly as the user
        # framed it instead of changing under a live, see-through overlay.
        self._frozen: QPixmap = QPixmap()
        # Pre-dimmed copy of the frozen desktop, painted as one blit instead of
        # blending a full-screen alpha overlay on every frame.
        self._frozen_dimmed: QPixmap = QPixmap()
        self._dimmed_source_key: int | None = None
        self._toolbar: QFrame | None = None
        self._property_bar: QFrame | None = None
        self._ocr_panel: QFrame | None = None
        self._ocr_edit: QTextEdit | None = None
        self._ocr_confirm_btn: QPushButton | None = None
        self._ocr_request = 0
        self._text_boxes: list[SelectableTextBox] = []
        self._text_selection: dict[int, tuple[int, int]] = {}
        self._text_drag_anchor: QPointF | None = None
        self._tool_buttons: dict[ScreenshotTool, QToolButton] = {}
        self._shape_button: QToolButton | None = None
        self._shape_buttons: dict[ScreenshotTool, QToolButton] = {}
        self._shape_tool = ScreenshotTool.RECTANGLE
        self._shape_separator: QFrame | None = None
        self._color_buttons: dict[str, QToolButton] = {}
        self._width_buttons: dict[float, QToolButton] = {}
        self._font_size_label: QLabel | None = None
        self._font_size_spin: QSpinBox | None = None
        self._undo_btn: QToolButton | None = None
        self._redo_btn: QToolButton | None = None
        self._active_tool: ScreenshotTool | None = None
        self._annotation_color = QColor(ANNOTATION_COLORS[0])
        self._annotation_width = ANNOTATION_WIDTHS[1]
        self._annotation_font_size = 20
        self._annotations: list[ScreenshotAnnotation] = []
        self._redo_annotations: list[ScreenshotAnnotation] = []
        self._draft_annotation: ScreenshotAnnotation | None = None
        self._next_number = 1
        self._text_editor: QLineEdit | None = None
        self._text_editor_pos = QPoint()
        self._dragging_panel = False
        self._panel_drag_offset = QPoint()
        # Resize state
        self._resize_edge: str = ""  # "N","S","E","W","NW","NE","SW","SE"
        self._resize_start_mouse = QPoint()
        self._resize_start_rect = QRect()
        self._resize_cursor_shape: Qt.CursorShape | None = None
        self._resize_annotation_snapshot: list[
            tuple[ScreenshotAnnotation, list[QPoint]]
        ] = []

        self._setup_window()
        self._capture_frozen()
        self._ocr_done.connect(self._on_ocr_ready)
        self._install_action_shortcuts(self)

    def show_capture(self) -> None:
        screens = QApplication.screens()
        if len(screens) <= 1:
            self.show()
            return
        for screen in screens:
            preview = _ScreenPreview(self, screen)
            self._previews.append(preview)
            self._install_action_shortcuts(preview)
        for preview in self._previews:
            preview.showFullScreen()

    def activate_capture(self) -> None:
        if self._capture_is_active():
            return
        canvas = self._canvas_at(self._desktop_point(QCursor.pos()))
        window = canvas.window()
        if window.isVisible():
            window.raise_()
            window.activateWindow()
            canvas.setFocus()

    def _capture_is_active(self) -> bool:
        return any(window.isVisible() and window.isActiveWindow() for window in self._previews or [self])

    def hide(self) -> None:
        for preview in self._previews:
            preview.hide()
        super().hide()

    def _desktop_point(self, point: QPoint) -> QPoint:
        if self._previews:
            return point - self.geometry().topLeft()
        return self.mapFromGlobal(point)

    def _canvas_at(self, point: QPoint) -> QWidget:
        for preview in self._previews:
            if preview.canvas.viewport.contains(point):
                return preview.canvas
        return self._previews[0].canvas if self._previews else self

    def _panel_canvas(self) -> QWidget:
        return self._canvas_at(self._desktop_point(self._end))

    def _canvas_bounds(self, canvas: QWidget) -> QRect:
        return canvas.viewport if isinstance(canvas, _PreviewCanvas) else self.rect()

    def _focus_canvas(self) -> None:
        canvas = self._canvas_at(self._desktop_point(QCursor.pos()))
        for preview in self._previews:
            if preview.isActiveWindow():
                canvas = preview.canvas
                break
        canvas.setFocus()

    def _update_previews(self) -> None:
        for preview in self._previews:
            preview.canvas.update()
        self.update()

    def _set_capture_cursor(self, shape: Qt.CursorShape) -> None:
        for preview in self._previews:
            preview.canvas.setCursor(shape)
        self.setCursor(shape)

    def _install_action_shortcuts(self, window: QWidget):
        from PyQt6.QtGui import QShortcut
        bindings = read_hotkeys()
        seen = set()
        for action in get_hotkey_actions():
            combo = normalize_combo(bindings.get(action.id, ""))
            if action.scope != "screenshot" or not combo or combo in seen:
                continue
            seen.add(combo)
            shortcut = QShortcut(QKeySequence(combo.replace("win+", "Meta+")), window)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(lambda key=action.id: self.trigger_shortcut(key))
            self._action_shortcuts.append(shortcut)

    def trigger_shortcut(self, action: str) -> bool:
        """Screenshot operations are local to a visible, selected capture region."""
        if (not self._capture_is_active()
                or self._state != "SELECTED" or not self._has_selection()
                or self._text_editor is not None or self._draft_annotation is not None):
            return False
        if action not in {a.id for a in get_hotkey_actions() if a.scope == "screenshot"}:
            return False
        self._on_action(action.split(":", 1)[1])
        return True

    # ── Window ─────────────────────────────────────────────────────────

    def _setup_window(self):
        self.setWindowFlags(CAPTURE_WINDOW_FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)

        screens = QApplication.screens()
        rect = QRect()
        for screen in screens:
            rect = rect.united(screen.geometry())
        self.setGeometry(rect)

    # ── Selection rects ────────────────────────────────────────────────

    def _normalized_rect(self) -> QRect:
        r = QRect(self._start, self._end).normalized()
        if r.width() < 4 and r.height() < 4:
            return QRect()
        return r

    def _normalized_rect_local(self) -> QRect:
        r = QRect(
            self._desktop_point(self._start),
            self._desktop_point(self._end),
        ).normalized()
        if r.width() < 4 and r.height() < 4:
            return QRect()
        return r

    def _has_selection(self) -> bool:
        return self._normalized_rect().isValid()

    def _edge_at(self, pos: QPoint) -> str:
        """Return which resize edge/corner *pos* (local coords) is near, or ''."""
        r = self._normalized_rect_local()
        if not r.isValid():
            return ""
        m = RESIZE_MARGIN
        x, y = pos.x(), pos.y()
        on_left   = abs(x - r.left())   <= m
        on_right  = abs(x - r.right())  <= m
        on_top    = abs(y - r.top())    <= m
        on_bottom = abs(y - r.bottom()) <= m
        in_x = r.left() - m <= x <= r.right()  + m
        in_y = r.top()  - m <= y <= r.bottom() + m

        if on_top    and on_left:  return "NW"
        if on_top    and on_right: return "NE"
        if on_bottom and on_left:  return "SW"
        if on_bottom and on_right: return "SE"
        if on_top    and in_x:     return "N"
        if on_bottom and in_x:     return "S"
        if on_left   and in_y:     return "W"
        if on_right  and in_y:     return "E"
        return ""

    _EDGE_CURSORS = {
        "N":  Qt.CursorShape.SizeVerCursor,
        "S":  Qt.CursorShape.SizeVerCursor,
        "W":  Qt.CursorShape.SizeHorCursor,
        "E":  Qt.CursorShape.SizeHorCursor,
        "NW": Qt.CursorShape.SizeFDiagCursor,
        "SE": Qt.CursorShape.SizeFDiagCursor,
        "NE": Qt.CursorShape.SizeBDiagCursor,
        "SW": Qt.CursorShape.SizeBDiagCursor,
    }

    def _set_resize_cursor(self, shape: Qt.CursorShape):
        if self._resize_cursor_shape is None:
            QApplication.setOverrideCursor(shape)
        elif shape != self._resize_cursor_shape:
            QApplication.changeOverrideCursor(shape)
        self._resize_cursor_shape = shape

    def _clear_resize_cursor(self):
        if self._resize_cursor_shape is not None:
            QApplication.restoreOverrideCursor()
            self._resize_cursor_shape = None

    def _update_hover_cursor(self, pos: QPoint) -> None:
        if self._is_on_panel(pos):
            self._clear_resize_cursor()
            self._set_capture_cursor(Qt.CursorShape.ArrowCursor)
            return
        if self._state == "SELECTED":
            edge = self._edge_at(pos) if self._draft_annotation is None else ""
            if edge:
                self._set_resize_cursor(self._EDGE_CURSORS[edge])
                return
            self._clear_resize_cursor()
            inside = self._normalized_rect_local().contains(pos)
            self._set_capture_cursor(
                Qt.CursorShape.CrossCursor if inside else Qt.CursorShape.ArrowCursor
            )

    # ── Screen capture ─────────────────────────────────────────────────

    def _capture_frozen(self):
        """Grab the whole virtual desktop once, before the overlay is shown.

        This still image becomes the overlay background and the source every
        action crops from — nothing is re-grabbed from the live screen, so the
        result always matches what the user framed.
        """
        self._frozen = self._grab_rect(self.geometry())
        self._ensure_dimmed_cache()

    def _ensure_dimmed_cache(self) -> bool:
        """Build the pre-dimmed desktop bitmap once per frozen snapshot."""
        if self._frozen.isNull():
            self._frozen_dimmed = QPixmap()
            self._dimmed_source_key = None
            return False
        key = int(self._frozen.cacheKey())
        if not self._frozen_dimmed.isNull() and self._dimmed_source_key == key:
            return True
        dpr = self._frozen.devicePixelRatio() or 1.0
        dimmed = QPixmap(self._frozen.size())
        dimmed.setDevicePixelRatio(dpr)
        dimmed.fill(Qt.GlobalColor.transparent)
        painter = QPainter(dimmed)
        painter.drawPixmap(0, 0, self._frozen)
        logical = QRectF(0.0, 0.0, self._frozen.width() / dpr, self._frozen.height() / dpr)
        painter.fillRect(logical, QColor(0, 0, 0, OVERLAY_ALPHA))
        painter.end()
        self._frozen_dimmed = dimmed
        self._dimmed_source_key = key
        return True

    def _crop_frozen(self, rect: QRect) -> QPixmap:
        """Crop *rect* (global coords) out of the frozen desktop snapshot."""
        if self._frozen.isNull():
            # Fallback: no snapshot (shouldn't happen) → live grab.
            return self._grab_rect(rect)
        dpr = self._frozen.devicePixelRatio()
        origin = self.geometry().topLeft()
        # Map the global rect into frozen-pixmap device pixels.
        src = QRect(
            round((rect.x() - origin.x()) * dpr),
            round((rect.y() - origin.y()) * dpr),
            round(rect.width() * dpr),
            round(rect.height() * dpr),
        )
        # Convert to QImage before cropping to match the paste path encoding
        # and avoid GPU-specific metadata that may confuse vision APIs.
        image = self._frozen.toImage()
        cropped_image = image.copy(src)
        # Convert back to QPixmap for display (keeps interface unchanged)
        piece = QPixmap.fromImage(cropped_image)
        piece.setDevicePixelRatio(dpr)
        return piece

    def _grab_rect(self, rect: QRect) -> QPixmap:
        """Capture at native device-pixel resolution for maximum quality."""
        # Use the highest DPR among screens intersecting the rect
        dpr = max(
            (s.devicePixelRatio() for s in QApplication.screens()
             if s.geometry().intersects(rect)),
            default=1.0,
        )
        dpr = max(dpr, 1.0)

        # Allocate at device-pixel size — ceil ensures logical size rounds back to rect
        import math
        pw = max(1, math.ceil(rect.width() * dpr))
        ph = max(1, math.ceil(rect.height() * dpr))
        screens = QApplication.screens()
        # Fast path: one screen fully covers the requested rect. The grabbed
        # pixmap already has the right device-pixel size, so return it without
        # allocating and copying a second full-screen bitmap.
        intersections = []
        for screen in screens:
            sg = screen.geometry()
            intersection = sg.intersected(rect)
            if intersection.isValid():
                intersections.append((screen, sg, intersection))
        if len(intersections) == 1 and intersections[0][2] == rect:
            screen, sg, intersection = intersections[0]
            piece = screen.grabWindow(
                0,
                intersection.x() - sg.x(),
                intersection.y() - sg.y(),
                intersection.width(),
                intersection.height(),
            )
            if (
                not piece.isNull()
                and piece.width() == pw
                and piece.height() == ph
            ):
                if piece.devicePixelRatio() != dpr:
                    piece.setDevicePixelRatio(dpr)
                return piece

        result = QPixmap(pw, ph)
        result.setDevicePixelRatio(dpr)
        result.fill(Qt.GlobalColor.transparent)
        painter = QPainter(result)

        for screen in screens:
            sg = screen.geometry()
            intersection = sg.intersected(rect)
            if not intersection.isValid():
                continue
            piece = screen.grabWindow(
                0,
                intersection.x() - sg.x(),
                intersection.y() - sg.y(),
                intersection.width(),
                intersection.height(),
            )
            # drawPixmap uses logical coords; QPainter maps to device pixels
            # automatically via the result pixmap's devicePixelRatio
            painter.drawPixmap(
                QRect(
                    intersection.x() - rect.x(),
                    intersection.y() - rect.y(),
                    intersection.width(),
                    intersection.height(),
                ),
                piece,
            )

        painter.end()
        return result

    # ── Toolbar ────────────────────────────────────────────────────────

    def _show_toolbar(self):
        if self._toolbar:
            return

        self._hide_ocr_panel()
        self._toolbar = QFrame(self._panel_canvas())
        self._toolbar.setCursor(Qt.CursorShape.ArrowCursor)
        self._toolbar.setObjectName("snipToolbar")
        self._toolbar.setStyleSheet(self._toolbar_qss)
        self._toolbar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

        root = QHBoxLayout(self._toolbar)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        accent = QFrame(self._toolbar)
        accent.setObjectName("snipToolbarAccent")
        accent.setFixedWidth(12)
        root.addWidget(accent)

        main_row = QHBoxLayout()
        main_row.setContentsMargins(3, 2, 4, 2)
        main_row.setSpacing(1)
        root.addLayout(main_row)

        self._shape_button = self._make_tool_button("shape", t("screenshot.tool.shape"))
        self._shape_button.setObjectName("snipShapeButton")
        self._shape_button.setCheckable(True)
        self._shape_button.clicked.connect(lambda: self._on_tool_clicked(self._shape_tool))
        main_row.addWidget(self._shape_button)

        tool_specs = (
            (ScreenshotTool.ARROW, t("screenshot.tool.arrow"), "A"),
            (ScreenshotTool.PEN, t("screenshot.tool.pen"), "P"),
            (ScreenshotTool.HIGHLIGHTER, t("screenshot.tool.highlighter"), "H"),
            (ScreenshotTool.TEXT, t("screenshot.tool.text"), "T"),
            (ScreenshotTool.NUMBER, t("screenshot.tool.number"), "N"),
        )
        for tool, label, shortcut in tool_specs:
            btn = self._make_tool_button(
                tool.value,
                f"{label} ({shortcut})",
            )
            btn.setCheckable(True)
            btn.clicked.connect(
                lambda _checked=False, current=tool: self._on_tool_clicked(current)
            )
            self._tool_buttons[tool] = btn
            main_row.addWidget(btn)

        main_row.addWidget(self._separator())

        ocr_btn = self._make_tool_button(
            "ocr",
            t("screenshot.localOcrTooltip"),
        )
        ocr_btn.clicked.connect(lambda: self._on_action("ocr"))
        main_row.addWidget(ocr_btn)

        select_text_btn = self._make_tool_button(
            "text_select",
            t("screenshot.selectText.tooltip"),
        )
        select_text_btn.clicked.connect(lambda: self._on_action("select_text"))
        main_row.addWidget(select_text_btn)

        ai_btn = self._make_tool_button(
            "ai",
            t("screenshot.aiTooltip"),
            text=t("screenshot.ai"),
            text_beside=True,
        )
        ai_menu = QMenu(ai_btn)
        ai_menu.setObjectName("snipAiMenu")
        ai_menu.setStyleSheet(style.menu_stylesheet(_SNIP_CHROME, "QMenu#snipAiMenu"))
        from app.ui.vision_actions import VISION_ACTIONS

        for action in VISION_ACTIONS:
            item = QAction(
                self._toolbar_icon("ai"),
                action.label,
                ai_menu,
            )
            item.triggered.connect(
                lambda _checked=False, action_id=action.action_id: self._on_action(
                    action_id
                )
            )
            ai_menu.addAction(item)
        ai_btn.setMenu(ai_menu)
        ai_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        main_row.addWidget(ai_btn)

        main_row.addWidget(self._separator())

        self._undo_btn = self._make_tool_button(
            "undo",
            f"{t('screenshot.tool.undo')} (Ctrl+Z)",
        )
        self._undo_btn.clicked.connect(self._undo_annotation)
        main_row.addWidget(self._undo_btn)
        self._redo_btn = self._make_tool_button(
            "redo",
            f"{t('screenshot.tool.redo')} (Ctrl+Y)",
        )
        self._redo_btn.clicked.connect(self._redo_annotation)
        main_row.addWidget(self._redo_btn)
        self._update_history_buttons()

        main_row.addWidget(self._separator())

        for action, icon, label in (
            ("pin", "pin", t("screenshot.pin")),
            ("copy", "copy", t("screenshot.copy")),
            ("save", "save", t("screenshot.save")),
            ("cancel", "close", t("screenshot.cancel")),
        ):
            btn = self._make_tool_button(icon, label)
            btn.clicked.connect(
                lambda _checked=False, current=action: self._on_action(current)
            )
            main_row.addWidget(btn)

        self._property_bar = QFrame(self._toolbar.parentWidget())
        self._property_bar.setCursor(Qt.CursorShape.ArrowCursor)
        self._property_bar.setObjectName("snipProperties")
        self._property_bar.setStyleSheet(self._toolbar_qss)
        self._property_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        property_row = QHBoxLayout(self._property_bar)
        property_row.setContentsMargins(7, 4, 7, 4)
        property_row.setSpacing(5)
        for tool, shortcut in zip(_SHAPE_TOOLS, ("R", "O"), strict=True):
            label = t(f"screenshot.tool.{tool.value}")
            btn = QToolButton(self._property_bar)
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setFixedSize(30, 30)
            btn.setToolTip(f"{label} ({shortcut})")
            btn.setAccessibleName(label)
            btn.setIcon(self._toolbar_icon(tool.value))
            btn.setIconSize(QSize(24, 24))
            btn.clicked.connect(
                lambda _checked=False, current=tool: self._on_tool_clicked(current, toggle=False)
            )
            self._shape_buttons[tool] = btn
            property_row.addWidget(btn)
        self._shape_separator = self._separator(self._property_bar)
        property_row.addWidget(self._shape_separator)
        for color in ANNOTATION_COLORS:
            btn = QToolButton(self._property_bar)
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setFixedSize(30, 30)
            btn.setToolTip(t("screenshot.tool.color", value=color))
            btn.setIcon(self._color_icon(color))
            btn.setIconSize(QSize(22, 22))
            btn.clicked.connect(
                lambda _checked=False, value=color: self._set_annotation_color(value)
            )
            self._color_buttons[color] = btn
            property_row.addWidget(btn)

        property_row.addWidget(self._separator(self._property_bar))
        for width in ANNOTATION_WIDTHS:
            btn = QToolButton(self._property_bar)
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setFixedSize(30, 30)
            btn.setToolTip(t("screenshot.tool.width", value=f"{width:g}"))
            btn.setIcon(self._width_icon(width))
            btn.setIconSize(QSize(20, 20))
            btn.clicked.connect(
                lambda _checked=False, value=width: self._set_annotation_width(value)
            )
            self._width_buttons[width] = btn
            property_row.addWidget(btn)

        self._font_size_label = QLabel(
            t("screenshot.tool.fontSize"),
            self._property_bar,
        )
        property_row.addWidget(self._font_size_label)
        self._font_size_spin = QSpinBox(self._property_bar)
        self._font_size_spin.setRange(10, 72)
        self._font_size_spin.setValue(self._annotation_font_size)
        self._font_size_spin.setFixedWidth(58)
        self._font_size_spin.valueChanged.connect(self._set_annotation_font_size)
        property_row.addWidget(self._font_size_spin)
        property_row.addStretch()
        self._property_bar.hide()
        self._property_bar.installEventFilter(self)
        self._update_annotation_property_buttons()

        self._resize_toolbar()
        self._toolbar.installEventFilter(self)
        self._toolbar.show()
        self._toolbar.raise_()
        QTimer.singleShot(0, self._position_toolbar)

    def _make_tool_button(
        self,
        icon_name: str,
        tooltip: str,
        *,
        text: str = "",
        text_beside: bool = False,
    ) -> QToolButton:
        button = QToolButton(self._toolbar)
        button.setIcon(self._toolbar_icon(icon_name))
        button.setIconSize(QSize(TOOLBAR_ICON_SIZE, TOOLBAR_ICON_SIZE))
        button.setToolTip(tooltip)
        button.setAccessibleName(tooltip)
        button.setAutoRaise(True)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if text_beside:
            button.setText(text)
            button.setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            )
            button.setMinimumWidth(50)
            button.setFixedHeight(30)
        else:
            button.setFixedSize(30, 30)
        return button

    _toolbar_icon = staticmethod(toolbar_icon)

    @staticmethod
    def _color_icon(color: str) -> QIcon:
        pixmap = QPixmap(22, 22)
        pixmap.fill(Qt.GlobalColor.transparent)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(255, 255, 255, 190), 1.0))
        p.setBrush(QColor(color))
        p.drawRect(1, 1, 20, 20)
        p.end()
        return QIcon(pixmap)

    @staticmethod
    def _width_icon(width: float) -> QIcon:
        pixmap = QPixmap(20, 20)
        pixmap.fill(Qt.GlobalColor.transparent)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#F5F5F5"), max(1.0, width)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPoint(4, 10), QPoint(16, 10))
        p.end()
        return QIcon(pixmap)

    def _separator(self, parent: QWidget | None = None) -> QFrame:
        line = QFrame(parent or self._toolbar)
        line.setFrameShape(QFrame.Shape.VLine)
        line.setFixedWidth(1)
        line.setStyleSheet(
            "border: none; background: rgba(255,255,255,0.18);"
        )
        return line

    def _resize_toolbar(self) -> None:
        if self._toolbar is None:
            return
        hint = self._toolbar.sizeHint()
        self._toolbar.setFixedSize(
            max(hint.width(), 200),
            hint.height(),
        )
        if self._property_bar is not None:
            self._property_bar.adjustSize()

    def _on_tool_clicked(self, tool: ScreenshotTool, *, toggle: bool = True) -> None:
        if toggle and self._active_tool is tool:
            self._deactivate_tool()
            return
        self._finish_text_edit()
        self._guide_fade.stop()
        self._set_guide_opacity(0.0)
        self._active_tool = tool
        if tool in _SHAPE_TOOLS:
            self._shape_tool = tool
        for current, button in self._tool_buttons.items():
            button.setChecked(current is tool)
        if self._property_bar is not None:
            self._property_bar.show()
        self._update_annotation_property_buttons()
        self._resize_toolbar()
        self._update_hover_cursor(self._desktop_point(QCursor.pos()))
        self._update_previews()
        QTimer.singleShot(0, self._position_toolbar)

    def _deactivate_tool(self) -> None:
        self._finish_text_edit()
        self._active_tool = None
        self._draft_annotation = None
        for button in self._tool_buttons.values():
            button.setChecked(False)
        self._update_shape_buttons()
        if self._property_bar is not None:
            self._property_bar.hide()
        self._resize_toolbar()
        self._update_hover_cursor(self._desktop_point(QCursor.pos()))
        self._update_previews()
        QTimer.singleShot(0, self._position_toolbar)

    def _update_shape_buttons(self) -> None:
        show_shapes = self._active_tool in _SHAPE_TOOLS
        if self._shape_button is not None:
            self._shape_button.setChecked(show_shapes)
        for tool, button in self._shape_buttons.items():
            button.setVisible(show_shapes)
            button.setChecked(self._active_tool is tool)
        if self._shape_separator is not None:
            self._shape_separator.setVisible(show_shapes)

    def _update_annotation_property_buttons(self) -> None:
        self._update_shape_buttons()
        for color, button in self._color_buttons.items():
            button.setChecked(
                QColor(color).rgb() == self._annotation_color.rgb()
            )
            button.setStyleSheet(
                "QToolButton { border: 1px solid rgba(255,255,255,0.25);"
                " border-radius: 3px; }"
                "QToolButton:checked { border: 2px solid #FFFFFF;"
                " background: rgba(255,255,255,0.12); }"
            )
        for width, button in self._width_buttons.items():
            button.setChecked(abs(width - self._annotation_width) < 0.01)
            button.setStyleSheet(
                "QToolButton { border: 1px solid transparent;"
                " border-radius: 3px; }"
                "QToolButton:checked { border: 1px solid #FFFFFF;"
                " background: rgba(255,255,255,0.18); }"
            )
        is_text = self._active_tool is ScreenshotTool.TEXT
        if self._font_size_label is not None:
            self._font_size_label.setVisible(is_text)
        if self._font_size_spin is not None:
            self._font_size_spin.setVisible(is_text)

    def _set_annotation_color(self, color: str) -> None:
        self._annotation_color = QColor(color)
        self._update_annotation_property_buttons()

    def _set_annotation_width(self, width: float) -> None:
        self._annotation_width = width
        self._update_annotation_property_buttons()

    def _set_annotation_font_size(self, size: int) -> None:
        self._annotation_font_size = size

    def _undo_annotation(self) -> None:
        if not self._annotations:
            return
        self._redo_annotations.append(self._annotations.pop())
        self._update_history_buttons()
        self._update_previews()

    def _redo_annotation(self) -> None:
        if not self._redo_annotations:
            return
        self._annotations.append(self._redo_annotations.pop())
        self._update_history_buttons()
        self._update_previews()

    def _update_history_buttons(self) -> None:
        if self._undo_btn is not None:
            self._undo_btn.setEnabled(bool(self._annotations))
        if self._redo_btn is not None:
            self._redo_btn.setEnabled(bool(self._redo_annotations))

    def _local_annotation_point(self, pos: QPoint) -> QPoint | None:
        rect = self._normalized_rect_local()
        if not rect.isValid() or not rect.contains(pos):
            return None
        return QPoint(pos.x() - rect.left(), pos.y() - rect.top())

    def _begin_annotation(self, pos: QPoint) -> None:
        tool = self._active_tool
        if tool is None:
            return
        local = self._local_annotation_point(pos)
        if local is None:
            return

        if tool is ScreenshotTool.TEXT:
            self._begin_text_edit(pos, local)
            return
        if tool is ScreenshotTool.NUMBER:
            self._annotations.append(
                ScreenshotAnnotation(
                    tool=tool,
                    points=[local],
                    color=QColor(self._annotation_color),
                    width=self._annotation_width,
                    text=str(self._next_number),
                )
            )
            self._next_number += 1
            self._redo_annotations.clear()
            self._update_history_buttons()
            self._update_previews()
            return

        self._draft_annotation = ScreenshotAnnotation(
            tool=tool,
            points=[local, QPoint(local)],
            color=QColor(self._annotation_color),
            width=self._annotation_width,
            font_size=self._annotation_font_size,
        )

    def _update_annotation_drag(self, pos: QPoint) -> None:
        draft = self._draft_annotation
        if draft is None:
            return
        local = self._local_annotation_point(pos)
        if local is None:
            rect = self._normalized_rect_local()
            local = QPoint(
                min(max(pos.x(), rect.left()), rect.right()) - rect.left(),
                min(max(pos.y(), rect.top()), rect.bottom()) - rect.top(),
            )
        if draft.tool in (ScreenshotTool.PEN, ScreenshotTool.HIGHLIGHTER):
            if draft.points[-1] != local:
                draft.points.append(local)
        else:
            draft.points[-1] = local
        self._update_previews()

    def _finish_annotation_drag(self) -> None:
        draft = self._draft_annotation
        self._draft_annotation = None
        if draft is None:
            return
        if draft.tool in (ScreenshotTool.RECTANGLE, ScreenshotTool.ELLIPSE):
            rect = QRect(draft.points[0], draft.points[-1]).normalized()
            valid = rect.width() >= 3 and rect.height() >= 3
        else:
            start = draft.points[0]
            end = draft.points[-1]
            valid = abs(start.x() - end.x()) + abs(start.y() - end.y()) >= 3
        if valid:
            self._annotations.append(draft)
            self._redo_annotations.clear()
            self._update_history_buttons()
        self._update_previews()

    def _begin_text_edit(self, pos: QPoint, local: QPoint) -> None:
        self._finish_text_edit()
        canvas = self._canvas_at(pos)
        bounds = self._canvas_bounds(canvas)
        editor = QLineEdit(canvas)
        editor.setObjectName("annotationTextEditor")
        editor.setPlaceholderText(t("screenshot.tool.textPlaceholder"))
        editor.setStyleSheet(
            "QLineEdit { color: white; background: rgba(30,30,30,0.94);"
            " border: 1px solid #A0A0A0; border-radius: 4px;"
            " padding: 3px 6px; font-size: 14px; }"
        )
        width = min(260, max(120, bounds.right() - pos.x() - 7))
        editor.setFixedSize(width, 32)
        x = min(pos.x(), bounds.right() + 1 - width - 4)
        y = min(max(bounds.top(), pos.y()), bounds.bottom() + 1 - 36)
        editor.move(x, y)
        self._text_editor = editor
        self._text_editor_pos = local
        editor.returnPressed.connect(self._finish_text_edit)
        editor.editingFinished.connect(self._finish_text_edit)
        editor.show()
        editor.setFocus()

    def _finish_text_edit(self) -> None:
        editor = self._text_editor
        if editor is None:
            return
        self._text_editor = None
        text = editor.text().strip()
        editor.hide()
        editor.deleteLater()
        if not text:
            return
        self._annotations.append(
            ScreenshotAnnotation(
                tool=ScreenshotTool.TEXT,
                points=[QPoint(self._text_editor_pos)],
                color=QColor(self._annotation_color),
                width=self._annotation_width,
                text=text,
                font_size=self._annotation_font_size,
            )
        )
        self._redo_annotations.clear()
        self._update_history_buttons()
        self._update_previews()

    def _annotated_crop(self, rect: QRect) -> QPixmap:
        """Crop the frozen image and bake annotations into physical pixels."""
        pixmap = self._crop_frozen(rect)
        if not self._annotations or pixmap.isNull():
            return pixmap
        image = pixmap.toImage()
        p = QPainter(image)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        sx = image.width() / max(1, rect.width())
        sy = image.height() / max(1, rect.height())
        p.scale(sx, sy)
        for annotation in self._annotations:
            annotation.draw(p)
        p.end()
        result = QPixmap.fromImage(image)
        result.setDevicePixelRatio(pixmap.devicePixelRatio())
        return result

    def _position_toolbar(self):
        self._position_panel(self._toolbar)
        if self._property_bar is None or not self._property_bar.isVisible():
            return
        toolbar = self._toolbar.geometry() if self._toolbar else QRect()
        selection = self._normalized_rect_local()
        gap = 6
        property_height = self._property_bar.height()
        if selection.isValid() and toolbar.top() >= selection.bottom():
            y = toolbar.bottom() + gap
        else:
            y = toolbar.top() - property_height - gap
        bounds = self._canvas_bounds(self._property_bar.parentWidget())
        right = bounds.right() + 1 - self._property_bar.width() - gap
        x = max(bounds.left() + gap, min(toolbar.left(), right))
        self._property_bar.move(x, max(bounds.top() + gap, y))
        self._property_bar.raise_()

    def _position_panel(self, panel: QFrame | None):
        """Position *panel* near the selection, preferring below."""
        r = self._normalized_rect_local()
        if not r.isValid() or not panel:
            return
        tw = panel.width()
        th = panel.height()
        margin = 6

        bounds = self._canvas_bounds(panel.parentWidget())
        bottom = min(r.bottom(), bounds.bottom())
        y = bottom + margin
        if y + th > bounds.bottom() + 1:
            y = max(r.top(), bounds.top()) - th - margin
        if y < bounds.top():
            y = bottom + margin

        right = bounds.right() + 1 - tw - margin
        x = max(bounds.left(), min(max(bounds.left() + margin, r.left()), right))
        y = max(bounds.top(), min(y, bounds.bottom() + 1 - th - margin))
        panel.move(x, y)

    def _hide_toolbar(self):
        self._finish_text_edit()
        self._active_tool = None
        self._draft_annotation = None
        self._tool_buttons.clear()
        self._shape_button = None
        self._shape_buttons.clear()
        self._shape_separator = None
        self._color_buttons.clear()
        self._width_buttons.clear()
        self._undo_btn = None
        self._redo_btn = None
        self._font_size_label = None
        self._font_size_spin = None
        if self._property_bar:
            self._property_bar.hide()
            self._property_bar.deleteLater()
            self._property_bar = None
        if self._toolbar:
            self._toolbar.hide()
            self._toolbar.deleteLater()
            self._toolbar = None

    def _cancel_capture(self):
        """Close the screenshot overlay without requiring Esc or right-click."""
        self._clear_resize_cursor()
        self.hide()
        self.captured.emit(QPixmap(), "cancel", "", QPoint())
        self.close()

    def _on_action(self, action: str):
        self._clear_resize_cursor()
        if action == "cancel":
            self._cancel_capture()
            return

        r = self._normalized_rect()
        if not r.isValid():
            return

        if action in ("ocr", "select_text"):
            self._do_ocr(select_text=action == "select_text")
            return

        # pin / copy / save / vision:* — crop the frozen snapshot & emit.
        # vision actions carry the screenshot pixmap through to the AI path;
        # OCR (above) is a separate path that extracts text locally.
        self._finish_text_edit()
        pixmap = self._annotated_crop(r)
        self.hide()
        # Hide the topmost overlay before the synchronous consumer runs. The
        # save action opens a modal native file dialog; emitting first leaves
        # that dialog behind the fullscreen overlay while it holds focus.
        self.captured.emit(pixmap, action, "", QPoint(r.topLeft()))
        QTimer.singleShot(0, self.close)

    # ── OCR ────────────────────────────────────────────────────────────

    def _do_ocr(self, *, select_text: bool = False):
        import numpy as np
        from PyQt6 import sip

        self._clear_resize_cursor()
        self._hide_ocr_panel()
        request = self._ocr_request
        r = self._normalized_rect()
        # Crop from the frozen snapshot — no need to hide/re-grab the live screen.
        pixmap = self._crop_frozen(r)

        self._hide_toolbar()
        self._state = "OCR_SELECTING" if select_text else "OCR_EDIT"
        self._set_capture_cursor(Qt.CursorShape.ArrowCursor)
        panel_text = t(
            "screenshot.selectText.recognizing"
            if select_text else "screenshot.ocr.recognizing"
        )
        self._show_ocr_panel(panel_text, select_text=select_text)
        self._update_previews()

        img = pixmap.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
        if img.isNull():
            self._on_ocr_ready(request, None, t("screenshot.ocr.empty"))
            return
        ptr = img.constBits()
        ptr.setsize(img.sizeInBytes())
        rgba = np.frombuffer(ptr, dtype=np.uint8).reshape(img.height(), img.width(), 4)
        bgr = rgba[:, :, 2::-1].copy()

        def _worker():
            boxes = None
            try:
                if select_text:
                    engine = self._ocr_engine_service.get_engine()
                    result, _ = engine(bgr)
                    boxes = (normalize_ocr_entries(result), bgr.shape[1], bgr.shape[0])
                    text = ""
                else:
                    text = self._run_ocr_from_array(bgr)
            except Exception as exc:
                text = t("screenshot.ocr.error", error=format_ocr_error(exc))
            if not sip.isdeleted(self):
                self._ocr_done.emit(request, boxes, text)

        threading.Thread(target=_worker, daemon=True).start()

    def _run_ocr_from_array(self, bgr) -> str:
        engine = self._ocr_engine_service.get_engine()
        result, _ = engine(bgr)
        return _reconstruct_layout(result).strip() or t("screenshot.ocr.empty")

    def _on_ocr_ready(self, request: int, boxes: tuple | None, text: str):
        editor = self._ocr_edit
        if request != self._ocr_request or editor is None:
            return
        if boxes is None:
            editor.setPlainText(text)
            editor.selectAll()
            return

        entries, width, height = boxes
        self._text_boxes = map_ocr_boxes(
            entries, width, height, self._normalized_rect_local().toRectF()
        )
        self._state = "OCR_SELECT"
        self._ocr_edit.setPlaceholderText(
            t("screenshot.selectText.empty")
            if not self._text_boxes else t("screenshot.selectText.placeholder")
        )
        self._ocr_edit.clear()
        self._focus_canvas()
        self._update_previews()


    # ── OCR editor panel ───────────────────────────────────────────────

    def _show_ocr_panel(self, text: str, *, select_text: bool = False):
        if self._ocr_panel:
            return

        self._ocr_panel = QFrame(self._panel_canvas())
        self._ocr_panel.setCursor(Qt.CursorShape.ArrowCursor)
        self._ocr_panel.setObjectName("ocrPanel")
        self._ocr_panel.setStyleSheet(self._toolbar_qss)
        self._ocr_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

        root = QVBoxLayout(self._ocr_panel)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(6)

        # Header
        header = QHBoxLayout()
        title = QLabel(t(
            "screenshot.selectText.panelTitle"
            if select_text else "screenshot.ocr.panelTitle"
        ))
        title.setStyleSheet(
            f"color: {self._theme['text_secondary']}; font-size: 12px;"
            "background: transparent; border: none;"
        )
        header.addWidget(title)
        header.addStretch()

        cancel_btn = QPushButton(t("screenshot.cancel"))
        cancel_btn.setObjectName("snipCloseBtn")
        cancel_btn.setFixedSize(28, 28)
        cancel_btn.clicked.connect(self._cancel_capture)
        header.addWidget(cancel_btn)
        root.addLayout(header)

        # Text editor
        self._ocr_edit = QTextEdit()
        self._ocr_edit.setPlainText(text)
        self._ocr_edit.setReadOnly(select_text)
        self._ocr_edit.setMinimumSize(340, 120)
        self._ocr_edit.setMaximumHeight(300)
        self._ocr_edit.setStyleSheet(f"""
            QTextEdit {{
                background: {self._theme["surface_raised"]};
                color: {self._theme["text"]};
                border: 1px solid {self._theme["border_solid"]};
                border-radius: 4px;
                padding: 6px;
                font-size: 13px;
            }}
        """)
        root.addWidget(self._ocr_edit)

        # Footer: close and confirm buttons
        footer = QHBoxLayout()
        footer.addStretch()
        close_btn = QPushButton(t("common.close"))
        close_btn.setObjectName("ocrCloseBtn")
        close_btn.clicked.connect(self._cancel_capture)
        footer.addWidget(close_btn)
        confirm_btn = QPushButton(t("screenshot.ocr.copyAndClose"))
        if select_text:
            confirm_btn.setText(t("screenshot.selectText.copyAndClose"))
            confirm_btn.setEnabled(False)
            self._ocr_edit.textChanged.connect(self._update_text_copy_button)
        confirm_btn.setObjectName("ocrConfirmBtn")
        confirm_btn.clicked.connect(self._on_ocr_confirm)
        footer.addWidget(confirm_btn)
        root.addLayout(footer)
        self._ocr_confirm_btn = confirm_btn

        self._ocr_panel.adjustSize()
        sh = self._ocr_panel.sizeHint()
        self._ocr_panel.setFixedSize(max(sh.width(), 400), max(sh.height(), 200))
        self._ocr_panel.installEventFilter(self)
        self._position_panel(self._ocr_panel)
        self._ocr_panel.show()
        self._ocr_panel.raise_()
        if not select_text:
            self._ocr_edit.setFocus()
            self._ocr_edit.selectAll()

    def _update_text_copy_button(self):
        if self._ocr_edit is not None and self._ocr_confirm_btn is not None:
            self._ocr_confirm_btn.setEnabled(
                self._state == "OCR_SELECT" and bool(self._ocr_edit.toPlainText().strip())
            )

    def _on_ocr_confirm(self):
        if self._ocr_edit is None:
            return
        text = self._ocr_edit.toPlainText().strip()
        if self._state != "OCR_EDIT" and (
            self._state != "OCR_SELECT" or not text
        ):
            return
        self.hide()
        self.captured.emit(QPixmap(), "ocr", text, QPoint())
        self.close()

    def _hide_ocr_panel(self):
        if self._ocr_panel:
            self._ocr_panel.hide()
            self._ocr_panel.deleteLater()
            self._ocr_panel = None
        self._ocr_edit = None
        self._ocr_confirm_btn = None
        self._ocr_request += 1
        self._dragging_panel = False
        self._text_drag_anchor = None
        self._text_boxes.clear()
        self._text_selection.clear()

    def _is_near_text_box(self, pos: QPoint) -> bool:
        point = QPointF(pos)
        return any(
            box.bounds.adjusted(-12, -12, 12, 12).contains(point)
            for box in self._text_boxes
        )

    def _update_text_selection(self, focus: QPointF) -> None:
        if self._text_drag_anchor is None:
            return
        result = select_text_between(self._text_boxes, self._text_drag_anchor, focus)
        if result is None:
            self._text_selection = {}
            text = ""
        else:
            text, self._text_selection = result
        if self._ocr_edit is not None:
            if text != self._ocr_edit.toPlainText():
                self._ocr_edit.setPlainText(text)
            self._ocr_edit.setReadOnly(not text)
        self._update_previews()

    def _draw_text_selection(self, painter: QPainter, clip_rect: QRect) -> None:
        painter.save()
        painter.setClipRect(clip_rect)
        for index, box in enumerate(self._text_boxes):
            bounds = box.bounds
            selected = self._text_selection.get(index)
            if selected is None:
                painter.setPen(QPen(QColor(205, 205, 205, 150), 1, Qt.PenStyle.DashLine))
                painter.setBrush(QColor(205, 205, 205, 22))
                painter.drawRect(bounds)
                continue

            first, last = selected
            left = bounds.left() + bounds.width() * box.boundaries[first]
            right = bounds.left() + bounds.width() * box.boundaries[last]
            painter.fillRect(
                QRectF(left, bounds.top(), max(1.0, right - left), bounds.height()),
                QColor(205, 205, 205, 105),
            )
        painter.restore()

    # ── Paint ──────────────────────────────────────────────────────────

    def paintEvent(self, event):
        p = QPainter(self)
        self._paint_preview(p, self.rect(), event.rect())

    def _paint_preview(self, p: QPainter, viewport: QRect, clip_rect: QRect | None = None):
        if clip_rect is not None:
            p.setClipRect(clip_rect)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Draw the frozen desktop snapshot as the base layer; the dim overlay
        # and selection chrome paint on top. This is what makes the screen look
        # "locked" — selection happens against a still image, not the live screen.
        if not self._frozen.isNull():
            p.drawPixmap(QPoint(), self._frozen)

        r_local = self._normalized_rect_local()

        if self._state in ("IDLE", "OCR_EDIT", "OCR_SELECTING"):
            if self._state in ("OCR_EDIT", "OCR_SELECTING"):
                # Show a lighter overlay during OCR editing
                p.fillRect(viewport, QColor(0, 0, 0, OVERLAY_ALPHA))
                if r_local.isValid():
                    full = QPainterPath()
                    full.addRect(viewport.toRectF())
                    cutout = QPainterPath()
                    cutout.addRect(r_local.toRectF())
                    p.fillPath(full.subtracted(cutout), QColor(0, 0, 0, OVERLAY_ALPHA))
            else:
                self._paint_dimmed_base(p, viewport)
                p.setPen(QColor(255, 255, 255, 160))
                font = QFont()
                font.setPointSize(14)
                p.setFont(font)
                p.drawText(
                    viewport,
                    Qt.AlignmentFlag.AlignCenter,
                    t("screenshot.selectHint"),
                )
            return

        overlay = QColor(0, 0, 0, OVERLAY_ALPHA)
        if r_local.isValid():
            # Mask outside selection, then reveal the undimmed frozen desktop
            # inside the selection rect.
            self._paint_dimmed_base(p, viewport)
            reveal = r_local if clip_rect is None else r_local.intersected(clip_rect)
            if not reveal.isEmpty():
                p.save()
                p.setClipRect(reveal)
                if self._frozen.isNull():
                    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
                    p.fillRect(r_local, Qt.GlobalColor.transparent)
                else:
                    p.drawPixmap(QPoint(), self._frozen)
                p.restore()

            if self._state == "OCR_SELECT":
                self._draw_text_selection(p, r_local)
                return

            is_dragging = self._state == "DRAGGING"
            if self._state in ("DRAGGING", "RESIZING") or (
                self._active_tool is None and self._guide_opacity > 0
            ):
                self._draw_center_guides(p, r_local)

            p.save()
            p.setClipRect(r_local)
            p.translate(r_local.left(), r_local.top())
            for annotation in self._annotations:
                annotation.draw(p)
            if self._draft_annotation is not None:
                self._draft_annotation.draw(p)
            p.restore()

            # ── Selection border ──
            border_w = 3 if is_dragging else BORDER_WIDTH
            border_pen = QPen(SELECTION_ACCENT, border_w)
            border_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(border_pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            # Inset by half the pen width so it sits inside the selection
            off = border_w / 2.0
            p.drawRect(r_local.toRectF().adjusted(off, off, -off, -off))

            # ── Corner and edge-midpoint handles ──
            self._draw_handles(p, r_local)

            # ── Size label ──
            self._draw_size_label(p, r_local, viewport)
        else:
            self._paint_dimmed_base(p, viewport)

    def _paint_dimmed_base(self, p: QPainter, viewport: QRect) -> None:
        """Paint the frozen desktop with the dim layer already applied."""
        if self._frozen.isNull():
            p.fillRect(viewport, QColor(0, 0, 0, OVERLAY_ALPHA))
            return
        if self._ensure_dimmed_cache():
            p.drawPixmap(QPoint(), self._frozen_dimmed)
            return
        p.drawPixmap(QPoint(), self._frozen)
        p.fillRect(viewport, QColor(0, 0, 0, OVERLAY_ALPHA))

    def _set_guide_opacity(self, value: float) -> None:
        self._guide_opacity = float(value)
        self._update_previews()

    def _show_center_guides(self) -> None:
        self._guide_fade.stop()
        self._set_guide_opacity(1.0)

    def _fade_center_guides(self) -> None:
        self._guide_fade.stop()
        self._guide_fade.setStartValue(self._guide_opacity)
        self._guide_fade.setEndValue(0.0)
        self._guide_fade.start()

    def _draw_center_guides(self, p: QPainter, r: QRect):
        """Draw the full-screen dashed cross through the selection center."""
        p.save()
        color = QColor("#D0D0D0")
        color.setAlpha(round(150 * self._guide_opacity))
        pen = QPen(color, 1, Qt.PenStyle.CustomDashLine)
        pen.setDashPattern([5, 5])
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        center = r.center()
        p.drawLine(center.x(), 0, center.x(), self.height())
        p.drawLine(0, center.y(), self.width(), center.y())
        p.restore()

    def _draw_handles(self, p: QPainter, r: QRect):
        """Draw circular handles at all four corners and edge midpoints."""
        points = (
            r.topLeft(),
            QPoint(r.center().x(), r.top()),
            r.topRight(),
            QPoint(r.left(), r.center().y()),
            QPoint(r.right(), r.center().y()),
            r.bottomLeft(),
            QPoint(r.center().x(), r.bottom()),
            r.bottomRight(),
        )
        p.setPen(QPen(SELECTION_ACCENT, 2))
        p.setBrush(SELECTION_ACCENT)
        for point in points:
            p.drawEllipse(QPointF(point), HANDLE_RADIUS, HANDLE_RADIUS)

    def _draw_size_label(self, p: QPainter, r: QRect, viewport: QRect):
        if not viewport.contains(r.topLeft()):
            return
        dpr = max(1.0, self._frozen.devicePixelRatio())
        origin = self._normalized_rect().topLeft()
        label = self._format_pixel_label(origin, r, dpr)
        font = QFont()
        font.setPointSize(10)
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        fm = p.fontMetrics()
        text_w = fm.horizontalAdvance(label) + 20
        text_h = fm.height() + 12

        label_x = r.left()
        label_y = r.top() - text_h
        if label_y < viewport.top():
            label_y = r.top() + 4
        if label_x + text_w > viewport.right() + 1:
            label_x = viewport.right() + 1 - text_w - 4

        label_rect = QRect(int(label_x), int(label_y), text_w, text_h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(16, 16, 16, 242))
        p.drawRect(label_rect)
        p.setPen(QPen(QColor(255, 255, 255, 220), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(label_rect.adjusted(0, 0, -1, -1))
        p.setPen(QColor("#FFFFFF"))
        p.drawText(
            label_rect.adjusted(10, 0, -10, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            label,
        )

    @staticmethod
    def _format_pixel_label(origin: QPoint, rect: QRect, dpr: float) -> str:
        x = round(origin.x() * dpr)
        y = round(origin.y() * dpr)
        width = round(rect.width() * dpr)
        height = round(rect.height() * dpr)
        return f"{x},{y}  {width} × {height} px"

    # ── Mouse ──────────────────────────────────────────────────────────

    def eventFilter(self, obj, event):
        # The resize cursor is a *global* override (QApplication.setOverrideCursor).
        # When the pointer crosses straight from the selection edge onto the
        # toolbar/panel, the overlay stops getting mouseMove events, so the
        # override never gets cleared and the resize cursor sticks on the
        # buttons. Clear it the moment the pointer enters a panel.
        if event.type() == QEvent.Type.Enter and obj in (
            self._toolbar,
            self._property_bar,
            self._ocr_panel,
        ):
            self._clear_resize_cursor()
            self._set_capture_cursor(Qt.CursorShape.ArrowCursor)
        return super().eventFilter(obj, event)

    def _is_on_panel(self, pos) -> bool:
        for panel in (self._toolbar, self._property_bar, self._ocr_panel):
            if panel and panel.isVisible() and panel.geometry().contains(pos):
                return True
        return False

    def _is_interactive_at(self, gpos: QPoint) -> bool:
        """Return True if the widget under gpos should receive events directly."""
        w = QApplication.widgetAt(gpos)
        return w is not None and isinstance(w, (QAbstractButton, QAbstractScrollArea))

    def mousePressEvent(self, event: QMouseEvent):
        pos = event.position().toPoint()
        gpos = event.globalPosition().toPoint()

        if event.button() == Qt.MouseButton.LeftButton:
            if self._is_on_panel(pos):
                if self._ocr_panel and not self._is_interactive_at(gpos):
                    # Non-interactive area of the panel → start drag
                    self._dragging_panel = True
                    self._panel_drag_offset = pos - self._ocr_panel.pos()
                else:
                    super().mousePressEvent(event)
                return
            if self._state == "OCR_SELECTING":
                return
            if self._state == "OCR_SELECT":
                self._focus_canvas()
                if self._is_near_text_box(pos):
                    self._text_drag_anchor = event.position()
                    self._update_text_selection(event.position())
                return
            if self._state == "OCR_EDIT":
                return  # Block new selection during OCR editing

            # Check for resize handle in SELECTED state
            if self._state == "SELECTED":
                self._finish_text_edit()
                edge = self._edge_at(pos)
                if edge:
                    self._resize_edge = edge
                    self._resize_start_mouse = gpos
                    self._resize_start_rect = self._normalized_rect()
                    self._resize_annotation_snapshot = [
                        (
                            annotation,
                            [QPoint(point) for point in annotation.points],
                        )
                        for annotation in self._annotations
                    ]
                    self._state = "RESIZING"
                    self._show_center_guides()
                    self._set_resize_cursor(self._EDGE_CURSORS[edge])
                    return
                if not self._normalized_rect_local().contains(pos):
                    self._cancel_capture()
                    return
                if self._active_tool is not None:
                    self._begin_annotation(pos)
                    return
                # With no annotation tool active, clicking inside starts a new
                # selection while retaining the previous annotation history.

            self._clear_resize_cursor()
            self._hide_toolbar()
            self._hide_ocr_panel()
            if self._state == "SELECTED":
                self._annotations.clear()
                self._redo_annotations.clear()
                self._next_number = 1
                self._update_history_buttons()
            self._start = event.globalPosition().toPoint()
            self._end = self._start
            self._state = "DRAGGING"
            self._set_capture_cursor(Qt.CursorShape.CrossCursor)
            self._show_center_guides()
            self._update_previews()

        elif event.button() == Qt.MouseButton.RightButton:
            if self._is_on_panel(pos):
                # Allow context menu inside the panel (e.g. text selection)
                super().mousePressEvent(event)
                return
            self._cancel_capture()

    def mouseMoveEvent(self, event: QMouseEvent):
        if self._draft_annotation is not None:
            self._update_hover_cursor(event.position().toPoint())
            self._update_annotation_drag(event.position().toPoint())
            return

        if self._dragging_panel and self._ocr_panel:
            new_pos = event.position().toPoint() - self._panel_drag_offset
            pw, ph = self._ocr_panel.width(), self._ocr_panel.height()
            bounds = self._canvas_bounds(self._ocr_panel.parentWidget())
            x = max(bounds.left(), min(new_pos.x(), bounds.right() + 1 - pw))
            y = max(bounds.top(), min(new_pos.y(), bounds.bottom() + 1 - ph))
            self._ocr_panel.move(x, y)
            return

        if self._state == "OCR_SELECT":
            if self._text_drag_anchor is not None:
                self._update_text_selection(event.position())
            cursor = (
                Qt.CursorShape.IBeamCursor
                if self._is_near_text_box(event.position().toPoint())
                else Qt.CursorShape.ArrowCursor
            )
            self._set_capture_cursor(cursor)
            return

        if self._state == "RESIZING":
            self._do_resize(event.globalPosition().toPoint())
            return

        if self._state == "DRAGGING":
            self._end = event.globalPosition().toPoint()
            self._update_previews()
            return

        # Use an arrow outside the selection and on panels, while retaining
        # crosshair and resize cursors where the capture can be edited.
        if self._state == "SELECTED":
            self._update_hover_cursor(event.position().toPoint())

    def _do_resize(self, gpos: QPoint):
        """Update _start/_end based on the active resize edge."""
        dx = gpos.x() - self._resize_start_mouse.x()
        dy = gpos.y() - self._resize_start_mouse.y()
        r = self._resize_start_rect

        # Work with the four sides of the original rect
        left   = r.left()
        top    = r.top()
        right  = r.right()
        bottom = r.bottom()

        edge = self._resize_edge
        if "W" in edge: left   = min(left + dx, right - 4)
        if "E" in edge: right  = max(right + dx, left + 4)
        if "N" in edge: top    = min(top + dy, bottom - 4)
        if "S" in edge: bottom = max(bottom + dy, top + 4)

        # Store as global coords (same coordinate space as _start/_end)
        self._start = QPoint(left, top)
        self._end   = QPoint(right, bottom)
        new_rect = QRect(self._start, self._end).normalized()
        dx = self._resize_start_rect.left() - new_rect.left()
        dy = self._resize_start_rect.top() - new_rect.top()
        for annotation, original_points in self._resize_annotation_snapshot:
            annotation.points = [
                QPoint(point.x() + dx, point.y() + dy)
                for point in original_points
            ]
        self._update_previews()
        # Reposition toolbar without recreating it
        QTimer.singleShot(0, self._position_toolbar)

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._state == "OCR_SELECT" and self._text_drag_anchor is not None:
                self._update_text_selection(event.position())
                self._text_drag_anchor = None
                return
            if self._draft_annotation is not None:
                self._finish_annotation_drag()
                return
            if self._dragging_panel:
                self._dragging_panel = False
                return
            if self._state == "RESIZING":
                self._clear_resize_cursor()
                self._state = "SELECTED"
                self._resize_edge = ""
                self._resize_annotation_snapshot = []
                self._fade_center_guides()
                self._update_hover_cursor(event.position().toPoint())
                self._update_previews()
                # Reposition toolbar after resize
                QTimer.singleShot(0, self._position_toolbar)
                return
            if self._state == "DRAGGING":
                self._end = event.globalPosition().toPoint()
                if self._has_selection():
                    self._state = "SELECTED"
                    self._fade_center_guides()
                    self._update_previews()
                    self._show_toolbar()
                    self._update_hover_cursor(event.position().toPoint())
                else:
                    # A plain left click without a drag is an explicit cancel.
                    self._cancel_capture()

    # ── Keyboard ───────────────────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent):
        if event.isAutoRepeat():
            return

        # QShortcut does not consistently receive synthetic Ctrl+Alt key
        # events on Windows' offscreen Qt platform. Match the configured
        # screenshot bindings here as a keyboard-event fallback.
        if self._state == "SELECTED":
            pressed_combo = normalize_combo(
                QKeySequence(event.keyCombination()).toString(
                    QKeySequence.SequenceFormat.PortableText
                )
            )
            bindings = read_hotkeys()
            for action in get_hotkey_actions():
                if (
                    action.scope == "screenshot"
                    and normalize_combo(bindings.get(action.id, "")) == pressed_combo
                    and self.trigger_shortcut(action.id)
                ):
                    event.accept()
                    return

        modifiers = event.modifiers()
        if (
            self._state == "OCR_SELECT"
            and event.matches(QKeySequence.StandardKey.Copy)
            and self._ocr_edit is not None
        ):
            text = self._ocr_edit.toPlainText().strip()
            if text:
                QApplication.clipboard().setText(text)
            return

        ctrl = Qt.KeyboardModifier.ControlModifier
        ctrl_shift = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
        if modifiers == ctrl_shift and event.key() == Qt.Key.Key_Z:
            self._redo_annotation()
            return
        if modifiers == ctrl:
            if event.key() == Qt.Key.Key_Z:
                self._undo_annotation()
                return
            if event.key() == Qt.Key.Key_Y:
                self._redo_annotation()
                return

        tool_shortcuts = {
            Qt.Key.Key_R: ScreenshotTool.RECTANGLE,
            Qt.Key.Key_O: ScreenshotTool.ELLIPSE,
            Qt.Key.Key_A: ScreenshotTool.ARROW,
            Qt.Key.Key_P: ScreenshotTool.PEN,
            Qt.Key.Key_H: ScreenshotTool.HIGHLIGHTER,
            Qt.Key.Key_T: ScreenshotTool.TEXT,
            Qt.Key.Key_N: ScreenshotTool.NUMBER,
        }
        if (
            self._state == "SELECTED"
            and self._toolbar is not None
            and modifiers == Qt.KeyboardModifier.NoModifier
            and event.key() in tool_shortcuts
        ):
            self._on_tool_clicked(tool_shortcuts[event.key()])
            return

        if event.key() == Qt.Key.Key_Escape:
            if self._text_editor is not None:
                self._finish_text_edit()
            elif self._active_tool is not None:
                self._deactivate_tool()
            else:
                self._cancel_capture()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self.hide()
        self._guide_fade.stop()
        self._clear_resize_cursor()
        self._ocr_request += 1
        self._hide_ocr_panel()
        for preview in self._previews:
            preview.deleteLater()
        self._previews.clear()
        # A full-desktop capture can be tens of MiB at a high-DPI setting.
        # Release it as soon as the overlay closes instead of waiting for the
        # Python wrapper and Qt's deferred deletion to happen to coincide.
        self._frozen = QPixmap()
        self._frozen_dimmed = QPixmap()
        self._dimmed_source_key = None
        self._text_boxes.clear()
        self._text_selection.clear()
        self._annotations.clear()
        self._redo_annotations.clear()
        self._draft_annotation = None
        self.closed.emit()
        super().closeEvent(event)
