import threading
import time
from unittest.mock import Mock

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QWidget

from app.content.ocr_engine import OcrEngineService
from app.desktop.screenshot_runtime import ScreenshotFeatureRuntime
from app.ui.screenshot_controller import ScreenshotController


def test_screenshot_feature_runtime_owns_controller_lifecycle(qapp):
    parent = QWidget()
    feature = ScreenshotFeatureRuntime(Mock())
    capture_states = []
    callback = Mock()

    feature.attach(
        parent=parent,
        on_capture_state_changed=capture_states.append,
    )
    feature.set_chat_callback(callback)

    assert feature.controller is not None
    assert feature.controller._vision_callback is callback
    assert feature.active is False
    assert feature.is_pin_window(123) is False
    feature.shutdown()
    parent.close()


def test_controller_start_warms_ocr_without_blocking_or_recognizing(
    qapp, qtbot, monkeypatch
):
    class _Service:
        def __init__(self):
            self.warm_calls = 0
            self.get_calls = 0

        def warm_async(self):
            self.warm_calls += 1
            return True

        def get_engine(self, timeout=None):
            self.get_calls += 1
            raise AssertionError("OCR must not start before a confirmed action")

    parent = QWidget()
    parent.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(parent)
    service = _Service()
    controller = ScreenshotController(parent, ocr_engine_service=service)
    shown = []
    monkeypatch.setattr(controller, "_show_overlay", lambda: shown.append(True))

    started = time.perf_counter()
    controller.start()
    elapsed = time.perf_counter() - started

    assert elapsed < 0.2
    assert service.warm_calls == 1
    assert service.get_calls == 0
    assert shown == []
    qtbot.waitUntil(lambda: shown == [True], timeout=1000)
    assert service.get_calls == 0

    controller._on_done(QPixmap(), "cancel", "", QPoint())


def test_controller_start_does_not_wait_for_blocking_engine_load(
    qapp, qtbot, monkeypatch
):
    started = threading.Event()
    release = threading.Event()

    def factory():
        started.set()
        release.wait(2)
        return lambda _image: (None, None)

    service = OcrEngineService(factory=factory)
    parent = QWidget()
    parent.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(parent)
    controller = ScreenshotController(parent, ocr_engine_service=service)
    shown = []
    monkeypatch.setattr(controller, "_show_overlay", lambda: shown.append(True))

    begin = time.perf_counter()
    controller.start()
    assert time.perf_counter() - begin < 0.2
    assert started.wait(1)
    qtbot.waitUntil(lambda: shown == [True], timeout=1000)
    assert service.state.value == "loading"
    controller._on_done(QPixmap(), "cancel", "", QPoint())
    release.set()
    qtbot.waitUntil(lambda: service.is_ready, timeout=2000)
    service.shutdown()


def test_controller_waits_for_window_hidden_before_showing_overlay(
    qapp, qtbot, monkeypatch
):
    class _Service:
        def warm_async(self):
            return True

        def get_engine(self, timeout=None):
            raise AssertionError("OCR must not start during capture")

    parent = QWidget()
    parent.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    qtbot.addWidget(parent)
    controller = ScreenshotController(parent, ocr_engine_service=_Service())
    visible = {"value": True}
    shown = []
    monkeypatch.setattr(controller, "_window_still_showing", lambda: visible["value"])
    monkeypatch.setattr(controller, "_show_overlay", lambda: shown.append(True))

    controller.start()
    assert shown == []
    qtbot.wait(20)
    assert shown == []
    visible["value"] = False
    qtbot.waitUntil(lambda: shown == [True], timeout=1000)
    assert shown == [True]
    controller._on_done(QPixmap(), "cancel", "", QPoint())


class _Service:
    def __init__(self):
        self.warm_calls = 0

    def warm_async(self):
        self.warm_calls += 1
        return True

    def get_engine(self, timeout=None):
        raise AssertionError("OCR must not start during capture")


class _RecordingWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.calls = []

    def show(self):
        self.calls.append("show")
        super().show()

    def raise_(self):
        self.calls.append("raise")
        super().raise_()

    def activateWindow(self):
        self.calls.append("activate")
        super().activateWindow()


def test_controller_aborts_when_window_stays_visible_past_timeout(
    qapp, qtbot, monkeypatch
):
    import app.ui.screenshot_controller as screenshot_controller_module

    parent = _RecordingWindow()
    qtbot.addWidget(parent)
    controller = ScreenshotController(parent, ocr_engine_service=_Service())
    monkeypatch.setattr(ScreenshotController, "_HIDE_MAX_WAIT_MS", 15)
    monkeypatch.setattr(controller, "_window_still_showing", lambda: True)

    class _ForbiddenOverlay:
        def __init__(self, **kwargs):
            raise AssertionError("overlay must not grab while the window is visible")

    monkeypatch.setattr(screenshot_controller_module, "ScreenshotOverlay", _ForbiddenOverlay)
    states = []
    controller.capture_state_changed.connect(states.append)

    controller.start()
    old_generation = controller._start_generation
    qtbot.waitUntil(lambda: controller.active is False and bool(parent.calls), timeout=1000)

    assert controller._starting is False
    assert controller._overlay is None
    assert states == [True, False]
    assert parent.calls == ["show", "raise", "activate"]

    # A queued poll from the aborted attempt must not open the overlay later.
    controller._show_overlay_after_hide(old_generation)
    qtbot.wait(20)
    assert controller.active is False
    assert states == [True, False]


def test_controller_cancel_and_rapid_reentry_ignore_stale_generation(
    qapp, qtbot, monkeypatch
):
    parent = _RecordingWindow()
    qtbot.addWidget(parent)
    service = _Service()
    controller = ScreenshotController(parent, ocr_engine_service=service)
    visible = {"value": True}
    monkeypatch.setattr(controller, "_window_still_showing", lambda: visible["value"])
    shown = []
    monkeypatch.setattr(
        controller, "_show_overlay", lambda: shown.append(controller._start_generation)
    )

    controller.start()
    first_generation = controller._start_generation
    # Second start while the hide poll is still running is ignored.
    controller.start()
    assert controller._start_generation == first_generation
    assert service.warm_calls == 1
    qtbot.wait(10)
    assert shown == []

    # Cancel while still waiting for the window to hide.
    controller._on_done(QPixmap(), "cancel", "", QPoint())
    assert controller.active is False
    assert parent.calls == ["show", "raise", "activate"]

    # Stale timer from the cancelled attempt must not show the overlay.
    controller._show_overlay_after_hide(first_generation)
    assert shown == []

    # Immediate re-entry starts a fresh generation; the old timer stays inert.
    controller.start()
    second_generation = controller._start_generation
    assert second_generation > first_generation
    controller._show_overlay_after_hide(first_generation)
    assert shown == []
    visible["value"] = False
    qtbot.waitUntil(lambda: shown == [second_generation], timeout=1000)
    assert shown == [second_generation]

    controller._on_done(QPixmap(), "cancel", "", QPoint())
    assert controller.active is False
    assert parent.calls == ["show", "raise", "activate"] * 2
