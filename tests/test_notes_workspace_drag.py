from PyQt6.QtCore import QMimeData, QPointF, Qt
from PyQt6.QtGui import QDropEvent
from PyQt6.QtWidgets import QTreeWidgetItem

from app.storage.db_manager import DatabaseManager
from app.storage.note_manager import NoteManager
from app.ui.notes_workspace import NotesWorkspace, _NoteTreeWidget, _ROLE_KIND, _ROLE_NOTE_ID


def test_dropping_active_note_moves_without_blocking_for_link_scan(qtbot, tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    note = notes.create("Current", "# Current\n\n[[Current]]")
    folder = notes.create_folder("Folder")
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    workspace._load_note(note.id)

    workspace._move_note_to_folder(note.id, folder.id)

    qtbot.waitUntil(
        lambda: not workspace._note_move_pending
        and notes.get(note.id).source_path == "Folder/Current.md",
        timeout=10_000,
    )
    moved = notes.get(note.id)
    expected_content = "# Current\n\n[[Folder/Current]]"
    assert moved.content == expected_content
    assert workspace._current_note_id == note.id
    assert workspace._loaded_source_path == moved.source_path
    assert workspace._draft_content == expected_content
    assert workspace._editor._markdown_path == notes.note_file_path(note.id)

    workspace.shutdown()
    workspace.close()


def test_tree_drop_queues_move_after_qt_drop_event(qtbot):
    tree = _NoteTreeWidget()
    qtbot.addWidget(tree)
    tree.resize(300, 180)
    folder_item = QTreeWidgetItem(["Destination"])
    folder_item.setData(0, _ROLE_NOTE_ID, 7)
    folder_item.setData(0, _ROLE_KIND, "folder")
    tree.addTopLevelItem(folder_item)
    tree.show()
    tree.doItemsLayout()
    tree._dragged_note_id = 41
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

    tree.dropEvent(event)

    assert event.isAccepted()
    assert moved == []
    qtbot.waitUntil(lambda: moved == [(41, 7)])
