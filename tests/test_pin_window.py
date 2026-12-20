"""Pin chrome must glow outside the image without altering capture pixels."""

from math import floor

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QColor, QKeyEvent, QMouseEvent, QPixmap, QWheelEvent
from PyQt6.QtWidgets import QApplication, QWidget

from app.content.ocr_engine import OcrEngineService
from app.ui.pin_window import PinWindow
from app.ui.screenshot_controller import ScreenshotController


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

    _send_wheel(window, angle=QPoint(0, 4))
    _send_wheel(window, pixels=QPoint(0, 4))
    assert geometry_updates == []
    qtbot.waitUntil(lambda: len(geometry_updates) == 1)
    assert window._image_rect().width() == 201

    geometry_updates.clear()
    for _ in range(4):
        _send_wheel(window, angle=QPoint(0, 30))
    assert geometry_updates == []
    qtbot.waitUntil(lambda: not window._wheel_zoom_timer.isActive())
    assert geometry_updates == []  # The image is still inside the reserved area.
    assert window._image_rect().width() == 209
    assert window._zoom_badge_text()
    qtbot.waitUntil(lambda: not window._zoom_badge_text())
    assert geometry_updates == []

    _send_wheel(window, angle=QPoint(0, -120), modifiers=Qt.KeyboardModifier.ControlModifier)
    assert window._opacity == pytest.approx(0.95)
    assert not window._wheel_zoom_timer.isActive()
    assert geometry_updates == []


def test_wheel_shrink_keeps_window_geometry_after_badge_hides(make_pin, qtbot):
    window = make_pin()
    original = window.geometry()
    frames = []
    window._wheel_zoom_timer.timeout.connect(
        lambda: frames.append((window._image_rect(), window.geometry()))
    )

    _send_wheel(window, angle=QPoint(0, -360))
    qtbot.waitUntil(lambda: not window._wheel_zoom_timer.isActive())
    assert frames[-1][0].width() == 178
    assert any(178 < image.width() < 200 for image, _ in frames)
    assert all(geometry == original for _, geometry in frames)
    assert window._resize_edges_at(QPoint(0, 0)) is None

    assert window._zoom_badge_text()
    qtbot.waitUntil(lambda: not window._zoom_badge_text())
    assert window.geometry() == original
    assert window._image_rect() == frames[-1][0]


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


def test_dragging_recognized_text_selects_without_moving_pin(qtbot, monkeypatch):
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
    assert QApplication.clipboard().text() == "Hello"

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
