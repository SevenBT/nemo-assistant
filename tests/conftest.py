import os

if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
    os.environ.setdefault(
        "QTWEBENGINE_CHROMIUM_FLAGS",
        "--disable-gpu --disable-gpu-compositing",
    )

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent, Qt
from PyQt6.QtWidgets import QApplication


def pytest_configure():
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)


@pytest.fixture(autouse=True)
def finish_qt_deferred_deletes():
    """Deliver deleteLater requests in the test that scheduled them."""
    yield
    if QCoreApplication.instance() is not None:
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture(autouse=True)
def isolate_assistant_panel_preferences(monkeypatch, tmp_path):
    from app.config.config import cfg

    monkeypatch.setattr(cfg, "file", tmp_path / "app_config.json")
    monkeypatch.setattr(cfg.canvasAiVisible, "value", True)
    monkeypatch.setattr(cfg.notesAssistantVisible, "value", True)


@pytest.fixture
def isolate_canvas_editor_geometry(monkeypatch, tmp_path):
    from app.config.config import cfg

    config_path = tmp_path / "app_config.json"
    monkeypatch.setattr(cfg, "file", config_path)
    monkeypatch.setattr(cfg.canvasEditorGeometry, "value", "")
    return config_path


@pytest.fixture
def notes(tmp_path):
    from app.storage.db_manager import DatabaseManager
    from app.storage.note_manager import NoteManager

    return NoteManager(DatabaseManager(tmp_path / "notes.db"))


@pytest.fixture
def notebook(notes, qapp):
    """Dispose desktop windows before their panel and signal receivers."""
    from app.ui.notes_dialog import NotesPanel
    from app.ui.sticky_note_controller import StickyNoteController

    panel = NotesPanel(notes)
    controller = StickyNoteController(notes, panel, parent=panel)
    controller.note_updated.connect(panel.refresh_note)
    panel.note_updated.connect(controller.sync_note_update)
    yield notes, panel, controller
    controller.shutdown()
    panel.close()
    panel.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
