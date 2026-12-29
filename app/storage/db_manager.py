"""
SQLite 数据库管理器。

负责数据库连接、表结构创建、索引和触发器管理。
"""

import sqlite3
from pathlib import Path
from typing import Optional

from app.config.config import DATA_DIR


class DatabaseManager:
    """SQLite 数据库管理器，提供连接和表结构初始化。"""

    def __init__(self, db_path: Optional[Path] = None):
        """
        初始化数据库管理器。

        Args:
            db_path: 数据库文件路径，默认为 DATA_DIR / "notes.db"
        """
        self.db_path = db_path or (DATA_DIR / "notes.db")
        self._ensure_schema()

    def get_connection(self) -> sqlite3.Connection:
        """
        获取数据库连接。

        Returns:
            sqlite3.Connection: 数据库连接对象
        """
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        # SQLite foreign-key enforcement is disabled by default and applies
        # independently to every connection.
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _ensure_schema(self):
        """确保数据库表结构存在，如果不存在则创建。"""
        with self.get_connection() as conn:
            self._create_tables(conn)
            self._cleanup_orphaned_rows(conn)
            self._create_indexes(conn)
            self._create_triggers(conn)

    def _create_tables(self, conn: sqlite3.Connection):
        """创建所有表结构。"""
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS folders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                parent_id INTEGER,
                sort_order INTEGER NOT NULL DEFAULT 0,
                path TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (parent_id) REFERENCES folders(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL DEFAULT '新笔记',
                content TEXT NOT NULL DEFAULT '',
                note_type TEXT NOT NULL DEFAULT 'note',
                folder_id INTEGER,
                source_path TEXT,
                file_hash TEXT,
                file_mtime_ns INTEGER,
                file_size INTEGER,
                priority TEXT,
                due_date TEXT,
                recurrence TEXT,
                is_completed INTEGER NOT NULL DEFAULT 0,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                is_pinned INTEGER NOT NULL DEFAULT 0,
                pin_position_x INTEGER,
                pin_position_y INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                deleted_at TEXT,
                FOREIGN KEY (folder_id) REFERENCES folders(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS note_tags (
                note_id INTEGER NOT NULL,
                tag_id INTEGER NOT NULL,
                PRIMARY KEY (note_id, tag_id),
                FOREIGN KEY (note_id) REFERENCES notes(id) ON DELETE CASCADE,
                FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                note_id INTEGER NOT NULL,
                file_path TEXT NOT NULL,
                file_type TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (note_id) REFERENCES notes(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS sticky_settings (
                note_id INTEGER PRIMARY KEY,
                settings TEXT NOT NULL DEFAULT '{}',
                FOREIGN KEY (note_id) REFERENCES notes(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS sticky_reminders (
                note_id INTEGER PRIMARY KEY,
                rule TEXT NOT NULL,
                next_at TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY (note_id) REFERENCES notes(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS sticky_templates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                content TEXT NOT NULL,
                settings TEXT NOT NULL DEFAULT '{}'
            );
            """
        )
        conn.commit()
        # Migrate existing databases: add missing columns
        cols = [r[1] for r in conn.execute("PRAGMA table_info(notes)").fetchall()]
        if "folder_id" not in cols:
            conn.execute("ALTER TABLE notes ADD COLUMN folder_id INTEGER REFERENCES folders(id) ON DELETE SET NULL")
            conn.commit()

        if "source_path" not in cols:
            conn.execute("ALTER TABLE notes ADD COLUMN source_path TEXT")
            conn.commit()
        if "file_hash" not in cols:
            conn.execute("ALTER TABLE notes ADD COLUMN file_hash TEXT")
            conn.commit()
        for column, column_type in (("file_mtime_ns", "INTEGER"), ("file_size", "INTEGER")):
            if column not in cols:
                conn.execute(f"ALTER TABLE notes ADD COLUMN {column} {column_type}")
                conn.commit()
        folder_cols = [r[1] for r in conn.execute("PRAGMA table_info(folders)").fetchall()]
        if "path" not in folder_cols:
            conn.execute("ALTER TABLE folders ADD COLUMN path TEXT")
            conn.commit()
        if "sort_order" not in cols:
            conn.execute("ALTER TABLE notes ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")
            # Initialise sort_order from current updated_at ordering so existing notes keep their visual order
            conn.execute("""
                UPDATE notes SET sort_order = (
                    SELECT COUNT(*) FROM notes n2
                    WHERE n2.is_deleted = 0
                      AND (n2.folder_id IS notes.folder_id OR (n2.folder_id IS NULL AND notes.folder_id IS NULL))
                      AND n2.updated_at > notes.updated_at
                )
            """)
            conn.commit()

    def _cleanup_orphaned_rows(self, conn: sqlite3.Connection) -> None:
        """Repair rows left by databases created before foreign keys were enabled."""
        conn.execute(
            """
            UPDATE folders
            SET parent_id = NULL
            WHERE parent_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM folders parent WHERE parent.id = folders.parent_id
              )
            """
        )
        conn.execute(
            """
            UPDATE notes
            SET folder_id = NULL
            WHERE folder_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM folders folder WHERE folder.id = notes.folder_id
              )
            """
        )
        conn.execute(
            """
            DELETE FROM note_tags
            WHERE NOT EXISTS (SELECT 1 FROM notes WHERE notes.id = note_tags.note_id)
               OR NOT EXISTS (SELECT 1 FROM tags WHERE tags.id = note_tags.tag_id)
            """
        )
        conn.execute(
            """
            DELETE FROM attachments
            WHERE NOT EXISTS (SELECT 1 FROM notes WHERE notes.id = attachments.note_id)
            """
        )
        conn.execute(
            """
            DELETE FROM sticky_settings
            WHERE NOT EXISTS (SELECT 1 FROM notes WHERE notes.id = sticky_settings.note_id)
            """
        )
        conn.execute(
            """
            DELETE FROM sticky_reminders
            WHERE NOT EXISTS (SELECT 1 FROM notes WHERE notes.id = sticky_reminders.note_id)
            """
        )
        conn.commit()

    def _create_indexes(self, conn: sqlite3.Connection):
        """创建索引以优化查询性能。"""
        conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_notes_sort_order ON notes(folder_id, sort_order);
            CREATE INDEX IF NOT EXISTS idx_notes_is_deleted ON notes(is_deleted);
            CREATE INDEX IF NOT EXISTS idx_notes_is_pinned ON notes(is_pinned);
            CREATE INDEX IF NOT EXISTS idx_notes_note_type ON notes(note_type);
            CREATE INDEX IF NOT EXISTS idx_notes_updated_at ON notes(updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_notes_due_date ON notes(due_date);
            CREATE INDEX IF NOT EXISTS idx_notes_folder_id ON notes(folder_id);
            CREATE INDEX IF NOT EXISTS idx_tags_name ON tags(name);
            CREATE INDEX IF NOT EXISTS idx_attachments_note_id ON attachments(note_id);
            CREATE INDEX IF NOT EXISTS idx_folders_parent_id ON folders(parent_id);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_folders_path ON folders(path) WHERE path IS NOT NULL;
            """
        )
        conn.commit()

    def _create_triggers(self, conn: sqlite3.Connection):
        """Remove the legacy trigger; content mutations write local ISO times.

        The old trigger timestamped moves/pins and overwrote application times
        with UTC text, making merely viewing a pinned note appear to edit it.
        """
        conn.execute("DROP TRIGGER IF EXISTS update_notes_timestamp")
        conn.commit()

