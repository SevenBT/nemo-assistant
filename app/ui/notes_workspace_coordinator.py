"""Coordination for NotesWorkspace refresh, opening, autosave, and conflicts."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QEventLoop, QObject, QRunnable, QTimer, Qt, pyqtSignal

from app.i18n import t
from app.models.note import Note
from app.storage.note_manager import NoteManager

if TYPE_CHECKING:
    from app.ui.notes_workspace import NotesWorkspace

logger = logging.getLogger(__name__)
_ROLE_NOTE_ID = Qt.ItemDataRole.UserRole


@dataclass(frozen=True)
class _WorkspaceSnapshot:
    request_id: int
    vault_path: Path
    watch_paths: frozenset[Path]
    folders: tuple
    all_notes: tuple[Note, ...]
    visible_notes: tuple[Note, ...]
    active_note: Note | None
    select_first: bool


class _WorkspaceRefreshSignals(QObject):
    finished = pyqtSignal(object, object)


def _read_workspace_snapshot(
    note_mgr: NoteManager,
    request_id: int,
    keyword: str,
    active_note_ids: tuple[int, ...],
    select_first: bool,
    force_sync: bool,
) -> _WorkspaceSnapshot:
    with note_mgr.serialized_vault_access():
        note_mgr.sync_vault(force=force_sync)
        vault = note_mgr.vault
        folders = tuple(folder for folder in note_mgr.get_folders() if folder.path)
        all_notes = tuple(note_mgr.get_note_summaries(note_types=["note", "todo", "daily"]))
        if keyword:
            visible_notes = tuple(
                note_mgr.search_notes(keyword, note_types=["note", "todo", "daily"])
            )
        else:
            visible_notes = all_notes
        notes_by_id = {note.id: note for note in all_notes}
        active_note_id = next(
            (note_id for note_id in active_note_ids if note_id in notes_by_id),
            None,
        )
        if active_note_id is None and select_first and not keyword and all_notes:
            first_note = min(
                all_notes,
                key=lambda note: (note.source_path or note.title).casefold(),
            )
            active_note_id = first_note.id
        active_note = note_mgr.get(active_note_id) if active_note_id is not None else None
    watch_paths = {vault.root}
    for folder in folders:
        try:
            path = vault.resolve_path(folder.path)
        except (OSError, ValueError):
            continue
        if path.is_dir():
            watch_paths.add(path)
    return _WorkspaceSnapshot(
        request_id=request_id,
        vault_path=vault.root,
        watch_paths=frozenset(watch_paths),
        folders=folders,
        all_notes=all_notes,
        visible_notes=visible_notes,
        active_note=active_note,
        select_first=select_first,
    )


class _WorkspaceRefreshTask(QRunnable):
    def __init__(
        self,
        note_mgr: NoteManager,
        request_id: int,
        keyword: str,
        active_note_ids: tuple[int, ...],
        select_first: bool,
        force_sync: bool,
    ):
        super().__init__()
        self._note_mgr = note_mgr
        self._request_id = request_id
        self._keyword = keyword
        self._active_note_ids = active_note_ids
        self._select_first = select_first
        self._force_sync = force_sync
        self.signals = _WorkspaceRefreshSignals()

    def run(self) -> None:
        try:
            snapshot = _read_workspace_snapshot(
                self._note_mgr,
                self._request_id,
                self._keyword,
                self._active_note_ids,
                self._select_first,
                self._force_sync,
            )
        except (OSError, ValueError, RuntimeError) as error:
            self.signals.finished.emit(self._request_id, error)
        else:
            self.signals.finished.emit(self._request_id, snapshot)


class _NoteLoadSignals(QObject):
    finished = pyqtSignal(object, object)


class _NoteLoadTask(QRunnable):
    def __init__(self, note_mgr: NoteManager, note_id: int, request_id: int):
        super().__init__()
        self._note_mgr = note_mgr
        self._note_id = note_id
        self._request_id = request_id
        self.signals = _NoteLoadSignals()

    def run(self) -> None:
        try:
            with self._note_mgr.serialized_vault_access():
                note = self._note_mgr.get(self._note_id)
            self.signals.finished.emit(self._request_id, note)
        except (OSError, ValueError, RuntimeError) as error:
            self.signals.finished.emit(self._request_id, error)


class _ExternalNoteChange(ValueError):
    pass


class _NoteSaveSignals(QObject):
    finished = pyqtSignal(object)


class _NoteAutosaveTask(QRunnable):
    def __init__(self, manager: NoteManager, original: Note, content: str):
        super().__init__()
        self.signals = _NoteSaveSignals()
        self._manager = manager
        self._original = original
        self._content = content

    def run(self) -> None:
        original = self._original
        try:
            with self._manager.serialized_vault_access():
                latest = self._manager.get(original.id)
                if latest is None:
                    raise ValueError("The note is no longer in the vault")
                if (
                    latest.title != original.title or latest.source_path != original.source_path
                    or latest.content not in (original.content, self._content)
                ):
                    raise _ExternalNoteChange()
                saved = self._manager.update(
                    latest.id, latest.title, self._content, tags=latest.tags,
                    priority=latest.priority, due_date=latest.due_date, recurrence=latest.recurrence,
                )
                if saved is None:
                    raise ValueError("The note could not be saved")
        except Exception as error:
            self.signals.finished.emit(error)
        else:
            self.signals.finished.emit(saved)


class NotesWorkspaceCoordinator:
    """Coordinate the workspace state machines used by the NotesWorkspace UI."""

    def __init__(self, workspace: NotesWorkspace):
        self._workspace = workspace

    def apply_search(self, keyword: str) -> None:
        workspace = self._workspace
        keyword = keyword.strip()
        if keyword != workspace._keyword:
            workspace._keyword = keyword
            workspace.refresh(force_sync=False)

    def refresh(self, *, force_sync: bool = True) -> None:
        workspace = self._workspace
        workspace._request_workspace_refresh(force_sync=force_sync)

    def _request_workspace_refresh(self, *, force_sync: bool = True) -> None:
        workspace = self._workspace
        workspace._refresh_request_id += 1
        workspace._refresh_force_sync = force_sync
        if workspace._refresh_task_running or workspace._workspace_closing or workspace._note_move_pending:
            workspace._refresh_pending = True
            return
        workspace._start_workspace_refresh(workspace._refresh_request_id)

    def _refresh_notes(self, *, select_first: bool = False) -> None:
        workspace = self._workspace
        if workspace._note_move_pending:
            workspace._request_workspace_refresh()
            return
        select_first = select_first or (
            workspace._current_note_id is None and workspace._tabs_restore_pending
        )
        workspace._refresh_select_first = select_first
        workspace._refresh_force_sync = True
        workspace._refresh_request_id += 1
        active_note_ids = tuple(
            note_id for note_id in (workspace._current_note_id, *workspace._open_note_ids)
            if isinstance(note_id, int)
        )
        try:
            snapshot = _read_workspace_snapshot(
                workspace._mgr,
                workspace._refresh_request_id,
                workspace._keyword,
                active_note_ids,
                workspace._refresh_select_first,
                True,
            )
        except (OSError, ValueError, RuntimeError):
            logger.exception("Could not scan Markdown vault")
            return
        workspace._refresh_select_first = False
        workspace._apply_workspace_snapshot(snapshot)

    def _start_workspace_refresh(self, request_id: int) -> None:
        workspace = self._workspace
        workspace._refresh_pending = False
        active_note_ids: list[int] = []
        if workspace._current_note_id is not None:
            active_note_ids.append(workspace._current_note_id)
        elif workspace._tabs_restore_pending:
            saved_active_id = workspace._loaded_workspace_state.get("active_note_id")
            open_note_ids = list(dict.fromkeys(workspace._open_note_ids))
            if saved_active_id not in open_note_ids:
                saved_active_id = open_note_ids[0] if open_note_ids else None
            if isinstance(saved_active_id, int) and not isinstance(saved_active_id, bool):
                active_note_ids.append(saved_active_id)
        task = _WorkspaceRefreshTask(
            workspace._mgr,
            request_id,
            workspace._keyword,
            tuple(dict.fromkeys(active_note_ids)),
            workspace._refresh_select_first,
            workspace._refresh_force_sync,
        )
        workspace._refresh_select_first = False
        workspace._refresh_task_running = True
        task.signals.finished.connect(workspace._on_workspace_refresh_finished)
        workspace._refresh_pool.start(task)

    def _on_workspace_refresh_finished(self, request_id: int, result: object) -> None:
        workspace = self._workspace
        workspace._refresh_task_running = False
        if workspace._workspace_closing:
            return
        if isinstance(result, _WorkspaceSnapshot) and request_id == workspace._refresh_request_id:
            workspace._apply_workspace_snapshot(result)
        elif isinstance(result, Exception) and request_id == workspace._refresh_request_id:
            logger.error(
                "Could not scan Markdown vault",
                exc_info=(type(result), result, result.__traceback__),
            )
            workspace._status.setText(t("notes.workspace.saveFailed"))
        if workspace._refresh_pending and not workspace._note_move_pending:
            workspace._start_workspace_refresh(workspace._refresh_request_id)

    def _apply_workspace_snapshot(self, snapshot: _WorkspaceSnapshot) -> None:
        workspace = self._workspace
        if snapshot.vault_path != workspace._mgr.vault_dir:
            return
        selected_id = workspace._current_note_id
        keyword = workspace._keyword
        folders = snapshot.folders
        all_notes = snapshot.all_notes
        notes = snapshot.visible_notes
        workspace._workspace_folders = folders
        workspace._note_summaries = {
            note.id: note for note in all_notes if isinstance(note.id, int)
        }
        note_by_id = {note.id: note for note in all_notes}
        for tab_index in range(workspace._note_tabs.count()):
            note_id = workspace._note_tabs.tabData(tab_index)
            note = note_by_id.get(note_id)
            if note is not None:
                if workspace._note_tabs.tabText(tab_index) != note.title:
                    workspace._note_tabs.setTabText(tab_index, note.title)
                tooltip = note.source_path or ""
                if workspace._note_tabs.tabToolTip(tab_index) != tooltip:
                    workspace._note_tabs.setTabToolTip(tab_index, tooltip)
        removed_tabs = False
        for note_id in list(workspace._open_note_ids):
            if note_id not in note_by_id and note_id != workspace._current_note_id:
                workspace._remove_tab(note_id)
                removed_tabs = True
        favorites_before = len(workspace._favorite_note_ids)
        workspace._favorite_note_ids.intersection_update(note_by_id)
        workspace._update_note_tree(snapshot)
        favorites = sorted(
            (note for note in notes if note.id in workspace._favorite_note_ids),
            key=lambda item: (item.source_path or item.title).casefold(),
        )
        favorite_entries = tuple((note.id, note.title, note.source_path) for note in favorites)
        if favorite_entries != workspace._favorite_entries:
            workspace._favorites_list.blockSignals(True)
            try:
                workspace._favorites_list.clear()
                workspace._favorites_list.addTopLevelItems([workspace._make_note_item(note) for note in favorites])
                workspace._favorites_list.setCurrentItem(
                    workspace._find_note_item(workspace._favorites_list, selected_id)
                )
            finally:
                workspace._favorites_list.blockSignals(False)
            workspace._favorite_entries = favorite_entries

        vault_dir = workspace._mgr.vault_dir
        vault_label = vault_dir.name or str(vault_dir)
        if workspace._vault_label.text() != vault_label:
            workspace._vault_label.setText(vault_label)
        vault_tooltip = str(vault_dir)
        if workspace._vault_label.toolTip() != vault_tooltip:
            workspace._vault_label.setToolTip(vault_tooltip)
        if workspace._tabs_restore_pending:
            first_note = min(notes, key=lambda note: (note.source_path or note.title).casefold(), default=None)
            workspace._restore_tabs(
                note_by_id,
                workspace._note_tree_items.get(first_note.id)
                if first_note is not None and snapshot.select_first and not keyword else None,
                active_note=snapshot.active_note,
            )
        elif removed_tabs or len(workspace._favorite_note_ids) != favorites_before:
            workspace._schedule_workspace_state_save()
        if (
            workspace._current_note_id is not None and workspace._worker is None and not workspace._autosave_pending
            and (snapshot.active_note is not None or workspace._current_note_id not in note_by_id)
        ):
            workspace._apply_external_note(snapshot.active_note)
        workspace._vault_watch_paths = snapshot.watch_paths
        if workspace.isVisible():
            workspace._sync_vault_watches()
        workspace._drain_pending_open_request()

    def _drain_pending_open_request(self) -> None:
        workspace = self._workspace
        if workspace._note_load_pending or workspace._tab_switch_pending:
            return
        while workspace._pending_open_requests:
            pending_open = workspace._pending_open_requests.pop(0)
            if pending_open[0] in workspace._note_summaries:
                workspace._request_open_note(
                    pending_open[0],
                    new_tab=pending_open[1],
                    close_after=pending_open[2],
                )
                return

    def _restore_tabs(
        self,
        notes: dict[int | None, Note],
        first_note_item: QTreeWidgetItem | None,
        *,
        active_note: Note | None = None,
    ) -> None:
        workspace = self._workspace
        saved = workspace._loaded_workspace_state
        note_ids = list(dict.fromkeys(
            note_id for note_id in workspace._open_note_ids if note_id in notes
        ))
        workspace._note_tabs.blockSignals(True)
        while workspace._note_tabs.count():
            workspace._note_tabs.removeTab(workspace._note_tabs.count() - 1)
        workspace._open_note_ids = []
        for note_id in note_ids:
            note = notes[note_id]
            workspace._add_tab(note.id, note.title, note.source_path or "")
        active_id = saved.get("active_note_id")
        if not isinstance(active_id, int) or isinstance(active_id, bool):
            active_id = None
        if active_id not in workspace._open_note_ids:
            active_id = workspace._open_note_ids[0] if workspace._open_note_ids else None
        if active_id is None and first_note_item is not None:
            active_id = first_note_item.data(0, _ROLE_NOTE_ID)
            note = notes.get(active_id)
            if note is not None:
                workspace._add_tab(note.id, note.title, note.source_path or "")
        if active_id in workspace._open_note_ids:
            workspace._note_tabs.setCurrentIndex(workspace._tab_index(active_id))
        workspace._note_tabs.blockSignals(False)
        workspace._tabs_restore_pending = False
        workspace._active_tab_note_id = active_id
        if active_id is not None:
            if active_note is not None and active_note.id == active_id:
                workspace._display_note(active_note)
            else:
                workspace._load_note(active_id)
            workspace._note_list.blockSignals(True)
            workspace._note_list.setCurrentItem(workspace._find_note_item(workspace._note_list, active_id))
            workspace._note_list.blockSignals(False)
        workspace._schedule_workspace_state_save()

    def _apply_external_note(self, note: Note | None) -> None:
        workspace = self._workspace
        if workspace._current_note_id is None:
            return
        if note is None:
            if workspace._editor_dirty:
                return
            removed_id = workspace._current_note_id
            workspace._tab_update_in_progress = True
            workspace._remove_tab(removed_id)
            workspace._current_note_id = None
            if workspace._note_tabs.count():
                next_id = workspace._note_tabs.tabData(workspace._note_tabs.currentIndex())
                if isinstance(next_id, int):
                    workspace._load_note(next_id)
            else:
                workspace._clear_note()
            workspace._tab_update_in_progress = False
            workspace._schedule_workspace_state_save()
            return
        if note.id != workspace._current_note_id:
            return
        unchanged = (
            note.content == workspace._loaded_content
            and note.title == workspace._loaded_title
            and (note.source_path or "") == workspace._loaded_source_path
        )
        if unchanged:
            return
        if workspace._editor_dirty:
            workspace._external_conflict = True
            workspace._conflict_bar.show()
            workspace._status.setText(t("notes.workspace.externalChange"))
            return
        workspace._display_note(note)
        workspace._status.setText(t("notes.workspace.externalReloaded"))

    def _request_open_note(
        self,
        note_id: int,
        *,
        new_tab: bool = False,
        close_after: int | None = None,
    ) -> None:
        workspace = self._workspace
        if workspace._note_move_pending:
            return
        if workspace._autosave_pending:
            workspace._after_autosave.append(
                lambda: workspace._request_open_note(note_id, new_tab=new_tab, close_after=close_after)
            )
            return
        note = workspace._note_summaries.get(note_id)
        if note is None or note.note_type not in {"note", "todo", "daily"}:
            request = (note_id, new_tab, close_after)
            if request not in workspace._pending_open_requests:
                workspace._pending_open_requests.append(request)
            workspace._request_workspace_refresh()
            return
        if note_id == workspace._current_note_id:
            if close_after is not None:
                workspace._remove_tab(close_after)
                workspace._schedule_workspace_state_save()
            return
        if workspace._worker is not None and note_id != workspace._worker_note_id:
            workspace._status.setText(t("notes.agent.activeNoteLocked"))
            workspace._select_note_id(workspace._worker_note_id)
            return
        if workspace._agent_snapshot_note_id is not None and note_id != workspace._agent_snapshot_note_id:
            workspace._status.setText(t("notes.agent.activeNoteLocked"))
            workspace._select_note_id(workspace._agent_snapshot_note_id)
            return
        if workspace._tab_switch_pending or workspace._snapshot_action_pending:
            return
        workspace._prompt_by_note[workspace._current_note_id] = workspace._assistant.current_prompt()
        existing_index = workspace._tab_index(note_id)
        if existing_index >= 0:
            mode = "activate"
        elif new_tab or workspace._current_note_id is None:
            mode = "new"
        else:
            mode = "replace"
        if workspace._current_note_id is None:
            workspace._begin_note_load(note.id, mode, close_after)
            return
        workspace._tab_switch_pending = True
        workspace._note_tabs.setEnabled(False)
        workspace._note_list.setEnabled(False)
        workspace._favorites_list.setEnabled(False)
        workspace._editor.request_snapshot(
            lambda snapshot, target_id=note.id, open_mode=mode, closing=close_after:
                workspace._finish_open_note(snapshot, target_id, open_mode, closing)
        )

    def _finish_open_note(
        self,
        snapshot: dict | None,
        note_id: int,
        mode: str,
        close_after: int | None,
    ) -> None:
        workspace = self._workspace
        snapshot_is_current = isinstance(snapshot, dict) and snapshot.get("generation") == workspace._editor.document_generation
        if snapshot_is_current:
            workspace._on_editor_content_changed(
                snapshot["content"], snapshot.get("revision", workspace._editor_revision), snapshot["generation"],
            )
        if ((not snapshot_is_current) and workspace._editor_dirty) or not workspace._save_current():
            workspace._restore_active_tab()
        else:
            workspace._begin_note_load(note_id, mode, close_after)
        workspace._tab_switch_pending = False
        workspace._note_tabs.setEnabled(True)
        workspace._note_list.setEnabled(True)
        workspace._favorites_list.setEnabled(True)

    def _begin_note_load(self, note_id: int, mode: str, close_after: int | None) -> None:
        workspace = self._workspace
        if workspace._note_load_pending:
            return
        workspace._note_load_request_id += 1
        request_id = workspace._note_load_request_id
        workspace._note_load_pending = True
        workspace._note_tabs.setEnabled(False)
        workspace._note_list.setEnabled(False)
        workspace._favorites_list.setEnabled(False)
        task = _NoteLoadTask(workspace._mgr, note_id, request_id)
        task.signals.finished.connect(
            lambda completed_id, result, open_mode=mode, closing=close_after:
                workspace._finish_note_load(completed_id, result, open_mode, closing)
        )
        workspace._refresh_pool.start(task)

    def _finish_note_load(
        self,
        request_id: int,
        result: object,
        mode: str,
        close_after: int | None,
    ) -> None:
        workspace = self._workspace
        if request_id != workspace._note_load_request_id or workspace._workspace_closing:
            return
        workspace._note_load_pending = False
        workspace._note_tabs.setEnabled(True)
        workspace._note_list.setEnabled(True)
        workspace._favorites_list.setEnabled(True)
        if isinstance(result, Exception):
            logger.error(
                "Could not load Markdown note",
                exc_info=(type(result), result, result.__traceback__),
            )
            workspace._status.setText(t("notes.workspace.saveFailed"))
            return
        if not isinstance(result, Note) or result.note_type not in {"note", "todo", "daily"}:
            workspace._request_workspace_refresh()
            return
        workspace._apply_open_note(result, mode, close_after)
        workspace._drain_pending_open_request()

    def _apply_open_note(self, note: Note, mode: str, close_after: int | None = None) -> None:
        workspace = self._workspace
        if note.id is None:
            return
        workspace._tabs_restore_pending = False
        workspace._tab_update_in_progress = True
        if mode == "new":
            workspace._add_tab(note.id, note.title, note.source_path or "")
        elif mode == "replace":
            index = workspace._tab_index(workspace._current_note_id)
            if index < 0:
                workspace._add_tab(note.id, note.title, note.source_path or "")
            else:
                workspace._open_note_ids[index] = note.id
                workspace._note_tabs.setTabData(index, note.id)
                workspace._note_tabs.setTabText(index, note.title)
                workspace._note_tabs.setTabToolTip(index, note.source_path or "")
        index = workspace._tab_index(note.id)
        if index >= 0:
            workspace._note_tabs.setCurrentIndex(index)
        workspace._tab_update_in_progress = False
        workspace._current_note_id = None
        workspace._load_note(note.id)
        if close_after is not None:
            workspace._remove_tab(close_after)
        workspace._record_recent(note.id)
        workspace._select_note_id(note.id)
        workspace._favorites_list.setCurrentItem(workspace._find_note_item(workspace._favorites_list, note.id))
        if getattr(self, "_rename_after_open_id", None) == note.id:
            workspace._rename_after_open_id = None
            workspace._prompt_note_rename(note.id)
        workspace._schedule_workspace_state_save()

    def _restore_active_tab(self) -> None:
        workspace = self._workspace
        index = workspace._tab_index(workspace._current_note_id)
        workspace._tab_update_in_progress = True
        workspace._note_tabs.setCurrentIndex(index)
        workspace._tab_update_in_progress = False
        workspace._active_tab_note_id = workspace._current_note_id
        workspace._select_note_id(workspace._current_note_id)

    def _snapshot_and_save(self, callback, *, on_failure=None) -> None:
        workspace = self._workspace
        if workspace._autosave_pending:
            workspace._after_autosave.append(lambda: workspace._snapshot_and_save(callback, on_failure=on_failure))
            return
        if workspace._current_note_id is None:
            callback()
            return
        if workspace._snapshot_action_pending:
            return
        workspace._snapshot_action_pending = True

        def saved_snapshot(snapshot: dict | None) -> None:
            snapshot_is_current = (
                isinstance(snapshot, dict)
                and snapshot.get("generation") == workspace._editor.document_generation
            )
            if snapshot_is_current:
                workspace._on_editor_content_changed(
                    snapshot["content"], snapshot.get("revision", workspace._editor_revision), snapshot["generation"],
                )
            saved = not (
                (not snapshot_is_current and workspace._editor_dirty)
                or not workspace._save_current()
            )
            workspace._snapshot_action_pending = False
            if saved:
                callback()
            elif on_failure is not None:
                on_failure()

        workspace._editor.request_snapshot(saved_snapshot)

    def _load_note(self, note_id: int) -> None:
        workspace = self._workspace
        note = workspace._mgr.get(note_id)
        if note is None or note.note_type not in {"note", "todo", "daily"}:
            workspace._refresh_notes()
            return
        workspace._display_note(note)

    def _display_note(self, note: Note) -> None:
        workspace = self._workspace
        workspace._current_note_id = note.id
        workspace._active_tab_note_id = note.id
        index = workspace._tab_index(note.id)
        if index >= 0:
            workspace._note_tabs.setTabText(index, note.title)
            workspace._note_tabs.setTabToolTip(index, note.source_path or "")
        workspace._loaded_content = note.content
        workspace._loaded_title = note.title
        workspace._loaded_source_path = note.source_path or ""
        workspace._saved_content = note.content
        workspace._draft_content = note.content
        workspace._editor_dirty = False
        workspace._external_conflict = False
        workspace._overwrite_external = False
        workspace._conflict_bar.hide()
        workspace._status.clear()
        workspace._editor_revision = workspace._revision_by_note.setdefault(note.id, 0)
        note_path = workspace._mgr.vault.resolve_path(note.source_path) if note.source_path else None
        if note_path is not None and not note_path.is_file():
            note_path = None
        workspace._editor.set_document(
            note.content,
            note.title,
            workspace._editor_revision,
            markdown_path=note_path,
            vault_root=workspace._mgr.vault_dir,
        )
        workspace._conversation = workspace._conversation_store.load(note.id)
        workspace._render_conversation()
        workspace._assistant.set_conversation_title(note.title)
        workspace._assistant.set_prompt(workspace._prompt_by_note.get(note.id, ""))
        workspace._favorite_button.setChecked(note.id in workspace._favorite_note_ids)
        workspace._update_favorite_button()
        workspace._outline_dirty = True
        if workspace._navigation.currentIndex() == 2:
            workspace._refresh_outline()
        workspace._set_note_available(True)

    def _clear_note(self) -> None:
        workspace = self._workspace
        workspace._current_note_id = None
        workspace._loaded_content = ""
        workspace._loaded_title = ""
        workspace._loaded_source_path = ""
        workspace._saved_content = ""
        workspace._draft_content = ""
        workspace._editor_dirty = False
        workspace._external_conflict = False
        workspace._overwrite_external = False
        workspace._conflict_bar.hide()
        workspace._editor.set_document("", "", 0, vault_root=workspace._mgr.vault_dir)
        workspace._conversation = []
        workspace._render_conversation()
        workspace._assistant.set_conversation_title("")
        workspace._assistant.set_prompt("")
        workspace._favorite_button.setChecked(False)
        workspace._update_favorite_button()
        workspace._outline_dirty = True
        if workspace._navigation.currentIndex() == 2:
            workspace._refresh_outline()
        workspace._set_note_available(False)

    def _on_editor_content_changed(
        self,
        content: str,
        revision: int,
        document_generation: int | None = None,
    ) -> None:
        workspace = self._workspace
        if workspace._current_note_id is None:
            return
        if document_generation is not None and document_generation != workspace._editor.document_generation:
            return
        if revision < workspace._editor_revision:
            return
        workspace._editor_revision = revision
        workspace._revision_by_note[workspace._current_note_id] = revision
        workspace._draft_content = content
        workspace._editor_dirty = content != workspace._saved_content
        if workspace._pending_edit is not None:
            pending = workspace._pending_edit
            if (
                pending.note_id == workspace._current_note_id
                and revision == pending.base_revision + 1
                and content == pending.content
            ):
                pending.result = {"status": "success", "data": {"revision": revision}}
                pending.completed.set()
                workspace._pending_edit = None
        if workspace._editor_dirty:
            workspace._status.setText("未保存")
            if not workspace._note_move_pending:
                workspace._save_timer.start()
        if workspace._navigation.currentIndex() == 2:
            workspace._refresh_outline()
        else:
            workspace._outline_dirty = True

    def _autosave_current(self) -> None:
        workspace = self._workspace
        if (
            workspace._autosave_pending or workspace._tab_switch_pending or workspace._snapshot_action_pending
            or workspace._agent_snapshot_note_id is not None or workspace._note_move_pending
            or workspace._current_note_id is None or not workspace._editor_dirty or workspace._external_conflict
        ):
            return
        original = Note(
            id=workspace._current_note_id, title=workspace._loaded_title,
            source_path=workspace._loaded_source_path or None, content=workspace._loaded_content,
        )
        content = workspace._draft_content
        revision = workspace._editor_revision
        task = _NoteAutosaveTask(workspace._mgr, original, content)
        workspace._autosave_pending = True
        task.signals.finished.connect(
            lambda result: workspace._finish_autosave(result, content, revision)
        )
        workspace._refresh_pool.start(task)

    def _finish_autosave(self, result: Note | Exception, content: str, revision: int) -> None:
        workspace = self._workspace
        workspace._autosave_pending = False
        if isinstance(result, Note):
            workspace._publish_saved_note(result, content, revision)
        elif isinstance(result, _ExternalNoteChange):
            workspace._external_conflict = True
            workspace._conflict_bar.show()
            workspace._status.setText(t("notes.workspace.externalChange"))
        else:
            logger.error(
                "Could not autosave Markdown note",
                exc_info=(type(result), result, result.__traceback__),
            )
            workspace._status.setText(t("notes.workspace.saveFailed"))
            if workspace._editor_dirty and workspace._editor_revision != revision:
                workspace._save_timer.start()
        callbacks, workspace._after_autosave = workspace._after_autosave, []
        workspace._autosave_finished.emit()
        for callback in callbacks:
            callback()

    def _save_current(self, title_override: str | None = None) -> bool:
        workspace = self._workspace
        if workspace._autosave_pending:
            return False
        raw_title = (title_override if title_override is not None else workspace._loaded_title).strip()
        note_id = workspace._current_note_id
        if raw_title:
            intended_title = raw_title
        elif note_id is not None:
            latest_for_title = workspace._mgr.get(note_id)
            intended_title = workspace._mgr.suggest_untitled_title(
                t("notes.untitled"),
                folder_id=latest_for_title.folder_id if latest_for_title is not None else None,
                exclude_note_id=note_id,
            )
        else:
            intended_title = t("notes.untitled")
        if not workspace._editor_dirty and intended_title == workspace._loaded_title:
            return True
        if note_id is None:
            return True
        if workspace._external_conflict:
            if not workspace._overwrite_external:
                workspace._status.setText(t("notes.workspace.externalChange"))
                return False
        latest = workspace._mgr.get(note_id)
        if latest is None:
            workspace._status.setText(t("notes.workspace.saveFailed"))
            return False
        if not workspace._overwrite_external and (
            (latest.content != workspace._loaded_content and latest.content != workspace._draft_content)
            or (latest.title != workspace._loaded_title and latest.title != intended_title)
            or ((latest.source_path or "") != workspace._loaded_source_path and latest.title != intended_title)
        ):
            workspace._external_conflict = True
            workspace._conflict_bar.show()
            workspace._status.setText(t("notes.workspace.externalChange"))
            return False
        title = intended_title
        content_to_save = workspace._draft_content
        if latest.title != title:
            try:
                plan = workspace._mgr.preview_note_rename(
                    note_id,
                    title,
                    source_content_override=workspace._draft_content,
                )
            except (OSError, ValueError):
                logger.exception("Could not inspect links before renaming note %s", note_id)
                workspace._status.setText(t("notes.workspace.saveFailed"))
                return False
            if not workspace._confirm_link_warnings(plan):
                workspace._status.setText(t("notes.workspace.linkWarningCancelled"))
                return False
        try:
            saved = workspace._mgr.update(
                note_id,
                title,
                content_to_save,
                tags=latest.tags,
                priority=latest.priority,
                due_date=latest.due_date,
                recurrence=latest.recurrence,
            )
        except (OSError, ValueError):
            logger.exception("Could not save Markdown note %s", note_id)
            workspace._status.setText(t("notes.workspace.saveFailed"))
            return False
        if saved is None:
            workspace._status.setText(t("notes.workspace.saveFailed"))
            return False

        workspace._publish_saved_note(saved, content_to_save, workspace._editor_revision)
        if workspace._mgr.last_link_update_plan.ambiguous_references:
            workspace._status.setText(t("notes.workspace.linksNeedReview"))
        workspace._show_link_update_failures(workspace._mgr.last_link_update_plan)
        return True

    def _publish_saved_note(self, saved: Note, content_to_save: str, revision: int) -> None:
        workspace = self._workspace
        workspace._save_timer.stop()
        path_changed = (saved.source_path or "") != workspace._loaded_source_path
        title_changed = saved.title != workspace._loaded_title
        same_draft = workspace._editor_revision == revision and workspace._draft_content == content_to_save
        workspace._loaded_content = saved.content
        workspace._loaded_title = saved.title
        workspace._loaded_source_path = saved.source_path or ""
        workspace._saved_content = saved.content
        if same_draft:
            workspace._draft_content = saved.content
            if saved.content != content_to_save:
                workspace._editor_revision = max(workspace._editor_revision, workspace._editor._revision) + 1
                workspace._revision_by_note[saved.id] = workspace._editor_revision
                workspace._editor.apply_content(saved.content, workspace._editor_revision)
        workspace._editor_dirty = workspace._draft_content != workspace._saved_content
        workspace._external_conflict = False
        workspace._overwrite_external = False
        workspace._conflict_bar.hide()
        tab_index = workspace._tab_index(saved.id)
        if tab_index >= 0:
            workspace._note_tabs.setTabText(tab_index, saved.title)
            workspace._note_tabs.setTabToolTip(tab_index, saved.source_path or "")
        if path_changed:
            try:
                workspace._editor.set_markdown_path(workspace._mgr.vault_dir, workspace._mgr.note_file_path(saved.id))
            except (OSError, TypeError, ValueError):
                logger.exception("Could not update the Markdown editor path for note %s", saved.id)
        if workspace._editor_dirty:
            workspace._save_timer.start()
        else:
            workspace._editor.mark_saved(workspace._editor_revision)
            workspace._status.setText(t("notes.status.saved"))
        if path_changed or title_changed or workspace._keyword:
            workspace._request_workspace_refresh(force_sync=False)
        workspace.note_updated.emit(saved.id, saved.title, saved.content)
        workspace._schedule_workspace_state_save()

    def _reload_external_note(self) -> None:
        workspace = self._workspace
        if workspace._current_note_id is not None:
            workspace._load_note(workspace._current_note_id)

    def _overwrite_external_note(self) -> None:
        workspace = self._workspace
        if workspace._current_note_id is None:
            return
        workspace._overwrite_external = True
        workspace._external_conflict = False
        workspace._conflict_bar.hide()
        workspace._save_current()

    def _save_current_snapshot_sync(self) -> bool:
        workspace = self._workspace
        if workspace._current_note_id is None or workspace._editor._page is None:
            return workspace._save_current()
        snapshots: list[dict | None] = []
        timed_out = False
        loop = QEventLoop(workspace)
        timeout = QTimer(workspace)
        timeout.setSingleShot(True)

        def stop_waiting() -> None:
            nonlocal timed_out
            timed_out = True
            loop.quit()

        timeout.timeout.connect(stop_waiting)

        def received(snapshot: dict | None) -> None:
            snapshots.append(snapshot)
            loop.quit()

        workspace._editor.request_snapshot(received)
        if not snapshots:
            timeout.start(1500)
            loop.exec()
            timeout.stop()
        if timed_out and workspace._editor_dirty:
            return False
        if snapshots:
            snapshot = snapshots[0]
            if not isinstance(snapshot, dict) or snapshot.get("generation") != workspace._editor.document_generation:
                return False
            workspace._on_editor_content_changed(
                snapshot["content"], snapshot.get("revision", workspace._editor_revision), snapshot["generation"],
            )
        return workspace._save_current()
