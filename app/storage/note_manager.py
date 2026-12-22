"""
Note manager backed by SQLite.

Provides note CRUD, trash management, tag management, and desktop-pin support.

笔记管理器，使用 SQLite 存储。
提供笔记的 CRUD 操作、回收站管理、标签管理和桌面固定功能。
"""

import sqlite3
import hashlib
import logging
import os
import re
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime
from dataclasses import replace
from functools import wraps
from pathlib import Path, PurePosixPath
from time import monotonic
from typing import Optional, Union

from app.models.note import Note, Folder
from app.content.note_links import LinkUpdatePlan, plan_note_link_updates
from app.storage.db_manager import DatabaseManager
from app.storage.markdown_vault import MarkdownVault, VaultConflictError, VaultNote
from app.storage.sticky_store import StickyStore
from app.config.config import DATA_DIR, NOTES_IMAGES_DIR, NOTES_VAULT_DIR, cfg

logger = logging.getLogger(__name__)
_FILE_NOTE_TYPES = {"note", "todo", "daily"}


def _is_legacy_rich_text_note(content: str) -> bool:
    """Return whether content is a complete HTML document from the legacy editor."""
    normalized = content.lstrip("\ufeff \t\r\n").lower()
    if not normalized.startswith(("<!doctype html", "<html")):
        return False
    return "</html>" in normalized or "<body" in normalized


def _legacy_rich_text_to_markdown(content: str) -> str:
    """Convert a complete legacy editor HTML document while leaving Markdown intact."""
    if not _is_legacy_rich_text_note(content):
        return content
    try:
        import html2text
    except ImportError:
        return content
    converter = html2text.HTML2Text()
    converter.ignore_links = False
    converter.ignore_images = False
    converter.body_width = 0
    return converter.handle(content).strip()


def _serialized_vault_operation(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._vault_operation_lock:
            return method(self, *args, **kwargs)

    return wrapped


class NoteManager(StickyStore):
    """笔记管理器，负责笔记的增删改查和回收站管理。"""

    def __init__(self, db_manager: Optional[DatabaseManager] = None, vault_dir: Path | str | None = None):
        """
        初始化笔记管理器。

        Args:
            db_manager: 数据库管理器实例，默认创建新实例
        """
        self.db = db_manager or DatabaseManager()
        self._vault_operation_lock = threading.RLock()
        self._uses_app_vault = Path(self.db.db_path).resolve() == (DATA_DIR / "notes.db").resolve()
        if vault_dir is None:
            configured = cfg.get(cfg.noteVaultPath) if self._uses_app_vault else None
            vault_dir = configured or (NOTES_VAULT_DIR if self._uses_app_vault else self.db.db_path.parent / "vault")
        self.vault = MarkdownVault(vault_dir)
        self._vault_syncing = False
        self._last_vault_sync = 0.0
        self.last_link_update_plan = LinkUpdatePlan()
        self._backup_legacy_note_bodies()
        self.migrate_html_to_markdown()
        self._prepare_legacy_folders()
        self._migrate_legacy_notes_to_files()
        self.sync_vault()

    @property
    def vault_dir(self) -> Path:
        return self.vault.root

    @contextmanager
    def serialized_vault_access(self):
        """Keep a workspace snapshot consistent with vault reconciliation and writes."""
        with self._vault_operation_lock:
            yield

    @_serialized_vault_operation
    def note_file_path(self, note_id: int | str) -> Path | None:
        note = self.get(note_id)
        if note is None or not self._is_file_note(note.note_type) or not note.source_path:
            return None
        path = self.vault.resolve_path(note.source_path)
        return path if path.is_file() else None

    @_serialized_vault_operation
    def note_asset_directory(self, note_id: int | str) -> Path | None:
        path = self.note_file_path(note_id)
        return self.vault.attachment_directory(path) if path is not None else None

    @_serialized_vault_operation
    def add_note_attachment(self, note_id: int | str, data: bytes, filename: str | None = None) -> str:
        path = self.note_file_path(note_id)
        if path is None:
            raise FileNotFoundError(f"Markdown note {note_id} is unavailable")
        return self.vault.add_attachment(path, data, filename=filename)

    @_serialized_vault_operation
    def get_by_path(self, path: Path | str) -> Note | None:
        resolved = self.vault._safe_note_path(path, allow_trash=False)
        relative = self.vault.relative_path(resolved)
        with self.db.get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM notes WHERE source_path=? AND is_deleted=0",
                (relative,),
            ).fetchone()
            if row is not None:
                note = Note.from_row(row)
                note.tags = self._get_note_tags(conn, note.id)
                return self._hydrate_file_note(note)
        note_file = self.vault.read(resolved)
        self.sync_vault()
        with self.db.get_connection() as conn:
            if note_file.id is not None:
                row = conn.execute(
                    "SELECT * FROM notes WHERE id=? AND is_deleted=0", (note_file.id,)
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM notes WHERE source_path=? AND is_deleted=0", (relative,)
                ).fetchone()
            if row is None:
                return None
            note = Note.from_row(row)
            note.tags = self._get_note_tags(conn, note.id)
        return self._hydrate_file_note(note)

    @_serialized_vault_operation
    def duplicate(self, note_id: int | str, title: str | None = None) -> Note | None:
        note = self.get(note_id)
        if note is None:
            return None
        duplicate_title = title or f"{note.title} - copy"
        if not self._is_file_note(note.note_type):
            duplicate = self.create(duplicate_title, note.content, note.note_type)
            return self.update(
                duplicate.id, duplicate_title, note.content, tags=note.tags,
                priority=note.priority, due_date=note.due_date, recurrence=note.recurrence,
            )

        source = self.note_file_path(note.id)
        if source is None:
            raise FileNotFoundError(f"Markdown note {note_id} is unavailable")
        note_id_new = self._allocate_note_id()
        destination = self._unique_note_path(self._folder_path(note.folder_id), duplicate_title)
        copied = self.vault.copy(source, destination, note_id=note_id_new)
        copied = self.vault.write(replace(copied, title=duplicate_title, tags=note.tags))
        self._index_file(copied, note_id_new)
        return self.get(note_id_new)

    @_serialized_vault_operation
    def set_vault_dir(self, path: Path | str) -> None:
        """Switch to a Markdown vault and rebuild the local note index from it."""
        target = Path(path).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        if target == self.vault.root:
            return
        self.sync_vault()
        with self.db.get_connection() as conn:
            conn.execute("UPDATE folders SET path=NULL")
            conn.commit()
        self.vault = MarkdownVault(target)
        if self._uses_app_vault:
            cfg.set(cfg.noteVaultPath, str(target))
            cfg.save()
        self._prepare_legacy_folders()
        self.sync_vault()

    @staticmethod
    def _is_file_note(note_type: str) -> bool:
        return note_type in _FILE_NOTE_TYPES

    def _backup_legacy_note_bodies(self) -> None:
        database_path = Path(self.db.db_path)
        backup_path = database_path.with_name(database_path.name + ".pre-vault.bak")
        if not database_path.is_file() or backup_path.exists():
            return
        with self.db.get_connection() as conn:
            legacy = conn.execute(
                """SELECT 1 FROM notes
                   WHERE note_type IN ('note','todo','daily')
                     AND source_path IS NULL AND content != '' LIMIT 1"""
            ).fetchone()
        if legacy is None:
            return
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=backup_path.name + ".", suffix=".tmp", dir=backup_path.parent,
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        source = target = None
        try:
            source = sqlite3.connect(database_path)
            target = sqlite3.connect(temporary)
            source.backup(target)
            target.close()
            target = None
            source.close()
            source = None
            os.replace(temporary, backup_path)
        except Exception:
            if target is not None:
                target.close()
            if source is not None:
                source.close()
            temporary.unlink(missing_ok=True)
            logger.exception("Could not preserve the legacy notes database before file migration")
            raise

    @staticmethod
    def _safe_folder_name(name: str) -> str:
        safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", name.strip()).rstrip(" .")
        return safe[:120] or "Folder"

    def _prepare_legacy_folders(self) -> None:
        """Give pre-existing logical folders stable vault-relative paths."""
        self.vault.root.mkdir(parents=True, exist_ok=True)
        with self.db.get_connection() as conn:
            rows = conn.execute("SELECT * FROM folders ORDER BY id").fetchall()
            by_id = {row["id"]: row for row in rows}
            resolved: dict[int, str] = {}

            def folder_path(folder_id: int, pending: set[int] | None = None) -> str:
                if folder_id in resolved:
                    return resolved[folder_id]
                row = by_id[folder_id]
                saved_path = row["path"] if "path" in row.keys() else None
                if saved_path:
                    resolved[folder_id] = PurePosixPath(saved_path).as_posix()
                    return resolved[folder_id]
                pending = set() if pending is None else pending
                if folder_id in pending:
                    raise ValueError("Folder hierarchy contains a cycle")
                pending.add(folder_id)
                parent = row["parent_id"]
                parent_path = folder_path(parent, pending) if parent in by_id else ""
                part = self._safe_folder_name(row["name"])
                resolved[folder_id] = str(PurePosixPath(parent_path, part)) if parent_path else part
                return resolved[folder_id]

            for row in rows:
                had_saved_path = bool(row["path"] if "path" in row.keys() else None)
                path = folder_path(row["id"])
                parent_path = str(PurePosixPath(path).parent)
                parent_id = next(
                    (folder_id for folder_id, value in resolved.items() if value == parent_path), None
                ) if parent_path != "." else None
                conn.execute(
                    "UPDATE folders SET path=?, parent_id=? WHERE id=?",
                    (path, parent_id, row["id"]),
                )
                if not had_saved_path:
                    self.vault.resolve_path(path).mkdir(parents=True, exist_ok=True)
            conn.commit()

    def _folder_path(self, folder_id: int | None) -> Path:
        if folder_id is None:
            return self.vault.root
        with self.db.get_connection() as conn:
            row = conn.execute("SELECT path FROM folders WHERE id=?", (folder_id,)).fetchone()
        if row is None or not row["path"]:
            raise ValueError(f"Folder {folder_id} does not exist")
        return self.vault.resolve_path(row["path"])

    def _unique_note_path(self, directory: Path, title: str, current: Path | None = None) -> Path:
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", title.strip()).rstrip(" .")
        stem = (stem[:160].rstrip(" .") or "未命名")
        relative_directory = directory.relative_to(self.vault.root)
        destination = self.vault.resolve_path(relative_directory / f"{stem}.md")
        if destination == current or not destination.exists():
            return destination
        suffix = 2
        while True:
            candidate = self.vault.resolve_path(relative_directory / f"{stem} ({suffix}).md")
            if candidate == current or not candidate.exists():
                return candidate
            suffix += 1

    def _folder_id_for_relative_path(self, relative_path: str) -> int | None:
        if not relative_path or relative_path == ".":
            return None
        relative = PurePosixPath(relative_path).as_posix()
        parent_id = None
        current = ""
        with self.db.get_connection() as conn:
            for part in PurePosixPath(relative).parts:
                current = str(PurePosixPath(current, part)) if current else part
                row = conn.execute("SELECT id FROM folders WHERE path=?", (current,)).fetchone()
                if row:
                    parent_id = row["id"]
                    continue
                now = datetime.now().isoformat()
                cursor = conn.execute(
                    "INSERT INTO folders(name,parent_id,sort_order,path,created_at) VALUES(?,?,?,?,?)",
                    (part, parent_id, 0, current, now),
                )
                parent_id = cursor.lastrowid
            conn.commit()
        return parent_id

    def _sync_disk_folders(self) -> None:
        self.vault.root.mkdir(parents=True, exist_ok=True)
        directories = []
        for path in self.vault.root.rglob("*"):
            if not path.is_dir():
                continue
            try:
                resolved = path.resolve()
                relative = resolved.relative_to(self.vault.root)
            except (OSError, ValueError):
                continue
            if any(part.startswith(".") for part in relative.parts):
                continue
            directories.append(relative.as_posix())
        for relative in sorted(directories, key=lambda value: (value.count("/"), value.casefold())):
            self._folder_id_for_relative_path(relative)

    def _prune_missing_folders(self) -> None:
        directories = set()
        for path in self.vault.root.rglob("*"):
            if not path.is_dir():
                continue
            try:
                relative = path.resolve().relative_to(self.vault.root).as_posix()
            except (OSError, ValueError):
                continue
            if not any(part.startswith(".") for part in PurePosixPath(relative).parts):
                directories.add(relative)
        with self.db.get_connection() as conn:
            rows = conn.execute("SELECT id,path FROM folders WHERE path IS NOT NULL").fetchall()
            used = {
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT folder_id FROM notes WHERE note_type='sticky' AND folder_id IS NOT NULL"
                )
            }
            parent_by_id = {
                row["id"]: row[0]
                for row in conn.execute("SELECT id,parent_id FROM folders").fetchall()
            }
            pending = list(used)
            while pending:
                parent = parent_by_id.get(pending.pop())
                if parent is not None and parent not in used:
                    used.add(parent)
                    pending.append(parent)
            missing_ids = [
                row["id"] for row in rows
                if row["path"] not in directories and row["id"] not in used
            ]
            if missing_ids:
                placeholders = ",".join("?" for _ in missing_ids)
                conn.execute(f"DELETE FROM folders WHERE id IN ({placeholders})", missing_ids)
                conn.commit()

    def _index_file(self, note_file: VaultNote, note_id: int, *, existing=None) -> None:
        relative_path = self.vault.relative_path(note_file.path)
        relative_parent = note_file.path.parent.relative_to(self.vault.root)
        if relative_parent.parts and relative_parent.parts[0] == ".trash":
            folder_id = existing["folder_id"] if existing is not None else None
        else:
            folder_id = self._folder_id_for_relative_path(relative_parent.as_posix())
        note_type = note_file.note_type if note_file.note_type in _FILE_NOTE_TYPES else "note"
        stat = note_file.path.stat()
        unchanged_file = (
            existing is not None
            and existing["source_path"] == relative_path
            and existing["file_mtime_ns"] == stat.st_mtime_ns
            and existing["file_size"] == stat.st_size
        )
        file_hash = (
            existing["file_hash"] if unchanged_file
            else hashlib.sha256(note_file.path.read_bytes()).hexdigest()
        )
        same_file_content = unchanged_file or (existing is not None and existing["file_hash"] == file_hash)
        created_at = (
            existing["created_at"] if same_file_content else note_file.created_at
        ) or datetime.fromtimestamp(note_file.path.stat().st_ctime).astimezone().isoformat()
        updated_at = (
            existing["updated_at"] if same_file_content else note_file.updated_at
        ) or datetime.fromtimestamp(note_file.path.stat().st_mtime).astimezone().isoformat()
        if (
            existing is not None and not same_file_content
            and updated_at == existing["updated_at"]
        ):
            updated_at = datetime.fromtimestamp(note_file.path.stat().st_mtime).astimezone().isoformat()
        values = (
            note_file.path.stem,
            "",
            note_type,
            folder_id,
            relative_path,
            file_hash,
            stat.st_mtime_ns,
            stat.st_size,
            note_file.priority,
            note_file.due_date,
            note_file.recurrence,
            int(note_file.is_completed),
            created_at,
            updated_at,
            note_id,
        )
        with self.db.get_connection() as conn:
            if existing is None:
                conn.execute(
                    """INSERT INTO notes
                       (id,title,content,note_type,folder_id,source_path,file_hash,file_mtime_ns,file_size,priority,due_date,recurrence,
                        is_completed,created_at,updated_at,is_deleted)
                       VALUES (?,?,?, ?,?,?,?,?,?, ?,?,?, ?,?,?,0)""",
                    (note_id, *values[:-1]),
                )
            else:
                conn.execute(
                    """UPDATE notes SET title=?,content=?,note_type=?,folder_id=?,source_path=?,file_hash=?,file_mtime_ns=?,file_size=?,priority=?,
                       due_date=?,recurrence=?,is_completed=?,created_at=?,updated_at=?,is_deleted=0,deleted_at=NULL
                       WHERE id=?""",
                    values,
                )
            self._set_note_tags(conn, note_id, note_file.tags)
            conn.commit()

    def _migrate_legacy_notes_to_files(self) -> None:
        """Export database-only Markdown notes once, then clear their body column."""
        with self.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM notes WHERE note_type IN ('note','todo','daily') ORDER BY id"
            ).fetchall()
        for row in rows:
            if row["source_path"]:
                continue
            existing = self.vault.find_by_id(row["id"])
            if existing is not None:
                if row["content"] and existing.content != row["content"]:
                    # Keep both copies if an external file collides with a legacy row.
                    new_id = self._allocate_note_id()
                    existing = self._assign_file_note_id(existing, new_id)
                    self._index_file(existing, new_id)
                    existing = None
                else:
                    existing = self.vault.write(replace(
                        existing,
                        title=existing.path.stem,
                        tags=self._get_note_tags_for_id(row["id"]),
                        note_type=row["note_type"],
                        created_at=row["created_at"],
                        updated_at=row["updated_at"],
                        priority=row["priority"],
                        due_date=row["due_date"],
                        recurrence=row["recurrence"],
                        is_completed=bool(row["is_completed"]),
                    ))
            if existing is None:
                note_file = self.vault.create(
                    row["id"], row["title"], row["content"],
                    directory=self._folder_path(row["folder_id"]),
                    tags=self._get_note_tags_for_id(row["id"]),
                    note_type=row["note_type"],
                    priority=row["priority"],
                    due_date=row["due_date"],
                    recurrence=row["recurrence"],
                    is_completed=bool(row["is_completed"]),
                )
                note_file = self.vault.write(replace(
                    note_file,
                    created_at=row["created_at"],
                    updated_at=row["updated_at"],
                ))
            else:
                note_file = existing
                if note_file.id is None:
                    note_file = self._assign_file_note_id(note_file, row["id"])
            note_file = self._migrate_legacy_images(note_file)
            if bool(row["is_deleted"]):
                trash_path = self.vault.delete(note_file.path)
                note_file = self.vault.read(trash_path)
            relative_path = self.vault.relative_path(note_file.path)
            with self.db.get_connection() as conn:
                conn.execute(
                    "UPDATE notes SET content='',source_path=?,file_hash=? WHERE id=?",
                    (relative_path, hashlib.sha256(note_file.path.read_bytes()).hexdigest(), row["id"]),
                )
                conn.commit()

    def _migrate_legacy_images(self, note_file: VaultNote) -> VaultNote:
        """Copy legacy global note images beside their Markdown file."""
        pattern = re.compile(r'(!\[[^\]]*\]\()([^\s)]+)([^)]*\))')
        content = note_file.content
        replacements: dict[str, str] = {}
        for match in pattern.finditer(content):
            reference = match.group(2).strip("<>")
            if not reference.startswith("images/"):
                continue
            image_path = (NOTES_IMAGES_DIR / Path(reference).name).resolve()
            try:
                image_path.relative_to(NOTES_IMAGES_DIR.resolve())
            except ValueError:
                continue
            if not image_path.is_file():
                continue
            migrated_reference = self.vault.add_attachment(
                note_file.path, image_path.read_bytes(), filename=image_path.name,
            )
            replacements[reference] = migrated_reference
        if not replacements:
            return note_file
        for old, new in replacements.items():
            content = content.replace(old, new)
        return self.vault.write(replace(note_file, content=content))

    def _get_note_tags_for_id(self, note_id: int) -> list[str]:
        with self.db.get_connection() as conn:
            return self._get_note_tags(conn, note_id)

    def _allocate_note_id(self) -> int:
        with self.db.get_connection() as conn:
            cursor = conn.execute(
                "INSERT INTO notes(title,content,note_type,created_at,updated_at) VALUES(?,?,?,?,?)",
                ("", "", "note", datetime.now().isoformat(), datetime.now().isoformat()),
            )
            note_id = cursor.lastrowid
            conn.execute("DELETE FROM notes WHERE id=?", (note_id,))
            conn.commit()
        return note_id

    def _assign_file_note_id(self, note_file: VaultNote, note_id: int) -> VaultNote:
        old_id = note_file.id
        if old_id == note_id:
            return note_file
        old_assets = self.vault._safe_path(self.vault._asset_directory(note_file.path, old_id))
        new_assets = self.vault._safe_path(self.vault._asset_directory(note_file.path, note_id))
        if old_assets != new_assets and old_assets.exists() and new_assets.exists():
            raise VaultConflictError("Cannot assign the note ID because both asset folders exist")
        moved_assets = False
        if old_assets != new_assets and old_assets.exists():
            new_assets.parent.mkdir(parents=True, exist_ok=True)
            old_assets.rename(new_assets)
            moved_assets = True
        content = note_file.content
        old_asset_id = old_id if old_id is not None else "unregistered"
        content = content.replace(
            f".nemo-assets/{old_asset_id}/", f".nemo-assets/{note_id}/"
        )
        try:
            return self.vault.write(replace(note_file, id=note_id, content=content))
        except Exception:
            if moved_assets and new_assets.exists():
                old_assets.parent.mkdir(parents=True, exist_ok=True)
                new_assets.rename(old_assets)
            raise

    @_serialized_vault_operation
    def sync_vault(self, *, force: bool = True) -> None:
        """Reconcile Markdown files into the rebuildable SQLite note index."""
        if self._vault_syncing:
            return
        if not force and monotonic() - self._last_vault_sync < 0.75:
            return
        self._vault_syncing = True
        try:
            self._prepare_legacy_folders()
            self._migrate_legacy_notes_to_files()
            self._sync_disk_folders()
            with self.db.get_connection() as conn:
                rows = conn.execute("SELECT * FROM notes").fetchall()
            rows_by_id = {row["id"]: row for row in rows}
            rows_by_path = {
                row["source_path"].casefold(): row
                for row in rows
                if row["source_path"] and not row["source_path"].startswith(".trash/")
            }
            seen: set[int] = set()
            for note_path in self.vault.list_note_paths():
                current_path = self.vault.relative_path(note_path)
                path_row = rows_by_path.get(current_path.casefold())
                try:
                    stat = note_path.stat()
                except OSError:
                    continue
                if (
                    path_row is not None
                    and path_row["file_mtime_ns"] == stat.st_mtime_ns
                    and path_row["file_size"] == stat.st_size
                ):
                    seen.add(path_row["id"])
                    continue
                try:
                    note_file = self.vault.read(note_path)
                except (OSError, ValueError) as exc:
                    logger.warning("Skipping unreadable Markdown note %s: %s", current_path, exc)
                    continue
                note_id = note_file.id
                row = rows_by_id.get(note_id) if note_id is not None else None
                duplicate = note_id in seen
                if row is not None and row["note_type"] == "sticky":
                    duplicate = True
                if row is not None and row["source_path"] and row["source_path"].casefold() != current_path.casefold():
                    old_path = self.vault.resolve_path(row["source_path"])
                    old_is_trash = PurePosixPath(row["source_path"]).parts[:1] == (".trash",)
                    new_is_trash = PurePosixPath(current_path).parts[:1] == (".trash",)
                    duplicate = duplicate or (old_path.is_file() and not (old_is_trash and not new_is_trash))
                    if not duplicate and note_id is not None:
                        try:
                            self.vault.relocate_assets(old_path, note_file.path, note_id=note_id)
                        except VaultConflictError:
                            logger.warning("Both old and new attachment folders exist for note %s", note_id)
                if (
                    row is not None and not row["source_path"] and row["content"]
                    and row["content"] != note_file.content
                ):
                    duplicate = True
                if note_id is None or duplicate:
                    note_id = self._allocate_note_id()
                    note_file = self._assign_file_note_id(note_file, note_id)
                    self._index_file(note_file, note_id)
                    rows_by_id[note_id] = self._row_for_id(note_id)
                elif row is None:
                    self._index_file(note_file, note_id)
                    rows_by_id[note_id] = self._row_for_id(note_id)
                else:
                    self._index_file(note_file, note_id, existing=row)
                    rows_by_id[note_id] = self._row_for_id(note_id)
                seen.add(note_id)
                rows_by_path[current_path.casefold()] = rows_by_id[note_id]

            for trashed_file in self.vault.list_trash():
                note_id = trashed_file.id
                if note_id is None:
                    continue
                row = rows_by_id.get(note_id)
                if row is not None and row["note_type"] == "sticky":
                    continue
                deleted_at = row["deleted_at"] if row is not None else None
                self._index_file(trashed_file, note_id, existing=row)
                relative_path = self.vault.relative_path(trashed_file.path)
                deleted_at = deleted_at or datetime.now().isoformat()
                with self.db.get_connection() as conn:
                    conn.execute(
                        "UPDATE notes SET is_deleted=1,deleted_at=?,source_path=? WHERE id=?",
                        (deleted_at, relative_path, note_id),
                    )
                    conn.commit()
                seen.add(note_id)

            with self.db.get_connection() as conn:
                indexed = conn.execute(
                    "SELECT id,source_path,is_deleted FROM notes WHERE note_type IN ('note','todo','daily')"
                ).fetchall()
                for row in indexed:
                    relative = row["source_path"]
                    if not relative or relative.startswith(".trash/") or row["id"] in seen:
                        continue
                    path = self.vault.resolve_path(relative)
                    if not path.is_file() and not row["is_deleted"]:
                        conn.execute(
                            "UPDATE notes SET is_deleted=1,deleted_at=? WHERE id=?",
                            (datetime.now().isoformat(), row["id"]),
                        )
                conn.commit()
            self._prune_missing_folders()
            self._last_vault_sync = monotonic()
        finally:
            self._vault_syncing = False

    def _row_for_id(self, note_id: int):
        with self.db.get_connection() as conn:
            return conn.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()

    def _hydrate_file_note(self, note: Note) -> Note:
        if not self._is_file_note(note.note_type):
            return note
        note_file = None
        if note.source_path:
            path = self.vault.resolve_path(note.source_path)
            if path.is_file():
                note_file = self.vault.read(path, note_id=note.id)
        if note_file is None:
            try:
                note_file = self.vault.find_by_id(note.id)
            except VaultConflictError:
                logger.exception("Duplicate Markdown note ID in vault for %s", note.id)
                return note
        if note_file is None:
            return note
        note.title = note_file.path.stem
        note.content = note_file.content
        note.tags = note_file.tags
        note.note_type = note_file.note_type if note_file.note_type in _FILE_NOTE_TYPES else "note"
        note.created_at = note_file.created_at or note.created_at
        note.priority = note_file.priority
        note.due_date = note_file.due_date
        note.recurrence = note_file.recurrence
        note.is_completed = note_file.is_completed
        note.source_path = self.vault.relative_path(note_file.path)
        return note

    @staticmethod
    def _normalize_id(note_id: Union[str, int]) -> int:
        """
        规范化笔记 ID，支持 str 和 int 类型。

        Args:
            note_id: 笔记 ID（str 或 int）

        Returns:
            int: 整数类型的笔记 ID

        Raises:
            ValueError: 如果 ID 无法转换为整数
        """
        try:
            return int(note_id)
        except (ValueError, TypeError) as e:
            raise ValueError(f"Invalid note_id: {note_id}") from e

    # ------------------------------------------------------------------ notes CRUD
    @_serialized_vault_operation
    def get_notes(self) -> list[Note]:
        """获取所有未删除的笔记，按 sort_order 排列。"""
        self.sync_vault(force=False)
        with self.db.get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM notes
                WHERE is_deleted = 0
                ORDER BY sort_order ASC, updated_at DESC
                """
            )
            notes = [Note.from_row(row) for row in cursor.fetchall()]
            self._attach_tags(conn, notes)
            return notes

    @_serialized_vault_operation
    def get_note_summaries(self, note_types: list[str] | None = None) -> list[Note]:
        """List Markdown note metadata without loading document bodies."""
        self.sync_vault(force=False)
        with self.db.get_connection() as conn:
            if note_types:
                placeholders = ",".join("?" for _ in note_types)
                rows = conn.execute(
                    f"SELECT * FROM notes WHERE is_deleted=0 AND note_type IN ({placeholders}) "
                    "ORDER BY sort_order ASC, updated_at DESC",
                    note_types,
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM notes WHERE is_deleted=0 ORDER BY sort_order ASC, updated_at DESC"
                ).fetchall()
            summaries = [Note.from_row(row) for row in rows]
            self._attach_tags(conn, summaries, hydrate_files=False)
        return summaries

    @_serialized_vault_operation
    def get(self, note_id: Union[str, int]) -> Optional[Note]:
        """
        根据 ID 获取单个笔记。

        Args:
            note_id: 笔记 ID（支持 str 或 int）

        Returns:
            Optional[Note]: 笔记对象，不存在则返回 None
        """
        note_id = self._normalize_id(note_id)
        with self.db.get_connection() as conn:
            cursor = conn.execute(
                "SELECT * FROM notes WHERE id = ? AND is_deleted = 0",
                (note_id,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            note = Note.from_row(row)
            note.tags = self._get_note_tags(conn, note.id)
        return self._hydrate_file_note(note)

    @_serialized_vault_operation
    def create(self, title: str = "新笔记", content: str = "", note_type: str = "note", folder_id: int | None = None) -> Note:
        """
        创建新笔记。

        Args:
            title: 笔记标题
            content: 笔记内容
            note_type: 笔记类型（note | sticky | todo | daily）

        Returns:
            Note: 创建的笔记对象
        """
        note = Note(title=title, content=content, note_type=note_type, folder_id=folder_id)
        if self._is_file_note(note_type):
            with self.db.get_connection() as conn:
                cursor = conn.execute(
                    """INSERT INTO notes
                       (title,content,note_type,folder_id,source_path,priority,due_date,recurrence,
                        is_completed,created_at,updated_at)
                       VALUES(?,?,?,?,NULL,?,?,?,?,?,?)""",
                    (title, "", note_type, folder_id, None, None, None, 0, note.created_at, note.updated_at),
                )
                note.id = cursor.lastrowid
                conn.commit()
            try:
                directory = self._folder_path(folder_id)
                note_file = self.vault.create(
                    note.id, title, content, directory=directory, note_type=note_type,
                    priority=note.priority, due_date=note.due_date, recurrence=note.recurrence,
                    is_completed=note.is_completed,
                )
                with self.db.get_connection() as conn:
                    conn.execute(
                        "UPDATE notes SET title=?,source_path=?,file_hash=?,created_at=?,updated_at=? WHERE id=?",
                        (note_file.path.stem, self.vault.relative_path(note_file.path),
                         hashlib.sha256(note_file.path.read_bytes()).hexdigest(),
                         note.created_at, note.updated_at, note.id),
                    )
                    conn.commit()
            except Exception:
                with self.db.get_connection() as conn:
                    conn.execute("DELETE FROM notes WHERE id=?", (note.id,))
                    conn.commit()
                raise
            return self.get(note.id)

        with self.db.get_connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO notes (title, content, note_type, folder_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (note.title, note.content, note.note_type, note.folder_id, note.created_at, note.updated_at),
            )
            note.id = cursor.lastrowid
            conn.commit()
        return note

    @_serialized_vault_operation
    def update(
        self,
        note_id: Union[str, int],
        title: str,
        content: str,
        tags: list[str] | None = None,
        priority: str | None = None,
        due_date: str | None = None,
        recurrence: str | None = None,
    ) -> Optional[Note]:
        """
        更新笔记内容。

        Args:
            note_id: 笔记 ID（支持 str 或 int）
            title: 新标题
            content: 新内容
            tags: 标签列表（可选）
            priority: 优先级（可选，仅待办）
            due_date: 截止日期（可选，仅待办）
            recurrence: 重复设置（可选，仅待办）

        Returns:
            Optional[Note]: 更新后的笔记对象，不存在则返回 None
        """
        self.last_link_update_plan = LinkUpdatePlan()
        note_id = self._normalize_id(note_id)
        current_note = self.get(note_id)
        if current_note and self._is_file_note(current_note.note_type):
            if current_note.note_type == "note" and content:
                content = _legacy_rich_text_to_markdown(content)
            current_path = self.vault.resolve_path(current_note.source_path or "")
            if not current_path.is_file():
                note_file = self.vault.find_by_id(note_id)
                if note_file is None:
                    return None
                current_path = note_file.path
            note_file = self.vault.read(current_path, note_id=note_id)
            normalized_title = title.strip() or "未命名"
            destination = current_path
            link_plan = LinkUpdatePlan()
            if current_note.title != normalized_title:
                destination = self._unique_note_path(
                    self._folder_path(current_note.folder_id), normalized_title, current_path,
                )
                if destination != current_path:
                    link_plan = plan_note_link_updates(
                        self.vault.root,
                        self.vault.list_note_paths(),
                        current_path,
                        destination,
                        source_content_override=content,
                    )
                    content = link_plan.updates.get(current_path, content)
            normalized_tags = note_file.tags if tags is None else list(dict.fromkeys(tags))
            self.last_link_update_plan = link_plan
            normalized_priority = priority
            normalized_due_date = due_date
            normalized_recurrence = recurrence
            if (
                current_note.title == normalized_title
                and current_note.content == content
                and set(current_note.tags) == set(normalized_tags)
                and current_note.priority == normalized_priority
                and current_note.due_date == normalized_due_date
                and current_note.recurrence == normalized_recurrence
            ):
                return current_note

            now = datetime.now().isoformat()
            if destination != current_path:
                note_file = self.vault.move(current_path, destination)
            updated_file = self.vault.write(replace(
                note_file,
                path=destination,
                title=normalized_title,
                content=content,
                tags=normalized_tags,
                note_type=current_note.note_type,
                created_at=current_note.created_at,
                updated_at=now,
                priority=normalized_priority,
                due_date=normalized_due_date,
                recurrence=normalized_recurrence,
                is_completed=current_note.is_completed,
            ))
            with self.db.get_connection() as conn:
                conn.execute(
                    """UPDATE notes SET title=?,content='',source_path=?,file_hash=?,priority=?,due_date=?,recurrence=?,
                       created_at=?,updated_at=?,is_completed=? WHERE id=? AND is_deleted=0""",
                    (updated_file.path.stem, self.vault.relative_path(updated_file.path),
                     hashlib.sha256(updated_file.path.read_bytes()).hexdigest(), normalized_priority,
                     normalized_due_date, normalized_recurrence, updated_file.created_at, now,
                     int(current_note.is_completed), note_id),
                )
                if tags is not None:
                    self._set_note_tags(conn, note_id, normalized_tags)
                conn.commit()
            if link_plan.updates:
                self._apply_note_link_updates(link_plan, current_path, destination)
            self.last_link_update_plan = link_plan
            return self.get(note_id)

        with self.db.get_connection() as conn:
            existing = conn.execute("SELECT * FROM notes WHERE id=? AND is_deleted=0", (note_id,)).fetchone()
            if not existing:
                return None
            same_fields = all(existing[key] == value for key, value in (
                ("title", title), ("content", content), ("priority", priority),
                ("due_date", due_date), ("recurrence", recurrence)))
            same_tags = tags is None or set(self._get_note_tags(conn, note_id)) == set(tags)
            if same_fields and same_tags:
                return self.get(note_id)
            now = datetime.now().isoformat()
            cursor = conn.execute(
                """
                UPDATE notes
                SET title = ?, content = ?, priority = ?, due_date = ?,
                    recurrence = ?, updated_at = ?
                WHERE id = ? AND is_deleted = 0
                """,
                (title, content, priority, due_date, recurrence, now, note_id),
            )
            if cursor.rowcount == 0:
                conn.rollback()
                return None

            # 更新标签
            if tags is not None:
                self._set_note_tags(conn, note_id, tags)

            conn.commit()
        return self.get(note_id)

    @_serialized_vault_operation
    def delete(self, note_id: Union[str, int]):
        """
        将笔记移入回收站（软删除）。

        Args:
            note_id: 笔记 ID（支持 str 或 int）
        """
        note_id = self._normalize_id(note_id)
        note = self.get(note_id)
        if note is not None and self._is_file_note(note.note_type) and note.source_path:
            source = self.vault.resolve_path(note.source_path)
            if source.is_file():
                now = datetime.now().isoformat()
                note_file = self.vault.read(source, note_id=note_id)
                self.vault.write(replace(note_file, updated_at=now))
                trashed_path = self.vault.delete(source)
                with self.db.get_connection() as conn:
                    conn.execute(
                        "UPDATE notes SET content='',source_path=?,is_deleted=1,deleted_at=?,updated_at=? WHERE id=?",
                        (self.vault.relative_path(trashed_path), now, now, note_id),
                    )
                    conn.commit()
                return
        with self.db.get_connection() as conn:
            now = datetime.now().isoformat()
            conn.execute(
                """
                UPDATE notes
                SET is_deleted = 1, deleted_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, now, note_id),
            )
            conn.execute("UPDATE sticky_reminders SET enabled=0 WHERE note_id=?", (note_id,))
            conn.commit()

    # ------------------------------------------------------------------ trash CRUD
    def get_trash(self) -> list[Note]:
        """
        获取回收站中的所有笔记，按更新时间倒序排列。

        Returns:
            list[Note]: 回收站笔记列表
        """
        with self.db.get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM notes
                WHERE is_deleted = 1
                ORDER BY updated_at DESC
                """
            )
            notes = [Note.from_row(row) for row in cursor.fetchall()]
            self._attach_tags(conn, notes)
            return notes

    def trash_count(self) -> int:
        """
        获取回收站中的笔记数量。

        Returns:
            int: 回收站笔记数量
        """
        with self.db.get_connection() as conn:
            cursor = conn.execute("SELECT COUNT(*) FROM notes WHERE is_deleted = 1")
            return cursor.fetchone()[0]

    @_serialized_vault_operation
    def restore(self, note_id: Union[str, int]) -> bool:
        """
        从回收站恢复笔记。

        Args:
            note_id: 笔记 ID（支持 str 或 int）

        Returns:
            bool: 恢复成功返回 True，笔记不存在返回 False
        """
        note_id = self._normalize_id(note_id)
        with self.db.get_connection() as conn:
            row = conn.execute("SELECT * FROM notes WHERE id=? AND is_deleted=1", (note_id,)).fetchone()
        if row is None:
            return False
        note = Note.from_row(row)
        if self._is_file_note(note.note_type) and note.source_path:
            trash_path = self.vault.resolve_path(note.source_path)
            if trash_path.is_file():
                try:
                    restored = self.vault.restore(trash_path)
                except VaultConflictError:
                    destination = self._unique_note_path(self._folder_path(note.folder_id), note.title)
                    restored = self.vault.restore(trash_path, destination=destination)
                with self.db.get_connection() as conn:
                    conn.execute(
                        "UPDATE notes SET source_path=?,is_deleted=0,deleted_at=NULL WHERE id=?",
                        (self.vault.relative_path(restored.path), note_id),
                    )
                    conn.commit()
                return True
        with self.db.get_connection() as conn:
            cursor = conn.execute(
                """
                UPDATE notes
                SET is_deleted = 0, deleted_at = NULL
                WHERE id = ? AND is_deleted = 1
                """,
                (note_id,),
            )
            conn.commit()
            return cursor.rowcount > 0

    @_serialized_vault_operation
    def purge(self, note_id: Union[str, int]):
        """
        永久删除回收站中的笔记。

        Args:
            note_id: 笔记 ID（支持 str 或 int）
        """
        note_id = self._normalize_id(note_id)
        note = next((item for item in self.get_trash() if item.id == note_id), None)
        with self.db.get_connection() as conn:
            exists = conn.execute("SELECT 1 FROM notes WHERE id=? AND is_deleted=1", (note_id,)).fetchone()
        if not exists:
            return
        if note is not None and self._is_file_note(note.note_type) and note.source_path:
            trash_path = self.vault.resolve_path(note.source_path)
            if trash_path.is_file():
                self.vault.purge(trash_path)
        with self.db.get_connection() as conn:
            conn.execute("DELETE FROM sticky_settings WHERE note_id=?", (note_id,))
            conn.execute("DELETE FROM sticky_reminders WHERE note_id=?", (note_id,))
            conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            conn.commit()
        if note is not None and self._is_file_note(note.note_type):
            from app.storage.note_conversation_store import NoteConversationStore
            NoteConversationStore(self.vault.root).clear(note_id)

    @_serialized_vault_operation
    def purge_all(self):
        """清空整个回收站。"""
        trashed_notes = self.get_trash()
        file_note_ids = []
        for note in trashed_notes:
            if self._is_file_note(note.note_type) and note.source_path:
                trash_path = self.vault.resolve_path(note.source_path)
                if trash_path.is_file():
                    self.vault.purge(trash_path)
                file_note_ids.append(note.id)
        with self.db.get_connection() as conn:
            conn.execute("DELETE FROM sticky_settings WHERE note_id IN (SELECT id FROM notes WHERE is_deleted=1)")
            conn.execute("DELETE FROM sticky_reminders WHERE note_id IN (SELECT id FROM notes WHERE is_deleted=1)")
            conn.execute("DELETE FROM notes WHERE is_deleted = 1")
            conn.commit()
        if file_note_ids:
            from app.storage.note_conversation_store import NoteConversationStore
            store = NoteConversationStore(self.vault.root)
            for note_id in file_note_ids:
                store.clear(note_id)

    # ------------------------------------------------------------------ pinned notes
    def get_pinned_notes(self) -> list[Note]:
        """
        获取所有钉到桌面的笔记。

        Returns:
            list[Note]: 固定笔记列表
        """
        self.sync_vault(force=False)
        with self.db.get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM notes
                WHERE is_pinned = 1 AND is_deleted = 0
                ORDER BY updated_at DESC
                """
            )
            notes = [Note.from_row(row) for row in cursor.fetchall()]
            self._attach_tags(conn, notes)
            return notes

    def pin_note(self, note_id: Union[str, int], x: int, y: int):
        """
        将笔记钉到桌面。

        Args:
            note_id: 笔记 ID（支持 str 或 int）
            x: 浮窗 X 坐标
            y: 浮窗 Y 坐标
        """
        note_id = self._normalize_id(note_id)
        with self.db.get_connection() as conn:
            conn.execute(
                """
                UPDATE notes
                SET is_pinned = 1, pin_position_x = ?, pin_position_y = ?
                WHERE id = ?
                """,
                (x, y, note_id),
            )
            conn.commit()

    def unpin_note(self, note_id: Union[str, int]):
        """
        取消笔记的桌面固定。

        Args:
            note_id: 笔记 ID（支持 str 或 int）
        """
        note_id = self._normalize_id(note_id)
        with self.db.get_connection() as conn:
            conn.execute(
                """
                UPDATE notes
                SET is_pinned = 0, pin_position_x = NULL, pin_position_y = NULL
                WHERE id = ?
                """,
                (note_id,),
            )
            conn.commit()

    def update_pin_position(self, note_id: Union[str, int], x: int, y: int):
        """
        更新固定笔记的浮窗位置。

        Args:
            note_id: 笔记 ID（支持 str 或 int）
            x: 新的 X 坐标
            y: 新的 Y 坐标
        """
        note_id = self._normalize_id(note_id)
        with self.db.get_connection() as conn:
            conn.execute(
                """
                UPDATE notes
                SET pin_position_x = ?, pin_position_y = ?
                WHERE id = ? AND is_pinned = 1
                """,
                (x, y, note_id),
            )
            conn.commit()

    # ------------------------------------------------------------------ ai helpers
    def get_preview_list(self, max_preview: int = 100) -> list[dict]:
        """
        获取笔记预览列表，用于 AI 工具调用。

        Args:
            max_preview: 内容预览的最大字符数

        Returns:
            list[dict]: 包含 id、title、preview、updated_at 的字典列表
        """
        notes = self.get_notes()
        return [
            {
                "id": n.id,
                "title": n.title,
                "preview": n.content[:max_preview].replace("\n", " "),
                "updated_at": n.updated_at,
            }
            for n in notes
        ]

    # ------------------------------------------------------------------ tags helpers
    def _get_note_tags(self, conn: sqlite3.Connection, note_id: int) -> list[str]:
        """
        获取笔记的所有标签。

        Args:
            conn: 数据库连接
            note_id: 笔记 ID

        Returns:
            list[str]: 标签名称列表
        """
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

    def _attach_tags(
        self, conn: sqlite3.Connection, notes: list[Note], *, hydrate_files: bool = True,
    ) -> None:
        """批量为一组笔记填充 tags，单次查询替代 N+1（每条笔记一次查询）。"""
        if not notes:
            return
        ids = [n.id for n in notes]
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
            if hydrate_files and self._is_file_note(note.note_type):
                self._hydrate_file_note(note)

    def get_all_tags(self) -> list[str]:
        """
        获取所有标签名称。

        Returns:
            list[str]: 标签名称列表
        """
        self.sync_vault(force=False)
        with self.db.get_connection() as conn:
            cursor = conn.execute("SELECT name FROM tags ORDER BY name")
            return [row["name"] for row in cursor.fetchall()]

    def get_tag_count(self, tag_name: str) -> int:
        """
        获取标签下的笔记数量。

        Args:
            tag_name: 标签名称

        Returns:
            int: 笔记数量
        """
        self.sync_vault(force=False)
        with self.db.get_connection() as conn:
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
        """
        获取所有标签及其笔记数量。

        Returns:
            list[tuple[str, int]]: (标签名, 笔记数量) 元组列表
        """
        self.sync_vault(force=False)
        with self.db.get_connection() as conn:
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
        """
        根据标签搜索笔记。

        Args:
            tag_name: 标签名称

        Returns:
            list[Note]: 笔记列表
        """
        self.sync_vault(force=False)
        with self.db.get_connection() as conn:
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
            self._attach_tags(conn, notes)
            return notes

    def _set_note_tags(self, conn: sqlite3.Connection, note_id: int, tags: list[str]):
        """
        设置笔记的标签（内部方法）。

        Args:
            conn: 数据库连接
            note_id: 笔记 ID
            tags: 标签名称列表
        """
        # 删除现有标签关联
        conn.execute("DELETE FROM note_tags WHERE note_id = ?", (note_id,))

        # 添加新标签
        for tag_name in tags:
            tag_name = tag_name.strip()
            if not tag_name:
                continue

            # 获取或创建标签
            cursor = conn.execute(
                "SELECT id FROM tags WHERE name = ?",
                (tag_name,),
            )
            row = cursor.fetchone()
            if row:
                tag_id = row["id"]
            else:
                now = datetime.now().isoformat()
                cursor = conn.execute(
                    "INSERT INTO tags (name, created_at) VALUES (?, ?)",
                    (tag_name, now),
                )
                tag_id = cursor.lastrowid

            # 创建关联
            conn.execute(
                "INSERT OR IGNORE INTO note_tags (note_id, tag_id) VALUES (?, ?)",
                (note_id, tag_id),
            )

    # ------------------------------------------------------------------ todo helpers
    def get_notes_by_type(self, note_type: str) -> list[Note]:
        """
        按类型获取笔记。

        Args:
            note_type: 笔记类型（note | todo | daily）

        Returns:
            list[Note]: 笔记列表
        """
        self.sync_vault(force=False)
        with self.db.get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM notes
                WHERE note_type = ? AND is_deleted = 0
                ORDER BY
                    CASE WHEN is_completed = 1 THEN 1 ELSE 0 END,
                    CASE priority
                        WHEN 'P1' THEN 1
                        WHEN 'P2' THEN 2
                        WHEN 'P3' THEN 3
                        ELSE 4
                    END,
                    due_date ASC NULLS LAST,
                    updated_at DESC
                """,
                (note_type,),
            )
            notes = [Note.from_row(row) for row in cursor.fetchall()]
            self._attach_tags(conn, notes)
            return notes

    @_serialized_vault_operation
    def toggle_todo_completed(self, note_id: Union[str, int]) -> bool:
        """
        切换待办的完成状态。

        Args:
            note_id: 笔记 ID（支持 str 或 int）

        Returns:
            bool: 新的完成状态
        """
        note_id = self._normalize_id(note_id)
        current = self.get(note_id)
        if current is None or current.note_type != "todo":
            return False
        new_state = not current.is_completed
        now = datetime.now().isoformat()
        if current.source_path:
            path = self.vault.resolve_path(current.source_path)
            if path.is_file():
                note_file = self.vault.read(path, note_id=note_id)
                updated = self.vault.write(replace(note_file, is_completed=new_state, updated_at=now))
                with self.db.get_connection() as conn:
                    conn.execute(
                        "UPDATE notes SET is_completed=?,updated_at=?,file_hash=? WHERE id=?",
                        (int(new_state), now, hashlib.sha256(updated.path.read_bytes()).hexdigest(), note_id),
                    )
                    conn.commit()
                return new_state
        with self.db.get_connection() as conn:
            # 获取当前状态
            cursor = conn.execute(
                "SELECT is_completed FROM notes WHERE id = ? AND note_type = 'todo'",
                (note_id,),
            )
            row = cursor.fetchone()
            if not row:
                return False

            new_state = not bool(row["is_completed"])
            now = datetime.now().isoformat()
            conn.execute(
                """
                UPDATE notes
                SET is_completed = ?, updated_at = ?
                WHERE id = ?
                """,
                (int(new_state), now, note_id),
            )
            conn.commit()
            return new_state

    # ------------------------------------------------------------------ migration
    def migrate_html_to_markdown(self):
        """一次性将旧 HTML 格式的 note 类型笔记内容迁移为 Markdown。"""
        with self.db.get_connection() as conn:
            cursor = conn.execute(
                "SELECT id, content FROM notes WHERE note_type = 'note' AND is_deleted = 0"
            )
            rows = cursor.fetchall()
            for row in rows:
                content = row["content"]
                if not content:
                    continue
                # Markdown notes may legitimately contain inline or block HTML.
                # Only migrate complete HTML documents produced by the old editor.
                md = _legacy_rich_text_to_markdown(content)
                if md != content:
                    conn.execute("UPDATE notes SET content = ? WHERE id = ?", (md, row["id"]))
            conn.commit()

    @_serialized_vault_operation
    def search_notes(
        self,
        keyword: str,
        tags: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        note_types: list[str] | None = None,
    ) -> list[Note]:
        """
        全文搜索笔记（标题 + 内容）。

        Args:
            keyword: 搜索关键词（空格分隔多个关键词）
            tags: 标签过滤列表（可选）
            start_date: 开始日期（可选，ISO 格式）
            end_date: 结束日期（可选，ISO 格式）
            note_types: 笔记类型过滤列表（可选）

        Returns:
            list[Note]: 搜索结果，按相关性排序（标题匹配优先）
        """
        notes = self.get_notes()
        words = [word.casefold() for word in keyword.strip().split() if word]
        requested_tags = set(tags or [])
        filtered = []
        for note in notes:
            if note_types and note.note_type not in note_types:
                continue
            if requested_tags and not requested_tags.intersection(note.tags):
                continue
            if start_date and (note.created_at or "") < start_date:
                continue
            if end_date and (note.created_at or "") > end_date:
                continue
            title = note.title.casefold()
            body = note.content.casefold()
            if words and not all(word in title or word in body for word in words):
                continue
            filtered.append(note)

        filtered.sort(key=lambda note: note.updated_at or "", reverse=True)
        filtered.sort(
            key=lambda note: sum(word in note.title.casefold() for word in words),
            reverse=True,
        )
        return filtered

    # ------------------------------------------------------------------ folder CRUD
    @_serialized_vault_operation
    def get_folders(self) -> list[Folder]:
        """获取所有文件夹，按 sort_order 排序。"""
        self.sync_vault(force=False)
        with self.db.get_connection() as conn:
            cursor = conn.execute("SELECT * FROM folders ORDER BY sort_order, name")
            return [Folder.from_row(row) for row in cursor.fetchall()]

    @_serialized_vault_operation
    def create_folder(self, name: str, parent_id: int | None = None) -> Folder:
        """创建文件夹。"""
        normalized_name = self._safe_folder_name(name)
        parent_path = self._folder_path(parent_id)
        relative_parent = parent_path.relative_to(self.vault.root)
        path = self.vault.resolve_path(relative_parent / normalized_name)
        path.mkdir(parents=True, exist_ok=False)
        relative_path = path.relative_to(self.vault.root).as_posix()
        folder = Folder(name=normalized_name, parent_id=parent_id)
        folder.path = relative_path
        with self.db.get_connection() as conn:
            cursor = conn.execute(
                "INSERT INTO folders (name, parent_id, sort_order, path, created_at) VALUES (?, ?, ?, ?, ?)",
                (folder.name, folder.parent_id, folder.sort_order, relative_path, folder.created_at),
            )
            folder.id = cursor.lastrowid
            conn.commit()
        return folder

    @_serialized_vault_operation
    def rename_folder(self, folder_id: int, name: str) -> bool:
        """重命名文件夹。"""
        row = self._folder_row(folder_id)
        if row is None:
            return False
        old_relative = row["path"]
        if not old_relative:
            self._prepare_legacy_folders()
            row = self._folder_row(folder_id)
            old_relative = row["path"] if row else None
        if not old_relative:
            return False
        parent = PurePosixPath(old_relative).parent
        normalized_name = self._safe_folder_name(name)
        new_relative = str(PurePosixPath(parent, normalized_name)) if parent != PurePosixPath(".") else normalized_name
        old_path = self.vault.resolve_path(old_relative)
        new_path = self.vault.resolve_path(new_relative)
        if old_path != new_path and new_path.exists():
            return False
        if old_path.exists() and old_path != new_path:
            new_path.parent.mkdir(parents=True, exist_ok=True)
            old_path.rename(new_path)
        try:
            with self.db.get_connection() as conn:
                folder_rows = conn.execute("SELECT id,path FROM folders").fetchall()
                for child in folder_rows:
                    child_path = child["path"] or ""
                    if child["id"] == folder_id or child_path.startswith(old_relative + "/"):
                        rewritten = new_relative + child_path[len(old_relative):]
                        conn.execute("UPDATE folders SET path=? WHERE id=?", (rewritten, child["id"]))
                conn.execute("UPDATE folders SET name=? WHERE id=?", (normalized_name, folder_id))
                for note_row in conn.execute("SELECT id,source_path FROM notes WHERE source_path IS NOT NULL").fetchall():
                    source_path = note_row["source_path"]
                    if source_path.startswith(old_relative + "/"):
                        updated_path = new_relative + source_path[len(old_relative):]
                        conn.execute("UPDATE notes SET source_path=? WHERE id=?", (updated_path, note_row["id"]))
                conn.commit()
        except Exception:
            if new_path.exists() and new_path != old_path:
                old_path.parent.mkdir(parents=True, exist_ok=True)
                new_path.rename(old_path)
            raise
        return True

    def _folder_row(self, folder_id: int):
        with self.db.get_connection() as conn:
            return conn.execute("SELECT * FROM folders WHERE id=?", (folder_id,)).fetchone()

    @_serialized_vault_operation
    def delete_folder(self, folder_id: int, move_notes_to: int | None = None):
        """删除文件夹。笔记移到 move_notes_to 文件夹，或置为无文件夹（None）。"""
        folder = self._folder_row(folder_id)
        if folder is None:
            return
        folder_path = folder["path"]
        if not folder_path:
            self._prepare_legacy_folders()
            folder = self._folder_row(folder_id)
            folder_path = folder["path"] if folder else None
        if not folder_path:
            return
        folders = self.get_folders()
        descendants = {folder_id}
        changed = True
        while changed:
            changed = False
            for item in folders:
                if item.parent_id in descendants and item.id not in descendants:
                    descendants.add(item.id)
                    changed = True
        destination = self._folder_path(move_notes_to)
        source_dir = self.vault.resolve_path(folder_path)
        if destination == source_dir or destination.is_relative_to(source_dir):
            raise ValueError("A folder cannot be moved into itself or one of its children")
        placeholders = ",".join("?" for _ in descendants)
        with self.db.get_connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM notes WHERE folder_id IN ({placeholders}) ORDER BY id",
                list(descendants),
            ).fetchall()
        for row in rows:
            note = Note.from_row(row)
            if self._is_file_note(note.note_type) and row["source_path"]:
                source = self.vault.resolve_path(row["source_path"])
                if source.is_file():
                    target = self._unique_note_path(destination, note.title, source)
                    moved = self.vault.move(source, target)
                    with self.db.get_connection() as conn:
                        conn.execute(
                            "UPDATE notes SET folder_id=?,source_path=? WHERE id=?",
                            (move_notes_to, self.vault.relative_path(moved.path), note.id),
                        )
                        conn.commit()
            else:
                with self.db.get_connection() as conn:
                    conn.execute("UPDATE notes SET folder_id=? WHERE id=?", (move_notes_to, note.id))
                    conn.commit()
        if source_dir.exists() and source_dir != destination:
            for child in sorted(source_dir.rglob("*"), key=lambda item: len(item.parts), reverse=True):
                if child.is_dir():
                    try:
                        child.rmdir()
                    except OSError:
                        pass
            try:
                source_dir.rmdir()
            except OSError:
                pass
        with self.db.get_connection() as conn:
            conn.execute(f"DELETE FROM folders WHERE id IN ({placeholders})", list(descendants))
            conn.commit()

    @_serialized_vault_operation
    def note_move_paths(self, note_id: int | str, folder_id: int | None) -> tuple[Path, Path] | None:
        """Resolve a note move without scanning the Markdown vault."""
        note = self.get(note_id)
        if note is None or not self._is_file_note(note.note_type) or not note.source_path:
            return None
        source = self.vault.resolve_path(note.source_path)
        if not source.is_file():
            return None
        destination = self._unique_note_path(self._folder_path(folder_id), note.title, source)
        return source, destination

    @_serialized_vault_operation
    def move_note_to_folder(
        self,
        note_id: int | str,
        folder_id: int | None,
        *,
        link_plan: LinkUpdatePlan | None = None,
    ):
        """将笔记移入文件夹（folder_id=None 表示移出文件夹）。"""
        self.last_link_update_plan = LinkUpdatePlan()
        if link_plan is None:
            self.sync_vault(force=False)
        note_id = self._normalize_id(note_id)
        note = self.get(note_id)
        if note is not None and note.folder_id == folder_id:
            return LinkUpdatePlan()
        if note and self._is_file_note(note.note_type) and note.source_path:
            source = self.vault.resolve_path(note.source_path)
            if source.is_file():
                destination_dir = self._folder_path(folder_id)
                destination = self._unique_note_path(destination_dir, note.title, source)
                if destination == source:
                    return link_plan or LinkUpdatePlan(source_path=source, destination_path=destination)
                if link_plan is None:
                    link_plan = plan_note_link_updates(
                        self.vault.root,
                        self.vault.list_note_paths(),
                        source,
                        destination,
                    )
                elif (
                    (link_plan.source_path, link_plan.destination_path) != (source, destination)
                    or not destination_dir.is_dir()
                ):
                    raise VaultConflictError("The Markdown vault changed while the note was being moved")
                elif any(not link_plan.file_is_current(path) for path in link_plan.file_versions):
                    raise VaultConflictError("A note changed while the move was being prepared")
                moved = self.vault.move(source, destination)
                with self.db.get_connection() as conn:
                    conn.execute(
                        "UPDATE notes SET folder_id=?,source_path=? WHERE id=?",
                        (folder_id, self.vault.relative_path(moved.path), note_id),
                    )
                    conn.commit()
                if link_plan.updates:
                    self._apply_note_link_updates(link_plan, source, moved.path)
                self.last_link_update_plan = link_plan
                return link_plan
        if link_plan is not None:
            raise VaultConflictError("The note is no longer in the Markdown vault")
        with self.db.get_connection() as conn:
            conn.execute(
                "UPDATE notes SET folder_id = ? WHERE id = ?", (folder_id, note_id)
            )
            conn.commit()
        return LinkUpdatePlan()

    @_serialized_vault_operation
    def preview_note_move(self, note_id: int | str, folder_id: int | None) -> LinkUpdatePlan:
        note = self.get(note_id)
        if note is None or not self._is_file_note(note.note_type) or not note.source_path:
            return LinkUpdatePlan()
        source = self.vault.resolve_path(note.source_path)
        destination = self._unique_note_path(self._folder_path(folder_id), note.title, source)
        return self.preview_note_path_change(note.id, destination)

    @_serialized_vault_operation
    def preview_note_rename(
        self,
        note_id: int | str,
        title: str,
        *,
        source_content_override: str | None = None,
    ) -> LinkUpdatePlan:
        note = self.get(note_id)
        if note is None or not self._is_file_note(note.note_type) or not note.source_path:
            return LinkUpdatePlan()
        source = self.vault.resolve_path(note.source_path)
        normalized_title = title.strip() or "未命名"
        destination = self._unique_note_path(
            self._folder_path(note.folder_id), normalized_title, source,
        )
        return self.preview_note_path_change(
            note.id,
            destination,
            source_content_override=source_content_override,
        )

    @_serialized_vault_operation
    def preview_note_path_change(
        self,
        note_id: int | str,
        destination: Path | str,
        *,
        source_content_override: str | None = None,
    ) -> LinkUpdatePlan:
        """Return link rewrites and ambiguous references for a proposed move."""
        self.sync_vault(force=False)
        note = self.get(note_id)
        if note is None or not self._is_file_note(note.note_type) or not note.source_path:
            return LinkUpdatePlan()
        source = self.vault.resolve_path(note.source_path)
        destination_path = Path(destination).expanduser()
        if destination_path.is_absolute():
            try:
                relative_destination = destination_path.resolve().relative_to(self.vault.root)
            except ValueError as error:
                raise ValueError("Destination must stay inside the Markdown vault") from error
        else:
            relative_destination = destination_path
        target = self.vault.resolve_path(relative_destination)
        return plan_note_link_updates(
            self.vault.root,
            self.vault.list_note_paths(),
            source,
            target,
            source_content_override=source_content_override,
        )

    def _apply_note_link_updates(
        self,
        plan: LinkUpdatePlan,
        source: Path,
        destination: Path,
    ) -> None:
        for original_path, content in plan.updates.items():
            target_path = destination if original_path == source else original_path
            if not target_path.is_file():
                plan.failed_references.append(original_path)
                continue
            try:
                note_file = self.vault.read(target_path)
                if note_file.id is None:
                    continue
                # The move publishes a copy of the source with a new file identity.
                if original_path != source and not plan.file_is_current(original_path):
                    plan.failed_references.append(original_path)
                    continue
                updated = self.vault.write(replace(note_file, content=content))
                with self.db.get_connection() as conn:
                    existing = conn.execute(
                        "SELECT * FROM notes WHERE id=? AND is_deleted=0", (note_file.id,),
                    ).fetchone()
                self._index_file(updated, note_file.id, existing=existing)
            except (OSError, ValueError, sqlite3.Error):
                logger.exception("Could not update links in Markdown note %s", target_path)
                plan.failed_references.append(original_path)

    @_serialized_vault_operation
    def reorder_notes(self, ordered_ids: list[int], folder_id: int | None):
        """
        按给定顺序更新同一 folder_id 下笔记的 sort_order，
        同时将这些笔记的 folder_id 设为 folder_id。
        ordered_ids 是该 folder（或顶层）内笔记的完整有序列表。
        """
        for note_id in ordered_ids:
            self.move_note_to_folder(note_id, folder_id)
        with self.db.get_connection() as conn:
            for idx, note_id in enumerate(ordered_ids):
                conn.execute(
                    "UPDATE notes SET sort_order = ?, folder_id = ? WHERE id = ?",
                    (idx, folder_id, note_id),
                )
            conn.commit()

    def get_notes_in_folder(self, folder_id: int | None) -> list[Note]:
        """获取指定文件夹内的笔记，按 sort_order 排列。"""
        self.sync_vault(force=False)
        with self.db.get_connection() as conn:
            if folder_id is None:
                cursor = conn.execute(
                    "SELECT * FROM notes WHERE folder_id IS NULL AND is_deleted = 0 ORDER BY sort_order ASC, updated_at DESC"
                )
            else:
                cursor = conn.execute(
                    "SELECT * FROM notes WHERE folder_id = ? AND is_deleted = 0 ORDER BY sort_order ASC, updated_at DESC",
                    (folder_id,),
                )
            notes = [Note.from_row(row) for row in cursor.fetchall()]
            self._attach_tags(conn, notes)
            return notes

