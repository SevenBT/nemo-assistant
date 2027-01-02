"""Legacy migration and Markdown vault synchronization for NoteManager."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import sqlite3
import tempfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path, PurePosixPath
from time import monotonic
from typing import TYPE_CHECKING

from app.config.config import NOTES_IMAGES_DIR
from app.storage.markdown_vault import VaultConflictError, VaultNote

if TYPE_CHECKING:
    from app.storage.note_manager import NoteManager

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


class NoteVaultSync:
    """Own the legacy migration and Markdown-to-SQLite reconciliation path."""

    def __init__(self, manager: NoteManager):
        self._manager = manager
        self._disk_scan_incomplete_prefixes: list[str] = []

    def __getattr__(self, name):
        # The migrated methods intentionally keep their existing manager-facing
        # collaborators while the public NoteManager facade remains unchanged.
        return getattr(self._manager, name)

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

    @staticmethod
    def _is_link_like(entry) -> bool:
        if entry.is_symlink():
            return True
        is_junction = getattr(entry, "is_junction", None)
        if is_junction is not None:
            return bool(is_junction())
        isjunction = getattr(os.path, "isjunction", None)
        if isjunction is not None:
            return bool(isjunction(entry.path))
        return False

    def _scan_disk_directories(self, *, skip_hidden: bool = True) -> tuple[set[str], list[str]]:
        """Collect vault-relative directories and any unreadable/uncertain prefixes."""
        directories: set[str] = set()
        incomplete: list[str] = []
        stack: list[tuple[Path, tuple[str, ...]]] = [(self.vault.root, ())]
        while stack:
            directory, rel_parts = stack.pop()
            try:
                with os.scandir(directory) as entries:
                    scanned = list(entries)
            except OSError:
                incomplete.append(PurePosixPath(*rel_parts).as_posix() if rel_parts else "")
                continue
            for entry in scanned:
                name = entry.name
                parts = (*rel_parts, name)
                rel = PurePosixPath(*parts).as_posix()
                try:
                    if self._is_link_like(entry):
                        # Never follow directory symlinks/junctions or loops; mark
                        # the prefix uncertain so pruning will not drop old folders.
                        incomplete.append(rel)
                        continue
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    incomplete.append(rel)
                    continue
                if skip_hidden and name.startswith("."):
                    continue
                directories.add(rel)
                stack.append((Path(entry.path), parts))
        return directories, incomplete

    def _disk_directories(self, *, skip_hidden: bool = True) -> set[str]:
        """Collect vault-relative directories with a single recursive scan."""
        return self._scan_disk_directories(skip_hidden=skip_hidden)[0]

    def _sync_disk_folders(self) -> set[str]:
        self.vault.root.mkdir(parents=True, exist_ok=True)
        directories, incomplete = self._scan_disk_directories()
        self._disk_scan_incomplete_prefixes = incomplete
        if not directories:
            return directories
        now = datetime.now().isoformat()
        with self.db.get_connection() as conn:
            existing = {
                row["path"]: row["id"]
                for row in conn.execute("SELECT id,path FROM folders WHERE path IS NOT NULL").fetchall()
            }
            changed = False
            for relative in sorted(directories, key=lambda value: (value.count("/"), value.casefold())):
                if relative in existing:
                    continue
                parent_id = None
                current = ""
                for part in PurePosixPath(relative).parts:
                    current = str(PurePosixPath(current, part)) if current else part
                    folder_id = existing.get(current)
                    if folder_id is not None:
                        parent_id = folder_id
                        continue
                    cursor = conn.execute(
                        "INSERT INTO folders(name,parent_id,sort_order,path,created_at) VALUES(?,?,?,?,?)",
                        (part, parent_id, 0, current, now),
                    )
                    folder_id = cursor.lastrowid
                    existing[current] = folder_id
                    parent_id = folder_id
                    changed = True
            if changed:
                conn.commit()
        return directories

    @staticmethod
    def _under_any_prefix(path: str, prefixes: list[str] | tuple[str, ...]) -> bool:
        folded = path.casefold()
        for prefix in prefixes:
            folded_prefix = prefix.casefold()
            if not folded_prefix or folded == folded_prefix or folded.startswith(folded_prefix + "/"):
                return True
        return False

    def _prune_missing_folders(
        self,
        directories: set[str] | None = None,
        *,
        preserve_prefixes: list[str] | tuple[str, ...] = (),
    ) -> None:
        if directories is None:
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
                if row["path"] not in directories
                and row["id"] not in used
                and not self._under_any_prefix(row["path"], preserve_prefixes)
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
        images_dir = getattr(self._manager, "_legacy_images_dir", NOTES_IMAGES_DIR)
        for match in pattern.finditer(content):
            reference = match.group(2).strip("<>")
            if not reference.startswith("images/"):
                continue
            image_path = (images_dir / Path(reference).name).resolve()
            try:
                image_path.relative_to(images_dir.resolve())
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
        return self._tag_operations.get_note_tags_for_id(note_id)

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
            disk_directories = self._sync_disk_folders()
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
                current_path = note_path.relative_to(self.vault.root).as_posix()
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
                    if not relative or row["id"] in seen:
                        continue
                    scan_failures = getattr(self.vault, "_last_scan_failures", [])
                    if self._under_any_prefix(relative, scan_failures):
                        continue
                    try:
                        path = self.vault.resolve_path(relative)
                    except (OSError, ValueError, RuntimeError):
                        continue
                    if row["is_deleted"] and relative.startswith(".trash/"):
                        if not path.is_file():
                            conn.execute("DELETE FROM notes WHERE id=?", (row["id"],))
                        continue
                    if relative.startswith(".trash/"):
                        continue
                    if not path.is_file() and not row["is_deleted"]:
                        conn.execute(
                            "UPDATE notes SET is_deleted=1,deleted_at=? WHERE id=?",
                            (datetime.now().isoformat(), row["id"]),
                        )
                conn.commit()
            self._prune_missing_folders(
                disk_directories,
                preserve_prefixes=self._disk_scan_incomplete_prefixes,
            )
            self._last_vault_sync = monotonic()
        finally:
            self._vault_syncing = False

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
