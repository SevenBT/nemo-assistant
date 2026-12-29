"""
Note manager backed by SQLite.

Provides note CRUD, trash management, tag management, and desktop-pin support.

笔记管理器，使用 SQLite 存储。
提供笔记的 CRUD 操作、回收站管理、标签管理和桌面固定功能。
"""

import sqlite3
import logging
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import replace
from functools import wraps
from pathlib import Path
from typing import Optional, Union

from app.models.note import Note, Folder
from app.content.note_links import LinkUpdatePlan
from app.storage.db_manager import DatabaseManager
from app.storage.markdown_vault import MarkdownVault, VaultConflictError, VaultNote
from app.storage.note_vault_operations import NoteVaultOperations
from app.storage.note_tag_operations import NoteTagOperations
from app.storage.note_trash_operations import NoteTrashOperations
from app.storage.note_vault_sync import NoteVaultSync
from app.storage.note_content_operations import NoteContentOperations
from app.storage.note_operation_journal import NoteOperationJournal
from app.storage.sticky_store import StickyStore
from app.config.config import DATA_DIR, NOTES_IMAGES_DIR, NOTES_VAULT_DIR, cfg

logger = logging.getLogger(__name__)
_FILE_NOTE_TYPES = {"note", "todo", "daily"}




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
        self._operation_journal = NoteOperationJournal(Path(self.db.db_path).parent)
        self._unresolved_operation_ids: set[str] = set()
        self._legacy_images_dir = NOTES_IMAGES_DIR
        self._vault_syncing = False
        self._last_vault_sync = 0.0
        self.last_link_update_plan = LinkUpdatePlan()
        self._vault_operations = NoteVaultOperations(self)
        self._tag_operations = NoteTagOperations(self)
        self._trash_operations = NoteTrashOperations(self)
        self._vault_sync = NoteVaultSync(self)
        self._content_operations = NoteContentOperations(self)
        self._recover_pending_operations()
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


    # These delegates keep the historical private collaboration points stable while
    # the complete vault synchronization path lives in one component.
    def _backup_legacy_note_bodies(self) -> None:
        return self._vault_sync._backup_legacy_note_bodies()

    @staticmethod
    def _safe_folder_name(name: str) -> str:
        return NoteVaultSync._safe_folder_name(name)

    def _prepare_legacy_folders(self) -> None:
        return self._vault_sync._prepare_legacy_folders()

    def _folder_path(self, folder_id: int | None) -> Path:
        return self._vault_sync._folder_path(folder_id)

    def _unique_note_path(self, directory: Path, title: str, current: Path | None = None) -> Path:
        return self._vault_sync._unique_note_path(directory, title, current)

    def _folder_id_for_relative_path(self, relative_path: str) -> int | None:
        return self._vault_sync._folder_id_for_relative_path(relative_path)

    def _sync_disk_folders(self) -> None:
        return self._vault_sync._sync_disk_folders()

    def _prune_missing_folders(self) -> None:
        return self._vault_sync._prune_missing_folders()

    def _index_file(self, note_file: VaultNote, note_id: int, *, existing=None) -> None:
        return self._vault_sync._index_file(note_file, note_id, existing=existing)

    def _migrate_legacy_notes_to_files(self) -> None:
        return self._vault_sync._migrate_legacy_notes_to_files()

    def _migrate_legacy_images(self, note_file: VaultNote) -> VaultNote:
        return self._vault_sync._migrate_legacy_images(note_file)

    def _allocate_note_id(self) -> int:
        return self._vault_sync._allocate_note_id()

    def _assign_file_note_id(self, note_file: VaultNote, note_id: int) -> VaultNote:
        return self._vault_sync._assign_file_note_id(note_file, note_id)

    def migrate_html_to_markdown(self):
        return self._vault_sync.migrate_html_to_markdown()

    def _recover_pending_operations(self) -> None:
        """Finish purge operations interrupted between vault and SQLite commits."""
        for record in self._operation_journal.pending():
            if record.get("name") != "purge":
                continue
            operation_id = record.get("id")
            details = record["details"]
            try:
                note_id = int(details["note_id"])
                trash_path = self.vault.resolve_path(details["trash_path"])
                if trash_path.is_file():
                    self.vault.purge(trash_path)
                with self.db.get_connection() as conn:
                    conn.execute(
                        "DELETE FROM sticky_settings WHERE note_id=?", (note_id,)
                    )
                    conn.execute(
                        "DELETE FROM sticky_reminders WHERE note_id=?", (note_id,)
                    )
                    conn.execute(
                        "DELETE FROM notes WHERE id=? AND is_deleted=1", (note_id,)
                    )
                    conn.commit()
                if self._is_file_note(
                    details.get("note_type", "note")
                ):
                    from app.storage.note_conversation_store import NoteConversationStore

                    NoteConversationStore(self.vault.root).clear(note_id)
            except (KeyError, TypeError, ValueError, OSError, sqlite3.Error):
                logger.exception("Could not recover note operation %s", operation_id)
                if isinstance(operation_id, str):
                    self._unresolved_operation_ids.add(operation_id)

    @_serialized_vault_operation
    def sync_vault(self, *, force: bool = True) -> None:
        self._vault_sync.sync_vault(force=force)
        self._operation_journal.clear_except(self._unresolved_operation_ids)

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
        return self._content_operations.get_notes()

    @_serialized_vault_operation
    def get_note_summaries(self, note_types: list[str] | None = None) -> list[Note]:
        return self._content_operations.get_note_summaries(note_types)

    @_serialized_vault_operation
    def suggest_untitled_title(
        self, base: str, folder_id: int | None = None, *, exclude_note_id: int | None = None
    ) -> str:
        return self._content_operations.suggest_untitled_title(
            base, folder_id=folder_id, exclude_note_id=exclude_note_id
        )

    @_serialized_vault_operation
    def get(self, note_id: Union[str, int]) -> Optional[Note]:
        return self._content_operations.get(note_id)

    @_serialized_vault_operation
    def create(
        self,
        title: str = "新笔记",
        content: str = "",
        note_type: str = "note",
        folder_id: int | None = None,
    ) -> Note:
        return self._content_operations.create(title, content, note_type, folder_id)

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
        return self._content_operations.update(
            note_id,
            title,
            content,
            tags=tags,
            priority=priority,
            due_date=due_date,
            recurrence=recurrence,
        )

    @_serialized_vault_operation
    def delete(self, note_id: Union[str, int]):
        """
        将笔记移入回收站（软删除）。

        Args:
            note_id: 笔记 ID（支持 str 或 int）
        """
        self._trash_operations.delete(note_id)

    # ------------------------------------------------------------------ trash CRUD
    def get_trash(self) -> list[Note]:
        """
        获取回收站中的所有笔记，按更新时间倒序排列。

        Returns:
            list[Note]: 回收站笔记列表
        """
        return self._trash_operations.get_trash()

    def trash_count(self) -> int:
        """
        获取回收站中的笔记数量。

        Returns:
            int: 回收站笔记数量
        """
        return self._trash_operations.trash_count()

    @_serialized_vault_operation
    def restore(self, note_id: Union[str, int]) -> bool:
        """
        从回收站恢复笔记。

        Args:
            note_id: 笔记 ID（支持 str 或 int）

        Returns:
            bool: 恢复成功返回 True，笔记不存在返回 False
        """
        return self._trash_operations.restore(note_id)

    @_serialized_vault_operation
    def purge(self, note_id: Union[str, int]):
        """
        永久删除回收站中的笔记。

        Args:
            note_id: 笔记 ID（支持 str 或 int）
        """
        self._trash_operations.purge(note_id)

    @_serialized_vault_operation
    def purge_all(self):
        """清空整个回收站。"""
        self._trash_operations.purge_all()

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
                WHERE is_pinned=1 AND is_deleted=0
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
                SET is_pinned=1, pin_position_x=?, pin_position_y=?
                WHERE id=?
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
                SET is_pinned=0, pin_position_x=NULL, pin_position_y=NULL
                WHERE id=?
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
                SET pin_position_x=?, pin_position_y=?
                WHERE id=? AND is_pinned=1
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
        """Return the ordered tags associated with a note using an open connection."""
        return self._tag_operations.get_note_tags(conn, note_id)

    def _attach_tags(
        self, conn: sqlite3.Connection, notes: list[Note], *, hydrate_files: bool = True,
    ) -> None:
        """Batch-attach tags and optionally hydrate Markdown-backed notes."""
        self._tag_operations.attach_tags(conn, notes, hydrate_files=hydrate_files)

    def get_all_tags(self) -> list[str]:
        """获取所有标签名称。"""
        return self._tag_operations.get_all_tags()

    def get_tag_count(self, tag_name: str) -> int:
        """获取指定标签关联的未删除笔记数量。"""
        return self._tag_operations.get_tag_count(tag_name)

    def get_all_tags_with_count(self) -> list[tuple[str, int]]:
        """获取所有标签及其未删除笔记数量。"""
        return self._tag_operations.get_all_tags_with_count()

    def search_by_tag(self, tag_name: str) -> list[Note]:
        """根据标签获取笔记及其标签数据。"""
        return self._tag_operations.search_by_tag(tag_name)

    def _set_note_tags(self, conn: sqlite3.Connection, note_id: int, tags: list[str]):
        """Replace a note's tag associations within the caller's transaction."""
        self._tag_operations.set_note_tags(conn, note_id, tags)

    # ------------------------------------------------------------------ todo helpers
    def get_notes_by_type(self, note_type: str) -> list[Note]:
        return self._content_operations.get_notes_by_type(note_type)

    @_serialized_vault_operation
    def toggle_todo_completed(self, note_id: Union[str, int]) -> bool:
        return self._content_operations.toggle_todo_completed(note_id)


    @_serialized_vault_operation
    def search_notes(
        self,
        keyword: str,
        tags: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        note_types: list[str] | None = None,
    ) -> list[Note]:
        return self._content_operations.search_notes(
            keyword,
            tags=tags,
            start_date=start_date,
            end_date=end_date,
            note_types=note_types,
        )

    # ------------------------------------------------------------------ folder CRUD
    @_serialized_vault_operation
    def get_folders(self) -> list[Folder]:
        """获取所有文件夹，按 sort_order 排序。"""
        return self._vault_operations.get_folders()

    @_serialized_vault_operation
    def create_folder(self, name: str, parent_id: int | None = None) -> Folder:
        """创建文件夹。"""
        return self._vault_operations.create_folder(name, parent_id)

    @_serialized_vault_operation
    def rename_folder(self, folder_id: int, name: str) -> bool:
        """重命名文件夹。"""
        return self._vault_operations.rename_folder(folder_id, name)

    def _folder_row(self, folder_id: int):
        return self._vault_operations.get_folder_row(folder_id)

    @_serialized_vault_operation
    def delete_folder(self, folder_id: int, move_notes_to: int | None = None):
        """删除文件夹。笔记移到 move_notes_to 文件夹，或置为无文件夹（None）。"""
        self._vault_operations.delete_folder(folder_id, move_notes_to)

    @_serialized_vault_operation
    def note_move_paths(self, note_id: int | str, folder_id: int | None) -> tuple[Path, Path] | None:
        """Resolve a note move without scanning the Markdown vault."""
        return self._vault_operations.note_move_paths(note_id, folder_id)

    @_serialized_vault_operation
    def move_note_to_folder(
        self,
        note_id: int | str,
        folder_id: int | None,
        *,
        link_plan: LinkUpdatePlan | None = None,
    ):
        """将笔记移入文件夹（folder_id=None 表示移出文件夹）。"""
        return self._vault_operations.move_note_to_folder(note_id, folder_id, link_plan=link_plan)

    @_serialized_vault_operation
    def preview_note_move(self, note_id: int | str, folder_id: int | None) -> LinkUpdatePlan:
        return self._vault_operations.preview_note_move(note_id, folder_id)

    @_serialized_vault_operation
    def preview_note_rename(
        self,
        note_id: int | str,
        title: str,
        *,
        source_content_override: str | None = None,
    ) -> LinkUpdatePlan:
        return self._vault_operations.preview_note_rename(
            note_id, title, source_content_override=source_content_override,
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
        return self._vault_operations.preview_note_path_change(
            note_id, destination, source_content_override=source_content_override,
        )

    def _apply_note_link_updates(
        self,
        plan: LinkUpdatePlan,
        source: Path,
        destination: Path,
    ) -> None:
        self._vault_operations.apply_link_updates(plan, source, destination)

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
