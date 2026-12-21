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
    assert not hasattr(workspace, "_title")
    assert not hasattr(workspace, "_path_label")
    assert workspace._editor.isHidden()
    assert workspace._assistant.isVisible()
    assert not workspace._assistant._prompt.isEnabled()

    workspace._new_note_button.click()

    assert workspace._placeholder.isHidden()
    assert workspace._editor.isVisible()
    assert workspace._note_tabs.count() == 1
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
    qtbot.waitUntil(lambda: workspace._draft_content == "Original text")
    qtbot.waitUntil(lambda: workspace._editor._cover.isHidden())
    get_note.assert_called_once_with(note.id)
    assert sum(call.kwargs.get("force", True) for call in sync_vault.call_args_list) == 1

    workspace.hide()
    original_file = note_path.read_text(encoding="utf-8")
    note_path.write_text(original_file.replace("Original text", "Changed outside Nemo"), encoding="utf-8")
    sync_vault.reset_mock()
    get_note.reset_mock()
    workspace.show()
    qtbot.waitUntil(lambda: workspace._draft_content == "Changed outside Nemo")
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

    assert workspace._save_current(title_override="Workspace renamed")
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


def test_workspace_tabs_save_latest_snapshot_and_ignore_old_document_events(qtbot, notes, monkeypatch):
    first = notes.create("First", "Saved first")
    second = notes.create("Second", "Saved second")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)

    workspace._request_open_note(first.id, new_tab=True)
    first_generation = workspace._editor.document_generation
    workspace._on_editor_content_changed("Earlier draft", 1, first_generation)

    def request_snapshot(callback):
        callback({
            "content": "Latest draft",
            "revision": 2,
            "generation": first_generation,
        })

    monkeypatch.setattr(workspace._editor, "request_snapshot", request_snapshot)
    workspace._request_open_note(second.id, new_tab=True)

    assert workspace._current_note_id == second.id
    assert workspace._open_note_ids == [first.id, second.id]
    assert notes.get(first.id).content == "Latest draft"
    second_generation = workspace._editor.document_generation
    workspace._on_editor_content_changed("Stale first-note edit", 3, first_generation)
    assert workspace._current_note_id == second.id
    assert workspace._draft_content == "Saved second"
    assert workspace._editor.document_generation == second_generation

    workspace._close_tab(workspace._tab_index(first.id))
    assert workspace._open_note_ids == [second.id]
    workspace.shutdown()
    workspace.close()


def test_workspace_restores_tabs_and_presents_favorites_and_outline(qtbot, notes):
    first = notes.create("First", "# Overview\n## Details\n\n[[Second]]")
    second = notes.create("Second", "# Second")
    notes.update(first.id, first.title, first.content, tags=["work"])
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._loaded_workspace_state = {
        "open_tabs": [first.id, second.id],
        "active_note_id": second.id,
        "favorites": [first.id],
        "recent": [second.id, first.id],
        "tag_filter": "",
    }
    workspace._open_note_ids = [first.id, second.id]
    workspace._favorite_note_ids = {first.id}
    workspace._recent_note_ids = [second.id, first.id]

    workspace._refresh_notes()

    assert workspace._open_note_ids == [first.id, second.id]
    assert workspace._current_note_id == second.id
    assert workspace._note_tabs.tabData(workspace._note_tabs.currentIndex()) == second.id
    assert not workspace._note_tabs.expanding()
    assert workspace._find_note_item(workspace._favorites_list, first.id) is not None

    workspace._request_open_note(first.id)
    qtbot.waitUntil(lambda: workspace._current_note_id == first.id)
    workspace._refresh_outline()
    assert workspace._outline_list.topLevelItemCount() == 1
    assert workspace._outline_list.topLevelItem(0).text(0) == "Overview"
    assert workspace._outline_list.topLevelItem(0).child(0).text(0) == "Details"
    workspace.shutdown()
    workspace.close()


def test_long_note_titles_do_not_expand_tabs_to_fill_the_editor(qtbot, notes):
    note = notes.create("A very long note title " * 12, "Body")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace.resize(1100, 700)
    workspace.show()
    workspace._refresh_notes()

    index = workspace._tab_index(note.id)
    assert index >= 0
    assert not workspace._note_tabs.expanding()
    assert workspace._note_tabs.tabSizeHint(index).width() <= 280
    assert workspace._note_tabs.tabToolTip(index) == note.source_path
    assert not hasattr(workspace, "_title")
    assert not hasattr(workspace, "_path_label")
    workspace.shutdown()
    workspace.close()


def test_tag_filter_control_is_removed_without_hiding_tagged_notes(qtbot, notes):
    tagged = notes.create("Tagged", "Body")
    untagged = notes.create("Untagged", "Body")
    notes.update(tagged.id, tagged.title, tagged.content, tags=["work"])
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._refresh_notes()

    assert not hasattr(workspace, "_tag_filter")
    assert workspace._find_note_item(workspace._note_list, tagged.id) is not None
    assert workspace._find_note_item(workspace._note_list, untagged.id) is not None
    workspace.shutdown()
    workspace.close()


def test_workspace_state_restores_tabs_favorites_and_recent_notes(qtbot, tmp_path, monkeypatch):
    from app.config.config import cfg

    monkeypatch.setattr(cfg, "file", tmp_path / "app_config.json")
    monkeypatch.setattr(cfg.notesWorkspaceState, "value", {})
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    notes._uses_app_vault = True
    first = notes.create("First", "Body")
    second = notes.create("Second", "Body")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)

    workspace._request_open_note(first.id, new_tab=True)
    workspace._request_open_note(second.id, new_tab=True)
    qtbot.waitUntil(lambda: workspace._current_note_id == second.id)
    assert workspace._open_note_ids == [first.id, second.id]
    workspace._toggle_favorite(first.id)
    assert workspace._current_note_id == second.id
    workspace._save_workspace_state()
    workspace.shutdown()
    workspace.close()

    reopened = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(reopened)
    reopened._refresh_notes()

    assert reopened._open_note_ids == [first.id, second.id]
    assert reopened._current_note_id == second.id
    assert reopened._favorite_note_ids == {first.id}
    assert reopened._recent_note_ids[:2] == [second.id, first.id]
    reopened.shutdown()
    reopened.close()
