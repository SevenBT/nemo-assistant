"""Pin chrome must glow outside the image without altering capture pixels."""

from math import floor
import threading
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QSize, Qt
from PyQt6.QtGui import QColor, QKeyEvent, QMouseEvent, QPixmap, QWheelEvent
from PyQt6.QtWidgets import QApplication, QWidget

from app.content.ocr_engine import OcrEngineService
from app.i18n import t
from app.ui import pin_window as pin_module
from app.ui.pin_window import PinWindow
from app.ui.screenshot_controller import ScreenshotController


class _FakeClipboard:
    def __init__(self):
        self.text_value = ""

    def setText(self, text):
        self.text_value = text

    def text(self):
        return self.text_value


@pytest.fixture
def fake_clipboard(monkeypatch):
    clipboard = _FakeClipboard()
    monkeypatch.setattr(
        pin_module.QApplication,
        "clipboard",
        staticmethod(lambda: clipboard),
    )
    return clipboard


@pytest.fixture
def make_pin(qtbot):
    def create(dpr=1.0, pos=QPoint(150, 120)):
        pixmap = QPixmap(round(200 * dpr), round(120 * dpr))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(QColor("#F7EFE2"))
        window = PinWindow(pixmap, pos=pos)
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        qtbot.addWidget(window)
        return window

    return create


def test_screenshot_controller_tracks_each_pin_until_destroyed(qtbot, monkeypatch):
    monkeypatch.setattr(PinWindow, "_recognize_text", lambda self: None)
    window = QWidget()
    qtbot.addWidget(window)
    controller = ScreenshotController(window, ocr_engine_service=OcrEngineService())
    pixmap = QPixmap(200, 120)
    pixmap.fill(QColor("white"))
    controller._pin_screenshot(pixmap, QPoint(150, 120))
    controller._pin_screenshot(pixmap, QPoint(400, 120))
    first, second = controller._pin_windows
    first_id, second_id = int(first.winId()), int(second.winId())
    try:
        assert controller.is_pin_window(first_id)
        assert controller.is_pin_window(second_id)
        assert not controller.is_pin_window(int(window.winId()))
        first.close()
        qtbot.waitUntil(lambda: not controller.is_pin_window(first_id))
        assert controller.is_pin_window(second_id)
    finally:
        for pin in controller._pin_windows[:]:
            pin.close()
        qtbot.waitUntil(lambda: not controller.is_pin_window(second_id))


@pytest.mark.parametrize("dpr", [1.0, 1.5, 2.0])
@pytest.mark.parametrize("pos", [QPoint(150, 120), QPoint(0, 0)])
def test_frame_preserves_capture_position_and_logical_size(make_pin, dpr, pos):
    window = make_pin(dpr, pos)
    image_rect = window._image_rect()
    assert window.mapToGlobal(image_rect.topLeft()) == pos
    assert image_rect.width() == 200
    assert image_rect.height() == 120


@pytest.mark.parametrize("source_dpr", [1.0, 1.5, 2.0])
def test_glow_fades_to_transparency_outside_unchanged_image(make_pin, source_dpr):
    window = make_pin(source_dpr)
    window.show()
    QApplication.setActiveWindow(window)
    rendered = window.grab().toImage()
    rect = window._image_rect()
    dpr = rendered.devicePixelRatio()

    def pixel(x, y):
        # Select the physical pixel containing this logical pixel's center.
        # Rounding can cross the image boundary at the right/bottom edge.
        return rendered.pixelColor(floor((x + 0.5) * dpr), floor((y + 0.5) * dpr))

    for point in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight(), rect.center()):
        assert pixel(point.x(), point.y()) == QColor("#F7EFE2")
    y = rect.center().y()
    near = pixel(rect.left() - 2, y)
    middle = pixel(rect.left() - 4, y)
    far = pixel(rect.left() - 7, y)
    assert near.alpha() > middle.alpha() > far.alpha() >= 0
    assert near.blue() > near.red()
    assert pixel(0, 0).alpha() == 0
    assert window._pixmap.toImage().pixelColor(0, 0) == QColor("#F7EFE2")


def test_frame_disappears_on_deactivation_and_returns_on_activation(make_pin, qtbot):
    window = make_pin()
    window.show()
    QApplication.setActiveWindow(window)
    geometry = window.geometry()
    content = window._image_rect()
    active = window.grab().toImage()
    ratio = active.devicePixelRatio()
    sample = QPoint(round((content.left() - 2) * ratio), round(content.center().y() * ratio))
    assert active.pixelColor(sample).alpha() > 0

    other = QWidget()
    other.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(other)
    other.show()
    QApplication.setActiveWindow(other)
    QCoreApplication.sendEvent(window, QEvent(QEvent.Type.Enter))
    inactive = window.grab().toImage()
    assert not window.isActiveWindow()
    assert inactive.pixelColor(sample).alpha() == 0
    crop = content.toRectF()
    crop.setX(crop.x() * ratio)
    crop.setY(crop.y() * ratio)
    crop.setWidth(content.width() * ratio)
    crop.setHeight(content.height() * ratio)
    assert active.copy(crop.toRect()) == inactive.copy(crop.toRect())
    assert window.geometry() == geometry

    QApplication.setActiveWindow(window)
    assert window.grab().toImage().pixelColor(sample).alpha() > 0


def _send_wheel(window, *, angle=QPoint(), pixels=QPoint(), modifiers=Qt.KeyboardModifier.NoModifier):
    pos = window.rect().center()
    event = QWheelEvent(
        QPointF(pos), QPointF(window.mapToGlobal(pos)), pixels, angle,
        Qt.MouseButton.NoButton, modifiers, Qt.ScrollPhase.NoScrollPhase, False,
    )
    QCoreApplication.sendEvent(window, event)
    return event.isAccepted()


def test_zoom_uses_content_aspect_ratio_and_keeps_center(make_pin, qtbot):
    window = make_pin()
    original = window._image_rect()
    original_pos = window.mapToGlobal(original.topLeft())
    center = original_pos + QPoint(original.width() // 2, original.height() // 2)
    _send_wheel(window, angle=QPoint(0, 120))
    qtbot.waitUntil(lambda: window._image_rect().width() == 208)
    rect = window._image_rect()
    assert rect.height() == 125
    assert window.mapToGlobal(rect.topLeft()) + QPoint(rect.width() // 2, rect.height() // 2) == center
    assert window._resize_edges_at(rect.topLeft()) == Qt.Edge.LeftEdge | Qt.Edge.TopEdge

    _send_wheel(window, angle=QPoint(0, -120))
    qtbot.waitUntil(lambda: not window._wheel_zoom_timer.isActive())
    restored = window._image_rect()
    assert restored.size() == original.size()
    assert window.mapToGlobal(restored.topLeft()) == original_pos


def test_wheel_consumes_fractional_steps_and_coalesces_bursts(make_pin, qtbot, monkeypatch):
    window = make_pin()
    geometry_updates = []
    set_geometry = window.setGeometry

    def record_geometry(*args):
        geometry_updates.append(args)
        set_geometry(*args)

    monkeypatch.setattr(window, "setGeometry", record_geometry)
    assert not _send_wheel(window, angle=QPoint(120, 0))
    assert not _send_wheel(window)
    assert not window._wheel_zoom_timer.isActive()

    _send_wheel(window, angle=QPoint(0, 4))
    qtbot.waitUntil(lambda: not window._wheel_zoom_timer.isActive())
    assert geometry_updates == []  # A subpixel step survives integer rounding.

    geometry_updates.clear()
    _send_wheel(window, angle=QPoint(0, 4))
    _send_wheel(window, pixels=QPoint(0, 4))
    frames = []
    window._wheel_zoom_timer.timeout.connect(
        lambda: frames.append(window._image_rect().width())
    )
    assert geometry_updates == []
    qtbot.waitUntil(lambda: not window._wheel_zoom_timer.isActive())
    assert window._image_rect().size() == QSize(201, 120)
    assert window._zoom_preview_size is None
    assert window.size() == QSize(221, 140)
    assert len(frames) >= 1
    assert len(geometry_updates) <= 2  # Reserve growth and one final tighten.

    geometry_updates.clear()
    frames.clear()
    for _ in range(4):
        _send_wheel(window, angle=QPoint(0, 30))
    assert geometry_updates == []
    qtbot.waitUntil(lambda: not window._wheel_zoom_timer.isActive())
    assert window._image_rect().width() == 209
    assert window._zoom_preview_size is None
    assert window.size() == QSize(
        window._image_rect().width() + 20,
        window._image_rect().height() + 20,
    )
    assert len(frames) >= 1
    assert 1 <= len(geometry_updates) <= 2
    updates_at_end = list(geometry_updates)
    assert window._zoom_badge_text()
    qtbot.waitUntil(lambda: not window._zoom_badge_text())
    assert geometry_updates == updates_at_end

    _send_wheel(window, angle=QPoint(0, -120), modifiers=Qt.KeyboardModifier.ControlModifier)
    assert window._opacity == pytest.approx(0.95)
    assert not window._wheel_zoom_timer.isActive()
    assert geometry_updates == updates_at_end


def test_wheel_shrink_tightens_window_after_animation(make_pin, qtbot, monkeypatch):
    window = make_pin()
    original = window.geometry()
    original_center = QPoint(
        original.x() + original.width() // 2,
        original.y() + original.height() // 2,
    )
    geometry_updates = []
    set_geometry = window.setGeometry

    def record_geometry(*args):
        geometry_updates.append(args)
        set_geometry(*args)

    monkeypatch.setattr(window, "setGeometry", record_geometry)

    _send_wheel(window, angle=QPoint(0, -360))
    qtbot.waitUntil(lambda: not window._wheel_zoom_timer.isActive())

    image = window._image_rect()
    assert image.width() == 178
    assert window.size() == QSize(198, 127)
    assert geometry_updates == [(
        original_center.x() - window.width() // 2,
        original_center.y() - window.height() // 2,
        window.width(),
        window.height(),
    )]
    assert window._zoom_preview_size is None
    assert window._zoom_width == pytest.approx(177.8, abs=0.1)
    geometry = window.geometry()
    assert QPoint(
        geometry.x() + geometry.width() // 2,
        geometry.y() + geometry.height() // 2,
    ) == original_center

    assert window._zoom_badge_text()
    qtbot.waitUntil(lambda: not window._zoom_badge_text())
    assert len(geometry_updates) == 1
    geometry = window.geometry()
    assert QPoint(
        geometry.x() + geometry.width() // 2,
        geometry.y() + geometry.height() // 2,
    ) == original_center
    assert window._image_rect() == image


def test_wheel_zoom_reverse_and_repeated_tighten_keep_center(make_pin, qtbot):
    window = make_pin()
    original_geometry = window.geometry()
    original_center = QPoint(
        original_geometry.x() + original_geometry.width() // 2,
        original_geometry.y() + original_geometry.height() // 2,
    )
    _send_wheel(window, angle=QPoint(0, 360))
    qtbot.waitUntil(lambda: not window._wheel_zoom_timer.isActive())
    zoomed = window._image_rect()
    assert zoomed.width() == 225
    assert window._zoom_preview_size is None
    assert window.size() == zoomed.size() + QSize(20, 20)
    geometry = window.geometry()
    assert QPoint(
        geometry.x() + geometry.width() // 2,
        geometry.y() + geometry.height() // 2,
    ) == original_center

    _send_wheel(window, angle=QPoint(0, -360))
    qtbot.waitUntil(lambda: not window._wheel_zoom_timer.isActive())
    restored = window._image_rect()
    assert restored.size() == QSize(200, 120)
    assert window._zoom_preview_size is None
    assert window.size() == restored.size() + QSize(20, 20)
    geometry = window.geometry()
    assert QPoint(
        geometry.x() + geometry.width() // 2,
        geometry.y() + geometry.height() // 2,
    ) == original_center


def test_dragging_interrupts_wheel_zoom_and_tightens_frame(make_pin, qtbot, monkeypatch):
    class WindowHandle:
        def startSystemMove(self):
            pass

    window = make_pin()
    monkeypatch.setattr(window, "windowHandle", lambda: WindowHandle())
    original_geometry = window.geometry()
    original_center = QPoint(
        original_geometry.x() + original_geometry.width() // 2,
        original_geometry.y() + original_geometry.height() // 2,
    )
    _send_wheel(window, angle=QPoint(0, 360))
    qtbot.waitUntil(
        lambda: window._zoom_preview_size is not None
        and 200 < window._zoom_preview_size.width() < 225
    )
    window.mousePressEvent(QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(window.rect().center()),
        QPointF(window.mapToGlobal(window.rect().center())),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    ))

    assert not window._wheel_zoom_timer.isActive()
    assert window._zoom_preview_size is None
    image = window._image_rect()
    assert window.size() == image.size() + QSize(20, 20)
    geometry = window.geometry()
    assert QPoint(
        geometry.x() + geometry.width() // 2,
        geometry.y() + geometry.height() // 2,
    ) == original_center
    assert window.width() < 245


def test_pin_disables_native_shadow_hint(make_pin):
    window = make_pin()
    assert window.windowFlags() & Qt.WindowType.NoDropShadowWindowHint


def test_pin_removes_windows_native_border_and_rounding(monkeypatch):
    calls = []

    def set_attribute(hwnd, attribute, value, size):
        raw = pin_module.ctypes.cast(
            value, pin_module.ctypes.POINTER(pin_module.ctypes.c_uint)
        ).contents.value
        calls.append((hwnd, attribute, raw, size))
        return 0

    monkeypatch.setattr(pin_module.sys, "platform", "win32")
    monkeypatch.setattr(
        pin_module.ctypes,
        "windll",
        SimpleNamespace(
            dwmapi=SimpleNamespace(DwmSetWindowAttribute=set_attribute)
        ),
        raising=False,
    )

    PinWindow._remove_native_shadow_border(4321)

    assert calls == [
        (4321, 34, 0xFFFFFFFE, pin_module.ctypes.sizeof(pin_module.ctypes.c_uint)),
        (4321, 33, 1, pin_module.ctypes.sizeof(pin_module.ctypes.c_uint)),
    ]


def test_pin_ocr_empty_and_error_show_distinct_notices(qtbot):
    pixmap = QPixmap(200, 120)
    pixmap.fill(QColor("#F7EFE2"))

    empty_service = OcrEngineService(factory=lambda: (lambda _image: (None, None)))
    empty_window = PinWindow(pixmap, pos=QPoint(150, 120), ocr_engine_service=empty_service)
    empty_window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(empty_window)
    qtbot.waitUntil(lambda: bool(empty_window._ocr_notice_text()))
    assert empty_window._ocr_notice_text() == t("pin.ocrEmpty")
    assert empty_window._source_text_boxes == []
    empty_window._clear_ocr_notice()
    assert empty_window._ocr_notice_text() == ""

    def fail():
        raise RuntimeError("boom")

    failed_service = OcrEngineService(factory=fail)
    failed_window = PinWindow(pixmap, pos=QPoint(150, 120), ocr_engine_service=failed_service)
    failed_window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(failed_window)
    qtbot.waitUntil(lambda: bool(failed_window._ocr_notice_text()))
    notice = failed_window._ocr_notice_text()
    assert notice != t("pin.ocrEmpty")
    assert "boom" in notice
    assert len(notice) < 160


def test_pin_ocr_success_has_no_notice(qtbot):
    def recognize(_image):
        return [[[[10, 10], [100, 10], [100, 40], [10, 40]], "Hello", 0.99]], 0.01

    service = OcrEngineService(factory=lambda: recognize)
    pixmap = QPixmap(200, 120)
    pixmap.fill(QColor("#F7EFE2"))
    window = PinWindow(pixmap, pos=QPoint(150, 120), ocr_engine_service=service)
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: bool(window._text_boxes))
    assert window._ocr_notice_text() == ""


def test_zoom_badge_shows_current_scale_then_hides(make_pin, qtbot):
    window = make_pin(dpr=1.5)
    window.show()

    def badge_pixel():
        preview = window.grab()
        pos = window._zoom_badge_area().topLeft() + QPoint(4, 12)
        return preview.toImage().pixelColor(QPointF(pos).__mul__(preview.devicePixelRatio()).toPoint())

    original_pixel = QColor("#F7EFE2")
    assert window._zoom_badge_text() == ""
    assert badge_pixel() == original_pixel

    for angle, expected in ((-120, "96%"), (120, "100%"), (120, "104%")):
        _send_wheel(window, angle=QPoint(0, angle))
        qtbot.waitUntil(lambda: window._zoom_badge_text() == expected)
        assert badge_pixel() != original_pixel

    qtbot.waitUntil(lambda: window._zoom_badge_text() == "")
    assert badge_pixel() == original_pixel


def test_dragging_recognized_text_selects_without_moving_pin(
    qtbot, monkeypatch, fake_clipboard
):
    def recognize(_bgr):
        return [[[[20, 20], [120, 20], [120, 50], [20, 50]], "Hello", 0.99]], None

    service = OcrEngineService(factory=lambda: recognize)
    pixmap = QPixmap(200, 120)
    pixmap.fill(QColor("#F7EFE2"))
    window = PinWindow(pixmap, pos=QPoint(150, 120), ocr_engine_service=service)
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: bool(window._text_boxes))

    bounds = window._text_boxes[0].bounds
    start = QPoint(round(bounds.left() + 1), round(bounds.center().y()))
    end = QPoint(round(bounds.right() - 1), round(bounds.center().y()))
    original_geometry = window.geometry()

    def send_mouse(event_type, pos, button, buttons):
        return QCoreApplication.sendEvent(
            window,
            QMouseEvent(
                event_type,
                QPointF(pos),
                QPointF(window.mapToGlobal(pos)),
                button,
                buttons,
                Qt.KeyboardModifier.NoModifier,
            ),
        )

    send_mouse(
        QEvent.Type.MouseButtonPress,
        start,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
    )
    send_mouse(
        QEvent.Type.MouseMove,
        end,
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
    )
    send_mouse(
        QEvent.Type.MouseButtonRelease,
        end,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
    )

    assert window.geometry() == original_geometry
    assert window._selected_text == "Hello"

    window.keyPressEvent(QKeyEvent(
        QEvent.Type.KeyPress,
        Qt.Key.Key_C,
        Qt.KeyboardModifier.ControlModifier,
    ))
    assert fake_clipboard.text() == "Hello"

    _send_wheel(window, angle=QPoint(0, 120))
    qtbot.waitUntil(lambda: window._image_rect().width() == 208)
    image = window._image_rect()
    scaled_bounds = window._text_boxes[0].bounds
    assert scaled_bounds.left() == pytest.approx(image.left() + image.width() * 0.1)
    assert scaled_bounds.width() == pytest.approx(image.width() * 0.5)
    assert window._text_selection == {0: (0, 5)}

    updates = []
    original_update = window.update

    def track_update(*args):
        updates.append(True)
        return original_update(*args)

    monkeypatch.setattr(window, "update", track_update)
    blank = QPoint(170, 100)
    zoomed_geometry = window.geometry()
    send_mouse(
        QEvent.Type.MouseButtonPress,
        blank,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
    )
    assert window._text_selection == {}
    assert updates
    assert window.geometry() == zoomed_geometry


def test_dragging_blank_pin_area_still_moves_window(make_pin, monkeypatch):
    class WindowHandle:
        def __init__(self):
            self.move_started = False

        def startSystemMove(self):
            self.move_started = True

    window = make_pin()
    handle = WindowHandle()
    monkeypatch.setattr(window, "windowHandle", lambda: handle)
    start = QPoint(80, 80)
    end = QPoint(90, 80)
    window.mousePressEvent(QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(start),
        QPointF(window.mapToGlobal(start)),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    ))
    window.mouseMoveEvent(QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(end),
        QPointF(window.mapToGlobal(end)),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    ))

    assert handle.move_started


def test_wheel_enlarge_grows_once_to_target_without_reserve_overshoot(
    make_pin, qtbot, monkeypatch
):
    window = make_pin()
    original = window.geometry()
    original_center = QPoint(
        original.x() + original.width() // 2,
        original.y() + original.height() // 2,
    )
    sizes = []
    set_geometry = window.setGeometry

    def record_geometry(*args):
        if len(args) == 1:
            sizes.append(args[0].size())
        else:
            sizes.append(QSize(args[2], args[3]))
        set_geometry(*args)

    monkeypatch.setattr(window, "setGeometry", record_geometry)
    _send_wheel(window, angle=QPoint(0, 360))
    qtbot.waitUntil(lambda: not window._wheel_zoom_timer.isActive())

    image = window._image_rect()
    assert image.size() == QSize(225, 135)
    assert window.size() == image.size() + QSize(20, 20)
    assert sizes == [window.size()]
    geometry = window.geometry()
    assert QPoint(
        geometry.x() + geometry.width() // 2,
        geometry.y() + geometry.height() // 2,
    ) == original_center


def test_continuous_reverse_zoom_keeps_center_and_tightens_without_overshoot(
    make_pin, qtbot, monkeypatch
):
    window = make_pin()
    original = window.geometry()
    original_center = QPoint(
        original.x() + original.width() // 2,
        original.y() + original.height() // 2,
    )
    sizes = []
    set_geometry = window.setGeometry

    def record_geometry(*args):
        if len(args) == 1:
            sizes.append(args[0].size())
        else:
            sizes.append(QSize(args[2], args[3]))
        set_geometry(*args)

    monkeypatch.setattr(window, "setGeometry", record_geometry)
    _send_wheel(window, angle=QPoint(0, 360))
    qtbot.waitUntil(
        lambda: window._zoom_preview_size is not None
        and 200 < window._zoom_preview_size.width() < 225,
        timeout=1000,
    )
    _send_wheel(window, angle=QPoint(0, -360))
    qtbot.waitUntil(lambda: not window._wheel_zoom_timer.isActive(), timeout=3000)

    assert window._zoom_preview_size is None
    assert window._image_rect().size() == QSize(200, 120)
    assert window.size() == QSize(220, 140)
    assert sizes
    assert max(size.width() for size in sizes) <= 245
    assert sizes[-1] == QSize(220, 140)
    geometry = window.geometry()
    assert QPoint(
        geometry.x() + geometry.width() // 2,
        geometry.y() + geometry.height() // 2,
    ) == original_center


class _BlockingOcrEngine:
    def __init__(self, box=(20, 20, 120, 50)):
        self.started = threading.Event()
        self.release = threading.Event()
        self.box = box

    def __call__(self, _image):
        self.started.set()
        assert self.release.wait(5)
        left, top, right, bottom = self.box
        return [[[[left, top], [right, top], [right, bottom], [left, bottom]],
                 "Hello", 0.99]], 0.01


def _pin_with_ocr(qtbot, service, box=(20, 20, 120, 50)):
    pixmap = QPixmap(200, 120)
    pixmap.fill(QColor("#F7EFE2"))
    window = PinWindow(pixmap, pos=QPoint(150, 120), ocr_engine_service=service)
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(window)
    window.show()
    return window


@pytest.mark.parametrize("cold", [True, False])
def test_ocr_ready_refreshes_stationary_hover_cursor(qtbot, monkeypatch, cold):
    engine = _BlockingOcrEngine()
    service = OcrEngineService(factory=lambda: engine)
    if not cold:
        assert service.warm_async() is True
        qtbot.waitUntil(lambda: service.is_ready, timeout=2000)
    window = _pin_with_ocr(qtbot, service)
    hover = QPoint(60, 40)  # Maps inside the recognized 20..120 x 20..50 box.
    global_pos = window.mapToGlobal(hover)
    monkeypatch.setattr(
        pin_module, "QCursor", SimpleNamespace(pos=lambda: global_pos)
    )
    QCoreApplication.sendEvent(window, QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(hover),
        QPointF(global_pos),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    ))
    assert window.cursor().shape() == Qt.CursorShape.ArrowCursor
    assert engine.started.wait(2)
    engine.release.set()
    qtbot.waitUntil(lambda: bool(window._text_boxes), timeout=2000)
    assert window._text_box_at(hover)
    # No further mouse move was sent; OCR completion must refresh the cursor.
    assert window.cursor().shape() == Qt.CursorShape.IBeamCursor


def test_ocr_ready_cursor_skips_blank_outside_drag_resize_and_selection(
    qtbot, monkeypatch
):
    def recognize(_image):
        return [[[[20, 20], [120, 20], [120, 50], [20, 50]],
                 "Hello", 0.99]], 0.01

    service = OcrEngineService(factory=lambda: recognize)
    window = _pin_with_ocr(qtbot, service)
    qtbot.waitUntil(lambda: bool(window._text_boxes), timeout=2000)
    text_point = QPoint(60, 40)
    blank_point = QPoint(190, 115)
    outside_point = QPoint(-30, 40)

    def set_pointer(point):
        global_pos = window.mapToGlobal(point)
        monkeypatch.setattr(
            pin_module, "QCursor", SimpleNamespace(pos=lambda: global_pos)
        )

    set_pointer(blank_point)
    window.setCursor(Qt.CursorShape.IBeamCursor)
    window._refresh_pointer_cursor()
    assert window.cursor().shape() == Qt.CursorShape.ArrowCursor

    set_pointer(outside_point)
    window.setCursor(Qt.CursorShape.IBeamCursor)
    window._refresh_pointer_cursor()
    assert window.cursor().shape() == Qt.CursorShape.ArrowCursor

    set_pointer(text_point)
    window.setCursor(Qt.CursorShape.ArrowCursor)
    window._refresh_pointer_cursor()
    assert window.cursor().shape() == Qt.CursorShape.IBeamCursor

    for flag in ("_drag_started", "_resize_active", "_selecting_text"):
        setattr(window, flag, True)
        window.setCursor(Qt.CursorShape.ArrowCursor)
        window._refresh_pointer_cursor()
        assert window.cursor().shape() == Qt.CursorShape.ArrowCursor
        setattr(window, flag, False)

    monkeypatch.setattr(
        pin_module.QApplication,
        "mouseButtons",
        staticmethod(lambda: Qt.MouseButton.LeftButton),
    )
    window.setCursor(Qt.CursorShape.ArrowCursor)
    window._refresh_pointer_cursor()
    assert window.cursor().shape() == Qt.CursorShape.ArrowCursor
    monkeypatch.setattr(
        pin_module.QApplication,
        "mouseButtons",
        staticmethod(lambda: Qt.MouseButton.NoButton),
    )

    edge_engine = _BlockingOcrEngine(box=(0, 20, 120, 50))
    edge_engine.release.set()
    edge_service = OcrEngineService(factory=lambda: edge_engine)
    edge_window = _pin_with_ocr(qtbot, edge_service)
    qtbot.waitUntil(lambda: bool(edge_window._text_boxes), timeout=2000)
    edge_point = QPoint(12, 40)  # In the box and within the resize border.
    assert edge_window._resize_edges_at(edge_point) is not None
    monkeypatch.setattr(
        pin_module,
        "QCursor",
        SimpleNamespace(pos=lambda: edge_window.mapToGlobal(edge_point)),
    )
    edge_window.setCursor(Qt.CursorShape.ArrowCursor)
    edge_window._refresh_pointer_cursor()
    assert edge_window.cursor().shape() == Qt.CursorShape.ArrowCursor
    edge_window._resize_cursor_shape = Qt.CursorShape.SizeHorCursor
    edge_window.setCursor(Qt.CursorShape.ArrowCursor)
    edge_window._refresh_pointer_cursor()
    assert edge_window.cursor().shape() == Qt.CursorShape.ArrowCursor
