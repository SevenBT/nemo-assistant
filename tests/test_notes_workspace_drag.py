from threading import Event

from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt
from PyQt6.QtGui import QDrag, QDropEvent
from PyQt6.QtWidgets import QTreeWidgetItem

from app.storage.db_manager import DatabaseManager
from app.storage.note_manager import NoteManager
from app.i18n import t
from app.ui.notes_workspace import NotesWorkspace, _NoteTreeWidget, _ROLE_KIND, _ROLE_NOTE_ID


def test_dropping_active_note_moves_without_blocking_for_link_scan(qtbot, tmp_path, monkeypatch):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    note = notes.create("Current", "# Current\n\n[[Current]]")
    folder = notes.create_folder("Folder")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._load_note(note.id)
    failed = []
    monkeypatch.setattr(
        workspace, "_show_link_update_failures", lambda plan: failed.extend(plan.failed_references),
    )

    workspace._move_note_to_folder(note.id, folder.id)

    qtbot.waitUntil(
        lambda: not workspace._note_move_pending
        and notes.get(note.id).source_path == "Folder/Current.md",
        timeout=10_000,
    )
    moved = notes.get(note.id)
    assert not failed
    expected_content = "# Current\n\n[[Folder/Current]]"
    assert moved.content == expected_content
    assert workspace._current_note_id == note.id
    assert workspace._loaded_source_path == moved.source_path
    assert workspace._draft_content == expected_content
    assert workspace._editor._markdown_path == notes.note_file_path(note.id)

    workspace.shutdown()
    workspace.close()


def test_tree_drop_queues_move_after_qt_drop_event(qtbot, monkeypatch):
    tree = _NoteTreeWidget()
    qtbot.addWidget(tree)
    tree.resize(300, 180)
    folder_item = QTreeWidgetItem(["Destination"])
    folder_item.setData(0, _ROLE_NOTE_ID, 7)
    folder_item.setData(0, _ROLE_KIND, "folder")
    tree.addTopLevelItem(folder_item)
    note_item = QTreeWidgetItem(tree, ["Note"])
    note_item.setData(0, _ROLE_NOTE_ID, 41)
    note_item.setData(0, _ROLE_KIND, "note")
    tree.setCurrentItem(note_item)
    tree.show()
    tree.doItemsLayout()
    position = tree.visualItemRect(folder_item).center()
    event = QDropEvent(
        QPointF(position),
        Qt.DropAction.MoveAction,
        QMimeData(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    moved = []
    tree.moveRequested.connect(lambda note_id, folder_id: moved.append((note_id, folder_id)))

    def drop(_drag, _actions):
        tree.dropEvent(event)
        return event.dropAction()

    monkeypatch.setattr(QDrag, "exec", drop)
    tree.startDrag(Qt.DropAction.MoveAction)
    assert event.isAccepted()
    assert tree.topLevelItem(1) is note_item
    assert moved == []
    qtbot.waitUntil(lambda: moved == [(41, 7)])


def test_clicking_folder_arrow_does_not_activate_current_note(qtbot):
    tree = _NoteTreeWidget()
    qtbot.addWidget(tree)
    folder = QTreeWidgetItem(tree, ["Folder"])
    QTreeWidgetItem(folder, ["Child"])
    note = QTreeWidgetItem(tree, ["Current"])
    note.setData(0, _ROLE_KIND, "note")
    note.setData(0, _ROLE_NOTE_ID, 1)
    tree.show()
    tree.doItemsLayout()
    tree.setCurrentItem(note)
    activated = []
    tree.noteActivated.connect(activated.append)
    rect = tree.visualItemRect(folder)

    qtbot.mouseClick(
        tree.viewport(), Qt.MouseButton.LeftButton,
        pos=QPoint(rect.left() - tree.indentation() // 2, rect.center().y()),
    )
    assert folder.isExpanded()
    assert activated == []
    qtbot.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=tree.visualItemRect(note).center())
    assert activated == [1]


def test_slow_move_commit_keeps_tree_responsive_and_reparents_existing_row(qtbot, notes, monkeypatch):
    note = notes.create("Current", "# Current")
    dest = notes.create_folder("Destination")
    other = notes.create_folder("Other")
    notes.create("Another", folder_id=other.id)
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._refresh_notes()
    item = workspace._note_tree_items[note.id]
    dest_item = workspace._folder_tree_items["Destination"]
    other_item = workspace._folder_tree_items["Other"]
    started, released = Event(), Event()
    move = notes.move_note_to_folder

    def slow_move(*args, **kwargs):
        started.set()
        if not released.wait(5):
            raise TimeoutError("Test did not release the move")
        return move(*args, **kwargs)

    monkeypatch.setattr(notes, "move_note_to_folder", slow_move)
    workspace._move_note_to_folder(note.id, dest.id)
    try:
        qtbot.waitUntil(started.is_set)
        assert workspace._note_list.isEnabled()
        assert item.parent() is None
        other_item.setExpanded(True)
        assert other_item.isExpanded()
    finally:
        released.set()

    qtbot.waitUntil(lambda: not workspace._note_move_pending)
    qtbot.waitUntil(lambda: not workspace._refresh_task_running)
    assert workspace._note_tree_items[note.id] is item
    assert item.parent() is dest_item
    assert dest_item.isExpanded()
    assert other_item.isExpanded()
    assert notes.get(note.id).source_path == "Destination/Current.md"
    workspace.close()


def test_move_rechecks_linked_files_after_confirmation(qtbot, notes, monkeypatch):
    source = notes.create("Source")
    reference = notes.create("Reference", "[[Source]] and [source](Source.md)")
    other = notes.create_folder("Other")
    notes.create("Source", folder_id=other.id)
    dest = notes.create_folder("Destination")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._refresh_notes()
    item = workspace._note_tree_items[source.id]
    confirmed = []

    def confirm(plan):
        assert plan.ambiguous_references
        assert plan.updates
        notes.update(reference.id, reference.title, "An external edit")
        confirmed.append(True)
        return True

    monkeypatch.setattr(workspace, "_confirm_link_warnings", confirm)
    workspace._move_note_to_folder(source.id, dest.id)
    qtbot.waitUntil(lambda: not workspace._note_move_pending)

    assert confirmed == [True]
    assert notes.get(reference.id).content == "An external edit"
    assert notes.get(source.id).source_path == "Source.md"
    assert item.parent() is None
    assert workspace._status.text() == t("notes.workspace.moveConflict")
    workspace.close()
