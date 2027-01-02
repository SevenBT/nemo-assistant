"""
会话管理器。

负责会话的 CRUD、消息追加、置顶排序，数据以 JSON 文件持久化到 SESSIONS_DIR。
启动时只保留会话摘要，完整消息记录按需读取。
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

from app.config.config import SESSIONS_DIR
from app.models.message import Message
from app.models.session import (
    SOURCE_MANUAL,
    Session,
    default_session_title,
    is_default_session_title,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SessionSummary:
    """Lightweight, non-persistable index entry for a session JSON file."""

    id: str
    title: str
    source: str
    pinned: bool
    archived: bool
    sort_order: int
    updated_at: float


def _summary_from_session(session: Session) -> SessionSummary:
    return SessionSummary(
        id=session.id,
        title=session.title,
        source=session.source,
        pinned=bool(session.pinned),
        archived=bool(session.archived),
        sort_order=session.sort_order,
        updated_at=session.updated_at,
    )


def _summary_from_dict(data: dict, fallback_id: str) -> SessionSummary:
    if not isinstance(data, dict):
        raise ValueError("session record must be an object")
    session_id = data.get("id")
    if not isinstance(session_id, str) or not session_id:
        session_id = fallback_id
    title = data.get("title", default_session_title())
    if not isinstance(title, str):
        title = default_session_title()
    source = data.get("source", SOURCE_MANUAL)
    if not isinstance(source, str):
        source = SOURCE_MANUAL
    sort_order = data.get("sort_order", 0)
    if isinstance(sort_order, bool) or not isinstance(sort_order, int):
        sort_order = 0
    updated_at = data.get("updated_at", time.time())
    if isinstance(updated_at, bool) or not isinstance(updated_at, (int, float)):
        updated_at = time.time()
    return SessionSummary(
        id=session_id,
        title=title,
        source=source,
        pinned=bool(data.get("pinned", False)),
        archived=bool(data.get("archived", False)),
        sort_order=sort_order,
        updated_at=float(updated_at),
    )


class SessionManager:
    """会话管理器，管理所有聊天会话的生命周期和持久化。"""

    def __init__(self):
        self._sessions: dict[str, Session] = {}
        self._summaries: dict[str, SessionSummary] = {}
        self._session_paths: dict[str, Path] = {}
        self._lru: OrderedDict[str, None] = OrderedDict()
        self._protected_ids: set[str] = set()
        self._save_failed: set[str] = set()
        self._active_operations: set[str] = set()
        self._versions: dict[str, int] = {}
        self._session_locks: dict[str, threading.RLock] = {}
        # UI 线程与 AgentLoop QThread 可能并发写同一会话文件，加锁串行化写入。
        self._lock = threading.RLock()
        self._load_index()
        first_active = self._first_active_summary_locked()
        if first_active is not None:
            try:
                self.load_session(first_active.id)
            except (OSError, ValueError, TypeError):
                logger.warning(
                    "[SessionManager] Failed to load active session %s",
                    first_active.id,
                    exc_info=True,
                )

    # ------------------------------------------------------------------ 加载/保存
    def _load_index(self) -> None:
        """Scan session files once, keeping only lightweight summaries."""
        for path in sorted(SESSIONS_DIR.glob("*.json")):
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                summary = _summary_from_dict(data, path.stem)
                del data
                with self._lock:
                    existing = self._summaries.get(summary.id)
                    if existing is not None and existing.updated_at > summary.updated_at:
                        continue
                    self._summaries[summary.id] = summary
                    self._session_paths[summary.id] = path
                    self._versions.setdefault(summary.id, 1)
            except Exception as e:
                logger.warning("[SessionManager] Failed to load %s: %s", path.name, e)

    # Backward-compatible name used by older tests/callers.
    def _load_all(self) -> None:
        with self._lock:
            self._summaries.clear()
            self._session_paths.clear()
            self._versions.clear()
        self._load_index()

    def _first_active_summary_locked(self) -> SessionSummary | None:
        with self._lock:
            return next(iter(self._active_summaries_locked()), None)

    def _active_summaries_locked(self) -> list[SessionSummary]:
        active = [s for s in self._summaries.values() if not s.archived]
        pinned = sorted(
            (s for s in active if s.pinned),
            key=lambda s: s.sort_order,
        )
        unpinned = sorted(
            (s for s in active if not s.pinned),
            key=lambda s: s.updated_at,
            reverse=True,
        )
        return pinned + unpinned

    def _path(self, session_id: str) -> Path:
        return self._session_paths.get(session_id, SESSIONS_DIR / f"{session_id}.json")

    def _session_lock(self, session_id: str) -> threading.RLock:
        with self._lock:
            lock = self._session_locks.get(session_id)
            if lock is None:
                lock = threading.RLock()
                self._session_locks[session_id] = lock
            return lock

    def _touch_locked(self, session_id: str) -> None:
        if session_id in self._sessions:
            self._lru[session_id] = None
            self._lru.move_to_end(session_id)

    def _maybe_evict_locked(self) -> None:
        if not self._sessions:
            return
        candidates = [
            session_id
            for session_id in self._lru
            if session_id in self._sessions
            and session_id not in self._protected_ids
            and session_id not in self._save_failed
            and session_id not in self._active_operations
        ]
        while len(candidates) > 1:
            session_id = candidates.pop(0)
            self._sessions.pop(session_id, None)
            self._lru.pop(session_id, None)

    def _save(self, session: Session) -> None:
        """Persist a complete Session atomically and update its summary on success."""
        if not isinstance(session, Session):
            raise TypeError("_save accepts only complete Session records")
        session_id = session.id
        try:
            data = json.dumps(session.to_dict(), ensure_ascii=False, indent=2)
            path = SESSIONS_DIR / f"{session_id}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(data)
                os.replace(tmp, path)  # 同目录替换，Windows/POSIX 均原子
            except Exception:
                Path(tmp).unlink(missing_ok=True)
                raise
        except Exception:
            with self._lock:
                self._lru[session_id] = None
                self._lru.move_to_end(session_id)
                self._save_failed.add(session_id)
                self._maybe_evict_locked()
            raise
        else:
            with self._lock:
                self._summaries[session_id] = _summary_from_session(session)
                self._session_paths[session_id] = path
                self._versions[session_id] = self._versions.get(session_id, 0) + 1
                self._save_failed.discard(session_id)
                self._sessions[session_id] = session
                self._lru[session_id] = None
                self._lru.move_to_end(session_id)
                self._maybe_evict_locked()

    def _load_full_locked(self, session_id: str) -> Session | None:
        """Load a complete session; caller holds the per-session lock."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session is not None:
                self._touch_locked(session_id)
                return session
            if session_id not in self._summaries:
                return None
            path = self._session_paths.get(session_id, SESSIONS_DIR / f"{session_id}.json")
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            session = Session.from_dict(data)
        except FileNotFoundError:
            logger.warning("[SessionManager] Missing session file for %s", session_id)
            return None
        except Exception as e:
            logger.warning("[SessionManager] Failed to load %s: %s", path.name, e)
            return None
        if session.id != session_id:
            # Preserve the summary identity and serialize back to its canonical file.
            session.id = session_id
        with self._lock:
            if session_id not in self._summaries:
                return None
            self._sessions[session_id] = session
            self._lru[session_id] = None
            self._lru.move_to_end(session_id)
            summary = _summary_from_session(session)
            if self._summaries.get(session_id) != summary:
                self._summaries[session_id] = summary
                self._versions[session_id] = self._versions.get(session_id, 0) + 1
            self._maybe_evict_locked()
        return session

    # ------------------------------------------------------------------ 摘要查询
    @property
    def protected_ids(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._protected_ids)

    def set_protected_sessions(self, session_ids: set[str] | frozenset[str]) -> None:
        """Pin in-memory sessions (current/busy/editing/settings) against eviction."""
        with self._lock:
            self._protected_ids = set(session_ids)
            self._maybe_evict_locked()

    def get_session_summaries(self) -> list[SessionSummary]:
        """Return active session summaries in display order."""
        with self._lock:
            return list(self._active_summaries_locked())

    def get_archived_session_summaries(self) -> list[SessionSummary]:
        with self._lock:
            return sorted(
                (s for s in self._summaries.values() if s.archived),
                key=lambda s: s.updated_at,
                reverse=True,
            )

    # Legacy names kept for callers that only need display metadata.
    def get_sessions(self) -> list[SessionSummary]:
        return self.get_session_summaries()

    def get_archived_sessions(self) -> list[SessionSummary]:
        return self.get_archived_session_summaries()

    def get_summary(self, session_id: str) -> SessionSummary | None:
        with self._lock:
            return self._summaries.get(session_id)

    def has_summary(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._summaries

    def data_version(self, session_id: str) -> int:
        with self._lock:
            return self._versions.get(session_id, 0)

    def get_loaded(self, session_id: str) -> Session | None:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is not None:
                self._touch_locked(session_id)
            return session

    def loaded_count(self) -> int:
        with self._lock:
            return len(self._sessions)

    def load_session(self, session_id: str) -> Session | None:
        """Load a session from disk in a thread-safe, single-read manner."""
        lock = self._session_lock(session_id)
        with lock:
            with self._lock:
                self._active_operations.add(session_id)
            try:
                return self._load_full_locked(session_id)
            finally:
                with self._lock:
                    self._active_operations.discard(session_id)
                    self._maybe_evict_locked()

    def load_session_with_version(self, session_id: str) -> tuple[Session, int] | None:
        lock = self._session_lock(session_id)
        with lock:
            with self._lock:
                self._active_operations.add(session_id)
            try:
                session = self._load_full_locked(session_id)
                if session is None:
                    return None
                with self._lock:
                    return session, self._versions.get(session_id, 0)
            finally:
                with self._lock:
                    self._active_operations.discard(session_id)
                    self._maybe_evict_locked()

    # ------------------------------------------------------------------ CRUD
    def get(self, session_id: str) -> Optional[Session]:
        return self.load_session(session_id)

    def _with_loaded_session(self, session_id: str, operation):
        lock = self._session_lock(session_id)
        with lock:
            with self._lock:
                self._active_operations.add(session_id)
            try:
                session = self._load_full_locked(session_id)
                if session is None:
                    return None
                result = operation(session)
                self._save(session)
                return result if result is not None else session
            finally:
                with self._lock:
                    self._active_operations.discard(session_id)
                    self._maybe_evict_locked()

    def create(self, title: str | None = None, source: str = SOURCE_MANUAL) -> Session:
        session = Session(source=source) if title is None else Session(title=title, source=source)
        lock = self._session_lock(session.id)
        with lock:
            self._save(session)
            with self._lock:
                self._summaries[session.id] = _summary_from_session(session)
                self._session_paths[session.id] = SESSIONS_DIR / f"{session.id}.json"
                self._versions.setdefault(session.id, 1)
        return session

    def delete(self, session_id: str):
        lock = self._session_lock(session_id)
        with lock:
            with self._lock:
                self._summaries.pop(session_id, None)
                self._sessions.pop(session_id, None)
                self._lru.pop(session_id, None)
                self._save_failed.discard(session_id)
                self._protected_ids.discard(session_id)
                path = self._session_paths.pop(session_id, SESSIONS_DIR / f"{session_id}.json")
                self._versions[session_id] = self._versions.get(session_id, 0) + 1
            path.unlink(missing_ok=True)

    def pin_session(self, session_id: str, pinned: bool):
        """设置/取消置顶（冷会话先读取完整记录再更新）。"""
        with self._lock:
            if pinned:
                max_order = max(
                    (s.sort_order for s in self._summaries.values() if s.pinned),
                    default=-1,
                )
            else:
                max_order = -1

        def apply(session: Session) -> None:
            session.pinned = pinned
            if pinned:
                session.sort_order = max_order + 1

        self._with_loaded_session(session_id, apply)

    def reorder_sessions(self, ordered_ids: list[str]):
        """按给定 ID 顺序更新 sort_order（仅影响置顶会话），逐条处理。"""
        first_error: Exception | None = None
        for i, sid in enumerate(ordered_ids):
            try:
                def apply(session: Session, order: int = i) -> None:
                    if session.pinned:
                        session.sort_order = order

                self._with_loaded_session(sid, apply)
            except Exception as exc:  # keep processing the remaining sessions
                logger.exception("[SessionManager] Could not reorder session %s", sid)
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            raise first_error

    def archive(self, session_id: str):
        """归档会话（软删除）：从列表移除但保留数据，可在设置中恢复。

        归档会取消置顶，避免恢复后仍占据置顶序位。
        """
        def apply(session: Session) -> None:
            session.archived = True
            session.pinned = False

        self._with_loaded_session(session_id, apply)

    def unarchive(self, session_id: str):
        """恢复已归档会话，重新出现在会话列表中。"""
        def apply(session: Session) -> None:
            session.archived = False

        self._with_loaded_session(session_id, apply)

    def rename(self, session_id: str, title: str):
        def apply(session: Session) -> None:
            session.title = title

        self._with_loaded_session(session_id, apply)

    # ------------------------------------------------------------------ 消息
    def add_message(self, session_id: str, message: Message):
        """向会话追加消息，首条用户消息自动设为会话标题。"""
        def apply(session: Session) -> None:
            session.messages.append(message)
            session.updated_at = time.time()
            # 从第一条用户消息自动生成标题（仅当标题仍是默认值时；
            # 识图等场景已设置自定义标题，不应被覆盖）
            if (
                len(session.messages) == 1
                and message.role == "user"
                and message.content
                and is_default_session_title(session.title)
            ):
                session.title = message.content[:25].strip()

        self._with_loaded_session(session_id, apply)

    def save_session(self, session_id: str):
        lock = self._session_lock(session_id)
        with lock:
            session = self.get_loaded(session_id)
            if session is None:
                with self._lock:
                    if session_id not in self._summaries:
                        return
                session = self._load_full_locked(session_id)
            if session is None:
                return
            with self._lock:
                self._active_operations.add(session_id)
            try:
                self._save(session)
            finally:
                with self._lock:
                    self._active_operations.discard(session_id)
                    self._maybe_evict_locked()

    def remember_loaded_tools(self, session_id: str, tool_ids: tuple[str, ...]) -> None:
        """Persist ordered IDs independently of the replayable message history."""
        lock = self._session_lock(session_id)
        with lock:
            with self._lock:
                if session_id not in self._summaries:
                    raise KeyError(session_id)
                self._active_operations.add(session_id)
            try:
                session = self._load_full_locked(session_id)
                if session is None:
                    raise KeyError(session_id)
                previous = session.loaded_tool_ids
                merged = list(dict.fromkeys([*previous, *tool_ids]))
                if merged == previous:
                    return
                session.loaded_tool_ids = merged
                try:
                    self._save(session)
                except OSError:
                    session.loaded_tool_ids = previous
                    with self._lock:
                        self._save_failed.discard(session_id)
                    raise
            finally:
                with self._lock:
                    self._active_operations.discard(session_id)
                    self._maybe_evict_locked()

    def update_system_prompt(self, session_id: str, system_prompt: str):
        """更新会话的 System Prompt"""
        def apply(session: Session) -> None:
            session.system_prompt = system_prompt

        self._with_loaded_session(session_id, apply)
