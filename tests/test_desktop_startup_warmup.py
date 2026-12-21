import pytest
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QWidget
from qfluentwidgets import FluentWindow

from app.content.ocr_engine import OcrEngineState
from app.ui.main_window import MainWindow


class _OcrProbe:
    def __init__(self):
        self.state = OcrEngineState.UNINITIALIZED
        self.state_on_start = OcrEngineState.LOADING
        self.starts = 0

    def warm_async(self):
        self.starts += 1
        self.state = self.state_on_start
        return True


class _NotesProbe(QWidget):
    editor_startup_finished = pyqtSignal(bool)

    def __init__(self, parent):
        super().__init__(parent)
        self.starts = 0
        self.preloads_finished = 0
        self.result_on_start = None

    def start_editor_loading(self):
        assert not self.isVisible()
        assert not self.window().isVisible()
        self.starts += 1
        if self.result_on_start is not None:
            self.editor_startup_finished.emit(self.result_on_start)

    def finish_editor_preload(self):
        assert not self.window().isVisible()
        self.preloads_finished += 1


class _StartupWindow(MainWindow):
    shown = pyqtSignal()

    def __init__(self):
        FluentWindow.__init__(self)
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self._ocr_engine_service = _OcrProbe()
        self.notes = _NotesProbe(self)
        self._notes_workspace = None
        self._canvas_library = None
        self.show_count = 0

    def _ensure_notes_workspace(self):
        self._notes_workspace = self.notes
        return self.notes

    def showEvent(self, event):
        FluentWindow.showEvent(self, event)
        self.show_count += 1
        self.shown.emit()

    closeEvent = FluentWindow.closeEvent
    resizeEvent = FluentWindow.resizeEvent


@pytest.fixture
def startup_window(qtbot):
    window = _StartupWindow()
    qtbot.addWidget(window)
    return window


@pytest.mark.parametrize("first", ["notes", "ocr"])
def test_first_show_waits_for_both_preloads(qtbot, startup_window, first):
    window = startup_window
    window.prepare_first_show()
    qtbot.waitUntil(lambda: window.notes.starts == 1)
    assert window._ocr_engine_service.starts == 1
    assert not window.isVisible()

    with qtbot.assertNotEmitted(window.shown, wait=60):
        if first == "notes":
            window.notes.editor_startup_finished.emit(True)
        else:
            window._ocr_engine_service.state = OcrEngineState.READY

    with qtbot.waitSignal(window.shown, timeout=1000):
        if first == "notes":
            window._ocr_engine_service.state = OcrEngineState.READY
        else:
            window.notes.editor_startup_finished.emit(True)

    assert window.isVisible()
    assert window.show_count == 1
    assert window._canvas_library is None


def test_warmup_timeout_shows_once_even_if_a_late_engine_finishes(qtbot, startup_window):
    window = startup_window
    with qtbot.waitSignal(window.shown, timeout=1000):
        window.prepare_first_show(timeout_ms=120)
        window.prepare_first_show(timeout_ms=120)

    assert window.notes.starts == 1
    assert window.notes.preloads_finished == 1
    assert window._ocr_engine_service.starts == 1
    assert window._ocr_engine_service.state is OcrEngineState.LOADING

    window.hide()
    with qtbot.assertNotEmitted(window.shown, wait=60):
        window.notes.editor_startup_finished.emit(True)
        window._ocr_engine_service.state = OcrEngineState.READY
        window.prepare_first_show()
    assert window.show_count == 1
    assert not window.isVisible()


def test_failed_ocr_and_missing_editor_allow_first_show_immediately(qtbot, startup_window):
    window = startup_window
    window.notes.result_on_start = False
    window._ocr_engine_service.state_on_start = OcrEngineState.FAILED

    with qtbot.waitSignal(window.shown, timeout=1000):
        window.prepare_first_show(timeout_ms=5000)

    assert window.isVisible()
    assert window.notes.starts == 1
    assert window._ocr_engine_service.starts == 1


def test_notes_construction_failure_keeps_startup_available(qtbot, startup_window, monkeypatch):
    window = startup_window

    def unavailable():
        raise OSError("Note editor resources unavailable")

    monkeypatch.setattr(window, "_ensure_notes_workspace", unavailable)
    window.prepare_first_show(timeout_ms=5000)
    assert window._ocr_engine_service.starts == 1
    assert not window.isVisible()

    with qtbot.waitSignal(window.shown, timeout=1000):
        window._ocr_engine_service.state = OcrEngineState.READY

    assert window.isVisible()
    assert window.notes.starts == 0
