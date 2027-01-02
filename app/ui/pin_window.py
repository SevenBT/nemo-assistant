"""
Frameless pin window — displays a screenshot pinned on top of other windows.

Features:
- Draggable from blank areas, with OCR text available for drag selection
- Resizable from all edges and corners (QApplication event filter)
- Scroll wheel adjusts size (maintains aspect ratio)
- Ctrl+scroll wheel adjusts opacity (0.3 ~ 1.0)
- Ctrl+C and right-click context menu copy selected text
- Right-click context menu: copy image / save-as / close
- Double-click to close
- Placed at the capture position, full resolution
- Blue glow only while the pin is the active window

Follows the frameless window conventions from CLAUDE.md.
"""

import ctypes
import logging
import sys
import threading
from dataclasses import replace

from PyQt6.QtCore import (
    QEvent,
    QMargins,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    QSizeF,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QImage,
    QKeyEvent,
    QKeySequence,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QRadialGradient,
    QTransform,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QMenu,
    QWidget,
)

from app.content.ocr_engine import (
    OcrEngineService,
    OcrRecognitionCancelled,
    format_ocr_error,
)
from app.i18n import t
from app.ui.screenshot_text_selection import (
    SelectableTextBox,
    map_ocr_boxes,
    normalize_ocr_entries,
    select_text_between,
)

logger = logging.getLogger(__name__)

_RESIZE_BORDER = 8
_MIN_W = 80
_MIN_H = 60
_GLOW_MARGIN = 10
_FRAME_PADDING = _GLOW_MARGIN * 2
_FRAME_MARGINS = QMargins(_GLOW_MARGIN, _GLOW_MARGIN, _GLOW_MARGIN, _GLOW_MARGIN)
_GLOW_STOPS = ((0.0, 155), (0.15, 110), (0.4, 52), (0.7, 13), (1.0, 0))
_WHEEL_ZOOM_FACTOR = 1.04
_WHEEL_ZOOM_INTERVAL_MS = 16
_WHEEL_ZOOM_FRAME_FRACTION = 0.45
_ZOOM_BADGE_MS = 650
_ZOOM_BADGE_SIZE = QSize(60, 24)
_OCR_NOTICE_MS = 1800


class PinWindow(QWidget):
    """A frameless, always-on-top window displaying a pinned screenshot."""

    closed = pyqtSignal()
    _ocr_done = pyqtSignal(object)
    _ocr_partial = pyqtSignal(object)
    _ocr_failed = pyqtSignal(str)

    def __init__(
        self,
        pixmap: QPixmap,
        pos: QPoint | None = None,
        parent=None,
        *,
        ocr_engine_service: OcrEngineService | None = None,
    ):
        super().__init__(parent)
        if pixmap.isNull():
            raise ValueError("PinWindow requires a valid pixmap")
        self._pixmap = pixmap
        self._opacity = 1.0
        self._capture_pos = QPoint(pos) if pos is not None else None
        self._ocr_engine_service = ocr_engine_service
        self._source_text_boxes: list[SelectableTextBox] = []
        self._mapped_text_boxes: list[SelectableTextBox] = []
        self._text_box_target = QRect()
        self._text_selection: dict[int, tuple[int, int]] = {}
        self._text_drag_anchor: QPointF | None = None
        self._selected_text = ""
        self._selecting_text = False
        self._selection_anchor_norm: QPointF | None = None
        self._selection_focus_norm: QPointF | None = None
        self._selection_incomplete = False
        self._ocr_notice = ""
        self._ocr_generation = 0
        self._ocr_cancel_event: threading.Event | None = None
        self._ocr_closed = False
        self._ocr_image_size = (0, 0)
        self._ocr_staged_entries: dict[int, list] = {}
        self._ocr_rows: dict[int, dict] = {}

        # Drag state — don't startSystemMove immediately; wait for threshold
        self._drag_pos = QPoint()
        self._drag_started = False

        # Resize state
        self._resize_active = False
        self._resize_edges = Qt.Edge(0)
        self._resize_start_geo = QRect()
        self._resize_start_pos = QPoint()
        self._resize_cursor_shape = None

        self._wheel_zoom_steps = 0.0
        self._zoom_width = 0.0
        self._zoom_preview_size: QSizeF | None = None
        self._wheel_zoom_timer = QTimer(self)
        self._wheel_zoom_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._wheel_zoom_timer.setInterval(_WHEEL_ZOOM_INTERVAL_MS)
        self._wheel_zoom_timer.timeout.connect(self._advance_wheel_zoom)
        self._zoom_badge_timer = QTimer(self)
        self._zoom_badge_timer.setSingleShot(True)
        self._zoom_badge_timer.setInterval(_ZOOM_BADGE_MS)
        self._zoom_badge_timer.timeout.connect(lambda: self.update(self._zoom_badge_area()))
        self._ocr_notice_timer = QTimer(self)
        self._ocr_notice_timer.setSingleShot(True)
        self._ocr_notice_timer.setInterval(_OCR_NOTICE_MS)
        self._ocr_notice_timer.timeout.connect(self._clear_ocr_notice)

        self._build_window()
        self._original_image_size = self._image_rect().size()
        self._install_resize_filter()
        self._ocr_done.connect(self._on_ocr_ready)
        self._ocr_partial.connect(self._on_ocr_partial)
        self._ocr_failed.connect(self._on_ocr_failed)
        if self._ocr_engine_service is not None:
            self._recognize_text()

    # ── Window setup ───────────────────────────────────────────────────

    def _build_window(self):
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)

        # Use logical (device-independent) pixel size so the window matches
        # the original selection exactly on HiDPI screens.
        dpr = self._pixmap.devicePixelRatio()
        pw = round(self._pixmap.width() / dpr)
        ph = round(self._pixmap.height() / dpr)

        # Cap to screen size to avoid window spilling off-screen
        sg = QApplication.primaryScreen().availableGeometry()
        available_w = max(1, sg.width() - _FRAME_PADDING)
        available_h = max(1, sg.height() - _FRAME_PADDING)
        if pw > available_w or ph > available_h:
            scale = min(available_w / pw, available_h / ph)
            pw = int(pw * scale)
            ph = int(ph * scale)

        self.setMinimumSize(_MIN_W + _FRAME_PADDING, _MIN_H + _FRAME_PADDING)
        self.resize(pw + _FRAME_PADDING, ph + _FRAME_PADDING)

        # Position at capture location or center
        if self._capture_pos is not None:
            self.move(self._capture_pos - QPoint(_GLOW_MARGIN, _GLOW_MARGIN))
        else:
            self.move(
                (sg.width() - self.width()) // 2 + sg.x(),
                (sg.height() - self.height()) // 2 + sg.y(),
            )

    # ── Paint — draw pixmap directly, no QLabel ────────────────────────

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        image_rect = self._image_rect()
        if self.isActiveWindow():
            self._draw_glow(p, QRectF(image_rect))
        p.drawPixmap(image_rect, self._pixmap)
        self._draw_text_selection(p, image_rect)
        # The bright core sits just outside the image; the pixels being pinned
        # remain intact, and only the transparent window margin carries chrome.
        if self.isActiveWindow():
            p.setPen(QPen(QColor("#398BF2"), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(image_rect).adjusted(-0.5, -0.5, 0.5, 0.5))
        self._draw_zoom_badge(p)
        self._draw_ocr_notice(p)

    @staticmethod
    def _remove_native_shadow_border(hwnd: int) -> None:
        """Suppress the Windows 11 border and rounded DWM shadow around the pin."""
        if sys.platform != "win32" or not hwnd:
            return
        try:
            dwmapi = ctypes.windll.dwmapi
            color_none = ctypes.c_uint(0xFFFFFFFE)
            dwmapi.DwmSetWindowAttribute(
                hwnd, 34, ctypes.byref(color_none), ctypes.sizeof(color_none)
            )
            corner = ctypes.c_int(1)  # DWMWCP_DONOTROUND
            dwmapi.DwmSetWindowAttribute(
                hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner)
            )
        except Exception:
            pass

    def showEvent(self, event):
        super().showEvent(event)
        if sys.platform == "win32":
            self._remove_native_shadow_border(int(self.winId()))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange:
            self.update()

    def _image_rect(self) -> QRect:
        if self._zoom_preview_size is not None:
            size = self._zoom_preview_size.toSize()
            return QRect(
                self.width() // 2 - size.width() // 2,
                self.height() // 2 - size.height() // 2,
                size.width(), size.height(),
            )
        return self.rect().adjusted(
            _GLOW_MARGIN, _GLOW_MARGIN, -_GLOW_MARGIN, -_GLOW_MARGIN
        )

    @staticmethod
    def _draw_glow(p: QPainter, rect: QRectF) -> None:
        """Continuous falloff on the sides and radial falloff at the corners."""
        left, top = rect.left(), rect.top()
        right, bottom = rect.right(), rect.bottom()
        margin = _GLOW_MARGIN

        def add_stops(gradient):
            for offset, alpha in _GLOW_STOPS:
                gradient.setColorAt(offset, QColor(51, 136, 255, alpha))
            return gradient

        for area, gradient in (
            (QRectF(left - margin, top, margin, rect.height()),
             QLinearGradient(left, top, left - margin, top)),
            (QRectF(right, top, margin, rect.height()),
             QLinearGradient(right, top, right + margin, top)),
            (QRectF(left, top - margin, rect.width(), margin),
             QLinearGradient(left, top, left, top - margin)),
            (QRectF(left, bottom, rect.width(), margin),
             QLinearGradient(left, bottom, left, bottom + margin)),
        ):
            p.fillRect(area, add_stops(gradient))
        for cx, cy, x, y in (
            (left, top, left - margin, top - margin),
            (right, top, right, top - margin),
            (left, bottom, left - margin, bottom),
            (right, bottom, right, bottom),
        ):
            gradient = add_stops(QRadialGradient(cx, cy, margin))
            p.fillRect(QRectF(x, y, margin, margin), gradient)

    def _recognize_text(self) -> None:
        """Recognize screenshot text off the UI thread for direct selection."""
        from PyQt6 import sip

        service = self._ocr_engine_service
        if service is None:
            return
        image = self._pixmap.toImage()
        if image.isNull():
            return
        width, height = image.width(), image.height()
        self._ocr_generation += 1
        generation = self._ocr_generation
        self._ocr_image_size = (width, height)
        self._ocr_staged_entries = {}
        self._ocr_rows = {}
        cancel_event = threading.Event()
        self._ocr_cancel_event = cancel_event
        recognize_staged = getattr(service, "recognize_staged", None)

        def recognize():
            try:
                import numpy as np

                rgba_image = image.convertToFormat(QImage.Format.Format_RGBA8888)
                bits = rgba_image.constBits()
                bits.setsize(rgba_image.sizeInBytes())
                rgba = np.frombuffer(bits, dtype=np.uint8).reshape(height, width, 4)
                bgr = rgba[:, :, 2::-1].copy()
                if callable(recognize_staged):
                    def on_event(payload):
                        if (
                            cancel_event.is_set()
                            or self._ocr_closed
                            or self._ocr_generation != generation
                            or sip.isdeleted(self)
                        ):
                            return
                        try:
                            self._ocr_partial.emit(payload)
                        except RuntimeError:
                            pass

                    result = recognize_staged(
                        bgr,
                        on_event=on_event,
                        cancel_event=cancel_event,
                    )
                    entries, _ = result
                else:
                    result, _ = service.get_engine()(bgr)
                    entries = result
                payload = (normalize_ocr_entries(entries), width, height)
            except OcrRecognitionCancelled:
                return
            except Exception as exc:
                logger.debug("贴图文字识别失败", exc_info=True)
                if (
                    cancel_event.is_set()
                    or self._ocr_closed
                    or self._ocr_generation != generation
                ):
                    return
                if not sip.isdeleted(self):
                    try:
                        self._ocr_failed.emit(format_ocr_error(exc))
                    except RuntimeError:
                        pass
                return
            if (
                cancel_event.is_set()
                or self._ocr_closed
                or self._ocr_generation != generation
                or sip.isdeleted(self)
            ):
                return
            try:
                self._ocr_done.emit(payload)
            except RuntimeError:
                pass

        threading.Thread(
            target=recognize,
            daemon=True,
            name="pin-screenshot-ocr",
        ).start()

    def _on_ocr_partial(self, payload) -> None:
        if self._ocr_closed or not isinstance(payload, dict):
            return
        kind = payload.get("kind")
        if kind == "det_done":
            rows = {}
            for row in payload.get("rows") or []:
                try:
                    row_id = int(row["id"])
                    bounds = tuple(float(value) for value in row["bounds"])
                except (TypeError, KeyError, ValueError):
                    continue
                if len(bounds) != 4:
                    continue
                rows[row_id] = {"bounds": bounds, "resolved": False}
            self._ocr_rows = rows
            if self._selection_anchor_norm is not None:
                self._recompute_selection()
                self.update()
            return
        if kind != "partial":
            return
        width, height = self._ocr_image_size
        if width <= 0 or height <= 0:
            return
        for row_id in payload.get("rows") or []:
            try:
                row_id = int(row_id)
            except (TypeError, ValueError):
                continue
            row = self._ocr_rows.get(row_id)
            if row is not None:
                row["resolved"] = True
        changed = False
        for record in payload.get("entries") or []:
            try:
                index = int(record["index"])
                box = record["box"]
                text = str(record["text"])
            except (KeyError, TypeError, ValueError):
                continue
            normalized = normalize_ocr_entries([[box, text]])
            if not normalized:
                continue
            if self._ocr_staged_entries.get(index) != normalized[0]:
                self._ocr_staged_entries[index] = normalized[0]
                changed = True
        if changed:
            entries = [
                self._ocr_staged_entries[index]
                for index in sorted(self._ocr_staged_entries)
            ]
            boxes = map_ocr_boxes(entries, width, height, QRectF(0, 0, 1, 1))
            self._apply_source_boxes(boxes)
        elif self._selection_anchor_norm is not None:
            self._recompute_selection()
            self.update()

    def _apply_source_boxes(self, boxes: list[SelectableTextBox]) -> None:
        self._source_text_boxes = boxes
        self._text_box_target = QRect()
        if self._selection_anchor_norm is not None:
            self._recompute_selection()
        self.update()
        self._refresh_pointer_cursor()

    def _on_ocr_ready(self, payload) -> None:
        if payload is None or self._ocr_closed:
            return
        entries, width, height = payload
        self._ocr_rows = {}
        # Keep OCR order and character boundaries stable across resizes.
        self._apply_source_boxes(
            map_ocr_boxes(entries, width, height, QRectF(0, 0, 1, 1))
        )
        if not self._source_text_boxes:
            self._show_ocr_notice(t("pin.ocrEmpty"))

    def _on_ocr_failed(self, message: str) -> None:
        if self._ocr_closed:
            return
        self._show_ocr_notice(t("pin.ocrError", error=format_ocr_error(message)))

    def _refresh_pointer_cursor(self) -> None:
        """Refresh the hover cursor at the stationary pointer after OCR."""
        if (
            not self.isVisible()
            or self._drag_started
            or self._resize_active
            or self._selecting_text
            or self._resize_cursor_shape is not None
            or QApplication.mouseButtons() & Qt.MouseButton.LeftButton
        ):
            return
        local = self.mapFromGlobal(QCursor.pos())
        if not self.rect().contains(local):
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if self._resize_edges_at(local) is not None:
            return
        self.setCursor(
            Qt.CursorShape.IBeamCursor
            if self._text_box_at(local)
            else Qt.CursorShape.ArrowCursor
        )

    @staticmethod
    def _text_transform(image: QRect) -> QTransform:
        return QTransform(image.width(), 0, 0, image.height(), image.x(), image.y())

    @property
    def _text_boxes(self) -> list[SelectableTextBox]:
        # Hit testing needs mapped boxes. Painting only needs the selected ones.
        image = self._image_rect()
        if image != self._text_box_target:
            transform = self._text_transform(image)
            self._mapped_text_boxes = [
                replace(box, bounds=transform.mapRect(box.bounds))
                for box in self._source_text_boxes
            ]
            self._text_box_target = image
        return self._mapped_text_boxes

    def _text_box_at(self, pos: QPoint) -> bool:
        point = QPointF(pos)
        return any(
            box.bounds.adjusted(-12, -12, 12, 12).contains(point)
            for box in self._text_boxes
        )

    def _widget_to_source_norm(self, point: QPointF) -> QPointF | None:
        image = self._image_rect()
        if image.width() <= 0 or image.height() <= 0:
            return None
        return QPointF(
            (point.x() - image.x()) / image.width(),
            (point.y() - image.y()) / image.height(),
        )

    def _source_norm_to_widget(self, point: QPointF) -> QPointF:
        image = self._image_rect()
        return QPointF(
            image.x() + point.x() * image.width(),
            image.y() + point.y() * image.height(),
        )

    def _pending_row_rects(self) -> list[QRectF]:
        width, height = self._ocr_image_size
        if width <= 0 or height <= 0 or not self._ocr_rows:
            return []
        image = self._image_rect()
        if image.width() <= 0 or image.height() <= 0:
            return []
        rects = []
        for row in self._ocr_rows.values():
            if row.get("resolved"):
                continue
            bounds = row.get("bounds")
            if not bounds or len(bounds) != 4:
                continue
            left, top, right, bottom = bounds
            rects.append(QRectF(
                image.x() + left / width * image.width(),
                image.y() + top / height * image.height(),
                max(0.0, (right - left) / width * image.width()),
                max(0.0, (bottom - top) / height * image.height()),
            ))
        return rects

    def _selection_crosses_pending(self, anchor: QPointF, focus: QPointF) -> bool:
        rects = self._pending_row_rects()
        if not rects:
            return False
        top, bottom = sorted((anchor.y(), focus.y()))
        return any(
            rect.bottom() >= top and rect.top() <= bottom
            for rect in rects
        )

    def _resolve_selection(self, anchor: QPointF, focus: QPointF) -> None:
        result = select_text_between(self._text_boxes, anchor, focus)
        if result is None:
            self._selected_text = ""
            self._text_selection = {}
            self._selection_incomplete = False
            return
        self._selected_text, self._text_selection = result
        self._selection_incomplete = self._selection_crosses_pending(anchor, focus)

    def _clear_text_selection(self) -> None:
        self._selected_text = ""
        self._text_selection = {}
        self._selection_anchor_norm = None
        self._selection_focus_norm = None
        self._selection_incomplete = False

    def _recompute_selection(self) -> None:
        if self._selection_anchor_norm is None or self._selection_focus_norm is None:
            self._clear_text_selection()
            return
        if not self._source_text_boxes:
            self._clear_text_selection()
            return
        anchor = self._source_norm_to_widget(self._selection_anchor_norm)
        focus = self._source_norm_to_widget(self._selection_focus_norm)
        self._resolve_selection(anchor, focus)

    def _update_text_selection(self, focus: QPointF) -> None:
        if self._text_drag_anchor is None:
            return
        self._selection_focus_norm = self._widget_to_source_norm(focus)
        if self._selection_anchor_norm is not None:
            anchor = self._source_norm_to_widget(self._selection_anchor_norm)
        else:
            anchor = self._text_drag_anchor
        self._resolve_selection(anchor, focus)
        self.update()

    def _draw_text_selection(self, painter: QPainter, image: QRect) -> None:
        if not self._text_selection:
            return
        painter.save()
        painter.setClipRect(image)
        transform = self._text_transform(image)
        for index, (first, last) in self._text_selection.items():
            box = self._source_text_boxes[index]
            bounds = transform.mapRect(box.bounds)
            left = bounds.left() + bounds.width() * box.boundaries[first]
            right = bounds.left() + bounds.width() * box.boundaries[last]
            painter.fillRect(
                QRectF(
                    left,
                    bounds.top(),
                    max(1.0, right - left),
                    bounds.height(),
                ),
                QColor(51, 136, 255, 105),
            )
        painter.restore()

    def _copy_selected_text(self) -> None:
        if self._selection_incomplete:
            self._show_ocr_notice(t("pin.ocrPendingSelection"))
            return
        if self._selected_text:
            QApplication.clipboard().setText(self._selected_text)

    # ── Drag (threshold to allow double-click) ────────────────────────

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pause_wheel_zoom()
            pos = event.position()
            self._drag_started = False
            self._drag_pos = event.globalPosition().toPoint()
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._selecting_text = self._text_box_at(pos.toPoint())
            self._text_drag_anchor = pos if self._selecting_text else None
            had_text_selection = bool(self._text_selection)
            if self._selecting_text:
                norm = self._widget_to_source_norm(pos)
                self._selection_anchor_norm = norm
                self._selection_focus_norm = norm
                self._update_text_selection(pos)
            else:
                self._clear_text_selection()
                if had_text_selection:
                    self.update()

    def mouseMoveEvent(self, event: QMouseEvent):
        if self._selecting_text and event.buttons() & Qt.MouseButton.LeftButton:
            self._update_text_selection(event.position())
            return
        if not self._drag_started and (event.buttons() & Qt.MouseButton.LeftButton):
            delta = (event.globalPosition().toPoint() - self._drag_pos).manhattanLength()
            if delta > 4:
                self._drag_started = True
                try:
                    self.windowHandle().startSystemMove()
                finally:
                    self._drag_started = False
        elif not event.buttons() & Qt.MouseButton.LeftButton:
            self.setCursor(
                Qt.CursorShape.IBeamCursor
                if self._text_box_at(event.position().toPoint())
                else Qt.CursorShape.ArrowCursor
            )

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_started = False
            if self._selecting_text:
                self._update_text_selection(event.position())
                self._text_drag_anchor = None
                self._selecting_text = False
                return

    def keyPressEvent(self, event: QKeyEvent):
        if self._selected_text and event.matches(QKeySequence.StandardKey.Copy):
            self._copy_selected_text()
            event.accept()
            return
        super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_started = False
            self.close()

    # ── Size via scroll wheel (Ctrl+wheel for opacity) ──────────────────

    def wheelEvent(self, event: QWheelEvent):
        delta = (event.angleDelta().y() or event.pixelDelta().y()) / 120.0
        if not delta:
            event.ignore()
            return

        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._opacity = max(0.3, min(1.0, self._opacity + delta * 0.05))
            self.setWindowOpacity(self._opacity)
        elif not self._resize_active and not self._selecting_text:
            self._wheel_zoom_steps += delta
            if not self._wheel_zoom_timer.isActive():
                self._wheel_zoom_timer.start()
        event.accept()

    def _advance_wheel_zoom(self) -> None:
        steps = self._wheel_zoom_steps
        self._wheel_zoom_steps = 0.0
        current_size = self._zoom_preview_size
        if current_size is None:
            current_size = QSizeF(self._image_rect().size())
            if int(self._zoom_width + 0.5) != current_size.width():
                self._zoom_width = current_size.width()

        original = self._original_image_size
        aspect = original.width() / original.height()
        if steps:
            minimum_width = max(_MIN_W, _MIN_H * aspect)
            self._zoom_width = max(minimum_width, self._zoom_width * _WHEEL_ZOOM_FACTOR ** steps)
        target_size = QSizeF(self._zoom_width, self._zoom_width / aspect)
        if self._zoom_preview_size is None and (not steps or target_size.toSize() == current_size.toSize()):
            self._wheel_zoom_timer.stop()
            return

        remaining = target_size - current_size
        if max(abs(remaining.width()), abs(remaining.height())) <= 1:
            self._finish_wheel_zoom(target_size)
            if steps:
                self._zoom_badge_timer.start()
                self.update(self._zoom_badge_area())
            return
        size = current_size + remaining * _WHEEL_ZOOM_FRAME_FRACTION

        old_frame = self._image_rect().marginsAdded(_FRAME_MARGINS)
        self._zoom_preview_size = size
        required = target_size.toSize().grownBy(_FRAME_MARGINS)
        resized = False
        if required.width() > self.width() or required.height() > self.height():
            self._resize_around_center(required.expandedTo(self.size()))
            resized = True
        if resized:
            # The native window moved/resized; paint the new preview frame
            # synchronously so the old surface is not shown at the new origin.
            self.repaint()
        else:
            new_frame = self._image_rect().marginsAdded(_FRAME_MARGINS)
            if new_frame != old_frame:
                self.update(old_frame.united(new_frame))
        if steps:
            self._zoom_badge_timer.start()
            self.update(self._zoom_badge_area())

    def _finish_wheel_zoom(self, size: QSizeF | QSize) -> None:
        """Tighten the native window once after the zoom preview settles."""
        if isinstance(size, QSizeF):
            image_size = size.toSize()
            self._zoom_width = size.width()
        else:
            image_size = size
            self._zoom_width = float(size.width())
        self._wheel_zoom_timer.stop()
        self._wheel_zoom_steps = 0.0
        self._zoom_preview_size = None
        self._resize_around_center(image_size.grownBy(_FRAME_MARGINS))
        # Resize and repaint together so Windows never presents the old
        # surface translated to the tightened window origin.
        self.repaint()

    def _pause_wheel_zoom(self) -> None:
        if self._wheel_zoom_timer.isActive():
            self._wheel_zoom_timer.stop()
            self._wheel_zoom_steps = 0.0
        if self._zoom_preview_size is not None:
            self._finish_wheel_zoom(self._zoom_preview_size)

    def _resize_around_center(self, size: QSize) -> None:
        if size == self.size():
            return
        # Use the same integer midpoint for odd and even sizes to avoid drift.
        cx = self.x() + self.width() // 2
        cy = self.y() + self.height() // 2
        width, height = size.width(), size.height()
        self.setGeometry(cx - width // 2, cy - height // 2, width, height)

    def _zoom_badge_area(self) -> QRect:
        return QRect(self._image_rect().topLeft() + QPoint(8, 8), _ZOOM_BADGE_SIZE)

    def _zoom_badge_text(self) -> str:
        if not self._zoom_badge_timer.isActive():
            return ""
        ratio = self._image_rect().width() / self._original_image_size.width()
        if ratio != 1 and round(ratio * 100) == 100:
            return f"{ratio * 100:.2f}".rstrip("0").rstrip(".") + "%"
        return f"{ratio:.0%}"

    def _draw_zoom_badge(self, painter: QPainter) -> None:
        text = self._zoom_badge_text()
        if not text:
            return
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        rect = self._zoom_badge_area()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(18, 20, 23, 225))
        painter.drawRoundedRect(rect, 5, 5)
        painter.setPen(Qt.GlobalColor.white)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def _ocr_notice_text(self) -> str:
        return self._ocr_notice if self._ocr_notice_timer.isActive() else ""

    def _show_ocr_notice(self, text: str) -> None:
        self._ocr_notice = text
        self._ocr_notice_timer.start()
        self.update()

    def _clear_ocr_notice(self) -> None:
        if not self._ocr_notice:
            return
        self._ocr_notice = ""
        self.update()

    def _draw_ocr_notice(self, painter: QPainter) -> None:
        text = self._ocr_notice_text()
        if not text:
            return
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        image = self._image_rect()
        max_width = max(80, image.width() - 16)
        elided = metrics.elidedText(
            text, Qt.TextElideMode.ElideRight, max(20, max_width - 20)
        )
        width = min(max_width, metrics.horizontalAdvance(elided) + 20)
        height = 24
        rect = QRectF(
            image.center().x() - width / 2,
            image.bottom() - height - 6,
            width,
            height,
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(18, 20, 23, 225))
        painter.drawRoundedRect(rect, 5, 5)
        painter.setPen(Qt.GlobalColor.white)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, elided)

    # ── Context menu ───────────────────────────────────────────────────

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        from app.ui.style import get_current_theme, menu_stylesheet
        menu.setStyleSheet(menu_stylesheet(get_current_theme()))
        if self._selected_text:
            menu.addAction(t("pin.copyText"), self._copy_selected_text)
            menu.addSeparator()
        menu.addAction(t("pin.copy"), self._copy_to_clipboard)
        menu.addAction(t("pin.saveAs"), self._save_as)
        menu.addSeparator()
        menu.addAction(t("pin.zoomHint"), lambda: None)  # hint
        menu.addAction(t("pin.opacityHint"), lambda: None)  # hint
        menu.addSeparator()
        menu.addAction(t("pin.close"), self.close)
        menu.exec(event.globalPos())

    def _copy_to_clipboard(self):
        QApplication.clipboard().setPixmap(self._pixmap)

    def _save_as(self):
        path, _ = QFileDialog.getSaveFileName(
            self, t("pin.saveDialogTitle"), "screenshot.png", "PNG (*.png)"
        )
        if path:
            self._pixmap.save(path, "PNG")

    # ── Resize (QApplication event filter) ─────────────────────────────

    def _resize_edges_at(self, win_pos: QPoint):
        frame = self._image_rect().marginsAdded(_FRAME_MARGINS)
        if not frame.contains(win_pos):
            return None
        x, y = win_pos.x() - frame.x(), win_pos.y() - frame.y()
        w, h = frame.width(), frame.height()
        B = _RESIZE_BORDER + _GLOW_MARGIN
        on_l = x < B
        on_r = x > w - B
        on_t = y < B
        on_b = y > h - B
        if not (on_l or on_r or on_t or on_b):
            return None
        edges = Qt.Edge(0)
        if on_l:
            edges |= Qt.Edge.LeftEdge
        if on_r:
            edges |= Qt.Edge.RightEdge
        if on_t:
            edges |= Qt.Edge.TopEdge
        if on_b:
            edges |= Qt.Edge.BottomEdge
        return edges

    @staticmethod
    def _cursor_for_edges(edges):
        L, R, T, B = (
            Qt.Edge.LeftEdge,
            Qt.Edge.RightEdge,
            Qt.Edge.TopEdge,
            Qt.Edge.BottomEdge,
        )
        has = lambda e: bool(edges & e)
        if (has(T) and has(L)) or (has(B) and has(R)):
            return Qt.CursorShape.SizeFDiagCursor
        if (has(T) and has(R)) or (has(B) and has(L)):
            return Qt.CursorShape.SizeBDiagCursor
        if has(L) or has(R):
            return Qt.CursorShape.SizeHorCursor
        return Qt.CursorShape.SizeVerCursor

    def _apply_resize_cursor(self, edges):
        shape = self._cursor_for_edges(edges)
        if self._resize_cursor_shape is None:
            QApplication.setOverrideCursor(shape)
        elif shape != self._resize_cursor_shape:
            QApplication.changeOverrideCursor(shape)
        else:
            return
        self._resize_cursor_shape = shape

    def _clear_resize_cursor(self):
        if self._resize_cursor_shape is not None:
            QApplication.restoreOverrideCursor()
            self._resize_cursor_shape = None

    def _do_manual_resize(self, global_pos: QPoint):
        geo = self._resize_start_geo
        dx = global_pos.x() - self._resize_start_pos.x()
        dy = global_pos.y() - self._resize_start_pos.y()
        x, y, w, h = geo.x(), geo.y(), geo.width(), geo.height()
        sg = QApplication.primaryScreen().availableGeometry()
        e = self._resize_edges
        nx, ny, nw, nh = x, y, w, h
        if bool(e & Qt.Edge.RightEdge):
            nw = max(self.minimumWidth(), min(sg.width(), w + dx))
        if bool(e & Qt.Edge.BottomEdge):
            nh = max(self.minimumHeight(), min(sg.height(), h + dy))
        if bool(e & Qt.Edge.LeftEdge):
            nw = max(self.minimumWidth(), min(sg.width(), w - dx))
            nx = x + w - nw
        if bool(e & Qt.Edge.TopEdge):
            nh = max(self.minimumHeight(), min(sg.height(), h - dy))
            ny = y + h - nh
        new_geometry = QRect(nx, ny, nw, nh)
        self._zoom_preview_size = None
        self._zoom_width = 0.0
        if new_geometry != self.geometry():
            self.setGeometry(new_geometry)
        else:
            self.update()

    def eventFilter(self, obj, event):
        etype = event.type()

        # 过滤器装在 QApplication 上会收到所有顶层窗口的鼠标事件。本窗口被
        # 别的窗口遮挡时，鼠标落在被遮挡的矩形区域内不应触发本窗口的 resize。
        if etype in (
            QEvent.Type.MouseMove,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonRelease,
        ):
            gpos = event.globalPosition().toPoint()
            top = QApplication.topLevelAt(gpos)
            if top is not None and top is not self and not self._resize_active:
                # 指针离开本窗口进入其它顶层窗口时，清掉可能残留的 resize
                # 覆盖光标——它是 QApplication 级全局覆盖，不清会盖住其它窗口
                # 控件自己的光标（表现为在别处停留仍显示上下/斜向箭头）。
                self._clear_resize_cursor()
                return False

        if etype == QEvent.Type.MouseMove:
            gpos = event.globalPosition().toPoint()
            if self._resize_active:
                if event.buttons() & Qt.MouseButton.LeftButton:
                    self._do_manual_resize(gpos)
                else:
                    self._resize_active = False
                return True
            local = self.mapFromGlobal(gpos)
            edges = (
                self._resize_edges_at(local)
                if self.rect().contains(local)
                else None
            )
            if edges is not None:
                self._apply_resize_cursor(edges)
            else:
                self._clear_resize_cursor()

        elif etype == QEvent.Type.MouseButtonPress:
            if event.button() == Qt.MouseButton.LeftButton:
                gpos = event.globalPosition().toPoint()
                local = self.mapFromGlobal(gpos)
                edges = (
                    self._resize_edges_at(local)
                    if self.rect().contains(local)
                    else None
                )
                if edges is not None:
                    self._pause_wheel_zoom()
                    if self._zoom_badge_timer.isActive():
                        self._zoom_badge_timer.stop()
                        self.update(self._zoom_badge_area())
                    self._resize_active = True
                    self._resize_edges = edges
                    self._resize_start_geo = self._image_rect().marginsAdded(_FRAME_MARGINS)
                    self._resize_start_geo.translate(self.geometry().topLeft())
                    self._resize_start_pos = gpos
                    self._clear_resize_cursor()
                    return True

        elif etype == QEvent.Type.MouseButtonRelease:
            if self._resize_active:
                self._resize_active = False
                return True

        return super().eventFilter(obj, event)

    def _install_resize_filter(self):
        app = QApplication.instance()
        if app:
            app.installEventFilter(self)

    # ── Cleanup ────────────────────────────────────────────────────────

    def closeEvent(self, event):
        self._ocr_closed = True
        self._ocr_generation += 1
        if self._ocr_cancel_event is not None:
            self._ocr_cancel_event.set()
            self._ocr_cancel_event = None
        self._wheel_zoom_timer.stop()
        self._zoom_badge_timer.stop()
        self._ocr_notice_timer.stop()
        self._clear_resize_cursor()
        app = QApplication.instance()
        if app:
            app.removeEventFilter(self)
        self.closed.emit()
        super().closeEvent(event)
