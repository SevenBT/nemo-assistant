import pytest
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QWidget
from qfluentwidgets import FluentWindow

from app.ui.main_window import MainWindow


class _OcrProbe:
    def __init__(self):
        self.starts = 0

    def warm_async(self):
        self.starts += 1
        return True


class _NotesProbe(QWidget):
    editor_startup_finished = pyqtSignal(bool)

    mode = "ready"

    def __init__(self, parent):
        super().__init__(parent)
        self.starts = 0
        self.preloads = 0
        self.finishes = 0

    def start_editor_loading(self):
        self.starts += 1
        if self.mode == "ready":
            self.editor_startup_finished.emit(True)
        elif self.mode == "failed":
            self.editor_startup_finished.emit(False)
        elif self.mode == "raise":
            raise RuntimeError("editor startup failed")

    def finish_editor_preload(self):
        self.finishes += 1

    def preload(self):
        self.preloads += 1
        if self.mode == "preload_raise":
            raise RuntimeError("vault refresh unavailable")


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


def test_first_show_preloads_notes_without_preloading_ocr_or_canvas(qtbot, startup_window):
    window = startup_window

    with qtbot.waitSignal(window.shown, timeout=1000):
        window.prepare_first_show()

    assert window.isVisible()
    assert window.show_count == 1
    assert window._ocr_engine_service.starts == 0
    assert window.notes.starts == 1
    assert window.notes.preloads == 1
    assert window._notes_workspace is window.notes
    assert window._canvas_library is None


def test_first_show_is_idempotent_and_keeps_legacy_timeout_argument(qtbot, startup_window):
    window = startup_window

    with qtbot.waitSignal(window.shown, timeout=1000):
        window.prepare_first_show(timeout_ms=1)
        window.prepare_first_show(timeout_ms=5000)

    qtbot.wait(50)
    assert window.show_count == 1
    assert window._ocr_engine_service.starts == 0
    assert window.notes.starts == 1
    assert window.notes.preloads == 1


def test_first_show_falls_back_to_timeout_and_ignores_late_signal(qtbot, startup_window):
    window = startup_window
    window.notes.mode = "deferred"

    with qtbot.waitSignal(window.shown, timeout=1000):
        window.prepare_first_show(timeout_ms=30)

    assert window.show_count == 1
    assert window.notes.finishes == 1

    window.notes.editor_startup_finished.emit(True)
    window.notes.editor_startup_finished.emit(True)
    qtbot.wait(50)
    assert window.show_count == 1
    assert window.notes.finishes == 1
    assert window.notes.starts == 1


def test_first_show_treats_editor_failure_signal_as_terminal(qtbot, startup_window):
    window = startup_window
    window.notes.mode = "failed"

    with qtbot.waitSignal(window.shown, timeout=1000):
        window.prepare_first_show(timeout_ms=5000)

    assert window.show_count == 1
    assert window.notes.finishes == 1


def test_first_show_displays_once_when_workspace_initialization_fails(qtbot, startup_window, monkeypatch):
    window = startup_window
    monkeypatch.setattr(
        window, "_ensure_notes_workspace",
        lambda: (_ for _ in ()).throw(RuntimeError("workspace unavailable")),
    )

    with qtbot.waitSignal(window.shown, timeout=1000):
        window.prepare_first_show(timeout_ms=5000)

    assert window.show_count == 1
    assert window.notes.preloads == 0
    assert window.notes.starts == 0


def test_first_show_displays_when_preload_or_editor_start_raises(qtbot, startup_window):
    window = startup_window
    window.notes.mode = "preload_raise"

    with qtbot.waitSignal(window.shown, timeout=1000):
        window.prepare_first_show(timeout_ms=5000)

    assert window.show_count == 1
    assert window.notes.preloads == 1
    assert window.notes.starts == 0
    assert window.notes.finishes == 1


def test_first_show_displays_when_editor_start_raises(qtbot, startup_window):
    window = startup_window
    window.notes.mode = "raise"

    with qtbot.waitSignal(window.shown, timeout=1000):
        window.prepare_first_show(timeout_ms=5000)

    assert window.show_count == 1
    assert window.notes.preloads == 1
    assert window.notes.starts == 1
    assert window.notes.finishes == 1
