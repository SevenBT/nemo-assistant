"""Vault organization operations for notes and folders."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from app.content.note_links import LinkUpdatePlan, plan_note_link_updates
from app.models.note import Folder, Note
from app.storage.markdown_vault import VaultConflictError

if TYPE_CHECKING:
    from app.storage.note_manager import NoteManager

logger = logging.getLogger(__name__)


class NoteVaultOperations:
    """Coordinate vault paths, folders, note moves, and link rewrites."""

    def __init__(self, manager: NoteManager):
        self._manager = manager

    def get_folder_row(self, folder_id: int):
        with self._manager.db.get_connection() as conn:
            return conn.execute("SELECT * FROM folders WHERE id=?", (folder_id,)).fetchone()

    def get_folders(self) -> list[Folder]:
        manager = self._manager
        manager.sync_vault(force=False)
        with manager.db.get_connection() as conn:
            cursor = conn.execute("SELECT * FROM folders ORDER BY sort_order, name")
            return [Folder.from_row(row) for row in cursor.fetchall()]

    def create_folder(self, name: str, parent_id: int | None = None) -> Folder:
        manager = self._manager
        normalized_name = manager._safe_folder_name(name)
        parent_path = manager._folder_path(parent_id)
        relative_parent = parent_path.relative_to(manager.vault.root)
        path = manager.vault.resolve_path(relative_parent / normalized_name)
        path.mkdir(parents=True, exist_ok=False)
        relative_path = path.relative_to(manager.vault.root).as_posix()
        folder = Folder(name=normalized_name, parent_id=parent_id)
        folder.path = relative_path
        with manager.db.get_connection() as conn:
            cursor = conn.execute(
                "INSERT INTO folders (name, parent_id, sort_order, path, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (folder.name, folder.parent_id, folder.sort_order, relative_path, folder.created_at),
            )
            folder.id = cursor.lastrowid
            conn.commit()
        return folder

    def rename_folder(self, folder_id: int, name: str) -> bool:
        manager = self._manager
        row = self.get_folder_row(folder_id)
        if row is None:
            return False
        old_relative = row["path"]
        if not old_relative:
            manager._prepare_legacy_folders()
            row = self.get_folder_row(folder_id)
            old_relative = row["path"] if row else None
        if not old_relative:
            return False
        parent = PurePosixPath(old_relative).parent
        normalized_name = manager._safe_folder_name(name)
        new_relative = str(PurePosixPath(parent, normalized_name)) if parent != PurePosixPath(".") else normalized_name
        old_path = manager.vault.resolve_path(old_relative)
        new_path = manager.vault.resolve_path(new_relative)
        if old_path != new_path and new_path.exists():
            return False
        if old_path.exists() and old_path != new_path:
            new_path.parent.mkdir(parents=True, exist_ok=True)
            old_path.rename(new_path)
        try:
            with manager.db.get_connection() as conn:
                folder_rows = conn.execute("SELECT id,path FROM folders").fetchall()
                for child in folder_rows:
                    child_path = child["path"] or ""
                    if child["id"] == folder_id or child_path.startswith(old_relative + "/"):
                        rewritten = new_relative + child_path[len(old_relative):]
                        conn.execute("UPDATE folders SET path=? WHERE id=?", (rewritten, child["id"]))
                conn.execute("UPDATE folders SET name=? WHERE id=?", (normalized_name, folder_id))
                note_rows = conn.execute(
                    "SELECT id,source_path FROM notes WHERE source_path IS NOT NULL"
                ).fetchall()
                for note_row in note_rows:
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

    def delete_folder(self, folder_id: int, move_notes_to: int | None = None) -> None:
        manager = self._manager
        folder = self.get_folder_row(folder_id)
        if folder is None:
            return
        folder_path = folder["path"]
        if not folder_path:
            manager._prepare_legacy_folders()
            folder = self.get_folder_row(folder_id)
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
        destination = manager._folder_path(move_notes_to)
        source_dir = manager.vault.resolve_path(folder_path)
        if destination == source_dir or destination.is_relative_to(source_dir):
            raise ValueError("A folder cannot be moved into itself or one of its children")
        placeholders = ",".join("?" for _ in descendants)
        with manager.db.get_connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM notes WHERE folder_id IN ({placeholders}) ORDER BY id",
                list(descendants),
            ).fetchall()
        for row in rows:
            note = Note.from_row(row)
            if manager._is_file_note(note.note_type) and row["source_path"]:
                source = manager.vault.resolve_path(row["source_path"])
                if source.is_file():
                    target = manager._unique_note_path(destination, note.title, source)
                    moved = manager.vault.move(source, target)
                    with manager.db.get_connection() as conn:
                        conn.execute(
                            "UPDATE notes SET folder_id=?,source_path=? WHERE id=?",
                            (move_notes_to, manager.vault.relative_path(moved.path), note.id),
                        )
                        conn.commit()
            else:
                with manager.db.get_connection() as conn:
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
        with manager.db.get_connection() as conn:
            conn.execute(f"DELETE FROM folders WHERE id IN ({placeholders})", list(descendants))
            conn.commit()

    def note_move_paths(self, note_id: int | str, folder_id: int | None) -> tuple[Path, Path] | None:
        manager = self._manager
        note = manager.get(note_id)
        if note is None or not manager._is_file_note(note.note_type) or not note.source_path:
            return None
        source = manager.vault.resolve_path(note.source_path)
        if not source.is_file():
            return None
        destination = manager._unique_note_path(manager._folder_path(folder_id), note.title, source)
        return source, destination

    def move_note_to_folder(
        self,
        note_id: int | str,
        folder_id: int | None,
        *,
        link_plan: LinkUpdatePlan | None = None,
    ) -> LinkUpdatePlan:
        manager = self._manager
        manager.last_link_update_plan = LinkUpdatePlan()
        if link_plan is None:
            manager.sync_vault(force=False)
        normalized_id = manager._normalize_id(note_id)
        note = manager.get(normalized_id)
        if note is not None and note.folder_id == folder_id:
            return LinkUpdatePlan()
        if note and manager._is_file_note(note.note_type) and note.source_path:
            source = manager.vault.resolve_path(note.source_path)
            if source.is_file():
                destination_dir = manager._folder_path(folder_id)
                destination = manager._unique_note_path(destination_dir, note.title, source)
                if destination == source:
                    return link_plan or LinkUpdatePlan(source_path=source, destination_path=destination)
                if link_plan is None:
                    link_plan = plan_note_link_updates(
                        manager.vault.root,
                        manager.vault.list_note_paths(),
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
                moved = manager.vault.move(source, destination)
                with manager.db.get_connection() as conn:
                    conn.execute(
                        "UPDATE notes SET folder_id=?,source_path=? WHERE id=?",
                        (folder_id, manager.vault.relative_path(moved.path), normalized_id),
                    )
                    conn.commit()
                if link_plan.updates:
                    self.apply_link_updates(link_plan, source, moved.path)
                manager.last_link_update_plan = link_plan
                return link_plan
        if link_plan is not None:
            raise VaultConflictError("The note is no longer in the Markdown vault")
        with manager.db.get_connection() as conn:
            conn.execute("UPDATE notes SET folder_id = ? WHERE id = ?", (folder_id, normalized_id))
            conn.commit()
        return LinkUpdatePlan()

    def preview_note_move(self, note_id: int | str, folder_id: int | None) -> LinkUpdatePlan:
        manager = self._manager
        note = manager.get(note_id)
        if note is None or not manager._is_file_note(note.note_type) or not note.source_path:
            return LinkUpdatePlan()
        source = manager.vault.resolve_path(note.source_path)
        destination = manager._unique_note_path(manager._folder_path(folder_id), note.title, source)
        return self.preview_note_path_change(note.id, destination)

    def preview_note_rename(
        self,
        note_id: int | str,
        title: str,
        *,
        source_content_override: str | None = None,
    ) -> LinkUpdatePlan:
        manager = self._manager
        note = manager.get(note_id)
        if note is None or not manager._is_file_note(note.note_type) or not note.source_path:
            return LinkUpdatePlan()
        source = manager.vault.resolve_path(note.source_path)
        normalized_title = title.strip() or "未命名"
        destination = manager._unique_note_path(
            manager._folder_path(note.folder_id), normalized_title, source,
        )
        return self.preview_note_path_change(
            note.id,
            destination,
            source_content_override=source_content_override,
        )

    def preview_note_path_change(
        self,
        note_id: int | str,
        destination: Path | str,
        *,
        source_content_override: str | None = None,
    ) -> LinkUpdatePlan:
        manager = self._manager
        manager.sync_vault(force=False)
        note = manager.get(note_id)
        if note is None or not manager._is_file_note(note.note_type) or not note.source_path:
            return LinkUpdatePlan()
        source = manager.vault.resolve_path(note.source_path)
        destination_path = Path(destination).expanduser()
        if destination_path.is_absolute():
            try:
                relative_destination = destination_path.resolve().relative_to(manager.vault.root)
            except ValueError as error:
                raise ValueError("Destination must stay inside the Markdown vault") from error
        else:
            relative_destination = destination_path
        target = manager.vault.resolve_path(relative_destination)
        return plan_note_link_updates(
            manager.vault.root,
            manager.vault.list_note_paths(),
            source,
            target,
            source_content_override=source_content_override,
        )

    def apply_link_updates(self, plan: LinkUpdatePlan, source: Path, destination: Path) -> None:
        manager = self._manager
        for original_path, content in plan.updates.items():
            target_path = destination if original_path == source else original_path
            if not target_path.is_file():
                plan.failed_references.append(original_path)
                continue
            try:
                note_file = manager.vault.read(target_path)
                if note_file.id is None:
                    continue
                if original_path != source and not plan.file_is_current(original_path):
                    plan.failed_references.append(original_path)
                    continue
                updated = manager.vault.write(replace(note_file, content=content))
                with manager.db.get_connection() as conn:
                    existing = conn.execute(
                        "SELECT * FROM notes WHERE id=? AND is_deleted=0", (note_file.id,),
                    ).fetchone()
                manager._index_file(updated, note_file.id, existing=existing)
            except (OSError, ValueError, sqlite3.Error):
                logger.exception("Could not update links in Markdown note %s", target_path)
                plan.failed_references.append(original_path)
