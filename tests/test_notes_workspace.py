import base64
import math
import threading
from unittest.mock import Mock

from PyQt6.QtCore import QPoint, Qt, QTimer
from PyQt6.QtGui import QContextMenuEvent
from PyQt6.QtQuickWidgets import QQuickWidget
from PyQt6.QtWidgets import (
    QApplication, QMenu, QPushButton, QStackedWidget, QStyle, QStyleOptionTab, QWidget,
)

from app.i18n import t
from app.storage.db_manager import DatabaseManager
from app.storage.note_manager import NoteManager
from app.ui.attachment_intake import attachments_from_paths
from app.ui.note_ai_panel import NoteAIPanel
from app.ui.notes_workspace import NotesWorkspace, _EditRequest
from app.ui.style import THEMES, _build_custom_qss


def test_empty_vault_disables_note_input_until_creating_a_note(qtbot, notes):
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace.resize(950, 550)
    workspace.show()

    assert workspace._navigation.tabBar().isHidden()
    assert workspace._navigation.currentWidget() is workspace._note_list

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


def test_note_chat_bubbles_stay_inside_the_panel_window(qtbot):
    panel = NoteAIPanel()
    qtbot.addWidget(panel)
    panel.resize(360, 480)
    panel.show()
    panel.append_message("user", "Can you operate my desktop files?")
    panel.append_message("assistant", "I can help you inspect a note.")
    qtbot.wait(50)

    assert panel._history.window() is panel.window()
    assert all(child.window() is panel.window() for child in panel._history.findChildren(QWidget))


def test_note_panel_header_has_new_conversation_and_history_buttons(qtbot):
    panel = NoteAIPanel()
    qtbot.addWidget(panel)
    panel.resize(360, 480)
    panel.show()
    qtbot.wait(20)

    assert panel.findChild(QPushButton, "noteAICollapse") is None
    assert not hasattr(panel, "_collapse")
    assert [
        button.objectName()
        for button in panel._header.findChildren(QPushButton)
    ] == ["noteAINewConversationButton", "noteAIConversationListButton"]
    assert panel._new_conversation_button.size().width() == 30
    assert panel._new_conversation_button.size().height() == 30
    assert panel._new_conversation_button.toolTip() == t("session.new")
    assert (
        panel._new_conversation_button.geometry().right()
        < panel._conversation_selector.geometry().left()
    )


def test_note_new_conversation_confirms_and_clears_only_the_current_note(
    qtbot, notes, tmp_path,
):
    note = notes.create("Conversation note", "Body")
    other = notes.create("Other note", "Keep")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace.resize(900, 600)
    workspace._refresh_on_show = False
    workspace.show()
    qtbot.wait(20)
    workspace._set_note_available(True)
    workspace._current_note_id = note.id
    workspace._note_summaries = {note.id: note, other.id: other}
    workspace._conversation = [
        {"role": "user", "content": "Summarize this note"},
        {"role": "assistant", "content": "A summary"},
    ]
    workspace._conversation_store.save(note.id, workspace._conversation)
    workspace._conversation_store.save(other.id, [{"role": "user", "content": "Other"}])
    workspace._render_conversation()
    panel = workspace._assistant
    panel.set_prompt("draft question")
    attachment_path = tmp_path / "context.txt"
    attachment_path.write_text("context", encoding="utf-8")
    panel.add_pending_attachments(attachments_from_paths([str(attachment_path)]))

    qtbot.mouseClick(panel._new_conversation_button, Qt.MouseButton.LeftButton)
    popup = panel._reset_confirm
    qtbot.waitUntil(panel.is_new_conversation_confirm_visible)
    assert panel.rect().contains(popup.geometry())
    assert workspace._conversation
    assert "Summarize this note" in panel._history.toPlainText()

    workspace.resize(760, 520)
    qtbot.wait(30)
    assert panel.rect().contains(popup.geometry())

    qtbot.mouseClick(popup._cancel, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not panel.is_new_conversation_confirm_visible())
    assert workspace._conversation
    assert panel.current_prompt() == "draft question"
    assert panel.has_pending_attachments()

    qtbot.mouseClick(panel._new_conversation_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(panel.is_new_conversation_confirm_visible)
    qtbot.mouseClick(popup._accept, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not workspace._conversation)

    assert not panel._history.has_messages()
    assert panel.current_prompt() == ""
    assert not panel.has_pending_attachments()
    assert workspace._conversation_store.load(note.id) == []
    assert workspace._conversation_store.load(other.id) == [{"role": "user", "content": "Other"}]
    assert notes.get(note.id).content == "Body"


def test_note_new_conversation_is_unavailable_while_running(qtbot):
    panel = NoteAIPanel()
    qtbot.addWidget(panel)
    panel.resize(360, 480)
    panel.show()
    panel.append_message("user", "Summarize this note")
    panel._new_conversation_button.click()
    qtbot.waitUntil(panel.is_new_conversation_confirm_visible)

    panel.set_running(True)

    assert not panel._new_conversation_button.isEnabled()
    assert not panel.is_new_conversation_confirm_visible()
    panel.set_running(False)
    assert panel._new_conversation_button.isEnabled()


def test_note_new_conversation_without_history_skips_confirmation(qtbot):
    panel = NoteAIPanel()
    qtbot.addWidget(panel)
    panel.resize(360, 480)
    panel.show()
    panel.set_prompt("draft question")
    requested = []
    panel.newConversationRequested.connect(lambda: requested.append(True))

    qtbot.mouseClick(panel._new_conversation_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: requested == [True])

    assert not panel.is_new_conversation_confirm_visible()
    assert panel.current_prompt() == ""


def test_note_chat_bubbles_use_tight_text_height_with_symmetric_padding(qtbot):
    panel = NoteAIPanel()
    qtbot.addWidget(panel)
    panel.resize(360, 480)
    panel.show()
    panel.append_message("user", "你是谁")
    panel.append_message("assistant", "第一段\n\n- 第一项\n- 第二项")
    qtbot.wait(60)

    user, assistant = panel._history._visual_messages
    margins = user._bubble.layout().contentsMargins()
    document = user._content.document()
    bottom = 0.0
    block = document.begin()
    while block.isValid():
        bottom = max(
            bottom,
            document.documentLayout().blockBoundingRect(block).bottom(),
        )
        block = block.next()
    expected_height = math.ceil(bottom + document.documentMargin())
    assert user._content.height() == expected_height
    assert user._content.height() < int(document.size().height())
    assert margins.top() == margins.bottom() == 10
    assert user._bubble.height() == expected_height + margins.top() + margins.bottom()

    # Multi-block assistant replies must keep their full height and stay visible
    # after the tight content measurement is applied.
    assert assistant.height() >= assistant._content.height() > 20
    assert assistant._bubble.height() >= assistant._content.height()
    assert "第一项" in assistant._content.toPlainText()


def test_note_chat_stream_updates_only_the_last_bubble(qtbot):
    panel = NoteAIPanel()
    qtbot.addWidget(panel)
    panel.resize(360, 480)
    panel.show()
    panel.append_message("user", "Summarize this note")
    panel.append_delta("The note starts with")
    qtbot.wait(60)
    first_messages = list(panel._history._visual_messages)

    panel.append_delta(" a short introduction")
    qtbot.wait(60)

    assert panel._history._visual_messages == first_messages
    assert len(panel._history._visual_messages) == 2


def test_note_conversation_list_stays_inside_assistant_and_closes_outside(qtbot, notes):
    note = notes.create("Conversation note", "Body")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._note_summaries = {note.id: note}
    workspace._conversation_store.save(note.id, [
        {"role": "user", "content": "Summarize this note"},
        {"role": "assistant", "content": "A summary"},
    ])
    workspace.resize(900, 600)
    workspace.show()
    assert not workspace._assistant._conversation_selector.text()
    workspace._show_note_conversations()

    assistant = workspace._assistant
    panel = assistant._conversation_panel
    qtbot.waitUntil(panel.isVisible)
    assistant_rect = assistant.rect()
    assert panel.window() is workspace.window()
    assert not panel.isWindow()
    assert assistant_rect.contains(panel.geometry())
    assert panel.width() < assistant.width()
    assert panel.width() >= 160
    assert assistant._conversation_list.item(0).text() == "Summarize this note"
    assert assistant._conversation_list.item(0).toolTip() == "Conversation note"

    workspace.resize(760, 520)
    qtbot.waitUntil(panel.isVisible)
    assert assistant.rect().contains(panel.geometry())
    assert panel.width() < assistant.width()

    qtbot.mouseClick(assistant._history, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    qtbot.waitUntil(panel.isHidden)

    qtbot.mouseClick(assistant._conversation_selector, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(panel.isVisible)
    qtbot.mouseClick(assistant._conversation_selector, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(panel.isHidden)
    workspace.close()


def test_editor_preload_does_not_scan_vault_and_first_show_reads_note_once(qtbot, notes, monkeypatch):
    note = notes.create("Workspace", "Original text")
    note_path = notes.note_file_path(note.id)
    sync_vault = Mock(wraps=notes.sync_vault)
    get_note = Mock(wraps=notes.get)
    monkeypatch.setattr(notes, "sync_vault", sync_vault)
    monkeypatch.setattr(notes, "get", get_note)

    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    view = workspace._editor._view
    with qtbot.waitSignal(workspace.editor_startup_finished, timeout=15_000) as startup:
        workspace.start_editor_loading()
        if QApplication.platformName() == "windows":
            assert workspace._editor._pre_render_window is None
            assert view.parentWidget() is workspace._editor
    assert startup.args == [True]
    assert not workspace.isVisible()
    assert workspace._editor._pre_render_window is None
    assert workspace._editor._view is view
    assert view.parentWidget() is workspace._editor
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
    assert sync_vault.call_args_list[-1].kwargs == {"force": False}
    workspace.close()


def test_fast_first_visit_covers_the_editor_through_native_frame(qtbot, notes):
    note = notes.create("First note", "First document")
    pages = QStackedWidget()
    qtbot.addWidget(pages)
    pages.addWidget(QWidget())
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    pages.addWidget(workspace)
    editor = workspace._editor
    browser_frames = []
    native_frames = []

    def observe_browser_frame(generation):
        browser_frames.append((generation, editor._cover.isVisible()))
        surface = editor._view.findChild(QQuickWidget)
        if surface is not None and surface.quickWindow() is not None:
            surface.quickWindow().afterFrameEnd.connect(
                lambda: native_frames.append(generation), Qt.ConnectionType.DirectConnection,
            )

    editor._bridge.editor_document_rendered.connect(observe_browser_frame)
    pages.resize(1100, 680)
    workspace.start_editor_loading()
    pages.show()
    with qtbot.waitSignal(editor.document_rendered, timeout=15000) as presented:
        pages.setCurrentWidget(workspace)
    assert workspace._current_note_id == note.id
    assert presented.args == [editor.document_generation]
    assert browser_frames == [(editor.document_generation, True)]
    # Headless platforms may reach the presentation timeout without a compositor frame.
    if QApplication.platformName() not in {"offscreen", "minimal"}:
        assert native_frames and native_frames[0] == editor.document_generation
    assert editor._cover.isHidden()
    workspace.close()
    pages.close()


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
        with qtbot.waitSignal(workspace._autosave_finished, timeout=5_000):
            qtbot.mouseClick(target, Qt.MouseButton.LeftButton, pos=QPoint(*point))
            decoration = "line-through" if checked else "none"
            qtbot.waitUntil(lambda: task_state() == [checked, decoration])
        assert notes.vault.read(note_path).content == expected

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
    qtbot.waitUntil(lambda: workspace._loaded_content == "Original")

    workspace._on_editor_content_changed("My draft", workspace._editor_revision + 1)
    notes.update(note.id, note.title, "Changed on disk")
    assert not workspace._save_current()
    qtbot.waitUntil(lambda: workspace._external_conflict)
    assert workspace._conflict_bar.isVisible()

    workspace._reload_external_note()
    qtbot.waitUntil(lambda: workspace._draft_content == "Changed on disk")

    workspace._on_editor_content_changed("My chosen version", workspace._editor_revision + 1)
    notes.update(note.id, note.title, "Another external edit")
    assert not workspace._save_current()
    qtbot.waitUntil(lambda: workspace._external_conflict)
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
    qtbot.waitUntil(lambda: workspace._current_note_id == first.id)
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

    qtbot.waitUntil(lambda: workspace._current_note_id == second.id)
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


def test_workspace_ignores_a_stale_async_note_load_result(qtbot, notes):
    first = notes.create("First", "Saved first")
    second = notes.create("Second", "Saved second")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)

    workspace._request_open_note(first.id, new_tab=True)
    qtbot.waitUntil(lambda: workspace._current_note_id == first.id)
    stale_request_id = workspace._note_load_request_id
    workspace._note_load_request_id += 1

    workspace._finish_note_load(stale_request_id, "new", None, second)

    assert workspace._current_note_id == first.id
    assert workspace._draft_content == "Saved first"
    workspace.shutdown()
    workspace.close()


def test_notes_menu_does_not_open_a_different_note_and_builds_folders_on_demand(qtbot, notes, monkeypatch):
    first = notes.create("First")
    second = notes.create("Second")
    notes.create_folder("Destination")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._refresh_notes()
    workspace._favorite_note_ids.update((first.id, second.id))
    workspace._refresh_notes()
    workspace.resize(1000, 600)
    workspace.show()
    qtbot.waitUntil(lambda: not workspace._refresh_task_running)
    assert workspace._current_note_id == first.id
    menu_paints = []

    class ObservedMenu(QMenu):
        def paintEvent(self, event):
            menu_paints.append((workspace._current_note_id, self.parentWidget().isEnabled()))
            super().paintEvent(event)

    monkeypatch.setattr("app.ui.notes_workspace.QMenu", ObservedMenu)

    for index, tree in enumerate((workspace._note_list, workspace._favorites_list)):
        workspace._navigation.setCurrentIndex(index)
        tree.doItemsLayout()
        item = workspace._find_note_item(tree, second.id)
        position = tree.visualItemRect(item).center()
        selection = tree.currentItem()
        menu_paints.clear()
        qtbot.mouseClick(tree.viewport(), Qt.MouseButton.RightButton, pos=position)
        assert not workspace._tab_switch_pending
        assert workspace._current_note_id == first.id
        assert tree.currentItem() is selection

        # Qt's synthetic mouse click does not generate the platform context-menu event.
        if not tree.findChildren(QMenu):
            event = QContextMenuEvent(
                QContextMenuEvent.Reason.Mouse, position, tree.viewport().mapToGlobal(position),
            )
            QApplication.sendEvent(tree.viewport(), event)
        menu = tree.findChildren(QMenu, options=Qt.FindChildOption.FindDirectChildrenOnly)[0]
        qtbot.waitUntil(lambda: bool(menu_paints))
        assert menu_paints[0] == (first.id, True)
        move_menu = next(action.menu() for action in menu.actions() if action.menu() is not None)
        assert menu.windowFlags() & Qt.WindowType.NoDropShadowWindowHint
        assert move_menu.windowFlags() & Qt.WindowType.NoDropShadowWindowHint
        assert move_menu.actions() == []
        assert menu.style().styleHint(QStyle.StyleHint.SH_Menu_SubMenuPopupDelay, None, menu) == 100
        move_menu.aboutToShow.emit()
        assert move_menu.actions()[-1].text() == "Destination"
        menu.close()
        qtbot.waitUntil(lambda: not menu.isVisible())
        QApplication.sendEvent(tree.viewport(), QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse, position, tree.viewport().mapToGlobal(position),
        ))
        assert tree.findChildren(QMenu, options=Qt.FindChildOption.FindDirectChildrenOnly) == [menu]
        assert menu.isVisible()
        menu.close()
    workspace.close()


def test_note_tree_refresh_keeps_expanded_folders_and_reuses_unchanged_rows(qtbot, notes):
    parent = notes.create_folder("Parent")
    child = notes.create_folder("Nested", parent_id=parent.id)
    note = notes.create("First", folder_id=child.id)
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._refresh_notes()
    parent_item = workspace._folder_tree_items["Parent"]
    child_item = workspace._folder_tree_items["Parent/Nested"]
    parent_item.setExpanded(True)
    child_item.setExpanded(True)
    note_item = workspace._note_tree_items[note.id]

    workspace._refresh_notes()
    assert workspace._folder_tree_items["Parent"] is parent_item
    assert workspace._note_tree_items[note.id] is note_item

    added = notes.create("New", folder_id=child.id)
    workspace._refresh_notes()
    assert workspace._folder_tree_items["Parent"].isExpanded()
    assert workspace._folder_tree_items["Parent/Nested"].isExpanded()
    assert workspace._note_list.currentItem() is workspace._note_tree_items[note.id]
    assert workspace._note_tree_items[added.id].parent() is workspace._folder_tree_items["Parent/Nested"]
    workspace.close()


def test_autosave_keeps_folder_clicks_responsive_and_preserves_newer_edits(qtbot, notes, monkeypatch):
    note = notes.create("Active", "Original")
    folder = notes.create_folder("Folder")
    notes.create("Child", folder_id=folder.id)
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._refresh_notes()
    workspace.resize(1000, 620)
    workspace.show()
    qtbot.waitUntil(lambda: not workspace._refresh_task_running and workspace._editor._cover.isHidden(), timeout=15000)
    started, released = threading.Event(), threading.Event()
    update = notes.update

    def slow_update(*args, **kwargs):
        started.set()
        if not released.wait(5):
            raise TimeoutError("Test did not release autosave")
        return update(*args, **kwargs)

    monkeypatch.setattr(notes, "update", slow_update)
    workspace._on_editor_content_changed("First draft", workspace._editor_revision + 1)
    workspace._save_timer.start(0)
    try:
        qtbot.waitUntil(started.is_set)
        workspace._save_timer.setInterval(500)
        tree = workspace._note_list
        folder_item = workspace._folder_tree_items["Folder"]
        rect = tree.visualItemRect(folder_item)
        qtbot.mouseClick(
            tree.viewport(), Qt.MouseButton.LeftButton,
            pos=QPoint(rect.left() - tree.indentation() // 2, rect.center().y()),
        )
        assert folder_item.isExpanded()
        assert workspace._current_note_id == note.id
        workspace._on_editor_content_changed("Second draft", workspace._editor_revision + 1)
    finally:
        released.set()

    qtbot.waitUntil(lambda: workspace._saved_content == "First draft")
    assert workspace._draft_content == "Second draft"
    assert workspace._editor_dirty
    qtbot.waitUntil(lambda: workspace._saved_content == "Second draft")
    assert notes.get(note.id).content == "Second draft"
    workspace.close()


def test_autosave_preserves_external_changes_and_keeps_the_draft(qtbot, notes):
    note = notes.create("Active", "Original")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._refresh_notes()
    workspace._on_editor_content_changed("My draft", workspace._editor_revision + 1)
    notes.update(note.id, note.title, "External change")

    workspace._autosave_current()

    qtbot.waitUntil(lambda: workspace._external_conflict)
    assert notes.get(note.id).content == "External change"
    assert workspace._draft_content == "My draft"
    assert workspace._editor_dirty
    workspace._reload_external_note()
    workspace.close()


def test_shutdown_waits_for_running_autosave(qtbot, notes, monkeypatch):
    note = notes.create("Active", "Original")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._refresh_notes()
    started, released = threading.Event(), threading.Event()
    update = notes.update

    def slow_update(*args, **kwargs):
        started.set()
        if not released.wait(5):
            raise TimeoutError("Test did not release autosave")
        return update(*args, **kwargs)

    monkeypatch.setattr(notes, "update", slow_update)
    workspace._on_editor_content_changed("Saved on close", workspace._editor_revision + 1)
    monkeypatch.setattr(workspace._editor, "request_snapshot", lambda callback: callback({
        "content": "Saved on close",
        "generation": workspace._editor.document_generation,
        "revision": workspace._editor_revision,
    }))
    workspace._autosave_current()
    try:
        qtbot.waitUntil(started.is_set)
        QTimer.singleShot(0, released.set)
        assert workspace.shutdown()
    finally:
        released.set()
    assert not workspace._autosave_pending
    assert notes.get(note.id).content == "Saved on close"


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


def test_note_tabs_keep_equal_width_and_elide_long_titles(qtbot, notes):
    long_note = notes.create("A very long note title " * 12, "Body")
    short_note = notes.create("Short", "Body")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace.setStyleSheet(_build_custom_qss(THEMES["pure_white"]))
    workspace.resize(1100, 700)
    workspace.show()
    workspace._refresh_notes()
    workspace._request_open_note(long_note.id, new_tab=True)
    qtbot.waitUntil(lambda: workspace._current_note_id == long_note.id)
    workspace._request_open_note(short_note.id, new_tab=True)
    qtbot.waitUntil(lambda: workspace._current_note_id == short_note.id)

    tabs = workspace._note_tabs
    long_index = workspace._tab_index(long_note.id)
    short_index = workspace._tab_index(short_note.id)
    assert not tabs.expanding()
    assert tabs.font().pixelSize() == 14
    assert tabs.tabRect(long_index).size() == tabs.tabRect(short_index).size()
    assert tabs.tabRect(long_index).width() == 200
    assert tabs.tabToolTip(long_index) == long_note.source_path

    for active_note in (long_note, short_note):
        workspace._request_open_note(active_note.id)
        qtbot.waitUntil(lambda: workspace._current_note_id == active_note.id)
        option = QStyleOptionTab()
        tabs.initStyleOption(option, long_index)
        assert option.text.endswith("…")
        assert tabs.tabText(long_index) == long_note.title
        tabs.initStyleOption(option, short_index)
        assert option.text == short_note.title
        assert tabs.tabRect(long_index).width() == tabs.tabRect(short_index).width() == 200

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


def test_note_tree_incremental_refresh_handles_rename_delete_and_keeps_state(
    qtbot, notes,
):
    folder = notes.create_folder("Folder")
    first = notes.create("First", folder_id=folder.id)
    second = notes.create("Second", folder_id=folder.id)
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._refresh_notes()
    folder_item = workspace._folder_tree_items["Folder"]
    folder_item.setExpanded(True)
    first_item = workspace._note_tree_items[first.id]
    workspace._note_list.setCurrentItem(first_item)

    notes.update(first.id, "First renamed", "Updated")
    notes.delete(second.id)
    added = notes.create("Added", folder_id=folder.id)
    workspace._refresh_notes()

    assert workspace._folder_tree_items["Folder"] is folder_item
    assert folder_item.isExpanded()
    assert workspace._note_tree_items[first.id] is first_item
    assert first_item.text(0) == "First renamed"
    assert second.id not in workspace._note_tree_items
    assert workspace._note_tree_items[added.id].parent() is folder_item
    assert workspace._note_list.currentItem() is first_item
    workspace.close()


def test_outline_refreshes_lazily_and_skips_rebuild_for_unchanged_headings(
    qtbot, notes, monkeypatch,
):
    from app.content import wiki_links

    note = notes.create("Document", "# One\n## Two\nBody")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._refresh_notes()
    workspace._current_note_id = note.id
    workspace._draft_content = "# One\n## Two\nBody"
    workspace._navigation.setCurrentIndex(0)
    calls = []
    original = wiki_links.extract_headings
    monkeypatch.setattr(
        wiki_links, "extract_headings",
        lambda content: (calls.append(content), original(content))[1],
    )
    workspace._outline_signature = None
    workspace._outline_dirty = True

    workspace._on_editor_content_changed(
        "# One\n## Two\nBody", workspace._editor_revision + 1,
    )
    assert calls == []
    assert workspace._outline_dirty
    assert workspace._outline_list.topLevelItemCount() == 0

    workspace._navigation.setCurrentIndex(2)
    assert len(calls) == 1
    assert not workspace._outline_dirty
    top = workspace._outline_list.topLevelItem(0)
    assert top.text(0) == "One"
    assert top.child(0).text(0) == "Two"

    calls.clear()
    workspace._navigation.setCurrentIndex(0)
    workspace._navigation.setCurrentIndex(2)
    assert calls == []

    workspace._on_editor_content_changed(
        "# One\n## Two\nChanged body", workspace._editor_revision + 1,
    )
    assert len(calls) == 1
    assert workspace._outline_list.topLevelItem(0) is top
    workspace.close()
