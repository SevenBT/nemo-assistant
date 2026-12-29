"""CRUD, search, and todo operations for notes."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Optional, Union

from app.content.note_links import LinkUpdatePlan, plan_note_link_updates
from app.models.note import Note

if TYPE_CHECKING:
    from app.storage.note_manager import NoteManager

from app.storage.note_vault_sync import _legacy_rich_text_to_markdown


class NoteContentOperations:
    """Own note content workflows behind the NoteManager compatibility facade."""

    def __init__(self, manager: NoteManager):
        self._manager = manager

    def __getattr__(self, name):
        return getattr(self._manager, name)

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

    def suggest_untitled_title(
        self, base: str, folder_id: int | None = None, *, exclude_note_id: int | None = None
    ) -> str:
        """Return base, base 2, base 3... without colliding in the folder."""
        base = (base or "").strip() or "未命名"
        existing = {
            (note.title or "").strip().casefold()
            for note in self.get_note_summaries(note_types=["note"])
            if note.folder_id == folder_id and note.id != exclude_note_id
        }
        if base.casefold() not in existing:
            return base
        number = 2
        while f"{base} {number}".casefold() in existing:
            number += 1
        return f"{base} {number}"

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
