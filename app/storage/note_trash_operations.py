"""Trash lifecycle operations for database- and Markdown-backed notes."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Union

from app.models.note import Note
from app.storage.markdown_vault import VaultConflictError

if TYPE_CHECKING:
    from app.storage.note_manager import NoteManager


class NoteTrashOperations:
    """Coordinate note soft deletion, restoration, and permanent removal."""

    def __init__(self, manager: NoteManager):
        self._manager = manager

    def delete(self, note_id: Union[str, int]) -> None:
        manager = self._manager
        note_id = manager._normalize_id(note_id)
        note = manager.get(note_id)
        if note is not None and manager._is_file_note(note.note_type) and note.source_path:
            source = manager.vault.resolve_path(note.source_path)
            if source.is_file():
                now = datetime.now().isoformat()
                note_file = manager.vault.read(source, note_id=note_id)
                manager.vault.write(replace(note_file, updated_at=now))
                trashed_path = manager.vault.delete(source)
                with manager.db.get_connection() as conn:
                    conn.execute(
                        "UPDATE notes SET content='',source_path=?,is_deleted=1,deleted_at=?,updated_at=? WHERE id=?",
                        (manager.vault.relative_path(trashed_path), now, now, note_id),
                    )
                    conn.commit()
                return
        with manager.db.get_connection() as conn:
            now = datetime.now().isoformat()
            conn.execute(
                "UPDATE notes SET is_deleted=1,deleted_at=?,updated_at=? WHERE id=?",
                (now, now, note_id),
            )
            conn.execute("UPDATE sticky_reminders SET enabled=0 WHERE note_id=?", (note_id,))
            conn.commit()

    def get_trash(self) -> list[Note]:
        with self._manager.db.get_connection() as conn:
            cursor = conn.execute(
                "SELECT * FROM notes WHERE is_deleted=1 ORDER BY updated_at DESC"
            )
            notes = [Note.from_row(row) for row in cursor.fetchall()]
            self._manager._attach_tags(conn, notes)
            return notes

    def trash_count(self) -> int:
        with self._manager.db.get_connection() as conn:
            cursor = conn.execute("SELECT COUNT(*) FROM notes WHERE is_deleted=1")
            return cursor.fetchone()[0]

    def restore(self, note_id: Union[str, int]) -> bool:
        manager = self._manager
        note_id = manager._normalize_id(note_id)
        with manager.db.get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM notes WHERE id=? AND is_deleted=1", (note_id,)
            ).fetchone()
        if row is None:
            return False
        note = Note.from_row(row)
        if manager._is_file_note(note.note_type) and note.source_path:
            trash_path = manager.vault.resolve_path(note.source_path)
            if trash_path.is_file():
                try:
                    restored = manager.vault.restore(trash_path)
                except VaultConflictError:
                    destination = manager._unique_note_path(
                        manager._folder_path(note.folder_id), note.title
                    )
                    restored = manager.vault.restore(trash_path, destination=destination)
                with manager.db.get_connection() as conn:
                    conn.execute(
                        "UPDATE notes SET source_path=?,is_deleted=0,deleted_at=NULL WHERE id=?",
                        (manager.vault.relative_path(restored.path), note_id),
                    )
                    conn.commit()
                return True
        with manager.db.get_connection() as conn:
            cursor = conn.execute(
                "UPDATE notes SET is_deleted=0,deleted_at=NULL WHERE id=? AND is_deleted=1",
                (note_id,),
            )
            conn.commit()
            return cursor.rowcount > 0

    def purge(self, note_id: Union[str, int]) -> None:
        manager = self._manager
        note_id = manager._normalize_id(note_id)
        note = next((item for item in self.get_trash() if item.id == note_id), None)
        with manager.db.get_connection() as conn:
            exists = conn.execute(
                "SELECT 1 FROM notes WHERE id=? AND is_deleted=1", (note_id,)
            ).fetchone()
        if not exists:
            return
        if note is not None and manager._is_file_note(note.note_type) and note.source_path:
            trash_path = manager.vault.resolve_path(note.source_path)
            if trash_path.is_file():
                manager.vault.purge(trash_path)
        with manager.db.get_connection() as conn:
            conn.execute("DELETE FROM sticky_settings WHERE note_id=?", (note_id,))
            conn.execute("DELETE FROM sticky_reminders WHERE note_id=?", (note_id,))
            conn.execute("DELETE FROM notes WHERE id=?", (note_id,))
            conn.commit()
        if note is not None and manager._is_file_note(note.note_type):
            from app.storage.note_conversation_store import NoteConversationStore

            NoteConversationStore(manager.vault.root).clear(note_id)

    def purge_all(self) -> None:
        manager = self._manager
        trashed_notes = self.get_trash()
        file_note_ids = []
        for note in trashed_notes:
            if manager._is_file_note(note.note_type) and note.source_path:
                trash_path = manager.vault.resolve_path(note.source_path)
                if trash_path.is_file():
                    manager.vault.purge(trash_path)
                file_note_ids.append(note.id)
        with manager.db.get_connection() as conn:
            conn.execute(
                "DELETE FROM sticky_settings WHERE note_id IN "
                "(SELECT id FROM notes WHERE is_deleted=1)"
            )
            conn.execute(
                "DELETE FROM sticky_reminders WHERE note_id IN "
                "(SELECT id FROM notes WHERE is_deleted=1)"
            )
            conn.execute("DELETE FROM notes WHERE is_deleted=1")
            conn.commit()
        if file_note_ids:
            from app.storage.note_conversation_store import NoteConversationStore

            store = NoteConversationStore(manager.vault.root)
            for note_id in file_note_ids:
                store.clear(note_id)
