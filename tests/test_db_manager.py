"""Database connection and referential-integrity regression tests."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.storage.db_manager import DatabaseManager


class DatabaseManagerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.db = DatabaseManager(Path(self._tmp.name) / "notes.db")

    def test_foreign_keys_are_enabled_on_every_connection(self):
        with self.db.get_connection() as conn:
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)

        with self.db.get_connection() as conn:
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_note_delete_cascades_all_note_owned_rows(self):
        with self.db.get_connection() as conn:
            now = "2026-12-29T00:00:00"
            cursor = conn.execute(
                """
                INSERT INTO notes (title, content, note_type, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                ("Cascade test", "", "sticky", now, now),
            )
            note_id = cursor.lastrowid
            tag_id = conn.execute(
                "INSERT INTO tags (name, created_at) VALUES (?, ?)",
                ("cascade", now),
            ).lastrowid
            conn.execute(
                "INSERT INTO note_tags (note_id, tag_id) VALUES (?, ?)",
                (note_id, tag_id),
            )
            conn.execute(
                """
                INSERT INTO attachments
                    (note_id, file_path, file_type, file_size, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (note_id, "image.png", "image/png", 1, now),
            )
            conn.execute(
                "INSERT INTO sticky_settings (note_id, settings) VALUES (?, ?)",
                (note_id, "{}"),
            )
            conn.execute(
                """
                INSERT INTO sticky_reminders (note_id, rule, next_at)
                VALUES (?, ?, ?)
                """,
                (note_id, "daily", now),
            )
            conn.commit()

            conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            conn.commit()

            for table in ("note_tags", "attachments", "sticky_settings", "sticky_reminders"):
                count = conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE note_id = ?", (note_id,)
                ).fetchone()[0]
                self.assertEqual(count, 0, table)

    def test_startup_repairs_legacy_orphaned_rows(self):
        path = self.db.db_path
        raw = sqlite3.connect(path)
        raw.execute("PRAGMA foreign_keys = OFF")
        raw.execute(
            """
            INSERT INTO folders (id, name, parent_id, created_at)
            VALUES (1, 'Legacy folder', 99, '2026-12-29T00:00:00')
            """
        )
        raw.execute(
            """
            INSERT INTO notes (id, title, content, note_type, folder_id, created_at, updated_at)
            VALUES (1, 'Legacy note', '', 'note', 99, '2026-12-29T00:00:00', '2026-12-29T00:00:00')
            """
        )
        raw.execute("INSERT INTO note_tags (note_id, tag_id) VALUES (1, 99)")
        raw.execute(
            """
            INSERT INTO attachments (note_id, file_path, file_type, file_size, created_at)
            VALUES (99, 'missing.png', 'image/png', 1, '2026-12-29T00:00:00')
            """
        )
        raw.execute("INSERT INTO sticky_settings (note_id, settings) VALUES (99, '{}')")
        raw.execute(
            "INSERT INTO sticky_reminders (note_id, rule, next_at) VALUES (99, 'daily', '2026-12-29T00:00:00')"
        )
        raw.commit()
        raw.close()

        manager = DatabaseManager(path)
        with manager.get_connection() as conn:
            self.assertIsNone(conn.execute("SELECT parent_id FROM folders WHERE id = 1").fetchone()[0])
            self.assertIsNone(conn.execute("SELECT folder_id FROM notes WHERE id = 1").fetchone()[0])
            for table in ("note_tags", "attachments", "sticky_settings", "sticky_reminders"):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)


if __name__ == "__main__":
    unittest.main()
