"""Tag queries and associations for notes stored in the shared database."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import TYPE_CHECKING

from app.models.note import Note

if TYPE_CHECKING:
    from app.storage.note_manager import NoteManager


class NoteTagOperations:
    """Own note-tag database queries while preserving NoteManager entry points."""

    def __init__(self, manager: NoteManager):
        self._manager = manager

    def get_note_tags_for_id(self, note_id: int) -> list[str]:
        with self._manager.db.get_connection() as conn:
            return self.get_note_tags(conn, note_id)

    def get_note_tags(self, conn: sqlite3.Connection, note_id: int) -> list[str]:
        cursor = conn.execute(
            """
            SELECT t.name FROM tags t
            JOIN note_tags nt ON t.id = nt.tag_id
            WHERE nt.note_id = ?
            ORDER BY t.name
            """,
            (note_id,),
        )
        return [row["name"] for row in cursor.fetchall()]

    def attach_tags(
        self, conn: sqlite3.Connection, notes: list[Note], *, hydrate_files: bool = True,
    ) -> None:
        """Attach tags in one query and optionally hydrate file-backed notes."""
        if not notes:
            return
        ids = [note.id for note in notes]
        placeholders = ",".join("?" * len(ids))
        cursor = conn.execute(
            f"""
            SELECT nt.note_id, t.name FROM tags t
            JOIN note_tags nt ON t.id = nt.tag_id
            WHERE nt.note_id IN ({placeholders})
            ORDER BY t.name
            """,
            ids,
        )
        tags_by_note: dict[int, list[str]] = {}
        for row in cursor.fetchall():
            tags_by_note.setdefault(row["note_id"], []).append(row["name"])
        for note in notes:
            note.tags = tags_by_note.get(note.id, [])
            if hydrate_files and self._manager._is_file_note(note.note_type):
                self._manager._hydrate_file_note(note)

    def get_all_tags(self) -> list[str]:
        self._manager.sync_vault(force=False)
        with self._manager.db.get_connection() as conn:
            cursor = conn.execute("SELECT name FROM tags ORDER BY name")
            return [row["name"] for row in cursor.fetchall()]

    def get_tag_count(self, tag_name: str) -> int:
        self._manager.sync_vault(force=False)
        with self._manager.db.get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT COUNT(DISTINCT n.id) FROM notes n
                JOIN note_tags nt ON n.id = nt.note_id
                JOIN tags t ON nt.tag_id = t.id
                WHERE t.name = ? AND n.is_deleted = 0
                """,
                (tag_name,),
            )
            return cursor.fetchone()[0]

    def get_all_tags_with_count(self) -> list[tuple[str, int]]:
        self._manager.sync_vault(force=False)
        with self._manager.db.get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT t.name, COUNT(DISTINCT n.id) as count
                FROM tags t
                LEFT JOIN note_tags nt ON t.id = nt.tag_id
                LEFT JOIN notes n ON nt.note_id = n.id AND n.is_deleted = 0
                GROUP BY t.id, t.name
                ORDER BY t.name
                """
            )
            return [(row["name"], row["count"]) for row in cursor.fetchall()]

    def search_by_tag(self, tag_name: str) -> list[Note]:
        self._manager.sync_vault(force=False)
        with self._manager.db.get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT DISTINCT n.* FROM notes n
                JOIN note_tags nt ON n.id = nt.note_id
                JOIN tags t ON nt.tag_id = t.id
                WHERE t.name = ? AND n.is_deleted = 0
                ORDER BY n.updated_at DESC
                """,
                (tag_name,),
            )
            notes = [Note.from_row(row) for row in cursor.fetchall()]
            self.attach_tags(conn, notes)
            return notes

    def set_note_tags(self, conn: sqlite3.Connection, note_id: int, tags: list[str]) -> None:
        conn.execute("DELETE FROM note_tags WHERE note_id = ?", (note_id,))
        for tag_name in tags:
            tag_name = tag_name.strip()
            if not tag_name:
                continue
            cursor = conn.execute("SELECT id FROM tags WHERE name = ?", (tag_name,))
            row = cursor.fetchone()
            if row:
                tag_id = row["id"]
            else:
                cursor = conn.execute(
                    "INSERT INTO tags (name, created_at) VALUES (?, ?)",
                    (tag_name, datetime.now().isoformat()),
                )
                tag_id = cursor.lastrowid
            conn.execute(
                "INSERT OR IGNORE INTO note_tags (note_id, tag_id) VALUES (?, ?)",
                (note_id, tag_id),
            )
