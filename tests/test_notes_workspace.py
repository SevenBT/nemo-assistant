import base64
import threading
from unittest.mock import Mock

from PyQt6.QtCore import QPoint, Qt

from app.storage.db_manager import DatabaseManager
from app.storage.note_manager import NoteManager
from app.ui.notes_workspace import NotesWorkspace, _EditRequest


def test_empty_vault_disables_note_input_until_creating_a_note(qtbot, notes):
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace.resize(950, 550)
    workspace.show()

    assert workspace._placeholder.isVisible()
    assert workspace._title.isHidden()
    assert workspace._editor.isHidden()
    assert workspace._assistant.isVisible()
    assert not workspace._assistant._prompt.isEnabled()

    workspace._new_note_button.click()

    assert workspace._placeholder.isHidden()
    assert workspace._editor.isVisible()
    assert workspace._title.isVisible()
    assert workspace._assistant._prompt.isEnabled()
    assert len(notes.get_notes()) == 1


def test_editor_preload_does_not_scan_vault_and_first_show_reads_note_once(qtbot, notes, monkeypatch):
    note = notes.create("Workspace", "Original text")
    note_path = notes.note_file_path(note.id)
    sync_vault = Mock(wraps=notes.sync_vault)
    get_note = Mock(wraps=notes.get)
    monkeypatch.setattr(notes, "sync_vault", sync_vault)
    monkeypatch.setattr(notes, "get", get_note)

    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    with qtbot.waitSignal(workspace.editor_startup_finished, timeout=15_000) as startup:
        workspace.start_editor_loading()
    assert startup.args == [True]
    assert not workspace.isVisible()
    sync_vault.assert_not_called()
    get_note.assert_not_called()

    workspace.show()
    assert workspace._draft_content == "Original text"
    get_note.assert_called_once_with(note.id)
    assert all(call.kwargs.get("force") is False for call in sync_vault.call_args_list)

    workspace.hide()
    original_file = note_path.read_text(encoding="utf-8")
    note_path.write_text(original_file.replace("Original text", "Changed outside Nemo"), encoding="utf-8")
    sync_vault.reset_mock()
    get_note.reset_mock()
    workspace.show()
    assert workspace._draft_content == "Changed outside Nemo"
    get_note.assert_called_once_with(note.id)
    assert sum(call.kwargs.get("force", True) for call in sync_vault.call_args_list) == 1
    workspace.close()


def test_notes_workspace_loads_live_preview_and_saves_the_file_source(qtbot, tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    note = notes.create("Workspace", "Original")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace.resize(1320, 760)
    workspace.show()
    qtbot.waitUntil(lambda: workspace._editor._view is not None and workspace._editor._view.url().path() == "/index.html", timeout=15000)

    workspace._load_note(note.id)
    qtbot.waitUntil(lambda: workspace._editor._bridge._editor_ready, timeout=5000)
    workspace._on_editor_content_changed("Changed in Live Preview", 1)

    assert workspace._save_current()
    saved = notes.get(note.id)
    assert saved.content == "Changed in Live Preview"
    assert (notes.vault_dir / saved.source_path).is_file()
    with notes.db.get_connection() as conn:
        row = conn.execute("SELECT content FROM notes WHERE id=?", (note.id,)).fetchone()
    assert row["content"] == ""

    workspace._title.setText("Workspace renamed")
    assert workspace._save_current()
    assert workspace._editor._markdown_path.name == "Workspace renamed.md"
    pasted_reference = workspace._editor._save_pasted_image(
        base64.b64encode(b"image").decode("ascii"),
        "photo.png",
    )
    assert pasted_reference.startswith("![photo](<.nemo-assets/")

    workspace.shutdown()
    workspace.close()


def test_live_preview_task_checkbox_toggles_and_saves_markdown(qtbot, notes):
    original = "# Plan\n\n- [ ] Finish **the draft**\n- [X] Send the outline"
    completed = original.replace("[ ]", "[x]", 1)
    note = notes.create("Plan", original)
    note_path = notes.note_file_path(note.id)
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace.resize(950, 550)
    with qtbot.waitSignal(workspace.editor_startup_finished, timeout=15_000):
        workspace.show()
        workspace.activateWindow()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            workspace._editor._page.runJavaScript(script, result)
        return result.args[0]

    def task_state():
        return evaluate("""(() => {
            const checkbox = document.querySelector('input.md-task-checkbox');
            const text = checkbox?.closest('.md-list-item').querySelector('.md-list-text');
            return checkbox && text ? [checkbox.checked, getComputedStyle(text).textDecorationLine] : null;
        })()""")

    qtbot.waitUntil(lambda: task_state() == [False, "none"], timeout=5_000)
    target = workspace._editor._view.focusProxy()
    for checked, expected in ((True, completed), (False, original)):
        point = evaluate("""(() => {
            const rect = document.querySelector('input.md-task-checkbox').getBoundingClientRect();
            return [Math.round(rect.left + rect.width / 2), Math.round(rect.top + rect.height / 2)];
        })()""")
        qtbot.mouseClick(target, Qt.MouseButton.LeftButton, pos=QPoint(*point))
        decoration = "line-through" if checked else "none"
        qtbot.waitUntil(lambda: task_state() == [checked, decoration])
        qtbot.waitUntil(lambda: notes.vault.read(note_path).content == expected, timeout=5_000)

    workspace.close()


def test_agent_note_edit_is_revision_checked_and_applied_as_one_editor_change(qtbot, tmp_path, monkeypatch):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    note = notes.create("Editable", "Before")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace.show()
    qtbot.waitUntil(lambda: workspace._editor._view is not None and workspace._editor._view.url().path() == "/index.html", timeout=15000)
    workspace._load_note(note.id)
    qtbot.waitUntil(lambda: workspace._editor._bridge._editor_ready, timeout=5000)

    def apply_content(content, revision):
        workspace._editor._on_content_changed(content, revision)

    monkeypatch.setattr(workspace._editor, "apply_content", apply_content)
    request = _EditRequest(note.id, 0, "After", threading.Event())
    workspace._apply_agent_edit(request)
    assert request.completed.is_set()
    assert request.result == {"status": "success", "data": {"revision": 1}}
    assert workspace._draft_content == "After"

    stale = _EditRequest(note.id, 0, "Stale edit", threading.Event())
    workspace._apply_agent_edit(stale)
    assert stale.completed.is_set()
    assert stale.result["status"] == "error"
    workspace.shutdown()
    workspace.close()


def test_external_file_conflict_can_be_reloaded_or_explicitly_overwritten(qtbot, tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    note = notes.create("Conflict", "Original")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace.show()
    qtbot.waitUntil(lambda: workspace._editor._view is not None and workspace._editor._view.url().path() == "/index.html", timeout=15000)
    workspace._load_note(note.id)

    workspace._on_editor_content_changed("My draft", 1)
    notes.update(note.id, note.title, "Changed on disk")
    workspace._check_external_changes()
    assert workspace._external_conflict
    assert workspace._conflict_bar.isVisible()

    workspace._reload_external_note()
    assert workspace._draft_content == "Changed on disk"

    workspace._on_editor_content_changed("My chosen version", 2)
    notes.update(note.id, note.title, "Another external edit")
    workspace._check_external_changes()
    workspace._overwrite_external_note()
    assert notes.get(note.id).content == "My chosen version"
    workspace.shutdown()
    workspace.close()
