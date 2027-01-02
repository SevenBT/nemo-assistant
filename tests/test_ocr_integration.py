"""Real default-process OCR contract and screenshot entry regressions."""
from __future__ import annotations

from pathlib import Path
import threading
import time

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont
from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QSize, Qt
from PyQt6.QtGui import QColor, QImage, QKeyEvent, QMouseEvent, QPixmap, QWheelEvent
from PyQt6.QtWidgets import QToolButton, QWidget

from app.content.file_parser import FileParser
from app.content.ocr_engine import (
    IDLE_TIMEOUT_SECONDS,
    OcrEngineLoadError,
    OcrEngineService,
    OcrEngineState,
)
from app.i18n import t
from app.ui import pin_window as pin_module
from app.ui.pin_window import PinWindow
from app.ui.screenshot_controller import ScreenshotController
from app.ui.screenshot_overlay import ScreenshotOverlay
from app.ui.screenshot_text_selection import normalize_ocr_entries


@pytest.fixture(scope="module")
def real_ocr_service():
    service = OcrEngineService()
    assert service._use_process
    yield service
    service.shutdown()


def _cjk_font_path() -> Path:
    font_dir = Path("C:/Windows/Fonts")
    for name in ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "simsun.ttc"):
        candidate = font_dir / name
        if candidate.exists():
            return candidate
    pytest.skip("No CJK font available for synthetic OCR image")


def _synthetic_text_image(width: int = 720, height: int = 260) -> QImage:
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(_cjk_font_path()), 42)
    draw.text((30, 25), "Hello OCR", fill="black", font=font)
    draw.text((30, 130), "本地识别测试", fill="black", font=font)
    rgba = image.convert("RGBA")
    data = rgba.tobytes()
    qimage = QImage(
        data, width, height, width * 4, QImage.Format.Format_RGBA8888
    )
    return qimage.copy()


def _bgr_array(image: QImage):
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    ptr = rgba.constBits()
    ptr.setsize(rgba.sizeInBytes())
    array = np.frombuffer(ptr, dtype=np.uint8).reshape(
        rgba.height(), rgba.width(), 4
    )
    return array[:, :, 2::-1].copy()


def _joined_text(result) -> str:
    return " ".join(str(entry[1]) for entry in result or [])


def test_default_ocr_worker_contract_array_path_empty_and_error(
    tmp_path, qtbot, real_ocr_service,
):
    image = _synthetic_text_image()
    path = tmp_path / "ocr_contract.png"
    assert image.save(str(path))

    engine = real_ocr_service.get_engine(timeout=30)
    worker_pid = real_ocr_service._process.pid
    result, elapsed = engine(_bgr_array(image))

    assert isinstance(result, list) and result
    assert isinstance(elapsed, float) and elapsed >= 0
    joined = _joined_text(result)
    assert "hello" in joined.lower()
    assert any("\u4e00" <= char <= "\u9fff" for char in joined)

    normalized = normalize_ocr_entries(result)
    assert normalized
    for box, text in normalized:
        assert text
        assert len(box) == 4
        for x, y in box:
            assert -1 <= x <= image.width() + 1
            assert -1 <= y <= image.height() + 1

    path_result, path_elapsed = engine(str(path))
    assert isinstance(path_result, list) and path_result
    assert isinstance(path_elapsed, float) and path_elapsed >= 0
    assert "hello" in _joined_text(path_result).lower()
    assert real_ocr_service._process.pid == worker_pid
    assert real_ocr_service.is_ready

    parsed = FileParser(ocr_engine_service=real_ocr_service).parse_file(str(path))
    assert "hello" in parsed.parsed_content.lower()
    assert real_ocr_service._process.pid == worker_pid

    blank = QImage(240, 120, QImage.Format.Format_RGB888)
    blank.fill(Qt.GlobalColor.white)
    empty_result, empty_elapsed = engine(_bgr_array(blank))
    assert empty_result is None or empty_result == []
    assert isinstance(empty_elapsed, float) and empty_elapsed >= 0

    with pytest.raises(OcrEngineLoadError):
        engine(str(tmp_path / "missing.png"))
    assert real_ocr_service.is_ready

    again_result, again_elapsed = engine(_bgr_array(image))
    assert isinstance(again_result, list) and again_result
    assert isinstance(again_elapsed, float)
    assert "hello" in _joined_text(again_result).lower()
    assert real_ocr_service._process.pid == worker_pid


def _select_region(overlay: ScreenshotOverlay, start: QPoint, end: QPoint) -> None:
    overlay._start = overlay.mapToGlobal(start)
    overlay._end = overlay.mapToGlobal(end)
    overlay._state = "SELECTED"
    overlay._show_toolbar()


def _mouse_event(widget, event_type, pos, button, buttons):
    return QMouseEvent(
        event_type,
        QPointF(pos),
        QPointF(widget.mapToGlobal(pos)),
        button,
        buttons,
        Qt.KeyboardModifier.NoModifier,
    )


def test_overlay_local_ocr_and_select_text_use_default_worker(
    qtbot, monkeypatch, real_ocr_service,
):
    monkeypatch.setattr(ScreenshotOverlay, "_capture_frozen", lambda self: None)
    screenshot = _synthetic_text_image(900, 500)
    frozen = QPixmap.fromImage(screenshot)

    overlay = ScreenshotOverlay(ocr_engine_service=real_ocr_service)
    overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    overlay.setGeometry(0, 0, 900, 500)
    qtbot.addWidget(overlay)
    overlay.show()
    overlay._frozen = frozen
    _select_region(overlay, QPoint(20, 20), QPoint(880, 430))
    ocr_buttons = [
        button for button in overlay.findChildren(QToolButton)
        if button.toolTip() == t("screenshot.localOcrTooltip")
    ]
    assert len(ocr_buttons) == 1
    assert not ocr_buttons[0].isHidden()
    ocr_buttons[0].click()
    qtbot.waitUntil(
        lambda: overlay._ocr_edit is not None
        and "hello" in overlay._ocr_edit.toPlainText().lower(),
        timeout=30000,
    )
    recognized = overlay._ocr_edit.toPlainText()
    assert any("\u4e00" <= char <= "\u9fff" for char in recognized)

    select_overlay = ScreenshotOverlay(ocr_engine_service=real_ocr_service)
    select_overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    select_overlay.setGeometry(0, 0, 900, 500)
    qtbot.addWidget(select_overlay)
    select_overlay.show()
    select_overlay._frozen = frozen
    _select_region(select_overlay, QPoint(20, 20), QPoint(880, 430))
    select_buttons = [
        button for button in select_overlay.findChildren(QToolButton)
        if button.toolTip() == t("screenshot.selectText.tooltip")
    ]
    assert len(select_buttons) == 1
    assert not select_buttons[0].isHidden()
    select_buttons[0].click()
    qtbot.waitUntil(
        lambda: select_overlay._state == "OCR_SELECT"
        and bool(select_overlay._text_boxes),
        timeout=30000,
    )
    boxes = select_overlay._text_boxes
    assert any("hello" in box.text.lower() for box in boxes)
    target = next(box for box in boxes if "hello" in box.text.lower())
    bounds = target.bounds
    start = QPoint(round(bounds.left() + 1), round(bounds.center().y()))
    end = QPoint(round(bounds.right() - 1), round(bounds.center().y()))
    QCoreApplication.sendEvent(
        select_overlay,
        _mouse_event(
            select_overlay,
            QEvent.Type.MouseButtonPress,
            start,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        ),
    )
    QCoreApplication.sendEvent(
        select_overlay,
        _mouse_event(
            select_overlay,
            QEvent.Type.MouseMove,
            end,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        ),
    )
    QCoreApplication.sendEvent(
        select_overlay,
        _mouse_event(
            select_overlay,
            QEvent.Type.MouseButtonRelease,
            end,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        ),
    )
    selected = select_overlay._ocr_edit.toPlainText()
    assert "hello" in selected.lower()
    assert select_overlay._ocr_confirm_btn.isEnabled()
    with qtbot.waitSignal(select_overlay.captured) as captured:
        select_overlay._on_ocr_confirm()
    assert captured.args[1] == "ocr"
    assert "hello" in captured.args[2].lower()


def _send_pin_wheel(window: PinWindow, angle: QPoint) -> None:
    pos = window.rect().center()
    QCoreApplication.sendEvent(
        window,
        QWheelEvent(
            QPointF(pos),
            QPointF(window.mapToGlobal(pos)),
            QPoint(),
            angle,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        ),
    )


def _send_pin_mouse(window, event_type, pos, button, buttons):
    QCoreApplication.sendEvent(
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


def test_pin_auto_ocr_shrink_drag_and_copy_use_default_worker(
    qtbot, monkeypatch, real_ocr_service,
):
    class FakeClipboard:
        def __init__(self):
            self.text_value = ""

        def setText(self, text):
            self.text_value = text

        def text(self):
            return self.text_value

    clipboard = FakeClipboard()
    monkeypatch.setattr(
        pin_module.QApplication,
        "clipboard",
        staticmethod(lambda: clipboard),
    )
    pixmap = QPixmap.fromImage(_synthetic_text_image(720, 260))
    window = PinWindow(
        pixmap,
        pos=QPoint(150, 120),
        ocr_engine_service=real_ocr_service,
    )
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: bool(window._text_boxes), timeout=30000)

    recognized = " ".join(box.text for box in window._text_boxes)
    assert "hello" in recognized.lower()
    assert any("一" <= char <= "鿿" for char in recognized)
    original_image = window._image_rect()
    original_boxes = list(window._text_boxes)
    assert original_boxes
    for box in original_boxes:
        assert box.bounds.width() > 0 and box.bounds.height() > 0
        assert box.bounds.left() >= original_image.left() - 2
        assert box.bounds.right() <= original_image.right() + 2
        assert box.bounds.top() >= original_image.top() - 2
        assert box.bounds.bottom() <= original_image.bottom() + 2

    _send_pin_wheel(window, QPoint(0, -360))
    qtbot.waitUntil(lambda: not window._wheel_zoom_timer.isActive(), timeout=5000)
    tightened = window._image_rect()
    assert tightened.width() < original_image.width()
    assert window._zoom_preview_size is None
    assert window.size() == tightened.size() + QSize(20, 20)

    scaled_boxes = window._text_boxes
    assert len(scaled_boxes) == len(original_boxes)
    for before, after in zip(original_boxes, scaled_boxes):
        before_left = (before.bounds.left() - original_image.left()) / original_image.width()
        after_left = (after.bounds.left() - tightened.left()) / tightened.width()
        before_width = before.bounds.width() / original_image.width()
        after_width = after.bounds.width() / tightened.width()
        assert after_left == pytest.approx(before_left, abs=0.002)
        assert after_width == pytest.approx(before_width, abs=0.002)
        assert after.bounds.left() >= tightened.left() - 2
        assert after.bounds.right() <= tightened.right() + 2

    target = next(box for box in scaled_boxes if "hello" in box.text.lower())
    bounds = target.bounds
    start = QPoint(round(bounds.left() + 1), round(bounds.center().y()))
    end = QPoint(round(bounds.right() - 1), round(bounds.center().y()))
    geometry = window.geometry()
    _send_pin_mouse(
        window, QEvent.Type.MouseButtonPress, start,
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
    )
    _send_pin_mouse(
        window, QEvent.Type.MouseMove, end,
        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
    )
    _send_pin_mouse(
        window, QEvent.Type.MouseButtonRelease, end,
        Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
    )
    assert "hello" in window._selected_text.lower()
    assert window.geometry() == geometry
    window.keyPressEvent(QKeyEvent(
        QEvent.Type.KeyPress,
        Qt.Key.Key_C,
        Qt.KeyboardModifier.ControlModifier,
    ))
    assert "hello" in clipboard.text().lower()
    assert real_ocr_service.is_ready


def _wait_condition(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not met before timeout")


def test_screenshot_entry_warms_default_worker_and_reclaims_after_cancel(
    qtbot, monkeypatch,
):
    assert IDLE_TIMEOUT_SECONDS == 300.0
    service = OcrEngineService(idle_timeout=0.4)
    parent = QWidget()
    parent.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(parent)
    controller = ScreenshotController(parent, ocr_engine_service=service)
    shown = []
    monkeypatch.setattr(
        controller, "_show_overlay", lambda: shown.append(time.perf_counter())
    )
    try:
        started = time.perf_counter()
        controller.start()
        assert time.perf_counter() - started < 0.5
        qtbot.waitUntil(lambda: bool(shown), timeout=1000)
        assert service.state in (OcrEngineState.LOADING, OcrEngineState.READY)
        qtbot.waitUntil(lambda: service.is_ready, timeout=30000)
        process = service._process
        assert process is not None and process.is_alive()
        first_pid = process.pid
        assert service.idle_timeout == 0.4

        controller._on_done(QPixmap(), "cancel", "", QPoint())
        qtbot.waitUntil(
            lambda: service.state is OcrEngineState.UNINITIALIZED, timeout=5000
        )
        assert not process.is_alive()

        service.get_engine(timeout=30)
        assert service._process is not None
        assert service._process.pid != first_pid
    finally:
        service.shutdown()


def test_idle_reclaim_never_interrupts_loading_running_or_queued_ocr():
    service = OcrEngineService(idle_timeout=0.4)
    threads = []
    try:
        service.warm_async()
        # Loading takes longer than the idle timeout and must not be reclaimed.
        _wait_condition(lambda: service.is_ready, timeout=30)
        process = service._process
        assert process is not None and process.is_alive()
        first_pid = process.pid

        image = _synthetic_text_image(720, 260)
        bgr = _bgr_array(image)
        results = []
        errors = []
        barrier = threading.Barrier(2)

        def recognize():
            try:
                barrier.wait(timeout=5)
                engine = service.get_engine(timeout=30)
                started = time.perf_counter()
                result, elapsed = engine(bgr)
                results.append((result, elapsed, time.perf_counter() - started))
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=recognize, name="ocr-queued-test")
            for _ in range(2)
        ]
        for thread in threads:
            thread.start()
        _wait_condition(lambda: service._active_uses >= 2, timeout=5)
        time.sleep(0.55)
        assert service.is_ready
        assert service._process is process
        assert process.is_alive()
        for thread in threads:
            thread.join(timeout=30)
        assert not errors, errors
        assert len(results) == 2
        for result, elapsed, wall in results:
            assert isinstance(result, list) and result
            assert isinstance(elapsed, float) and elapsed >= 0
            assert wall >= 0
        assert service._process is process and process.is_alive()

        _wait_condition(
            lambda: service.state is OcrEngineState.UNINITIALIZED, timeout=5
        )
        assert not process.is_alive()

        service.get_engine(timeout=30)
        second_process = service._process
        assert second_process is not None and second_process.is_alive()
        second_pid = second_process.pid
        assert second_pid != first_pid
        blank = QImage(240, 120, QImage.Format.Format_RGB888)
        blank.fill(Qt.GlobalColor.white)
        engine = service.get_engine(timeout=30)
        empty, elapsed = engine(_bgr_array(blank))
        assert empty is None or empty == []
        assert isinstance(elapsed, float) and elapsed >= 0
        assert service._process is second_process
        _wait_condition(
            lambda: service.state is OcrEngineState.UNINITIALIZED, timeout=5
        )
        assert not second_process.is_alive()

        service.get_engine(timeout=30)
        assert service._process is not None
        assert service._process.pid not in (first_pid, second_pid)
    finally:
        for thread in threads:
            thread.join(timeout=1)
        service.shutdown()


def test_reclaimed_worker_keeps_pin_selection_and_restarts_for_new_ocr(
    qtbot, monkeypatch,
):
    class FakeClipboard:
        def __init__(self):
            self.text_value = ""

        def setText(self, text):
            self.text_value = text

        def text(self):
            return self.text_value

    clipboard = FakeClipboard()
    monkeypatch.setattr(
        pin_module.QApplication,
        "clipboard",
        staticmethod(lambda: clipboard),
    )
    service = OcrEngineService(idle_timeout=0.4)
    pixmap = QPixmap.fromImage(_synthetic_text_image(720, 260))
    windows = []
    try:
        window = PinWindow(
            pixmap, pos=QPoint(150, 120), ocr_engine_service=service
        )
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        qtbot.addWidget(window)
        windows.append(window)
        window.show()
        qtbot.waitUntil(lambda: bool(window._text_boxes), timeout=30000)
        process = service._process
        assert process is not None and process.is_alive()
        first_pid = process.pid
        original_boxes = [
            (box.text, box.bounds.left(), box.bounds.top(),
             box.bounds.width(), box.bounds.height())
            for box in window._text_boxes
        ]

        qtbot.waitUntil(
            lambda: service.state is OcrEngineState.UNINITIALIZED, timeout=5000
        )
        assert not process.is_alive()
        assert [
            (box.text, box.bounds.left(), box.bounds.top(),
             box.bounds.width(), box.bounds.height())
            for box in window._text_boxes
        ] == original_boxes

        target = next(
            box for box in window._text_boxes if "hello" in box.text.lower()
        )
        bounds = target.bounds
        start = QPoint(round(bounds.left() + 1), round(bounds.center().y()))
        end = QPoint(round(bounds.right() - 1), round(bounds.center().y()))
        _send_pin_mouse(
            window, QEvent.Type.MouseButtonPress, start,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        )
        _send_pin_mouse(
            window, QEvent.Type.MouseMove, end,
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
        )
        _send_pin_mouse(
            window, QEvent.Type.MouseButtonRelease, end,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
        )
        assert "hello" in window._selected_text.lower()
        window.keyPressEvent(QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_C,
            Qt.KeyboardModifier.ControlModifier,
        ))
        assert "hello" in clipboard.text().lower()

        reopened = PinWindow(
            pixmap, pos=QPoint(150, 120), ocr_engine_service=service
        )
        reopened.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        qtbot.addWidget(reopened)
        windows.append(reopened)
        reopened.show()
        qtbot.waitUntil(
            lambda: bool(reopened._text_boxes) or bool(reopened._ocr_notice_text()),
            timeout=30000,
        )
        assert reopened._text_boxes
        assert any("hello" in box.text.lower() for box in reopened._text_boxes)
        assert service._process is not None
        assert service._process.pid != first_pid
    finally:
        service.shutdown()
