from types import SimpleNamespace

from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication

from app.content.ocr_engine import OcrEngineService
from app.ui.screenshot_overlay import ScreenshotOverlay, _ScreenPreview


def test_mixed_dpi_preview_preserves_cross_screen_crop(qtbot, monkeypatch):
    left = QRect(-1200, 0, 800, 500)
    right = QRect(0, 0, 900, 600)
    desktop = left.united(right)
    monkeypatch.setattr(
        QApplication, "screens",
        lambda: [
            SimpleNamespace(geometry=lambda: left, devicePixelRatio=lambda: 1.5),
            SimpleNamespace(geometry=lambda: right, devicePixelRatio=lambda: 1.0),
        ],
    )
    monkeypatch.setattr(_ScreenPreview, "setScreen", lambda _self, _screen: None)

    def show_preview(widget):
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        widget.show()

    monkeypatch.setattr(_ScreenPreview, "showFullScreen", show_preview)

    def capture_test_frame(overlay):
        frame = QPixmap(desktop.width() * 3 // 2, desktop.height() * 3 // 2)
        frame.setDevicePixelRatio(1.5)
        frame.fill(QColor("#205090"))
        painter = QPainter(frame)
        for screen in (left, right):
            local = screen.translated(-desktop.topLeft())
            painter.fillRect(
                QRect(local.left(), local.bottom() - 29, local.width(), 30),
                QColor("#c03020"),
            )
        painter.end()
        overlay._frozen = frame

    monkeypatch.setattr(ScreenshotOverlay, "_capture_frozen", capture_test_frame)
    overlay = ScreenshotOverlay(ocr_engine_service=OcrEngineService())
    qtbot.addWidget(overlay)
    start, end = QPoint(-1100, 200), QPoint(650, 420)
    selection = QRect(start, end).normalized()
    original_crop = overlay._crop_frozen(selection).toImage()

    overlay.show_capture()
    first, second = overlay._previews
    assert first.geometry() == left
    assert second.geometry() == right
    for preview in (first, second):
        image = preview.grab().toImage()
        middle = image.pixelColor(15, image.height() // 2)
        bottom = image.pixelColor(15, image.height() - 10)
        assert middle.blue() > middle.red()
        assert bottom.red() > bottom.blue()

    def send_mouse(event_type, global_pos, button, buttons):
        event = QMouseEvent(
            event_type, QPointF(global_pos - desktop.topLeft()), QPointF(global_pos),
            button, buttons, Qt.KeyboardModifier.NoModifier,
        )
        QCoreApplication.sendEvent(first.canvas, event)

    left_button = Qt.MouseButton.LeftButton
    no_button = Qt.MouseButton.NoButton
    send_mouse(QEvent.Type.MouseButtonPress, start, left_button, left_button)
    send_mouse(QEvent.Type.MouseMove, end, no_button, left_button)
    send_mouse(QEvent.Type.MouseButtonRelease, end, left_button, no_button)
    assert overlay._normalized_rect() == selection
    assert overlay._toolbar.parentWidget() is second.canvas
    qtbot.waitUntil(lambda: second.canvas.viewport.contains(overlay._toolbar.geometry()))

    results = []
    overlay.captured.connect(lambda image, *_: results.append(
        (image.toImage(), first.isVisible(), second.isVisible()),
    ))
    with qtbot.waitSignal(overlay.closed):
        overlay._on_action("save")
    assert results == [(original_crop, False, False)]


def test_grab_rect_reuses_single_screen_pixmap_without_copy(qtbot, monkeypatch):
    overlay = ScreenshotOverlay(ocr_engine_service=OcrEngineService())
    qtbot.addWidget(overlay)
    rect = QRect(0, 0, 200, 100)
    calls = []
    grabbed = QPixmap(300, 150)
    grabbed.fill(QColor("#00c8ff"))
    grabbed.setDevicePixelRatio(1.5)
    screen = SimpleNamespace(
        geometry=lambda: rect,
        devicePixelRatio=lambda: 1.5,
        grabWindow=lambda *args: calls.append(args) or grabbed,
    )
    monkeypatch.setattr(QApplication, "screens", lambda: [screen])

    first = overlay._grab_rect(rect)
    assert calls == [(0, 0, 0, 200, 100)]
    assert first.cacheKey() == grabbed.cacheKey()
    assert first.devicePixelRatio() == 1.5

    mismatched = QPixmap(200, 100)
    mismatched.fill(QColor("#00c8ff"))
    screen_mismatch = SimpleNamespace(
        geometry=lambda: rect,
        devicePixelRatio=lambda: 1.5,
        grabWindow=lambda *args: calls.append(args) or mismatched,
    )
    monkeypatch.setattr(QApplication, "screens", lambda: [screen_mismatch])
    copied = overlay._grab_rect(rect)
    assert copied.cacheKey() != mismatched.cacheKey()
    assert (copied.width(), copied.height()) == (300, 150)
    assert copied.devicePixelRatio() == 1.5
    assert calls[-1] == (0, 0, 0, 200, 100)
    overlay.close()


def test_overlay_dimmed_cache_reuses_and_invalidates_and_paints_only_clip(
    qtbot,
):
    overlay = ScreenshotOverlay(ocr_engine_service=OcrEngineService())
    qtbot.addWidget(overlay)
    assert overlay._guide_fade.duration() == 160
    frozen = QPixmap(40, 40)
    frozen.fill(QColor("#ffffff"))
    overlay._frozen = frozen
    assert overlay._ensure_dimmed_cache() is True
    first_cache = overlay._frozen_dimmed
    assert not first_cache.isNull()
    assert overlay._dimmed_source_key == int(frozen.cacheKey())
    assert overlay._ensure_dimmed_cache() is True
    assert overlay._frozen_dimmed is first_cache

    replacement = QPixmap(40, 40)
    replacement.fill(QColor("#ffffff"))
    overlay._frozen = replacement
    assert overlay._ensure_dimmed_cache() is True
    assert overlay._dimmed_source_key == int(replacement.cacheKey())
    assert overlay._frozen_dimmed.cacheKey() != first_cache.cacheKey()

    canvas = QImage(40, 40, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    overlay._paint_preview(painter, QRect(0, 0, 40, 40), QRect(0, 0, 20, 40))
    painter.end()
    assert canvas.pixelColor(5, 20).alpha() > 0
    assert canvas.pixelColor(35, 20).alpha() == 0
    overlay._frozen = QPixmap()
    overlay._frozen_dimmed = QPixmap()
    overlay._dimmed_source_key = None
    overlay.close()
