"""Three-pane file-backed Markdown workspace with a note-scoped Agent."""

from __future__ import annotations

import logging
import os
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from PyQt6.QtCore import (
    QEvent,
    QFileSystemWatcher,
    QEventLoop,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QRunnable,
    QSize,
    Qt,
    QThread,
    QThreadPool,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import QCloseEvent, QDesktopServices, QDrag, QKeySequence, QPalette, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProxyStyle,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStyle,
    QTabBar,
    QTreeWidget,
    QTreeWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon, TransparentToolButton

from app.agent.agent_context import AgentContext
from app.content.note_links import LinkUpdatePlan, plan_note_link_updates
from app.desktop.agent_thread import AgentThread
from app.config.config import cfg
from app.i18n import t
from app.models.note import Note
from app.storage.markdown_vault import VaultConflictError
from app.storage.note_conversation_store import NoteConversationStore
from app.storage.note_manager import NoteManager
from app.ui.note_ai_panel import NoteAIPanel
from app.ui.note_editor_host import NoteEditorHost
from app.ui.message_boxes import show_message
from app.ui.style import get_current_theme, menu_stylesheet, set_text_role

logger = logging.getLogger(__name__)
_ROLE_NOTE_ID = Qt.ItemDataRole.UserRole
_ROLE_KIND = Qt.ItemDataRole.UserRole + 1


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


@dataclass(frozen=True)
class _NoteMoveResult:
    moved: Note
    active_note: Note | None
    plan: LinkUpdatePlan


class _NoteMoveThread(QThread):
    def __init__(
        self,
        note_mgr: NoteManager,
        note_id: int,
        folder_id: int | None,
        active_note_id: int | None,
        approved_plan: LinkUpdatePlan | None,
        parent: QWidget,
    ):
        super().__init__(parent)
        self.note_id = note_id
        self.folder_id = folder_id
        self.result: _NoteMoveResult | LinkUpdatePlan | Exception | None = None
        self._note_mgr = note_mgr
        self._active_note_id = active_note_id
        self._approved_plan = approved_plan

    def run(self) -> None:
        try:
            self.result = self._move()
        except Exception as error:
            self.result = error

    def _move(self) -> _NoteMoveResult | LinkUpdatePlan | None:
        manager = self._note_mgr
        plan = self._approved_plan
        if plan is None:
            paths = manager.note_move_paths(self.note_id, self.folder_id)
            if paths is None:
                raise VaultConflictError("The note is no longer in the Markdown vault")
            source, destination = paths
            if source == destination:
                return None
            vault = manager.vault
            plan = plan_note_link_updates(vault.root, vault.list_note_paths(), source, destination)
            if plan.ambiguous_references:
                return plan
        with manager.serialized_vault_access():
            updated = manager.move_note_to_folder(self.note_id, self.folder_id, link_plan=plan)
            if updated.destination_path is None:
                return None
            moved = manager.get(self.note_id)
            if moved is None:
                raise ValueError("The moved note is missing from the vault")
            active_note = moved if moved.id == self._active_note_id else None
            if self._active_note_id is not None and active_note is None:
                active_note = manager.get(self._active_note_id)
        return _NoteMoveResult(moved, active_note, updated)


class _NoteTreeWidget(QTreeWidget):
    moveRequested = pyqtSignal(int, object)
    noteActivated = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None, *, drag_enabled: bool = True):
        super().__init__(parent)
        self._dragged_note_id: int | None = None
        self._mouse_press_active = False
        self._pressed_note = QPersistentModelIndex()
        self._press_position = QPoint()
        self.setHeaderHidden(True)
        self.setIndentation(16)
        if drag_enabled:
            self.setDragEnabled(True)
            self.setAcceptDrops(True)
            self.setDropIndicatorShown(True)
            self.setAutoExpandDelay(600)
            self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
            self.setDefaultDropAction(Qt.DropAction.MoveAction)

    def startDrag(self, supported_actions) -> None:
        item = self.currentItem()
        if item is None or item.data(0, _ROLE_KIND) != "note":
            return
        note_id = item.data(0, _ROLE_NOTE_ID)
        if not isinstance(note_id, int):
            return
        mime_data = self.model().mimeData([self.currentIndex()])
        if mime_data is None:
            return
        drag = QDrag(self)
        drag.setMimeData(mime_data)
        rect = self.visualItemRect(item).intersected(self.viewport().rect())
        if rect.isValid():
            drag.setPixmap(self.viewport().grab(rect))
            drag.setHotSpot(self._press_position - rect.topLeft())
        self._dragged_note_id = note_id
        self._pressed_note = QPersistentModelIndex()
        try:
            # The vault commit owns the move. QAbstractItemView would remove the source row
            # as soon as the drop is accepted, before the file is moved.
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            drag.deleteLater()
            self._dragged_note_id = None
            self._mouse_press_active = False

    def _note_index_at(self, position: QPoint) -> QPersistentModelIndex:
        item = self.itemAt(position)
        if (
            item is not None
            and item.data(0, _ROLE_KIND) == "note"
            and self.visualItemRect(item).contains(position)
        ):
            return QPersistentModelIndex(self.indexFromItem(item))
        return QPersistentModelIndex()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        self._mouse_press_active = True
        self._pressed_note = QPersistentModelIndex()
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_position = event.position().toPoint()
            self._pressed_note = self._note_index_at(self._press_position)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        super().mouseReleaseEvent(event)
        self._mouse_press_active = False
        pressed = self._pressed_note
        self._pressed_note = QPersistentModelIndex()
        if event.button() == Qt.MouseButton.LeftButton and pressed.isValid():
            released = self._note_index_at(event.position().toPoint())
            if pressed == released:
                note_id = pressed.data(_ROLE_NOTE_ID)
                if isinstance(note_id, int):
                    self.noteActivated.emit(note_id)

    def dropEvent(self, event) -> None:
        if self._dragged_note_id is None:
            event.ignore()
            return
        item = self.itemAt(event.position().toPoint())
        if item is None:
            folder_id = None
        elif item.data(0, _ROLE_KIND) == "folder":
            folder_id = item.data(0, _ROLE_NOTE_ID)
        else:
            event.ignore()
            return
        note_id = self._dragged_note_id
        event.acceptProposedAction()
        QTimer.singleShot(0, lambda: self.moveRequested.emit(note_id, folder_id))


class _NoteMenuStyle(QProxyStyle):
    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_Menu_SubMenuPopupDelay:
            return 100
        return super().styleHint(hint, option, widget, returnData)


class _NoteTabStyle(QProxyStyle):
    def drawItemText(self, painter, rect, flags, palette, enabled, text,
                     textRole=QPalette.ColorRole.NoRole):
        # Keep the native elision and button layout, but align titles to the leading edge.
        flags = (flags & ~int(Qt.AlignmentFlag.AlignHorizontal_Mask)) | Qt.AlignmentFlag.AlignLeading
        super().drawItemText(painter, rect, flags, palette, enabled, text, textRole)


class _QuickOpenDialog(QDialog):
    def __init__(self, notes: list[Note], recent_ids: list[int], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(t("notes.workspace.quickOpen"))
        self.setMinimumWidth(480)
        self.selected_note_id: int | None = None
        self.open_in_new_tab = False
        recent_order = {note_id: index for index, note_id in enumerate(recent_ids)}
        self._notes = sorted(notes, key=lambda note: (note.title or "").casefold())
        self._notes.sort(key=lambda note: note.updated_at or "", reverse=True)
        self._notes.sort(key=lambda note: recent_order.get(note.id, len(recent_order)))

        layout = QVBoxLayout(self)
        self._search = QLineEdit(self)
        self._search.setPlaceholderText(t("notes.workspace.quickOpenHint"))
        self._search.installEventFilter(self)
        self._results = QListWidget(self)
        self._results.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        layout.addWidget(self._search)
        layout.addWidget(self._results, 1)
        self._search.textChanged.connect(self._update_results)
        self._search.returnPressed.connect(self._open_current)
        self._results.itemActivated.connect(lambda _item: self._open_current())
        new_tab_shortcut = QShortcut(QKeySequence("Ctrl+Enter"), self)
        new_tab_shortcut.activated.connect(self._open_new_tab)
        self._update_results("")
        self._search.setFocus()

    def eventFilter(self, watched, event) -> bool:
        if watched is self._search and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up) and self._results.count():
                self._results.setFocus()
                if self._results.currentRow() < 0:
                    self._results.setCurrentRow(0)
                return True
        return super().eventFilter(watched, event)

    def _update_results(self, keyword: str) -> None:
        folded = keyword.casefold().strip()
        self._results.clear()
        for note in self._notes:
            label = note.title
            path = note.source_path or ""
            if folded and folded not in label.casefold() and folded not in path.casefold():
                continue
            item = QListWidgetItem(f"{label}  —  {path}")
            item.setData(Qt.ItemDataRole.UserRole, note.id)
            self._results.addItem(item)
        if self._results.count():
            self._results.setCurrentRow(0)

    def _open_current(self) -> None:
        item = self._results.currentItem()
        if item is None:
            return
        self.selected_note_id = item.data(Qt.ItemDataRole.UserRole)
        self.accept()

    def _open_new_tab(self) -> None:
        self.open_in_new_tab = True
        self._open_current()


@dataclass
class _EditRequest:
    note_id: int
    base_revision: int
    content: str
    completed: threading.Event
    result: dict | None = None


class NotesWorkspace(QWidget):
    """Embedded Markdown workspace with Live Preview and Agent chat."""

    _agent_edit_requested = pyqtSignal(object)
    _autosave_finished = pyqtSignal()
    note_updated = pyqtSignal(int, str, str)
    editor_startup_finished = pyqtSignal(bool)

    def __init__(
        self,
        parent: QWidget | None,
        note_mgr: NoteManager,
        llm_gateway,
    ):
        super().__init__(parent)
        self.setObjectName("notesWorkspace")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self._mgr = note_mgr
        self._llm = llm_gateway
        # Note bodies and tool results stay out of traces. Conversation history is
        # stored with the portable vault instead.
        self._current_note_id: int | None = None
        self._conversation_store = NoteConversationStore(self._mgr.vault_dir)
        self._conversation: list[dict[str, str]] = []
        self._worker = None
        self._worker_note_id: int | None = None
        self._editor_revision = 0
        self._revision_by_note: dict[int, int] = {}
        self._loaded_content = ""
        self._loaded_title = ""
        self._loaded_source_path = ""
        self._saved_content = ""
        self._draft_content = ""
        self._editor_dirty = False
        self._external_conflict = False
        self._overwrite_external = False
        self._pending_edit: _EditRequest | None = None
        self._queued_prompt = ""
        self._agent_snapshot_note_id: int | None = None
        self._keyword = ""
        self._assistant_expanded = True
        self._sidebar_expanded = True
        self._compact_assistant_open = False
        self._open_note_ids: list[int] = []
        self._note_summaries: dict[int, Note] = {}
        self._workspace_folders: tuple = ()
        self._vault_watch_paths = frozenset({self._mgr.vault_dir})
        self._tree_vault_path: Path | None = None
        self._tree_folders: dict[str, tuple[int | None, str]] = {}
        self._tree_notes: dict[int, tuple[str, str]] = {}
        self._folder_tree_items: dict[str, QTreeWidgetItem] = {}
        self._note_tree_items: dict[int, QTreeWidgetItem] = {}
        self._favorite_entries: tuple = ()
        self._note_context_menus = {}
        self._favorite_note_ids: set[int] = set()
        self._recent_note_ids: list[int] = []
        self._prompt_by_note: dict[int, str] = {}
        self._tabs_restore_pending = True
        self._tab_switch_pending = False
        self._snapshot_action_pending = False
        self._note_move_pending = False
        self._note_move_thread: _NoteMoveThread | None = None
        self._tab_update_in_progress = False
        self._active_tab_note_id: int | None = None
        self._workspace_state_key = os.path.normcase(str(self._mgr.vault_dir.resolve()))
        self._refresh_request_id = 0
        self._refresh_task_running = False
        self._refresh_pending = False
        self._refresh_select_first = False
        self._refresh_force_sync = True
        self._workspace_closing = False
        self._note_load_request_id = 0
        self._note_load_pending = False
        self._pending_open_requests: list[tuple[int, bool, int | None]] = []
        self._autosave_pending = False
        self._after_autosave: list[Callable[[], None]] = []
        self._load_workspace_state()
        self._build_ui()
        self._agent_edit_requested.connect(self._apply_agent_edit)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self._autosave_current)
        self._refresh_pool = QThreadPool(self)
        self._refresh_pool.setMaxThreadCount(1)
        self._vault_watcher = QFileSystemWatcher(self)
        self._vault_watcher.directoryChanged.connect(self._on_vault_directory_changed)
        self._watch_debounce_timer = QTimer(self)
        self._watch_debounce_timer.setSingleShot(True)
        self._watch_debounce_timer.setInterval(250)
        self._watch_debounce_timer.timeout.connect(self._request_workspace_refresh)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(30_000)
        self._refresh_timer.timeout.connect(self._request_workspace_refresh)
        self._workspace_state_timer = QTimer(self)
        self._workspace_state_timer.setSingleShot(True)
        self._workspace_state_timer.setInterval(250)
        self._workspace_state_timer.timeout.connect(self._save_workspace_state)
        for sequence, callback in (
            ("Ctrl+N", self._new_note),
            ("Ctrl+Shift+N", self._new_folder),
            ("Ctrl+O", self._quick_open),
            ("Ctrl+Shift+Space", self._focus_agent),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(callback)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.setHandleWidth(5)
        root.addWidget(self._splitter, 1)

        self._sidebar = QWidget(self._splitter)
        self._sidebar.setObjectName("notesWorkspaceSidebar")
        self._sidebar.setMinimumWidth(150)
        sidebar_layout = QVBoxLayout(self._sidebar)
        sidebar_layout.setContentsMargins(6, 7, 4, 5)
        sidebar_layout.setSpacing(4)

        toolbar = QWidget(self._sidebar)
        toolbar.setObjectName("notesWorkspaceToolbar")
        toolbar_layout = QHBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(0, 0, 0, 0)
        toolbar_layout.setSpacing(2)
        self._new_note_button = self._toolbar_button(
            FluentIcon.EDIT, t("notes.workspace.new"), self._new_note, toolbar,
        )
        self._new_folder_button = self._toolbar_button(
            FluentIcon.FOLDER_ADD, t("notes.workspace.newFolder"), self._new_folder, toolbar,
        )
        self._open_vault_button = self._toolbar_button(
            FluentIcon.FOLDER, t("notes.workspace.openVault"), self._open_vault, toolbar,
        )
        self._change_vault_button = self._toolbar_button(
            FluentIcon.LIBRARY, t("notes.workspace.changeVault"), self._choose_vault, toolbar,
        )
        self._quick_open_button = self._toolbar_button(
            FluentIcon.SEARCH, t("notes.workspace.quickOpen"), self._quick_open, toolbar,
        )
        for button in (
            self._new_note_button, self._new_folder_button, self._open_vault_button,
            self._change_vault_button, self._quick_open_button,
        ):
            toolbar_layout.addWidget(button)
        toolbar_layout.addStretch(1)
        sidebar_layout.addWidget(toolbar)

        self._navigation = QTabWidget(self._sidebar)
        self._navigation.setObjectName("notesWorkspaceNavigation")
        self._navigation.setDocumentMode(True)
        self._note_list = _NoteTreeWidget(self._navigation)
        self._note_list.setObjectName("notesWorkspaceList")
        self._note_list.setUniformRowHeights(True)
        self._note_list.moveRequested.connect(self._move_note_to_folder)
        self._note_list.currentItemChanged.connect(self._on_note_selected)
        self._note_list.noteActivated.connect(self._request_open_note)
        self._note_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._note_list.customContextMenuRequested.connect(self._show_note_context_menu)
        self._favorites_list = _NoteTreeWidget(self._navigation, drag_enabled=False)
        self._favorites_list.setObjectName("notesWorkspaceFavorites")
        self._favorites_list.setHeaderHidden(True)
        self._favorites_list.currentItemChanged.connect(self._on_note_selected)
        self._favorites_list.noteActivated.connect(self._request_open_note)
        self._favorites_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._favorites_list.customContextMenuRequested.connect(self._show_note_context_menu)
        self._outline_list = QTreeWidget(self._navigation)
        self._outline_list.setObjectName("notesWorkspaceOutline")
        self._outline_list.setHeaderHidden(True)
        self._outline_list.itemActivated.connect(self._on_outline_activated)
        self._outline_list.itemClicked.connect(self._on_outline_clicked)
        self._navigation.addTab(self._note_list, t("notes.workspace.files"))
        self._navigation.addTab(self._favorites_list, t("notes.workspace.favorites"))
        self._navigation.addTab(self._outline_list, t("notes.workspace.outline"))
        self._navigation.currentChanged.connect(self._on_navigation_changed)
        sidebar_layout.addWidget(self._navigation, 1)
        self._vault_label = QLabel(self._sidebar)
        self._vault_label.setObjectName("notesWorkspaceVault")
        self._vault_label.setTextFormat(Qt.TextFormat.PlainText)
        self._vault_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        sidebar_layout.addWidget(self._vault_label)
        self._splitter.addWidget(self._sidebar)

        editor_pane = QWidget(self._splitter)
        editor_pane.setObjectName("notesWorkspaceEditor")
        editor_pane.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        editor_layout = QVBoxLayout(editor_pane)
        editor_layout.setContentsMargins(16, 12, 12, 12)
        editor_layout.setSpacing(5)
        self._status = QLabel(editor_pane)
        self._status.setObjectName("notesWorkspaceStatus")
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._reopen_agent_button = self._toolbar_button(
            FluentIcon.ROBOT, t("notes.workspace.ai"), self._focus_agent, editor_pane,
        )
        self._favorite_button = QPushButton(editor_pane)
        self._favorite_button.setObjectName("notesWorkspaceFavorite")
        self._favorite_button.setCheckable(True)
        self._favorite_button.setFixedSize(30, 30)
        self._favorite_button.clicked.connect(self._toggle_current_favorite)
        self._note_tabs = QTabBar(editor_pane)
        self._note_tabs.setObjectName("notesWorkspaceTabs")
        tab_style = _NoteTabStyle()
        tab_style.setParent(self._note_tabs)
        self._note_tabs.setStyle(tab_style)
        self._note_tabs.setTabsClosable(True)
        self._note_tabs.setMovable(True)
        self._note_tabs.setUsesScrollButtons(True)
        self._note_tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self._note_tabs.setExpanding(False)
        self._note_tabs.setMinimumWidth(0)
        self._note_tabs.currentChanged.connect(self._on_tab_changed)
        self._note_tabs.tabCloseRequested.connect(self._close_tab)
        self._note_tabs.tabMoved.connect(self._on_tab_moved)
        tab_header = QHBoxLayout()
        tab_header.setContentsMargins(0, 0, 0, 0)
        tab_header.setSpacing(4)
        tab_header.addWidget(self._note_tabs, 1)
        tab_header.addWidget(self._favorite_button)
        tab_header.addWidget(self._reopen_agent_button)
        editor_layout.addLayout(tab_header)
        editor_layout.addWidget(self._status)
        self._conflict_bar = QWidget(editor_pane)
        conflict_layout = QHBoxLayout(self._conflict_bar)
        conflict_layout.setContentsMargins(0, 0, 0, 0)
        self._reload_external_button = QPushButton(t("notes.workspace.reload"), self._conflict_bar)
        self._overwrite_external_button = QPushButton(t("notes.workspace.overwrite"), self._conflict_bar)
        conflict_layout.addWidget(QLabel(t("notes.workspace.externalChange"), self._conflict_bar), 1)
        conflict_layout.addWidget(self._reload_external_button)
        conflict_layout.addWidget(self._overwrite_external_button)
        self._conflict_bar.hide()
        editor_layout.addWidget(self._conflict_bar)
        self._editor = NoteEditorHost(editor_pane, vault_root=self._mgr.vault_dir)
        self._editor.startup_finished.connect(self.editor_startup_finished)
        self._editor.contentChanged.connect(self._on_editor_content_changed)
        self._editor.wikiLinkRequested.connect(self._open_wiki_link)
        self._editor.saveFailed.connect(self._on_save_failed)
        editor_layout.addWidget(self._editor, 1)
        self._placeholder = QLabel(t("notes.select.placeholder"), editor_pane)
        self._placeholder.setObjectName("notesWorkspacePlaceholder")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setWordWrap(True)
        set_text_role(self._placeholder, "secondary")
        editor_layout.addWidget(self._placeholder, 1)
        self._splitter.addWidget(editor_pane)

        self._assistant = NoteAIPanel(self._splitter)
        self._assistant.setMinimumWidth(210)
        self._assistant.setMaximumWidth(600)
        self._assistant.promptSubmitted.connect(self._submit_agent_prompt)
        self._assistant.cancelRequested.connect(self._cancel_agent)
        self._assistant.collapseRequested.connect(self._collapse_agent)
        self._splitter.addWidget(self._assistant)
        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setStretchFactor(2, 0)
        self._saved_splitter_sizes = cfg.get(cfg.notesWorkspaceSplitter)
        if not isinstance(self._saved_splitter_sizes, list) or len(self._saved_splitter_sizes) != 3:
            self._saved_splitter_sizes = [260, 800, 340]
        self._splitter.setSizes(self._saved_splitter_sizes)
        self._splitter.splitterMoved.connect(self._remember_splitter_sizes)

        self._reload_external_button.clicked.connect(self._reload_external_note)
        self._overwrite_external_button.clicked.connect(self._overwrite_external_note)
        self._reopen_agent_button.hide()
        self._set_note_available(False)

    @staticmethod
    def _toolbar_button(icon: FluentIcon, tooltip: str, callback, parent: QWidget) -> TransparentToolButton:
        """Create a compact icon-only action in the workspace toolbar."""
        button = TransparentToolButton(icon, parent)
        button.setFixedSize(28, 28)
        button.setIconSize(QSize(16, 16))
        button.setToolTip(tooltip)
        button.setAccessibleName(tooltip)
        button.clicked.connect(callback)
        return button

    def _remember_splitter_sizes(self, *_args) -> None:
        self._saved_splitter_sizes = [
            size or previous
            for size, previous in zip(self._splitter.sizes(), self._saved_splitter_sizes)
        ]
        cfg.set(cfg.notesWorkspaceSplitter, self._saved_splitter_sizes)

    def apply_search(self, keyword: str) -> None:
        keyword = keyword.strip()
        if keyword != self._keyword:
            self._keyword = keyword
            self.refresh(force_sync=False)

    def refresh(self, *, force_sync: bool = True) -> None:
        self._request_workspace_refresh(force_sync=force_sync)

    def _request_workspace_refresh(self, *, force_sync: bool = True) -> None:
        self._refresh_request_id += 1
        self._refresh_force_sync = force_sync
        if self._refresh_task_running or self._workspace_closing or self._note_move_pending:
            self._refresh_pending = True
            return
        self._start_workspace_refresh(self._refresh_request_id)

    def start_editor_loading(self) -> None:
        self._editor.pre_render()

    def finish_editor_preload(self) -> None:
        self._editor.finish_pre_render()

    def _refresh_notes(self, *, select_first: bool = False) -> None:
        if self._note_move_pending:
            self._request_workspace_refresh()
            return
        select_first = select_first or (
            self._current_note_id is None and self._tabs_restore_pending
        )
        self._refresh_select_first = select_first
        self._refresh_force_sync = True
        self._refresh_request_id += 1
        active_note_ids = tuple(
            note_id for note_id in (self._current_note_id, *self._open_note_ids)
            if isinstance(note_id, int)
        )
        try:
            snapshot = _read_workspace_snapshot(
                self._mgr,
                self._refresh_request_id,
                self._keyword,
                active_note_ids,
                self._refresh_select_first,
                True,
            )
        except (OSError, ValueError, RuntimeError):
            logger.exception("Could not scan Markdown vault")
            return
        self._refresh_select_first = False
        self._apply_workspace_snapshot(snapshot)

    def _start_workspace_refresh(self, request_id: int) -> None:
        self._refresh_pending = False
        active_note_ids: list[int] = []
        if self._current_note_id is not None:
            active_note_ids.append(self._current_note_id)
        elif self._tabs_restore_pending:
            saved_active_id = self._loaded_workspace_state.get("active_note_id")
            open_note_ids = list(dict.fromkeys(self._open_note_ids))
            if saved_active_id not in open_note_ids:
                saved_active_id = open_note_ids[0] if open_note_ids else None
            if isinstance(saved_active_id, int) and not isinstance(saved_active_id, bool):
                active_note_ids.append(saved_active_id)
        task = _WorkspaceRefreshTask(
            self._mgr,
            request_id,
            self._keyword,
            tuple(dict.fromkeys(active_note_ids)),
            self._refresh_select_first,
            self._refresh_force_sync,
        )
        self._refresh_select_first = False
        self._refresh_task_running = True
        task.signals.finished.connect(self._on_workspace_refresh_finished)
        self._refresh_pool.start(task)

    def _on_workspace_refresh_finished(self, request_id: int, result: object) -> None:
        self._refresh_task_running = False
        if self._workspace_closing:
            return
        if isinstance(result, _WorkspaceSnapshot) and request_id == self._refresh_request_id:
            self._apply_workspace_snapshot(result)
        elif isinstance(result, Exception) and request_id == self._refresh_request_id:
            logger.error(
                "Could not scan Markdown vault",
                exc_info=(type(result), result, result.__traceback__),
            )
            self._status.setText(t("notes.workspace.saveFailed"))
        if self._refresh_pending and not self._note_move_pending:
            self._start_workspace_refresh(self._refresh_request_id)

    def _apply_workspace_snapshot(self, snapshot: _WorkspaceSnapshot) -> None:
        if snapshot.vault_path != self._mgr.vault_dir:
            return
        selected_id = self._current_note_id
        keyword = self._keyword
        folders = snapshot.folders
        all_notes = snapshot.all_notes
        notes = snapshot.visible_notes
        self._workspace_folders = folders
        self._note_summaries = {
            note.id: note for note in all_notes if isinstance(note.id, int)
        }
        note_by_id = {note.id: note for note in all_notes}
        for tab_index in range(self._note_tabs.count()):
            note_id = self._note_tabs.tabData(tab_index)
            note = note_by_id.get(note_id)
            if note is not None:
                self._note_tabs.setTabText(tab_index, note.title)
                self._note_tabs.setTabToolTip(tab_index, note.source_path or "")
        removed_tabs = False
        for note_id in list(self._open_note_ids):
            if note_id not in note_by_id and note_id != self._current_note_id:
                self._remove_tab(note_id)
                removed_tabs = True
        favorites_before = len(self._favorite_note_ids)
        self._favorite_note_ids.intersection_update(note_by_id)
        self._update_note_tree(snapshot)
        favorites = sorted(
            (note for note in notes if note.id in self._favorite_note_ids),
            key=lambda item: (item.source_path or item.title).casefold(),
        )
        favorite_entries = tuple((note.id, note.title, note.source_path) for note in favorites)
        if favorite_entries != self._favorite_entries:
            self._favorites_list.blockSignals(True)
            try:
                self._favorites_list.clear()
                self._favorites_list.addTopLevelItems([self._make_note_item(note) for note in favorites])
                self._favorites_list.setCurrentItem(
                    self._find_note_item(self._favorites_list, selected_id)
                )
            finally:
                self._favorites_list.blockSignals(False)
            self._favorite_entries = favorite_entries

        vault_dir = self._mgr.vault_dir
        self._vault_label.setText(vault_dir.name or str(vault_dir))
        self._vault_label.setToolTip(str(vault_dir))
        if self._tabs_restore_pending:
            first_note = min(notes, key=lambda note: (note.source_path or note.title).casefold(), default=None)
            self._restore_tabs(
                note_by_id,
                self._note_tree_items.get(first_note.id)
                if first_note is not None and snapshot.select_first and not keyword else None,
                active_note=snapshot.active_note,
            )
        elif removed_tabs or len(self._favorite_note_ids) != favorites_before:
            self._schedule_workspace_state_save()
        if (
            self._current_note_id is not None and self._worker is None and not self._autosave_pending
            and (snapshot.active_note is not None or self._current_note_id not in note_by_id)
        ):
            self._apply_external_note(snapshot.active_note)
        self._vault_watch_paths = snapshot.watch_paths
        if self.isVisible():
            self._sync_vault_watches()
        self._drain_pending_open_request()

    def _update_note_tree(self, snapshot: _WorkspaceSnapshot) -> None:
        folders = {folder.path: (folder.id, folder.name) for folder in snapshot.folders}
        notes = {
            note.id: (note.title, note.source_path or "")
            for note in snapshot.visible_notes if isinstance(note.id, int)
        }
        same_vault = self._tree_vault_path == snapshot.vault_path
        if same_vault and folders == self._tree_folders and notes == self._tree_notes:
            return

        tree = self._note_list
        scrollbar = tree.verticalScrollBar()
        scroll_value = scrollbar.value() if same_vault else 0
        expanded = {
            path for path, item in self._folder_tree_items.items() if same_vault and item.isExpanded()
        }
        tree.setUpdatesEnabled(False)
        tree.blockSignals(True)
        try:
            tree.clear()
            self._folder_tree_items.clear()
            self._note_tree_items.clear()

            def ensure_folder(path: PurePosixPath) -> QTreeWidgetItem | None:
                if not path.parts:
                    return None
                key = path.as_posix()
                item = self._folder_tree_items.get(key)
                if item is None:
                    parent = ensure_folder(path.parent)
                    folder_id, name = folders.get(key, (None, path.name))
                    item = QTreeWidgetItem([name])
                    item.setData(0, _ROLE_NOTE_ID, folder_id)
                    item.setData(0, _ROLE_KIND, "folder")
                    (parent.addChild if parent else tree.addTopLevelItem)(item)
                    self._folder_tree_items[key] = item
                return item

            for path in sorted(folders, key=lambda value: (value.count("/"), value.casefold())):
                ensure_folder(PurePosixPath(path))
            for note in sorted(
                snapshot.visible_notes, key=lambda item: (item.source_path or item.title).casefold(),
            ):
                parent = ensure_folder(PurePosixPath(note.source_path or f"{note.title}.md").parent)
                item = self._make_note_item(note)
                (parent.addChild if parent else tree.addTopLevelItem)(item)
                self._note_tree_items[note.id] = item
            tree.setCurrentItem(self._note_tree_items.get(self._current_note_id))
            for path in expanded.intersection(self._folder_tree_items):
                self._folder_tree_items[path].setExpanded(True)
            tree.doItemsLayout()
            scrollbar.setValue(scroll_value)
        finally:
            tree.blockSignals(False)
            tree.setUpdatesEnabled(True)
        self._tree_vault_path = snapshot.vault_path
        self._tree_folders = folders
        self._tree_notes = notes

    def _drain_pending_open_request(self) -> None:
        if self._note_load_pending or self._tab_switch_pending:
            return
        while self._pending_open_requests:
            pending_open = self._pending_open_requests.pop(0)
            if pending_open[0] in self._note_summaries:
                self._request_open_note(
                    pending_open[0],
                    new_tab=pending_open[1],
                    close_after=pending_open[2],
                )
                return

    @staticmethod
    def _make_note_item(note: Note) -> QTreeWidgetItem:
        item = QTreeWidgetItem([note.title])
        item.setData(0, _ROLE_NOTE_ID, note.id)
        item.setData(0, _ROLE_KIND, "note")
        item.setToolTip(0, note.source_path or "")
        return item

    @staticmethod
    def _find_note_item(tree: QTreeWidget, note_id: int | None) -> QTreeWidgetItem | None:
        if note_id is None:
            return None
        pending = [tree.topLevelItem(index) for index in range(tree.topLevelItemCount())]
        while pending:
            item = pending.pop()
            if item.data(0, _ROLE_KIND) == "note" and item.data(0, _ROLE_NOTE_ID) == note_id:
                return item
            pending.extend(item.child(index) for index in range(item.childCount()))
        return None

    def _refresh_outline(self) -> None:
        self._outline_list.clear()
        if not self._current_note_id:
            return
        from app.content.wiki_links import extract_headings

        parents: list[QTreeWidgetItem] = []
        occurrences: dict[str, int] = {}
        for level, heading in extract_headings(self._draft_content):
            item = QTreeWidgetItem([heading])
            item.setData(0, _ROLE_KIND, "heading")
            item.setData(0, _ROLE_NOTE_ID, (heading, occurrences.get(heading, 0)))
            occurrences[heading] = occurrences.get(heading, 0) + 1
            while len(parents) >= level:
                parents.pop()
            if parents:
                parents[-1].addChild(item)
            else:
                self._outline_list.addTopLevelItem(item)
            parents.append(item)
        self._outline_list.expandAll()

    def _restore_tabs(
        self,
        notes: dict[int | None, Note],
        first_note_item: QTreeWidgetItem | None,
        *,
        active_note: Note | None = None,
    ) -> None:
        saved = self._loaded_workspace_state
        note_ids = list(dict.fromkeys(
            note_id for note_id in self._open_note_ids if note_id in notes
        ))
        self._note_tabs.blockSignals(True)
        while self._note_tabs.count():
            self._note_tabs.removeTab(self._note_tabs.count() - 1)
        self._open_note_ids = []
        for note_id in note_ids:
            note = notes[note_id]
            self._add_tab(note.id, note.title, note.source_path or "")
        active_id = saved.get("active_note_id")
        if not isinstance(active_id, int) or isinstance(active_id, bool):
            active_id = None
        if active_id not in self._open_note_ids:
            active_id = self._open_note_ids[0] if self._open_note_ids else None
        if active_id is None and first_note_item is not None:
            active_id = first_note_item.data(0, _ROLE_NOTE_ID)
            note = notes.get(active_id)
            if note is not None:
                self._add_tab(note.id, note.title, note.source_path or "")
        if active_id in self._open_note_ids:
            self._note_tabs.setCurrentIndex(self._tab_index(active_id))
        self._note_tabs.blockSignals(False)
        self._tabs_restore_pending = False
        self._active_tab_note_id = active_id
        if active_id is not None:
            if active_note is not None and active_note.id == active_id:
                self._display_note(active_note)
            else:
                self._load_note(active_id)
            self._note_list.blockSignals(True)
            self._note_list.setCurrentItem(self._find_note_item(self._note_list, active_id))
            self._note_list.blockSignals(False)
        self._schedule_workspace_state_save()

    def _apply_external_note(self, note: Note | None) -> None:
        if self._current_note_id is None:
            return
        if note is None:
            if self._editor_dirty:
                return
            removed_id = self._current_note_id
            self._tab_update_in_progress = True
            self._remove_tab(removed_id)
            self._current_note_id = None
            if self._note_tabs.count():
                next_id = self._note_tabs.tabData(self._note_tabs.currentIndex())
                if isinstance(next_id, int):
                    self._load_note(next_id)
            else:
                self._clear_note()
            self._tab_update_in_progress = False
            self._schedule_workspace_state_save()
            return
        if note.id != self._current_note_id:
            return
        unchanged = (
            note.content == self._loaded_content
            and note.title == self._loaded_title
            and (note.source_path or "") == self._loaded_source_path
        )
        if unchanged:
            return
        if self._editor_dirty:
            self._external_conflict = True
            self._conflict_bar.show()
            self._status.setText(t("notes.workspace.externalChange"))
            return
        self._display_note(note)
        self._status.setText(t("notes.workspace.externalReloaded"))

    def _add_tab(self, note_id: int, title: str, path: str) -> None:
        index = self._note_tabs.addTab(title)
        self._note_tabs.setTabData(index, note_id)
        self._note_tabs.setTabToolTip(index, path)
        self._open_note_ids.append(note_id)

    def _tab_index(self, note_id: int | None) -> int:
        for index in range(self._note_tabs.count()):
            if self._note_tabs.tabData(index) == note_id:
                return index
        return -1

    def _load_workspace_state(self) -> None:
        all_states = cfg.get(cfg.notesWorkspaceState)
        if not isinstance(all_states, dict):
            all_states = {}
        state = all_states.get(self._workspace_state_key, {})
        if not isinstance(state, dict):
            state = {}
        self._loaded_workspace_state = state
        self._open_note_ids = [
            note_id for note_id in state.get("open_tabs", [])
            if isinstance(note_id, int) and not isinstance(note_id, bool) and note_id > 0
        ]
        self._favorite_note_ids = {
            note_id for note_id in state.get("favorites", [])
            if isinstance(note_id, int) and not isinstance(note_id, bool) and note_id > 0
        }
        self._recent_note_ids = [
            note_id for note_id in state.get("recent", [])
            if isinstance(note_id, int) and not isinstance(note_id, bool) and note_id > 0
        ]

    def _schedule_workspace_state_save(self, *_args) -> None:
        self._workspace_state_timer.start()

    def _save_workspace_state(self) -> None:
        if not self._mgr._uses_app_vault:
            return
        self._open_note_ids = [
            self._note_tabs.tabData(index)
            for index in range(self._note_tabs.count())
            if isinstance(self._note_tabs.tabData(index), int)
        ]
        active_id = self._current_note_id or self._active_tab_note_id
        state = {
            "open_tabs": list(self._open_note_ids),
            "active_note_id": active_id,
            "favorites": sorted(self._favorite_note_ids),
            "recent": self._recent_note_ids[:50],
        }
        all_states = cfg.get(cfg.notesWorkspaceState)
        if not isinstance(all_states, dict):
            all_states = {}
        all_states = dict(all_states)
        all_states[self._workspace_state_key] = state
        try:
            cfg.set(cfg.notesWorkspaceState, all_states)
            cfg.save()
        except OSError:
            logger.exception("Could not persist Notes workspace state")

    def _on_tab_moved(self, _from_index: int, _to_index: int) -> None:
        self._open_note_ids = [
            self._note_tabs.tabData(index)
            for index in range(self._note_tabs.count())
            if isinstance(self._note_tabs.tabData(index), int)
        ]
        self._schedule_workspace_state_save()

    def _on_navigation_changed(self, index: int) -> None:
        if index == 2:
            self._refresh_outline()

    def _on_outline_activated(self, item: QTreeWidgetItem, _column: int) -> None:
        self._jump_to_outline_item(item)

    def _on_outline_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        self._jump_to_outline_item(item)

    def _jump_to_outline_item(self, item: QTreeWidgetItem) -> None:
        target = item.data(0, _ROLE_NOTE_ID)
        if not isinstance(target, tuple) or len(target) != 2:
            return
        self._editor.scroll_to_heading(target[0], target[1])

    def _quick_open(self) -> None:
        try:
            notes = self._mgr.get_note_summaries(note_types=["note", "todo", "daily"])
        except (OSError, ValueError):
            logger.exception("Could not list notes for quick switch")
            return
        dialog = _QuickOpenDialog(notes, self._recent_note_ids, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.selected_note_id is not None:
            self._request_open_note(dialog.selected_note_id, new_tab=dialog.open_in_new_tab)

    def _record_recent(self, note_id: int) -> None:
        self._recent_note_ids = [note_id, *(item for item in self._recent_note_ids if item != note_id)][:50]

    def _toggle_current_favorite(self) -> None:
        note_id = self._current_note_id
        if note_id is None:
            return
        if note_id in self._favorite_note_ids:
            self._favorite_note_ids.remove(note_id)
        else:
            self._favorite_note_ids.add(note_id)
        self._favorite_button.setChecked(note_id in self._favorite_note_ids)
        self._update_favorite_button()
        self._refresh_notes()
        self._schedule_workspace_state_save()

    def _update_favorite_button(self) -> None:
        favorite = self._current_note_id in self._favorite_note_ids
        self._favorite_button.setText("★" if favorite else "☆")
        label = t("notes.workspace.unfavorite") if favorite else t("notes.workspace.favorite")
        self._favorite_button.setToolTip(label)
        self._favorite_button.setAccessibleName(label)

    def _show_note_context_menu(self, position: QPoint) -> None:
        tree = self.sender()
        if not isinstance(tree, _NoteTreeWidget):
            return
        item = tree.itemAt(position)
        if item is None or item.data(0, _ROLE_KIND) != "note":
            return
        note_id = item.data(0, _ROLE_NOTE_ID)
        if note_id not in self._note_summaries:
            return

        if tree not in self._note_context_menus:
            self._note_context_menus[tree] = self._create_note_context_menu(tree)
        menu, favorite_action, note_actions = self._note_context_menus[tree]
        menu.setProperty("noteId", note_id)
        favorite_action.setText(t(
            "notes.workspace.unfavorite" if note_id in self._favorite_note_ids
            else "notes.workspace.favorite"
        ))
        for action in note_actions:
            action.setEnabled(not self._note_move_pending)
        style = menu_stylesheet(get_current_theme())
        if menu.styleSheet() != style:
            menu.setStyleSheet(style)

        # Qt reads these effects when opening a popup. Scope the override to this menu.
        animate = Qt.UIEffect.UI_AnimateMenu
        fade = Qt.UIEffect.UI_FadeMenu
        animate_enabled = QApplication.isEffectEnabled(animate)
        fade_enabled = QApplication.isEffectEnabled(fade)
        if animate_enabled:
            QApplication.setEffectEnabled(animate, False)
        try:
            menu.popup(tree.viewport().mapToGlobal(position))
        finally:
            if animate_enabled:
                QApplication.setEffectEnabled(animate, True)
                QApplication.setEffectEnabled(fade, fade_enabled)

    def _create_note_context_menu(self, tree: _NoteTreeWidget):
        menu = QMenu(tree)
        menu.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint)
        style = _NoteMenuStyle()
        style.setParent(menu)
        menu.setStyle(style)
        open_action = menu.addAction(
            t("notes.workspace.openInNewTab"),
            lambda: self._request_open_note(menu.property("noteId"), new_tab=True),
        )
        duplicate_action = menu.addAction(
            t("notes.menu.duplicate"), lambda: self._duplicate_note(menu.property("noteId")),
        )
        move_menu = menu.addMenu(t("notes.menu.moveToFolder"))
        move_menu.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint)
        populated_folders = None

        def populate_move_menu() -> None:
            nonlocal populated_folders
            folders = tuple(
                (folder.id, folder.path) for folder in self._workspace_folders
                if folder.id is not None and folder.path
            )
            if folders == populated_folders:
                return
            populated_folders = folders
            move_menu.clear()
            move_menu.addAction(
                t("notes.workspace.vaultRoot"),
                lambda: self._move_note_to_folder(menu.property("noteId"), None),
            )
            for folder_id, path in folders:
                move_menu.addAction(
                    path.replace("/", "  /  "),
                    lambda checked=False, target=folder_id: self._move_note_to_folder(
                        menu.property("noteId"), target,
                    ),
                )

        move_menu.aboutToShow.connect(populate_move_menu)
        menu.addSeparator()
        favorite_action = menu.addAction(
            t("notes.workspace.favorite"), lambda: self._toggle_favorite(menu.property("noteId")),
        )
        menu.addAction(t("notes.workspace.reveal"), lambda: self._reveal_note(menu.property("noteId")))
        rename_action = menu.addAction(
            t("notes.menu.rename"), lambda: self._begin_note_rename(menu.property("noteId")),
        )
        delete_action = menu.addAction(
            t("notes.menu.delete"), lambda: self._delete_note(menu.property("noteId")),
        )
        return menu, favorite_action, (
            open_action, duplicate_action, move_menu.menuAction(), favorite_action, rename_action, delete_action,
        )

    def _toggle_favorite(self, note_id: int) -> None:
        if note_id in self._favorite_note_ids:
            self._favorite_note_ids.remove(note_id)
        else:
            self._favorite_note_ids.add(note_id)
        if self._current_note_id == note_id:
            self._favorite_button.setChecked(note_id in self._favorite_note_ids)
            self._update_favorite_button()
        self._refresh_notes()
        self._schedule_workspace_state_save()

    def _begin_note_rename(self, note_id: int) -> None:
        if self._note_move_pending:
            return
        self._rename_after_open_id = note_id
        self._request_open_note(note_id)
        if note_id == self._current_note_id:
            self._rename_after_open_id = None
            self._prompt_note_rename(note_id)

    def _prompt_note_rename(self, note_id: int) -> None:
        if note_id != self._current_note_id:
            return
        title, accepted = QInputDialog.getText(
            self,
            t("notes.menu.rename"),
            t("notes.title.placeholder"),
            QLineEdit.EchoMode.Normal,
            self._loaded_title,
        )
        if accepted and title.strip() and title.strip() != self._loaded_title:
            self._snapshot_and_save(lambda: self._save_current(title_override=title))

    def _confirm_link_warnings(self, plan: LinkUpdatePlan) -> bool:
        if not plan.ambiguous_references:
            return True
        references = "\n".join(
            f"• {path.relative_to(self._mgr.vault_dir).as_posix()}: [[{target}]]"
            for path, target in plan.ambiguous_references[:8]
        )
        if len(plan.ambiguous_references) > 8:
            references += f"\n{t('notes.workspace.moreLinks', count=len(plan.ambiguous_references) - 8)}"
        answer = QMessageBox.question(
            self,
            t("notes.workspace.linkWarningTitle"),
            t("notes.workspace.linkWarning", references=references),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _show_link_update_failures(self, plan: LinkUpdatePlan) -> None:
        if not plan.failed_references:
            return
        paths = "\n".join(
            path.relative_to(self._mgr.vault_dir).as_posix()
            for path in plan.failed_references[:8]
        )
        if len(plan.failed_references) > 8:
            paths += f"\n{t('notes.workspace.moreLinks', count=len(plan.failed_references) - 8)}"
        QMessageBox.warning(
            self,
            t("notes.workspace.linkUpdateFailedTitle"),
            t("notes.workspace.linkUpdateFailed", paths=paths),
        )

    def _move_note_to_folder(self, note_id: int, folder_id: int | None) -> None:
        if self._worker is not None or self._agent_snapshot_note_id is not None:
            self._status.setText(t("notes.agent.activeNoteLocked"))
            return
        if (
            self._note_move_pending or self._snapshot_action_pending
            or self._tab_switch_pending or self._note_load_pending
        ):
            return
        summary = self._note_summaries.get(note_id)
        if summary is not None and summary.folder_id == folder_id:
            return

        self._note_move_pending = True
        self._refresh_request_id += 1
        self._refresh_timer.stop()
        self._watch_debounce_timer.stop()
        self._save_timer.stop()
        self._set_note_move_controls_enabled(False)
        self._status.setText(t("notes.workspace.movingNote"))
        self._snapshot_and_save(
            lambda: self._start_note_move(note_id, folder_id),
            on_failure=lambda: self._end_note_move(save_failed=True),
        )

    def _set_note_move_controls_enabled(self, enabled: bool) -> None:
        self._note_list.setDragEnabled(enabled)
        for widget in (
            self._editor, self._assistant, self._note_tabs, self._new_note_button,
            self._new_folder_button, self._change_vault_button, self._conflict_bar,
        ):
            widget.setEnabled(enabled)

    def _start_note_move(
        self, note_id: int, folder_id: int | None, approved_plan: LinkUpdatePlan | None = None,
    ) -> None:
        self._save_timer.stop()
        self._status.setText(t("notes.workspace.movingNote"))
        thread = _NoteMoveThread(
            self._mgr, note_id, folder_id, self._current_note_id, approved_plan, self,
        )
        self._note_move_thread = thread
        thread.finished.connect(self._finish_note_move)
        thread.start()

    def _finish_note_move(self) -> None:
        thread = self._note_move_thread
        result = thread.result
        note_id, folder_id = thread.note_id, thread.folder_id
        self._note_move_thread = None
        thread.deleteLater()
        if isinstance(result, LinkUpdatePlan) and self._confirm_link_warnings(result):
            self._start_note_move(note_id, folder_id, result)
            return
        try:
            if isinstance(result, Exception):
                logger.error(
                    "Could not move Markdown note %s", note_id,
                    exc_info=(type(result), result, result.__traceback__),
                )
                message = (
                    "notes.workspace.moveConflict"
                    if isinstance(result, VaultConflictError) else "notes.workspace.moveFailed"
                )
                self._status.setText(t(message))
            elif isinstance(result, _NoteMoveResult):
                self._apply_note_move(result)
                self._show_link_update_failures(result.plan)
        finally:
            self._end_note_move()

    def _apply_note_move(self, result: _NoteMoveResult) -> None:
        moved = result.moved
        note_id = moved.id
        path = moved.source_path or ""
        self._note_summaries[note_id] = moved
        tab_index = self._tab_index(note_id)
        if tab_index >= 0:
            self._note_tabs.setTabToolTip(tab_index, path)

        tree = self._note_list
        root = tree.invisibleRootItem()
        parent_path = PurePosixPath(path).parent.as_posix()
        parent = root if parent_path == "." else self._folder_tree_items.get(parent_path)
        item = self._note_tree_items.get(note_id)
        if item is not None and parent is not None:
            tree.blockSignals(True)
            try:
                selected = tree.currentItem() is item
                previous_parent = item.parent() or root
                previous_parent.removeChild(item)
                item.setToolTip(0, path)
                item.setText(0, moved.title)
                index = parent.childCount()
                sort_key = (path or moved.title).casefold()
                for row in range(index):
                    sibling = parent.child(row)
                    if sibling.data(0, _ROLE_KIND) != "note":
                        continue
                    if (sibling.toolTip(0) or sibling.text(0)).casefold() > sort_key:
                        index = row
                        break
                parent.insertChild(index, item)
                self._tree_notes[note_id] = (moved.title, path)
                while parent is not root:
                    parent.setExpanded(True)
                    parent = parent.parent() or root
                if selected:
                    tree.setCurrentItem(item)
            finally:
                tree.blockSignals(False)

        favorite = self._find_note_item(self._favorites_list, note_id)
        if favorite is not None:
            favorite.setToolTip(0, path)
        active = result.active_note
        if active is not None and active.id == self._current_note_id:
            if (
                active.id == moved.id and active.content == self._loaded_content
                and active.title == self._loaded_title and not self._editor_dirty
            ):
                self._loaded_source_path = path
                self._editor.set_markdown_path(self._mgr.vault_dir, result.plan.destination_path)
            else:
                self._apply_external_note(active)
        if result.plan.ambiguous_references:
            self._status.setText(t("notes.workspace.linksNeedReview"))

    def _end_note_move(self, *, save_failed: bool = False) -> None:
        self._note_move_pending = False
        self._set_note_move_controls_enabled(True)
        if self._status.text() == t("notes.workspace.movingNote"):
            self._status.setText(t("notes.workspace.moveFailed") if save_failed else "")
        if self._editor_dirty:
            self._save_timer.start()
        if self.isVisible():
            self._refresh_timer.start()
            self._watch_debounce_timer.start()
        else:
            self._request_workspace_refresh()

    def _duplicate_note(self, note_id: int) -> None:
        if self._note_move_pending:
            return

        def duplicate() -> None:
            try:
                copied = self._mgr.duplicate(note_id)
            except (OSError, ValueError):
                logger.exception("Could not duplicate Markdown note %s", note_id)
                self._status.setText(t("notes.workspace.saveFailed"))
                return
            if copied is None or copied.id is None:
                return
            self._refresh_notes()
            self._request_open_note(copied.id, new_tab=True)

        if note_id == self._current_note_id:
            self._snapshot_and_save(duplicate)
        else:
            duplicate()

    def _reveal_note(self, note_id: int) -> None:
        def reveal() -> None:
            path = self._mgr.note_file_path(note_id)
            if path is None:
                return
            try:
                if os.name == "nt":
                    subprocess.Popen(["explorer.exe", "/select,", str(path)], close_fds=True)
                else:
                    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
            except (OSError, RuntimeError):
                logger.exception("Could not open note folder %s", path.parent)

        if note_id == self._current_note_id:
            self._snapshot_and_save(reveal)
        else:
            reveal()

    def _delete_note(self, note_id: int) -> None:
        if self._note_move_pending:
            return
        answer = QMessageBox.question(
            self,
            t("notes.delete.title"),
            t("notes.delete.msgOne"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        def delete() -> None:
            try:
                self._mgr.delete(note_id)
            except (OSError, ValueError):
                logger.exception("Could not move note %s to the trash", note_id)
                self._status.setText(t("notes.workspace.saveFailed"))
                return
            was_active = note_id == self._current_note_id
            self._favorite_note_ids.discard(note_id)
            self._recent_note_ids = [item for item in self._recent_note_ids if item != note_id]
            self._prompt_by_note.pop(note_id, None)
            self._tab_update_in_progress = True
            self._remove_tab(note_id)
            if was_active:
                self._current_note_id = None
                if self._note_tabs.count():
                    next_id = self._note_tabs.tabData(self._note_tabs.currentIndex())
                    if isinstance(next_id, int):
                        self._load_note(next_id)
                else:
                    self._clear_note()
            self._tab_update_in_progress = False
            self._refresh_notes()
            self._save_workspace_state()

        if note_id == self._current_note_id:
            self._snapshot_and_save(delete)
        else:
            delete()

    def _set_note_available(self, available: bool) -> None:
        self._favorite_button.setVisible(available)
        self._editor.setVisible(available)
        self._placeholder.setVisible(not available)
        self._assistant.set_note_available(available)

    def _on_note_selected(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None) -> None:
        tree = self.sender()
        if isinstance(tree, _NoteTreeWidget) and tree._mouse_press_active:
            return
        if current is None or current.data(0, _ROLE_KIND) != "note":
            return
        note_id = current.data(0, _ROLE_NOTE_ID)
        if not isinstance(note_id, int):
            return
        self._request_open_note(note_id)

    def _on_tab_changed(self, index: int) -> None:
        if self._tab_update_in_progress or index < 0:
            return
        note_id = self._note_tabs.tabData(index)
        if not isinstance(note_id, int) or note_id == self._current_note_id:
            self._active_tab_note_id = note_id if isinstance(note_id, int) else None
            return
        old_index = self._tab_index(self._current_note_id)
        self._tab_update_in_progress = True
        self._note_tabs.setCurrentIndex(old_index)
        self._tab_update_in_progress = False
        self._request_open_note(note_id)

    def _request_open_note(
        self,
        note_id: int,
        *,
        new_tab: bool = False,
        close_after: int | None = None,
    ) -> None:
        if self._note_move_pending:
            return
        if self._autosave_pending:
            self._after_autosave.append(
                lambda: self._request_open_note(note_id, new_tab=new_tab, close_after=close_after)
            )
            return
        note = self._note_summaries.get(note_id)
        if note is None or note.note_type not in {"note", "todo", "daily"}:
            request = (note_id, new_tab, close_after)
            if request not in self._pending_open_requests:
                self._pending_open_requests.append(request)
            self._request_workspace_refresh()
            return
        if note_id == self._current_note_id:
            if close_after is not None:
                self._remove_tab(close_after)
                self._schedule_workspace_state_save()
            return
        if self._worker is not None and note_id != self._worker_note_id:
            self._status.setText(t("notes.agent.activeNoteLocked"))
            self._select_note_id(self._worker_note_id)
            return
        if self._agent_snapshot_note_id is not None and note_id != self._agent_snapshot_note_id:
            self._status.setText(t("notes.agent.activeNoteLocked"))
            self._select_note_id(self._agent_snapshot_note_id)
            return
        if self._tab_switch_pending or self._snapshot_action_pending:
            return
        self._prompt_by_note[self._current_note_id] = self._assistant.current_prompt()
        existing_index = self._tab_index(note_id)
        if existing_index >= 0:
            mode = "activate"
        elif new_tab or self._current_note_id is None:
            mode = "new"
        else:
            mode = "replace"
        if self._current_note_id is None:
            self._begin_note_load(note.id, mode, close_after)
            return
        self._tab_switch_pending = True
        self._note_tabs.setEnabled(False)
        self._note_list.setEnabled(False)
        self._favorites_list.setEnabled(False)
        self._editor.request_snapshot(
            lambda snapshot, target_id=note.id, open_mode=mode, closing=close_after:
                self._finish_open_note(snapshot, target_id, open_mode, closing)
        )

    def _finish_open_note(
        self,
        snapshot: dict | None,
        note_id: int,
        mode: str,
        close_after: int | None,
    ) -> None:
        snapshot_is_current = isinstance(snapshot, dict) and snapshot.get("generation") == self._editor.document_generation
        if snapshot_is_current:
            self._on_editor_content_changed(
                snapshot["content"], snapshot.get("revision", self._editor_revision), snapshot["generation"],
            )
        if ((not snapshot_is_current) and self._editor_dirty) or not self._save_current():
            self._restore_active_tab()
        else:
            self._begin_note_load(note_id, mode, close_after)
        self._tab_switch_pending = False
        self._note_tabs.setEnabled(True)
        self._note_list.setEnabled(True)
        self._favorites_list.setEnabled(True)

    def _begin_note_load(self, note_id: int, mode: str, close_after: int | None) -> None:
        if self._note_load_pending:
            return
        self._note_load_request_id += 1
        request_id = self._note_load_request_id
        self._note_load_pending = True
        self._note_tabs.setEnabled(False)
        self._note_list.setEnabled(False)
        self._favorites_list.setEnabled(False)
        task = _NoteLoadTask(self._mgr, note_id, request_id)
        task.signals.finished.connect(
            lambda completed_id, result, open_mode=mode, closing=close_after:
                self._finish_note_load(completed_id, result, open_mode, closing)
        )
        self._refresh_pool.start(task)

    def _finish_note_load(
        self,
        request_id: int,
        result: object,
        mode: str,
        close_after: int | None,
    ) -> None:
        if request_id != self._note_load_request_id or self._workspace_closing:
            return
        self._note_load_pending = False
        self._note_tabs.setEnabled(True)
        self._note_list.setEnabled(True)
        self._favorites_list.setEnabled(True)
        if isinstance(result, Exception):
            logger.error(
                "Could not load Markdown note",
                exc_info=(type(result), result, result.__traceback__),
            )
            self._status.setText(t("notes.workspace.saveFailed"))
            return
        if not isinstance(result, Note) or result.note_type not in {"note", "todo", "daily"}:
            self._request_workspace_refresh()
            return
        self._apply_open_note(result, mode, close_after)
        self._drain_pending_open_request()

    def _apply_open_note(self, note: Note, mode: str, close_after: int | None = None) -> None:
        if note.id is None:
            return
        self._tabs_restore_pending = False
        self._tab_update_in_progress = True
        if mode == "new":
            self._add_tab(note.id, note.title, note.source_path or "")
        elif mode == "replace":
            index = self._tab_index(self._current_note_id)
            if index < 0:
                self._add_tab(note.id, note.title, note.source_path or "")
            else:
                self._open_note_ids[index] = note.id
                self._note_tabs.setTabData(index, note.id)
                self._note_tabs.setTabText(index, note.title)
                self._note_tabs.setTabToolTip(index, note.source_path or "")
        index = self._tab_index(note.id)
        if index >= 0:
            self._note_tabs.setCurrentIndex(index)
        self._tab_update_in_progress = False
        self._current_note_id = None
        self._load_note(note.id)
        if close_after is not None:
            self._remove_tab(close_after)
        self._record_recent(note.id)
        self._select_note_id(note.id)
        self._favorites_list.setCurrentItem(self._find_note_item(self._favorites_list, note.id))
        if getattr(self, "_rename_after_open_id", None) == note.id:
            self._rename_after_open_id = None
            self._prompt_note_rename(note.id)
        self._schedule_workspace_state_save()

    def _restore_active_tab(self) -> None:
        index = self._tab_index(self._current_note_id)
        self._tab_update_in_progress = True
        self._note_tabs.setCurrentIndex(index)
        self._tab_update_in_progress = False
        self._active_tab_note_id = self._current_note_id
        self._select_note_id(self._current_note_id)

    def _snapshot_and_save(self, callback, *, on_failure=None) -> None:
        if self._autosave_pending:
            self._after_autosave.append(lambda: self._snapshot_and_save(callback, on_failure=on_failure))
            return
        if self._current_note_id is None:
            callback()
            return
        if self._snapshot_action_pending:
            return
        self._snapshot_action_pending = True

        def saved_snapshot(snapshot: dict | None) -> None:
            snapshot_is_current = (
                isinstance(snapshot, dict)
                and snapshot.get("generation") == self._editor.document_generation
            )
            if snapshot_is_current:
                self._on_editor_content_changed(
                    snapshot["content"], snapshot.get("revision", self._editor_revision), snapshot["generation"],
                )
            saved = not (
                (not snapshot_is_current and self._editor_dirty)
                or not self._save_current()
            )
            self._snapshot_action_pending = False
            if saved:
                callback()
            elif on_failure is not None:
                on_failure()

        self._editor.request_snapshot(saved_snapshot)

    def _remove_tab(self, note_id: int) -> None:
        index = self._tab_index(note_id)
        if index < 0:
            return
        self._note_tabs.removeTab(index)
        self._open_note_ids.pop(index)

    def _close_tab(self, index: int) -> None:
        if self._note_move_pending or index < 0 or index >= self._note_tabs.count():
            return
        note_id = self._note_tabs.tabData(index)
        if not isinstance(note_id, int):
            return
        if note_id != self._current_note_id:
            self._remove_tab(note_id)
            self._schedule_workspace_state_save()
            return
        if self._note_tabs.count() == 1:
            self._snapshot_and_save(lambda: self._close_last_tab(note_id))
            return
        next_index = index + 1 if index + 1 < self._note_tabs.count() else index - 1
        next_id = self._note_tabs.tabData(next_index)
        if isinstance(next_id, int):
            self._request_open_note(next_id, close_after=note_id)

    def _close_last_tab(self, note_id: int) -> None:
        if note_id != self._current_note_id:
            return
        self._tab_update_in_progress = True
        self._remove_tab(note_id)
        self._tab_update_in_progress = False
        self._active_tab_note_id = None
        self._clear_note()
        self._save_workspace_state()

    def _select_note_id(self, note_id: int | None) -> None:
        item = self._note_tree_items.get(note_id)
        self._note_list.setCurrentItem(item)

    def _load_note(self, note_id: int) -> None:
        note = self._mgr.get(note_id)
        if note is None or note.note_type not in {"note", "todo", "daily"}:
            self._refresh_notes()
            return
        self._display_note(note)

    def _display_note(self, note: Note) -> None:
        self._current_note_id = note.id
        self._active_tab_note_id = note.id
        index = self._tab_index(note.id)
        if index >= 0:
            self._note_tabs.setTabText(index, note.title)
            self._note_tabs.setTabToolTip(index, note.source_path or "")
        self._loaded_content = note.content
        self._loaded_title = note.title
        self._loaded_source_path = note.source_path or ""
        self._saved_content = note.content
        self._draft_content = note.content
        self._editor_dirty = False
        self._external_conflict = False
        self._overwrite_external = False
        self._conflict_bar.hide()
        self._status.clear()
        self._editor_revision = self._revision_by_note.setdefault(note.id, 0)
        note_path = self._mgr.vault.resolve_path(note.source_path) if note.source_path else None
        if note_path is not None and not note_path.is_file():
            note_path = None
        self._editor.set_document(
            note.content,
            note.title,
            self._editor_revision,
            markdown_path=note_path,
            vault_root=self._mgr.vault_dir,
        )
        self._conversation = self._conversation_store.load(note.id)
        self._render_conversation()
        self._assistant.set_prompt(self._prompt_by_note.get(note.id, ""))
        self._favorite_button.setChecked(note.id in self._favorite_note_ids)
        self._update_favorite_button()
        self._set_note_available(True)

    def _clear_note(self) -> None:
        self._current_note_id = None
        self._loaded_content = ""
        self._loaded_title = ""
        self._loaded_source_path = ""
        self._saved_content = ""
        self._draft_content = ""
        self._editor_dirty = False
        self._external_conflict = False
        self._overwrite_external = False
        self._conflict_bar.hide()
        self._editor.set_document("", "", 0, vault_root=self._mgr.vault_dir)
        self._conversation = []
        self._render_conversation()
        self._assistant.set_prompt("")
        self._favorite_button.setChecked(False)
        self._update_favorite_button()
        self._set_note_available(False)

    def _on_editor_content_changed(
        self,
        content: str,
        revision: int,
        document_generation: int | None = None,
    ) -> None:
        if self._current_note_id is None:
            return
        if document_generation is not None and document_generation != self._editor.document_generation:
            return
        if revision < self._editor_revision:
            return
        self._editor_revision = revision
        self._revision_by_note[self._current_note_id] = revision
        self._draft_content = content
        self._editor_dirty = content != self._saved_content
        if self._pending_edit is not None:
            pending = self._pending_edit
            if (
                pending.note_id == self._current_note_id
                and revision == pending.base_revision + 1
                and content == pending.content
            ):
                pending.result = {"status": "success", "data": {"revision": revision}}
                pending.completed.set()
                self._pending_edit = None
        if self._editor_dirty:
            self._status.setText("未保存")
            if not self._note_move_pending:
                self._save_timer.start()
        self._refresh_outline()

    def _autosave_current(self) -> None:
        if (
            self._autosave_pending or self._tab_switch_pending or self._snapshot_action_pending
            or self._agent_snapshot_note_id is not None or self._note_move_pending
            or self._current_note_id is None or not self._editor_dirty or self._external_conflict
        ):
            return
        original = Note(
            id=self._current_note_id, title=self._loaded_title,
            source_path=self._loaded_source_path or None, content=self._loaded_content,
        )
        content = self._draft_content
        revision = self._editor_revision
        task = _NoteAutosaveTask(self._mgr, original, content)
        self._autosave_pending = True
        task.signals.finished.connect(
            lambda result: self._finish_autosave(result, content, revision)
        )
        self._refresh_pool.start(task)

    def _finish_autosave(self, result: Note | Exception, content: str, revision: int) -> None:
        self._autosave_pending = False
        if isinstance(result, Note):
            self._publish_saved_note(result, content, revision)
        elif isinstance(result, _ExternalNoteChange):
            self._external_conflict = True
            self._conflict_bar.show()
            self._status.setText(t("notes.workspace.externalChange"))
        else:
            logger.error(
                "Could not autosave Markdown note",
                exc_info=(type(result), result, result.__traceback__),
            )
            self._status.setText(t("notes.workspace.saveFailed"))
            if self._editor_dirty and self._editor_revision != revision:
                self._save_timer.start()
        callbacks, self._after_autosave = self._after_autosave, []
        self._autosave_finished.emit()
        for callback in callbacks:
            callback()

    def _save_current(self, title_override: str | None = None) -> bool:
        if self._autosave_pending:
            return False
        intended_title = title_override if title_override is not None else self._loaded_title
        intended_title = intended_title.strip() or t("notes.untitled")
        if not self._editor_dirty and intended_title == self._loaded_title:
            return True
        note_id = self._current_note_id
        if note_id is None:
            return True
        if self._external_conflict:
            if not self._overwrite_external:
                self._status.setText(t("notes.workspace.externalChange"))
                return False
        latest = self._mgr.get(note_id)
        if latest is None:
            self._status.setText(t("notes.workspace.saveFailed"))
            return False
        if not self._overwrite_external and (
            (latest.content != self._loaded_content and latest.content != self._draft_content)
            or (latest.title != self._loaded_title and latest.title != intended_title)
            or ((latest.source_path or "") != self._loaded_source_path and latest.title != intended_title)
        ):
            self._external_conflict = True
            self._conflict_bar.show()
            self._status.setText(t("notes.workspace.externalChange"))
            return False
        title = intended_title
        content_to_save = self._draft_content
        if latest.title != title:
            try:
                plan = self._mgr.preview_note_rename(
                    note_id,
                    title,
                    source_content_override=self._draft_content,
                )
            except (OSError, ValueError):
                logger.exception("Could not inspect links before renaming note %s", note_id)
                self._status.setText(t("notes.workspace.saveFailed"))
                return False
            if not self._confirm_link_warnings(plan):
                self._status.setText(t("notes.workspace.linkWarningCancelled"))
                return False
        try:
            saved = self._mgr.update(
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
            self._status.setText(t("notes.workspace.saveFailed"))
            return False
        if saved is None:
            self._status.setText(t("notes.workspace.saveFailed"))
            return False

        self._publish_saved_note(saved, content_to_save, self._editor_revision)
        if self._mgr.last_link_update_plan.ambiguous_references:
            self._status.setText(t("notes.workspace.linksNeedReview"))
        self._show_link_update_failures(self._mgr.last_link_update_plan)
        return True

    def _publish_saved_note(self, saved: Note, content_to_save: str, revision: int) -> None:
        self._save_timer.stop()
        path_changed = (saved.source_path or "") != self._loaded_source_path
        title_changed = saved.title != self._loaded_title
        same_draft = self._editor_revision == revision and self._draft_content == content_to_save
        self._loaded_content = saved.content
        self._loaded_title = saved.title
        self._loaded_source_path = saved.source_path or ""
        self._saved_content = saved.content
        if same_draft:
            self._draft_content = saved.content
            if saved.content != content_to_save:
                self._editor_revision = max(self._editor_revision, self._editor._revision) + 1
                self._revision_by_note[saved.id] = self._editor_revision
                self._editor.apply_content(saved.content, self._editor_revision)
        self._editor_dirty = self._draft_content != self._saved_content
        self._external_conflict = False
        self._overwrite_external = False
        self._conflict_bar.hide()
        tab_index = self._tab_index(saved.id)
        if tab_index >= 0:
            self._note_tabs.setTabText(tab_index, saved.title)
            self._note_tabs.setTabToolTip(tab_index, saved.source_path or "")
        if path_changed:
            try:
                self._editor.set_markdown_path(self._mgr.vault_dir, self._mgr.note_file_path(saved.id))
            except (OSError, TypeError, ValueError):
                logger.exception("Could not update the Markdown editor path for note %s", saved.id)
        if self._editor_dirty:
            self._save_timer.start()
        else:
            self._editor.mark_saved(self._editor_revision)
            self._status.setText(t("notes.status.saved"))
        if path_changed or title_changed or self._keyword:
            self._request_workspace_refresh(force_sync=False)
        self.note_updated.emit(saved.id, saved.title, saved.content)
        self._schedule_workspace_state_save()

    def _on_save_failed(self, message: str) -> None:
        self._status.setText(message or t("notes.workspace.saveFailed"))

    def _check_external_changes(self, *, refresh_tree: bool = False) -> None:
        if self._note_move_pending:
            return
        if self._current_note_id is None:
            self._refresh_select_first = True
        self._request_workspace_refresh()

    def _on_vault_directory_changed(self, _path: str) -> None:
        if self._workspace_closing or not self.isVisible():
            return
        self._watch_debounce_timer.start()

    def _sync_vault_watches(self) -> None:
        desired = self._vault_watch_paths
        current = {Path(path) for path in self._vault_watcher.directories()}
        stale = [str(path) for path in current - desired]
        missing = [str(path) for path in desired - current]
        if stale:
            self._vault_watcher.removePaths(stale)
        if missing:
            self._vault_watcher.addPaths(missing)
        watched = {Path(path) for path in self._vault_watcher.directories()}
        interval = 30_000 if desired.issubset(watched) else 1600
        if interval != self._refresh_timer.interval():
            self._refresh_timer.setInterval(interval)

    def _reload_external_note(self) -> None:
        if self._current_note_id is not None:
            self._load_note(self._current_note_id)

    def _overwrite_external_note(self) -> None:
        if self._current_note_id is None:
            return
        self._overwrite_external = True
        self._external_conflict = False
        self._conflict_bar.hide()
        self._save_current()

    def _new_note(self) -> None:
        if self._note_move_pending:
            return
        if self._worker is not None:
            self._status.setText(t("notes.agent.activeNoteLocked"))
            return

        def create() -> None:
            try:
                note = self._mgr.create(t("notes.defaultNote"), "", "note", folder_id=None)
            except (OSError, ValueError):
                logger.exception("Could not create Markdown note")
                self._status.setText(t("notes.workspace.saveFailed"))
                return
            self._refresh_notes()
            self._request_open_note(note.id, new_tab=True)

        self._snapshot_and_save(create)

    def _new_folder(self) -> None:
        if self._note_move_pending:
            return
        name, accepted = QInputDialog.getText(self, t("notes.workspace.newFolder"), t("notes.workspace.newFolder"))
        if not accepted or not name.strip():
            return
        try:
            self._mgr.create_folder(name.strip())
            self._refresh_notes()
        except (OSError, ValueError):
            show_message(
                self,
                t("notes.workspace.title"),
                str(t("notes.workspace.saveFailed")),
                icon=QMessageBox.Icon.Warning,
            )

    def _choose_vault(self) -> None:
        if self._note_move_pending:
            return
        if self._worker is not None:
            self._status.setText(t("notes.agent.activeNoteLocked"))
            return
        selected = QFileDialog.getExistingDirectory(
            self, t("notes.workspace.changeVault"), str(self._mgr.vault_dir),
        )
        if not selected:
            return

        def change_vault() -> None:
            try:
                self._save_workspace_state()
                self._mgr.set_vault_dir(selected)
                self._conversation_store = NoteConversationStore(self._mgr.vault_dir)
                self._workspace_state_key = os.path.normcase(str(self._mgr.vault_dir.resolve()))
                self._load_workspace_state()
                self._prompt_by_note.clear()
                self._tabs_restore_pending = True
                self._current_note_id = None
                self._tab_update_in_progress = True
                while self._note_tabs.count():
                    self._note_tabs.removeTab(self._note_tabs.count() - 1)
                self._tab_update_in_progress = False
                self._clear_note()
                self._refresh_notes()
            except (OSError, ValueError):
                logger.exception("Could not open Markdown vault")
                self._status.setText(t("notes.workspace.saveFailed"))

        self._snapshot_and_save(change_vault)

    def _open_vault(self) -> None:
        try:
            os.startfile(str(self._mgr.vault_dir))
        except (OSError, AttributeError):
            self._status.setText(t("notes.workspace.saveFailed"))

    def _open_wiki_link(self, target: str) -> None:
        if self._current_note_id is None:
            return
        target = target.split("#", 1)[0].strip()
        current_path = self._mgr.note_file_path(self._current_note_id)
        if current_path is None:
            return
        target_path = Path(target)
        if target_path.is_absolute() or ".." in target_path.parts:
            self._status.setText(t("notes.workspace.linkNotFound", target=target))
            return
        from app.content.wiki_links import resolve_link

        resolved = resolve_link(target, self._mgr.vault_dir)
        if resolved is None:
            self._status.setText(t("notes.workspace.linkNotFound", target=target))
            return
        try:
            linked = self._mgr.get_by_path(resolved)
        except (OSError, ValueError):
            linked = None
        if linked is None:
            self._status.setText(t("notes.workspace.linkNotFound", target=target))
            return
        self._request_open_note(linked.id)

    def _render_conversation(self) -> None:
        # Reconstruct the compact side panel after changing the active note.
        self._assistant.clear_history()
        for message in self._conversation:
            self._assistant.append_message(message["role"], message["content"])

    def _persist_conversation(self) -> None:
        if self._current_note_id is not None:
            try:
                self._conversation_store.save(self._current_note_id, self._conversation)
            except OSError:
                logger.exception("Could not save note conversation %s", self._current_note_id)
                self._status.setText(t("notes.workspace.saveFailed"))

    def _submit_agent_prompt(self, prompt: str) -> None:
        if self._worker is not None or self._note_move_pending or self._current_note_id is None:
            return
        self._queued_prompt = prompt.strip()
        if not self._queued_prompt:
            return
        self._agent_snapshot_note_id = self._current_note_id
        self._editor.request_snapshot(self._start_agent_with_snapshot)

    def _start_agent_with_snapshot(self, snapshot: dict | None) -> None:
        if self._autosave_pending:
            self._after_autosave.append(lambda: self._start_agent_with_snapshot(snapshot))
            return
        note_id = self._agent_snapshot_note_id
        if note_id is None or note_id != self._current_note_id or self._worker is not None:
            self._agent_snapshot_note_id = None
            return
        if (
            not isinstance(snapshot, dict)
            or not isinstance(snapshot.get("content"), str)
            or snapshot.get("generation") != self._editor.document_generation
        ):
            self._agent_snapshot_note_id = None
            self._status.setText(t("notes.workspace.saveFailed"))
            return
        content = snapshot["content"]
        revision = snapshot.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int):
            self._agent_snapshot_note_id = None
            return
        self._agent_snapshot_note_id = None
        self._on_editor_content_changed(content, revision, snapshot["generation"])
        if not self._save_current():
            return
        prompt = self._queued_prompt
        self._queued_prompt = ""
        if not prompt:
            return
        note = self._mgr.get(note_id)
        if note is None:
            return
        self._conversation.append({"role": "user", "content": prompt})
        self._persist_conversation()
        self._assistant.append_message("user", prompt)
        self._assistant.clear_prompt()
        self._assistant.set_running(True)
        self._assistant.set_status(t("notes.agent.working"))
        self._worker_note_id = note_id
        self._create_agent_worker(note, prompt, content, revision)

    def _create_agent_worker(self, note, prompt: str, content: str, revision: int) -> None:
        from app.ui.note_agent_runtime import NoteAgentRuntime

        runtime = NoteAgentRuntime(
            self._mgr,
            current_snapshot=self._agent_current_snapshot,
            apply_content=self._request_agent_edit,
            create_note=lambda title, body: self._mgr.create(title, body, "note"),
        )
        system_prompt = cfg.get(cfg.systemPrompt).strip()
        if not system_prompt:
            from app.conversation.constants import get_default_user_prompt
            system_prompt = get_default_user_prompt()
        system_prompt += (
            "\n\nYou are the assistant in a Markdown note workspace. Read and search notes when useful. "
            "Only change the active note through replace_current_note. Its base_revision must match the "
            "revision shown below. Preserve the user's intent and return concise Markdown."
        )
        api_messages = [{"role": "system", "content": system_prompt}]
        api_messages.extend(self._conversation[:-1])
        api_messages.append({
            "role": "user",
            "content": (
                f"Active note ID: {note.id}\nTitle: {note.title}\n"
                f"Current editor revision: {revision}\n\n"
                f"Current Markdown note:\n```markdown\n{content}\n```\n\n"
                f"Request:\n{prompt}"
            ),
        })
        self._worker = AgentThread(
            context=AgentContext(llm_gateway=self._llm, registry=runtime, refresh_tool_definitions=True),
            api_messages=api_messages,
            session_id=f"note-{note.id}",
            parent=self,
        )
        self._worker.text_chunk.connect(self._assistant.append_delta)
        self._worker.tool_event.connect(self._on_agent_tool_event)
        self._worker.done.connect(self._on_agent_done)
        worker = self._worker
        worker.finished.connect(lambda w=worker: self._on_agent_finished(w))
        worker.start()

    def _request_agent_edit(self, base_revision: int, content: str) -> dict:
        note_id = self._worker_note_id
        if note_id is None:
            return {"status": "error", "data": {"message": "No active note."}}
        request = _EditRequest(note_id, base_revision, content, threading.Event())
        self._agent_edit_requested.emit(request)
        if not request.completed.wait(20):
            return {"status": "error", "data": {"message": "The editor did not confirm the change."}}
        return request.result or {"status": "error", "data": {"message": "The change was not applied."}}

    def _agent_current_snapshot(self) -> dict | None:
        if self._worker_note_id is None or self._worker_note_id != self._current_note_id:
            return None
        return {
            "id": self._current_note_id,
            "title": self._loaded_title,
            "content": self._draft_content,
            "revision": self._editor_revision,
        }

    def _apply_agent_edit(self, request: _EditRequest) -> None:
        if self._current_note_id != request.note_id or self._editor_revision != request.base_revision:
            request.result = {
                "status": "error",
                "data": {"message": "The note changed while you were editing. Read it again and retry."},
            }
            request.completed.set()
            return
        self._pending_edit = request
        new_revision = request.base_revision + 1
        self._editor.apply_content(request.content, new_revision)
        QTimer.singleShot(2000, lambda r=request: self._expire_pending_edit(r))

    def _expire_pending_edit(self, request: _EditRequest) -> None:
        if self._pending_edit is request and not request.completed.is_set():
            request.result = {"status": "error", "data": {"message": "The editor did not apply the change."}}
            request.completed.set()
            self._pending_edit = None

    def _on_agent_tool_event(self, _call_id: str, phase: str, payload: dict) -> None:
        if phase == "start":
            name = payload.get("name", "")
            statuses = {
                "read_current_note": t("notes.agent.reading"),
                "search_notes": t("notes.agent.searching"),
                "replace_current_note": t("notes.agent.editing"),
                "create_note": t("notes.agent.creating"),
            }
            self._assistant.set_status(statuses.get(name, t("notes.agent.working")))

    def _on_agent_done(self, result: dict) -> None:
        self._assistant.set_status("")
        self._assistant.discard_streamed_response()
        if self._worker_note_id != self._current_note_id:
            return
        self._refresh_notes()
        if result.get("ok"):
            answer = result.get("answer") or ""
            if answer.strip():
                self._assistant.append_message("assistant", answer)
                self._conversation.append({"role": "assistant", "content": answer})
                self._persist_conversation()
        else:
            message = t("notes.agent.failed")
            self._assistant.append_message("assistant", message)
            self._conversation.append({"role": "assistant", "content": message})
            self._persist_conversation()

    def _on_agent_finished(self, worker) -> None:
        if self._worker is worker:
            self._worker = None
            self._worker_note_id = None
        worker.deleteLater()
        self._assistant.set_running(False)
        self._assistant.set_status("")

    def _cancel_agent(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            self._assistant.set_status(t("canvas.ai.cancelledStatus"))

    def _collapse_agent(self) -> None:
        self._assistant_expanded = False
        self._compact_assistant_open = False
        self._update_panes()

    def _focus_agent(self) -> None:
        self._assistant_expanded = True
        self._compact_assistant_open = True
        self._update_panes()
        self._assistant.focus_input()

    def toggle_list(self) -> None:
        self._sidebar_expanded = self._sidebar.isHidden()
        if self._sidebar_expanded:
            self._compact_assistant_open = False
        self._update_panes()

    def _update_panes(self) -> None:
        compact = self.width() < 650
        show_assistant = self._assistant_expanded and (not compact or self._compact_assistant_open)
        show_sidebar = self._sidebar_expanded and not (compact and show_assistant)
        if show_assistant == self._assistant.isHidden() or show_sidebar == self._sidebar.isHidden():
            self._assistant.setVisible(show_assistant)
            self._sidebar.setVisible(show_sidebar)
            left, center, right = self._saved_splitter_sizes
            self._splitter.setSizes([left if show_sidebar else 0, center, right if show_assistant else 0])
        self._reopen_agent_button.setVisible(not show_assistant)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_panes()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self.shutdown():
            event.ignore()
            return
        super().closeEvent(event)

    def shutdown(self) -> bool:
        if self._autosave_pending:
            wait = QEventLoop(self)
            timeout = QTimer(wait)
            timeout.setSingleShot(True)
            timeout.timeout.connect(wait.quit)
            self._autosave_finished.connect(wait.quit)
            timeout.start(5000)
            wait.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            timeout.stop()
            self._autosave_finished.disconnect(wait.quit)
            wait.deleteLater()
            if self._autosave_pending:
                return False
        if self._note_move_pending:
            return False
        self._save_timer.stop()
        if not self._save_current_snapshot_sync():
            if self._editor_dirty and not self._external_conflict:
                self._save_timer.start()
            return False
        self._refresh_timer.stop()
        self._watch_debounce_timer.stop()
        self._workspace_state_timer.stop()
        self._workspace_closing = True
        self._refresh_pool.clear()
        if self._pending_edit is not None:
            self._pending_edit.result = {
                "status": "error",
                "data": {"message": "The workspace is closing."},
            }
            self._pending_edit.completed.set()
            self._pending_edit = None
        worker = self._worker
        if worker is not None:
            worker.cancel()
            if worker.isRunning():
                worker.wait(5000)
            if worker.isRunning():
                return False
            self._worker = None
        if not self._refresh_pool.waitForDone(5000):
            return False
        self._save_workspace_state()
        return True

    def _save_current_snapshot_sync(self) -> bool:
        if self._current_note_id is None or self._editor._page is None:
            return self._save_current()
        snapshots: list[dict | None] = []
        timed_out = False
        loop = QEventLoop(self)
        timeout = QTimer(self)
        timeout.setSingleShot(True)

        def stop_waiting() -> None:
            nonlocal timed_out
            timed_out = True
            loop.quit()

        timeout.timeout.connect(stop_waiting)

        def received(snapshot: dict | None) -> None:
            snapshots.append(snapshot)
            loop.quit()

        self._editor.request_snapshot(received)
        if not snapshots:
            timeout.start(1500)
            loop.exec()
            timeout.stop()
        if timed_out and self._editor_dirty:
            return False
        if snapshots:
            snapshot = snapshots[0]
            if not isinstance(snapshot, dict) or snapshot.get("generation") != self._editor.document_generation:
                return False
            self._on_editor_content_changed(
                snapshot["content"], snapshot.get("revision", self._editor_revision), snapshot["generation"],
            )
        return self._save_current()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._current_note_id is None:
            self._refresh_select_first = True
            self._request_workspace_refresh()
        else:
            self._check_external_changes(refresh_tree=True)
        self._refresh_timer.start()
        self._sync_vault_watches()

    def hideEvent(self, event) -> None:
        self._refresh_timer.stop()
        self._watch_debounce_timer.stop()
        watched = self._vault_watcher.directories()
        if watched:
            self._vault_watcher.removePaths(watched)
        super().hideEvent(event)
