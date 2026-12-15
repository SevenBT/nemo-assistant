"""Screenshot text selection interaction tests."""

from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QColor, QMouseEvent, QPixmap

from app.content.ocr_engine import OcrEngineService
from app.ui.screenshot_overlay import ScreenshotOverlay


def _mouse_event(widget, event_type, pos, button, buttons):
    return QMouseEvent(
        event_type,
        QPointF(pos),
        QPointF(widget.mapToGlobal(pos)),
        button,
        buttons,
        Qt.KeyboardModifier.NoModifier,
    )


def test_dragging_over_ocr_text_updates_copy_preview(qtbot, monkeypatch):
    monkeypatch.setattr(ScreenshotOverlay, "_capture_frozen", lambda self: None)
    calls = []

    def recognize(bgr):
        calls.append((bgr.shape, bgr[0, 0].tolist()))
        return [[[[0, 0], [150, 0], [150, 30], [0, 30]], "Hello", 0.99]], None

    overlay = ScreenshotOverlay(
        ocr_engine_service=OcrEngineService(factory=lambda: recognize),
    )
    overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    overlay.setGeometry(0, 0, 1000, 700)
    qtbot.addWidget(overlay)
    overlay.show()

    overlay._start = overlay.mapToGlobal(QPoint(100, 100))
    overlay._end = overlay.mapToGlobal(QPoint(650, 400))
    overlay._frozen = QPixmap(1500, 1050)
    overlay._frozen.setDevicePixelRatio(1.5)
    overlay._frozen.fill(QColor(255, 0, 0))
    overlay._state = "SELECTED"
    overlay._show_toolbar()
    overlay._on_action("select_text")

    qtbot.waitUntil(lambda: overlay._state == "OCR_SELECT")
    assert calls == [((452, 826, 3), [0, 0, 255])]
    assert not overlay._ocr_confirm_btn.isEnabled()
    assert len(overlay._text_boxes) == 1
    assert overlay._text_boxes[0].bounds.contains(QPointF(120, 110))

    QCoreApplication.sendEvent(
        overlay,
        _mouse_event(
            overlay,
            QEvent.Type.MouseButtonPress,
            QPoint(120, 110),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        ),
    )
    assert overlay._text_drag_anchor is not None
    QCoreApplication.sendEvent(
        overlay,
        _mouse_event(
            overlay,
            QEvent.Type.MouseMove,
            QPoint(180, 110),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        ),
    )
    QCoreApplication.sendEvent(
        overlay,
        _mouse_event(
            overlay,
            QEvent.Type.MouseButtonRelease,
            QPoint(180, 110),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        ),
    )

    assert overlay._ocr_edit.toPlainText() == "ell"
    assert overlay._ocr_confirm_btn.isEnabled()

    with qtbot.waitSignal(overlay.captured) as captured:
        qtbot.mouseClick(overlay._ocr_confirm_btn, Qt.MouseButton.LeftButton)
    assert captured.args[1:3] == ["ocr", "ell"]


def test_text_preview_stays_visible_for_full_window_capture(qtbot, monkeypatch):
    monkeypatch.setattr(ScreenshotOverlay, "_capture_frozen", lambda self: None)
    overlay = ScreenshotOverlay(ocr_engine_service=OcrEngineService())
    overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    overlay.setGeometry(0, 0, 1000, 700)
    qtbot.addWidget(overlay)
    overlay.show()
    overlay._start = overlay.mapToGlobal(overlay.rect().topLeft())
    overlay._end = overlay.mapToGlobal(overlay.rect().bottomRight())
    overlay._show_ocr_panel("", select_text=True)

    assert overlay.rect().contains(overlay._ocr_panel.geometry())
