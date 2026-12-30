import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QFrame, QLabel, QPushButton, QWidget

from app import i18n
from app.canvas.agent_tools import model_history, model_request
from app.config.config import cfg
from app.i18n import t
from app.models.attachment import Attachment
from app.storage.canvas_store import CanvasDocumentStore
from app.storage.note_conversation_store import NoteConversationStore
from app.ui.attachment_intake import attachments_from_paths
from app.ui.assistant_chat import AssistantConversationHistory
from app.ui.canvas_ai_panel import CanvasAIPanel, CanvasEditorSurface
from app.ui.canvas_preview import CanvasPreview
from app.ui.canvas_window import CanvasWindow
from app.ui.note_ai_panel import NoteAIPanel
from app.ui.notes_workspace import NotesWorkspace
from app.ui.main_window import MainWindow
from app.ui.title_bar import TitleBar


def _write_text(tmp_path: Path, name: str = "context.txt", content: str = "alpha beta") -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def test_assistant_history_append_does_not_schedule_a_second_full_layout(qtbot):
    history = AssistantConversationHistory()
    qtbot.addWidget(history)
    history.append_message("user", "first")

    scheduled = Mock()
    history._schedule_relayout = scheduled
    history.append_message("assistant", "second")

    scheduled.assert_not_called()
    assert history.toPlainText().endswith("AI: second")


def test_assistant_history_measures_first_message_and_resizes_existing_messages(qtbot):
    history = AssistantConversationHistory()
    qtbot.addWidget(history)
    history.resize(360, 400)
    history.show()
    qtbot.waitUntil(lambda: history.viewport().width() > 0)

    history.append_message("assistant", "word " * 300)

    message = history._visual_messages[0]
    assert message._content.width() <= history.viewport().width() - 20
    assert history.verticalScrollBar().maximum() > 0
    initial_content_height = history._visual_content.height()

    history.resize(720, 400)
    qtbot.waitUntil(
        lambda: history._visual_content.height() < initial_content_height
    )
    assert history.verticalScrollBar().maximum() > 0


def test_new_notes_get_numbered_untitled_titles_per_folder(qtbot, notes, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", "zh")
    folder = notes.create_folder("工作")
    assert notes.suggest_untitled_title(t("notes.untitled"), folder_id=None) == "未命名"
    notes.create("未命名", "", "note", None)
    assert notes.suggest_untitled_title(t("notes.untitled"), folder_id=None) == "未命名 2"
    notes.create("未命名 2", "", "note", None)
    assert notes.suggest_untitled_title(t("notes.untitled"), folder_id=None) == "未命名 3"
    assert notes.suggest_untitled_title(t("notes.untitled"), folder_id=folder.id) == "未命名"

    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    monkeypatch.setattr(workspace, "_refresh_notes", lambda *args, **kwargs: None)
    monkeypatch.setattr(workspace, "_request_open_note", lambda *args, **kwargs: None)
    workspace._new_note()
    created = {
        note.title
        for note in notes.get_note_summaries(note_types=["note"])
        if note.folder_id is None
    }
    assert "未命名 3" in created
    workspace.shutdown()
    workspace.close()


def test_note_conversation_store_round_trips_attachment_metadata(tmp_path):
    store = NoteConversationStore(tmp_path / "vault")
    path = _write_text(tmp_path)
    attachment = {
        "file_path": str(path),
        "file_name": path.name,
        "file_type": "text",
        "file_size": path.stat().st_size,
        "parsed_content": "alpha beta",
        "thumbnail_path": None,
    }
    store.save(7, [
        {"role": "user", "content": "Summarize", "attachments": [attachment]},
        {"role": "assistant", "content": "Done"},
    ])

    loaded = store.load(7)
    assert loaded[0]["content"] == "Summarize"
    assert loaded[0]["attachments"][0]["file_name"] == "context.txt"
    assert loaded[0]["attachments"][0]["parsed_content"] == "alpha beta"


def test_note_assistant_accepts_files_shows_chips_and_sends_on_enter(qapp, qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", "zh")
    path = _write_text(tmp_path)
    panel = NoteAIPanel()
    qtbot.addWidget(panel)
    panel.resize(360, 480)
    panel.show()

    panel.add_pending_attachments(attachments_from_paths([str(path)]))
    assert panel.has_pending_attachments()
    assert not panel._pending_bar.isHidden()
    assert panel._send.isEnabled()
    assert panel._pending_bar.parentWidget() is panel._composer
    assert panel._pending_bar._compact
    chip = panel._pending_bar.findChild(QFrame, "pendingCompactChip")
    assert chip is not None
    assert panel._composer.graphicsEffect() is not None
    assert panel._attach_button.size().width() == 30
    assert panel._send.size().width() == 30
    sheet = panel.styleSheet()
    assert "QPlainTextEdit#noteAIPrompt:focus" not in sheet
    assert "border: none; border-radius: 0; padding: 0;" in sheet

    submitted = []
    panel.promptSubmitted.connect(submitted.append)
    panel._prompt.setPlainText("整理一下")
    qtbot.keyClick(panel._prompt, Qt.Key.Key_Return, modifier=Qt.KeyboardModifier.ControlModifier)
    assert submitted == []
    qtbot.keyClick(panel._prompt, Qt.Key.Key_Return, modifier=Qt.KeyboardModifier.ShiftModifier)
    assert submitted == []
    qtbot.keyClick(panel._prompt, Qt.Key.Key_Return)
    assert submitted == ["整理一下"]

    taken = panel.take_pending_attachments()
    assert [attachment.file_name for attachment in taken] == ["context.txt"]
    assert not panel.has_pending_attachments()

    panel.append_message("user", "整理一下", attachments=taken)
    qtbot.wait(60)
    latest = panel._history._visual_messages[-1]
    assert len(latest._chips) == 1
    assert latest._chips[0]._attachment.file_name == "context.txt"
    assert "context.txt" in panel._history.toPlainText()


def test_canvas_ai_accepts_files_and_shows_attachment_names_in_history(qapp, qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", "zh")
    path = _write_text(tmp_path, "diagram.md", "# Flow\nA -> B")
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    panel.resize(320, 420)
    panel.show()

    panel.add_pending_attachments(attachments_from_paths([str(path)]))
    assert panel.has_pending_attachments()
    assert panel._send.isEnabled()
    assert panel._pending_bar.parentWidget() is panel._composer
    assert panel._pending_bar._compact
    chip = panel._pending_bar.findChild(QFrame, "pendingCompactChip")
    assert chip is not None
    assert panel._composer.graphicsEffect() is not None
    assert panel._attach_button.size().width() == 30
    assert panel._send.size().width() == 30
    sheet = panel.styleSheet()
    assert "QPlainTextEdit#canvasAIPrompt:focus" not in sheet
    assert "border: none; border-radius: 0; padding: 0;" in sheet
    chip.findChild(QPushButton, "pendingCompactRemove").click()
    assert not panel.has_pending_attachments()
    assert panel._pending_bar.isHidden()
    assert not panel._send.isEnabled()
    panel.add_pending_attachments(attachments_from_paths([str(path)]))
    assert panel._send.isEnabled()
    submitted = []
    panel.promptSubmitted.connect(submitted.append)
    qtbot.keyClick(panel._prompt, Qt.Key.Key_Return)
    assert submitted == [""]

    taken = panel.take_pending_attachments()
    panel.append_message("user", "", attachments=taken)
    assert "diagram.md" in panel._history.toPlainText()


def test_attachment_content_inlines_text_and_respects_vision(tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", "en")
    text_path = _write_text(tmp_path)
    image_path = tmp_path / "shot.png"
    image = QImage(8, 8, QImage.Format.Format_RGB32)
    image.fill(QColor("#336699"))
    assert image.save(str(image_path))
    text_att = attachments_from_paths([str(text_path)])[0]
    image_att = attachments_from_paths([str(image_path)])[0]
    image_att.parsed_content = "ocr text"

    from app.conversation.attachment_content import build_attachment_content

    text_content = build_attachment_content("Please summarize", [text_att], vision_enabled=False)
    assert isinstance(text_content, str)
    assert "context.txt" in text_content and "alpha beta" in text_content
    assert "Please summarize" in text_content

    vision_content = build_attachment_content("What is this", [image_att], vision_enabled=True)
    assert isinstance(vision_content, list)
    assert any(part.get("type") == "image_url" for part in vision_content)
    fallback = build_attachment_content("What is this", [image_att], vision_enabled=False)
    assert isinstance(fallback, str)
    assert "shot.png" in fallback


def test_canvas_model_request_persists_and_replays_attachment_content(tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", "en")
    path = _write_text(tmp_path, "flow.md", "Start -> Finish")
    attachment = attachments_from_paths([str(path)])[0]
    state = {"revision": "r1"}

    messages, user_message = model_request(
        [], "Use this flow", state, attachments=[attachment]
    )
    assert user_message["attachments"][0]["file_name"] == "flow.md"
    assert "Start -> Finish" in messages[-1]["content"]
    assert "Use this flow" in messages[-1]["content"]

    replayed, _known = model_history([user_message])
    assert "Start -> Finish" in replayed[-1]["content"]


def test_title_bar_panel_buttons_follow_view_and_visibility(qapp, qtbot):
    window = QWidget()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.is_maximized = False
    window._snap_mgr = None
    for name in (
        "_minimize", "_toggle_maximize", "_hide_to_tray", "_toggle_session_panel",
        "_toggle_notes_list", "_toggle_canvas_list", "_toggle_sticky_manager",
        "_start_screenshot",
    ):
        setattr(window, name, lambda *args, **kwargs: None)
    calls: list[str] = []
    window._toggle_notes_assistant = lambda: calls.append("notes")
    window._toggle_canvas_ai = lambda: calls.append("canvas")
    bar = TitleBar(window)
    qtbot.addWidget(window)
    window.show()

    assert bar._notes_assistant_button.isHidden()
    assert bar._canvas_ai_button.isHidden()
    bar.set_active_view(1)
    assert not bar._notes_assistant_button.isHidden()
    assert bar._notes_assistant_button.toolTip() == t("titlebar.hideNotesAssistant")
    bar.set_notes_assistant_visible(False)
    assert bar._notes_assistant_button.toolTip() == t("titlebar.showNotesAssistant")
    qtbot.mouseClick(bar._notes_assistant_button, Qt.MouseButton.LeftButton)
    assert calls == ["notes"]

    bar.set_active_view(2)
    assert bar._canvas_ai_button.isHidden()
    bar.set_canvas_ai_available(True)
    assert not bar._canvas_ai_button.isHidden()
    bar.set_canvas_ai_visible(False)
    assert bar._canvas_ai_button.toolTip() == t("titlebar.showCanvasAI")
    qtbot.mouseClick(bar._canvas_ai_button, Qt.MouseButton.LeftButton)
    assert calls == ["notes", "canvas"]


def test_canvas_ai_visibility_restores_and_persists(qapp, qtbot):
    cfg.set(cfg.canvasAiVisible, False)
    surface = CanvasEditorSurface(QLabel("canvas"), responsive=False)
    qtbot.addWidget(surface)
    surface.resize(800, 500)
    surface.show()
    assert surface.panel.isHidden()
    assert not hasattr(surface, "_rail")

    surface.set_sidebar_visible(True)
    assert not surface.panel.isHidden()
    assert cfg.get(cfg.canvasAiVisible) is True
    surface.set_sidebar_visible(False)
    assert cfg.get(cfg.canvasAiVisible) is False
    assert surface.panel.isHidden()


def test_canvas_ai_titlebar_toggle_leaves_no_rail(qapp, qtbot):
    surface = CanvasEditorSurface(QLabel("canvas"), responsive=False)
    qtbot.addWidget(surface)
    surface.resize(800, 500)
    surface.show()
    assert not surface.panel.isHidden()

    fake = SimpleNamespace(_editor_surface=surface)
    CanvasWindow.toggle_ai_panel(fake)
    assert surface.panel.isHidden()
    assert not hasattr(surface, "_rail")
    assert surface.is_ai_visible() is False

    CanvasWindow.toggle_ai_panel(fake)
    assert not surface.panel.isHidden()
    assert not hasattr(surface, "_rail")
    assert surface.is_ai_visible() is True


def test_notes_assistant_visibility_restores_and_persists(qapp, qtbot, notes):
    cfg.set(cfg.notesAssistantVisible, False)
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace.resize(1000, 620)
    workspace.show()
    qapp.processEvents()
    assert workspace._assistant.isHidden()
    assert not workspace._reopen_agent_button.isHidden()

    workspace.toggle_assistant()
    assert not workspace._assistant.isHidden()
    assert cfg.get(cfg.notesAssistantVisible) is True
    workspace.toggle_assistant()
    assert workspace._assistant.isHidden()
    assert cfg.get(cfg.notesAssistantVisible) is False
    workspace.shutdown()
    workspace.close()


def test_canvas_preview_uses_device_pixel_ratio_for_crisp_scaling(qapp, qtbot, tmp_path, monkeypatch):
    store = CanvasDocumentStore(tmp_path)
    document = store.create("Preview", elements=[{
        "id": "box", "type": "geometry", "shape": "rectangle", "points": [[0, 0], [100, 50]],
    }])
    image = QImage(800, 400, QImage.Format.Format_RGB32)
    image.fill(QColor("#177f98"))
    image_path = tmp_path / "preview.png"
    assert image.save(str(image_path))
    assert store.save_thumbnail(document.document_id, image_path.read_bytes())

    preview = CanvasPreview(store)
    qtbot.addWidget(preview)
    preview.resize(100, 100)
    monkeypatch.setattr(preview, "devicePixelRatioF", lambda: 2.0)
    preview.set_document(store.get(document.document_id))
    preview._fit_image()
    scaled = preview._scaled
    assert not scaled.isNull()
    assert scaled.devicePixelRatio() == 2.0
    assert (scaled.width(), scaled.height()) == (200, 100)


def test_canvas_window_accepts_attachments_and_restores_history(
    qtbot, tmp_path, monkeypatch, isolate_canvas_editor_geometry
):
    monkeypatch.setattr(i18n, "_current_lang", "en")

    class FakeGateway:
        def __init__(self):
            self.requests = []

        def chat_stream(self, messages, tools, **kwargs):
            self.requests.append({"messages": messages, "tools": tools})
            yield {"type": "text", "delta": "Applied the spec."}
            yield {"type": "done"}

    dist = tmp_path / "drawnix"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")
    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Board")
    gateway = FakeGateway()
    window = CanvasWindow(document=document, store=store, dist_dir=dist, llm_gateway=gateway)
    qtbot.addWidget(window)
    with qtbot.waitSignal(window._view.loadFinished, timeout=15000):
        window.show()
    window._bridge.documentChanged(json.dumps({
        **window._bridge.currentSnapshot(), "elementRevision": 0,
    }))
    path = _write_text(tmp_path, "spec.txt", "blue theme")
    window._ai_panel.add_pending_attachments(attachments_from_paths([str(path)]))
    window._submit_canvas_prompt("Follow the spec")
    qtbot.waitUntil(lambda: window._ai_worker is None, timeout=10000)

    saved = store.load(document.document_id)
    assert saved.conversation[0]["attachments"][0]["file_name"] == "spec.txt"
    assert "blue theme" in gateway.requests[0]["messages"][-1]["content"]
    assert "spec.txt" in window._ai_panel._history.toPlainText()

    window._ai_panel.clear_history()
    for message in saved.conversation:
        if (
            message.get("role") in {"user", "assistant"}
            and isinstance(message.get("content"), str)
            and not message.get("tool_calls")
        ):
            window._ai_panel.append_message(
                message["role"], message["content"], attachments=message.get("attachments")
            )
    assert "spec.txt" in window._ai_panel._history.toPlainText()
    window.close()


def test_main_window_wires_assistant_toggle_methods(qapp):
    class Editor(QObject):
        aiVisibilityChanged = pyqtSignal(bool)

        def __init__(self):
            super().__init__()
            self.visible = True

        def is_ai_visible(self):
            return self.visible

        def toggle_ai_panel(self):
            self.visible = not self.visible
            self.aiVisibilityChanged.emit(self.visible)

    title_bar = Mock()
    window = SimpleNamespace(
        _title_bar=title_bar,
        _active_canvas_editor=None,
        _canvas_editor_listeners=set(),
    )
    window._on_canvas_ai_visibility = (
        lambda current, visible: MainWindow._on_canvas_ai_visibility(window, current, visible)
    )
    editor = Editor()
    MainWindow._on_canvas_editor_changed(window, editor)
    title_bar.set_canvas_ai_available.assert_called_with(True)
    title_bar.set_canvas_ai_visible.assert_called_with(True)
    MainWindow._toggle_canvas_ai(window)
    assert editor.visible is False
    title_bar.set_canvas_ai_visible.assert_called_with(False)
    editor.aiVisibilityChanged.emit(True)
    title_bar.set_canvas_ai_visible.assert_called_with(True)
    MainWindow._on_canvas_editor_changed(window, None)
    title_bar.set_canvas_ai_available.assert_called_with(False)

    workspace = Mock()
    workspace.is_assistant_visible.return_value = False
    notes_window = SimpleNamespace(_notes_workspace=workspace, _title_bar=title_bar)
    MainWindow._toggle_notes_assistant(notes_window)
    workspace.toggle_assistant.assert_called_once_with()
    title_bar.set_notes_assistant_visible.assert_called_with(False)
