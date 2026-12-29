from app.storage.db_manager import DatabaseManager
from app.storage.note_manager import NoteManager


def test_pin_compatibility_api_handles_positions_tags_and_deleted_notes(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    pinned = notes.create("Pinned", "Body")
    deleted = notes.create("Deleted pin", "Hidden")
    unpinned = notes.create("Unpinned", "Body")
    notes.update(pinned.id, pinned.title, pinned.content, tags=["work"])

    notes.pin_note(str(pinned.id), 12, 34)
    notes.pin_note(deleted.id, 50, 60)
    notes.update_pin_position(str(pinned.id), 21, 43)
    notes.delete(deleted.id)

    visible = notes.get_pinned_notes()
    assert [(note.id, note.tags) for note in visible] == [(pinned.id, ["work"])]
    with notes.db.get_connection() as conn:
        row = conn.execute(
            "SELECT is_pinned,pin_position_x,pin_position_y FROM notes WHERE id=?",
            (pinned.id,),
        ).fetchone()
        unpinned_row = conn.execute(
            "SELECT pin_position_x,pin_position_y FROM notes WHERE id=?",
            (unpinned.id,),
        ).fetchone()
    assert tuple(row) == (1, 21, 43)
    assert tuple(unpinned_row) == (None, None)

    notes.update_pin_position(unpinned.id, 8, 9)
    notes.unpin_note(str(pinned.id))
    assert notes.get_pinned_notes() == []
    with notes.db.get_connection() as conn:
        cleared = conn.execute(
            "SELECT is_pinned,pin_position_x,pin_position_y FROM notes WHERE id=?",
            (pinned.id,),
        ).fetchone()
    assert tuple(cleared) == (0, None, None)
