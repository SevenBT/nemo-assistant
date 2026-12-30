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

    def __init__(self, parent):
        super().__init__(parent)
        self.starts = 0

    def start_editor_loading(self):
        self.starts += 1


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


def test_first_show_is_immediate_and_does_not_preload_heavy_features(qtbot, startup_window):
    window = startup_window

    with qtbot.waitSignal(window.shown, timeout=1000):
        window.prepare_first_show()

    assert window.isVisible()
    assert window.show_count == 1
    assert window._ocr_engine_service.starts == 0
    assert window.notes.starts == 0
    assert window._notes_workspace is None
    assert window._canvas_library is None


def test_first_show_is_idempotent_and_keeps_legacy_timeout_argument(qtbot, startup_window):
    window = startup_window

    with qtbot.waitSignal(window.shown, timeout=1000):
        window.prepare_first_show(timeout_ms=1)
        window.prepare_first_show(timeout_ms=5000)

    qtbot.wait(50)
    assert window.show_count == 1
    assert window._ocr_engine_service.starts == 0
    assert window.notes.starts == 0
