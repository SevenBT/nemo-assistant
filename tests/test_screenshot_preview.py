from types import SimpleNamespace

from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QColor, QMouseEvent, QPainter, QPixmap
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
