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
from PyQt6.QtGui import QCloseEvent, QCursor, QDesktopServices, QDrag, QKeySequence, QPalette, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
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
from app.config import config as app_config
from app.config.config import cfg
from app.conversation.attachment_content import (
    build_attachment_content,
    message_api_content,
    prepend_text_to_content,
)
from app.i18n import t
from app.models.note import Note
from app.storage.markdown_vault import VaultConflictError
from app.storage.note_conversation_store import NoteConversationStore
from app.storage.note_manager import NoteManager
from app.ui.sidebar_metrics import (
    LIST_SIDEBAR_COLLAPSE_WIDTH,
    LIST_SIDEBAR_DEFAULT_WIDTH,
    LIST_SIDEBAR_MAX_WIDTH,
    LIST_SIDEBAR_MIN_WIDTH,
    normalize_sidebar_width,
)
from app.ui.note_ai_panel import NoteAIPanel
from app.ui.notes_workspace_coordinator import (
    NotesWorkspaceCoordinator,
    _ExternalNoteChange,
    _NoteAutosaveTask,
    _NoteLoadTask,
    _WorkspaceRefreshTask,
    _WorkspaceSnapshot,
    _read_workspace_snapshot,
)
from app.ui.note_editor_host import NoteEditorHost
from app.ui.message_boxes import show_message
from app.ui.style import get_current_theme, menu_stylesheet, set_text_role

logger = logging.getLogger(__name__)
_ROLE_NOTE_ID = Qt.ItemDataRole.UserRole
_ROLE_KIND = Qt.ItemDataRole.UserRole + 1
_EDITOR_MIN_USABLE_WIDTH = 270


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
    assistantVisibilityChanged = pyqtSignal(bool)
    sidebarVisibilityChanged = pyqtSignal(bool)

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
        self._queued_attachments: list = []
        self._agent_snapshot_note_id: int | None = None
        self._keyword = ""
        self._assistant_expanded = cfg.get(cfg.notesAssistantVisible) is not False
        self._assistant_shown: bool | None = None
        self._sidebar_shown: bool | None = None
        self._sidebar_expanded = True
        self._sidebar_dragging = False
        self._sidebar_drag_collapsed = False
        self._sidebar_drag_applying = False
        self._rebalancing_splitter = False
        self._sidebar_drag_start_x = 0.0
        self._sidebar_drag_start_width = 0.0
        self._sidebar_drag_timer = QTimer(self)
        self._sidebar_drag_timer.setInterval(16)
        self._sidebar_drag_timer.timeout.connect(self._poll_sidebar_drag)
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
        self._outline_signature: tuple | None = None
        self._outline_dirty = True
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
        self._coordinator = NotesWorkspaceCoordinator(self)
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
        self._show_refresh_timer = QTimer(self)
        self._show_refresh_timer.setSingleShot(True)
        self._show_refresh_timer.timeout.connect(self._refresh_after_show)
        self._refresh_on_show = True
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
        self._sidebar.setMinimumWidth(0)
        self._sidebar.setMaximumWidth(LIST_SIDEBAR_MAX_WIDTH)
        self._sidebar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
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
        self._navigation.tabBar().hide()
        sidebar_layout.addWidget(self._navigation, 1)
        self._vault_label = QLabel(self._sidebar)
        self._vault_label.setObjectName("notesWorkspaceVault")
        self._vault_label.setTextFormat(Qt.TextFormat.PlainText)
        self._vault_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        sidebar_layout.addWidget(self._vault_label)
        self._splitter.addWidget(self._sidebar)

        editor_pane = QFrame(self._splitter)
        self._editor_pane = editor_pane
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
        self._assistant.newConversationRequested.connect(self._start_new_note_conversation)
        self._assistant.conversationListRequested.connect(self._show_note_conversations)
        self._assistant.conversationSelected.connect(self._request_open_note)
        self._splitter.addWidget(self._assistant)
        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setStretchFactor(2, 0)
        self._saved_splitter_sizes = cfg.get(cfg.notesWorkspaceSplitter)
        if not isinstance(self._saved_splitter_sizes, list) or len(self._saved_splitter_sizes) != 3:
            self._saved_splitter_sizes = [LIST_SIDEBAR_DEFAULT_WIDTH, 800, 340]
        else:
            saved_width = normalize_sidebar_width(
                self._saved_splitter_sizes[0], default=LIST_SIDEBAR_DEFAULT_WIDTH,
            )
            self._saved_splitter_sizes = [
                saved_width, self._saved_splitter_sizes[1], self._saved_splitter_sizes[2],
            ]
        self._splitter.setSizes(self._saved_splitter_sizes)
        self._splitter.splitterMoved.connect(self._remember_splitter_sizes)
        self._sidebar_handle = self._splitter.handle(1)
        self._sidebar_handle.installEventFilter(self)
        if QApplication.instance() is not None:
            QApplication.instance().installEventFilter(self)

        self._reload_external_button.clicked.connect(self._reload_external_note)
        self._overwrite_external_button.clicked.connect(self._overwrite_external_note)
        self._reopen_agent_button.hide()
        if not self._assistant_expanded:
            self._assistant.hide()
            self._reopen_agent_button.show()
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

    def _remember_splitter_sizes(self, pos: int = 0, index: int = 0) -> None:
        if self._rebalancing_splitter:
            return
        sizes = self._splitter.sizes()
        if not sizes:
            return
        if sizes[0] > LIST_SIDEBAR_MAX_WIDTH:
            excess = sizes[0] - LIST_SIDEBAR_MAX_WIDTH
            sizes = [LIST_SIDEBAR_MAX_WIDTH, sizes[1] + excess, sizes[2]]
            self._set_sidebar_drag_sizes(sizes)
            sizes = self._splitter.sizes()
        sidebar_width = sizes[0]
        if self._sidebar_dragging and index == 1:
            if self._sidebar_drag_applying:
                return
            self._apply_sidebar_drag_width(float(pos))
            return
        if sidebar_width <= LIST_SIDEBAR_COLLAPSE_WIDTH:
            self._saved_splitter_sizes = [
                self._saved_splitter_sizes[0],
                sizes[1] or self._saved_splitter_sizes[1],
                sizes[2] or self._saved_splitter_sizes[2],
            ]
            self._sidebar_expanded = False
            self._update_panes()
        else:
            self._saved_splitter_sizes = [
                normalize_sidebar_width(sidebar_width, default=self._saved_splitter_sizes[0]),
                sizes[1] or self._saved_splitter_sizes[1],
                sizes[2] or self._saved_splitter_sizes[2],
            ]
        cfg.set(cfg.notesWorkspaceSplitter, self._saved_splitter_sizes)

    def _apply_sidebar_drag_width(self, pointer_width: float) -> None:
        sizes = self._splitter.sizes()
        if not sizes:
            return
        if pointer_width <= LIST_SIDEBAR_COLLAPSE_WIDTH:
            if not self._sidebar_drag_collapsed:
                self._sidebar_drag_collapsed = True
                adjusted = [0, sizes[1] + sizes[0], sizes[2]]
                self._saved_splitter_sizes = [
                    self._saved_splitter_sizes[0], adjusted[1], adjusted[2],
                ]
                self._splitter.setChildrenCollapsible(True)
                self._set_sidebar_drag_sizes(adjusted)
                if self._sidebar_shown is not False:
                    self._sidebar_shown = False
                    self.sidebarVisibilityChanged.emit(False)
                cfg.set(cfg.notesWorkspaceSplitter, self._saved_splitter_sizes)
            return
        target = int(round(min(
            LIST_SIDEBAR_MAX_WIDTH,
            max(LIST_SIDEBAR_MIN_WIDTH, pointer_width),
        )))
        sidebar_width = sizes[0]
        was_collapsed = self._sidebar_drag_collapsed
        if was_collapsed:
            self._sidebar_drag_collapsed = False
        if pointer_width <= LIST_SIDEBAR_MIN_WIDTH:
            if was_collapsed or abs(sidebar_width - target) > 2:
                adjusted = list(sizes)
                delta = target - adjusted[0]
                adjusted[0] = target
                adjusted[1] = max(0, adjusted[1] - delta)
                self._set_sidebar_drag_sizes(adjusted)
                sizes = self._splitter.sizes()
            self._saved_splitter_sizes = [
                LIST_SIDEBAR_MIN_WIDTH,
                sizes[1] or self._saved_splitter_sizes[1],
                sizes[2] or self._saved_splitter_sizes[2],
            ]
            cfg.set(cfg.notesWorkspaceSplitter, self._saved_splitter_sizes)
            if self._sidebar_shown is not True:
                self._sidebar_shown = True
                self.sidebarVisibilityChanged.emit(True)
            return
        if was_collapsed or abs(sidebar_width - target) > 2:
            adjusted = list(sizes)
            delta = target - adjusted[0]
            adjusted[0] = target
            adjusted[1] = max(0, adjusted[1] - delta)
            self._set_sidebar_drag_sizes(adjusted)
            sizes = self._splitter.sizes()
            sidebar_width = sizes[0]
        if was_collapsed and self._sidebar_shown is not True:
            self._sidebar_shown = True
            self.sidebarVisibilityChanged.emit(True)
        self._saved_splitter_sizes = [
            normalize_sidebar_width(sidebar_width, default=self._saved_splitter_sizes[0]),
            sizes[1] or self._saved_splitter_sizes[1],
            sizes[2] or self._saved_splitter_sizes[2],
        ]
        cfg.set(cfg.notesWorkspaceSplitter, self._saved_splitter_sizes)

    def _set_sidebar_drag_sizes(self, sizes: list[int]) -> None:
        self._sidebar_drag_applying = True
        try:
            self._splitter.setSizes(sizes)
        finally:
            self._sidebar_drag_applying = False

    def _poll_sidebar_drag(self) -> None:
        if not self._sidebar_dragging:
            self._sidebar_drag_timer.stop()
            return
        pointer_width = self._sidebar_drag_start_width + (
            QCursor.pos().x() - self._sidebar_drag_start_x
        )
        sizes = self._splitter.sizes()
        current_width = sizes[0] if sizes else 0
        collapsed_target = pointer_width <= LIST_SIDEBAR_COLLAPSE_WIDTH
        target = 0 if collapsed_target else int(round(min(
            LIST_SIDEBAR_MAX_WIDTH,
            max(LIST_SIDEBAR_MIN_WIDTH, pointer_width),
        )))
        if (
            self._sidebar_drag_collapsed != collapsed_target
            or abs(current_width - target) > 2
        ):
            self._apply_sidebar_drag_width(pointer_width)

    def _finish_sidebar_drag(self) -> None:
        self._sidebar_dragging = False
        self._sidebar_drag_timer.stop()
        self._sidebar_handle.setCursor(Qt.CursorShape.ArrowCursor)
        if self._sidebar.isHidden() or not self._sidebar_expanded:
            self._sidebar_drag_collapsed = False
            return
        if self._sidebar_drag_collapsed:
            self._sidebar_drag_collapsed = False
            self._splitter.setChildrenCollapsible(False)
            self._sidebar_expanded = False
            self._update_panes()
            return
        sizes = self._splitter.sizes()
        if not sizes:
            return
        sidebar_width = sizes[0]
        self._splitter.setChildrenCollapsible(False)
        if sidebar_width <= LIST_SIDEBAR_COLLAPSE_WIDTH:
            self._sidebar_expanded = False
            self._update_panes()
            return
        if sidebar_width < LIST_SIDEBAR_MIN_WIDTH:
            adjusted = list(sizes)
            adjusted[0] = LIST_SIDEBAR_MIN_WIDTH
            adjusted[1] = max(
                0, adjusted[1] - (LIST_SIDEBAR_MIN_WIDTH - sidebar_width),
            )
            self._splitter.setSizes(adjusted)
            self._saved_splitter_sizes = [
                LIST_SIDEBAR_MIN_WIDTH, adjusted[1], adjusted[2],
            ]
            cfg.set(cfg.notesWorkspaceSplitter, self._saved_splitter_sizes)

    def eventFilter(self, watched, event) -> bool:
        if self._sidebar_dragging:
            if event.type() == QEvent.Type.MouseMove:
                buttons = event.buttons() if hasattr(event, "buttons") else Qt.MouseButton.NoButton
                if buttons & Qt.MouseButton.LeftButton:
                    global_position = event.globalPosition()
                    pointer_width = self._sidebar_drag_start_width + (
                        global_position.x() - self._sidebar_drag_start_x
                    )
                    self._apply_sidebar_drag_width(pointer_width)
                    return True
            elif (
                event.type() == QEvent.Type.MouseButtonRelease
                and hasattr(event, "button")
                and event.button() == Qt.MouseButton.LeftButton
            ):
                self._sidebar_drag_timer.stop()
                QTimer.singleShot(0, self._finish_sidebar_drag)
                # Let QSplitterHandle receive release so it releases mouse capture.
                return False
        if watched is getattr(self, "_sidebar_handle", None):
            if event.type() in (QEvent.Type.Enter, QEvent.Type.HoverEnter):
                if not self._sidebar_dragging:
                    self._sidebar_handle.setCursor(Qt.CursorShape.SplitHCursor)
            elif event.type() == QEvent.Type.MouseButtonPress:
                self._sidebar_dragging = True
                self._sidebar_handle.setCursor(Qt.CursorShape.SplitHCursor)
                self._sidebar_drag_collapsed = False
                sizes = self._splitter.sizes()
                self._sidebar_drag_start_width = float(sizes[0]) if sizes else 0.0
                self._sidebar_drag_start_x = (
                    event.globalPosition().x()
                    if hasattr(event, "globalPosition")
                    else QCursor.pos().x()
                )
            elif event.type() == QEvent.Type.MouseButtonRelease:
                self._sidebar_drag_timer.stop()
                QTimer.singleShot(0, self._finish_sidebar_drag)
        return super().eventFilter(watched, event)

    def apply_search(self, keyword: str) -> None:
        return self._coordinator.apply_search(keyword)

    def refresh(self, *, force_sync: bool = True) -> None:
        return self._coordinator.refresh(force_sync=force_sync)

    def _request_workspace_refresh(self, *, force_sync: bool = True) -> None:
        return self._coordinator._request_workspace_refresh(force_sync=force_sync)

    def start_editor_loading(self) -> None:
        self._editor.pre_render()

    def preload(self) -> None:
        """Start the initial vault snapshot while the editor is warming up."""
        self._refresh_on_show = False
        self._request_workspace_refresh(force_sync=True)

    def finish_editor_preload(self) -> None:
        self._editor.finish_pre_render()

    def _refresh_notes(self, *, select_first: bool = False) -> None:
        return self._coordinator._refresh_notes(select_first=select_first)

    def _start_workspace_refresh(self, request_id: int) -> None:
        return self._coordinator._start_workspace_refresh(request_id)

    def _on_workspace_refresh_finished(self, request_id: int, result: object) -> None:
        return self._coordinator._on_workspace_refresh_finished(request_id, result)

    def _apply_workspace_snapshot(self, snapshot: _WorkspaceSnapshot) -> None:
        return self._coordinator._apply_workspace_snapshot(snapshot)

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

        def folder_chain(path: str) -> list[str]:
            if not path:
                return []
            parts = PurePosixPath(path).parts
            return [PurePosixPath(*parts[:index]).as_posix() for index in range(1, len(parts) + 1)]

        desired_folders: set[str] = set()
        folder_parents: dict[str, str] = {}
        for path in folders:
            for key in folder_chain(path):
                desired_folders.add(key)
        note_parent: dict[int, str] = {}
        for note in snapshot.visible_notes:
            if not isinstance(note.id, int):
                continue
            parent = PurePosixPath(note.source_path or f"{note.title}.md").parent.as_posix()
            if parent == ".":
                parent = ""
            note_parent[note.id] = parent
            for key in folder_chain(parent):
                desired_folders.add(key)
        for path in desired_folders:
            parent_path = PurePosixPath(path).parent.as_posix()
            folder_parents[path] = "" if parent_path == "." else parent_path

        def detach(item: QTreeWidgetItem) -> None:
            parent = item.parent()
            if parent is not None:
                parent.removeChild(item)
                return
            index = tree.indexOfTopLevelItem(item)
            if index >= 0:
                tree.takeTopLevelItem(index)

        tree.setUpdatesEnabled(False)
        tree.blockSignals(True)
        structure_changed = False
        try:
            # 1. Drop notes that are no longer visible.
            for note_id in [key for key in self._note_tree_items if key not in notes]:
                detach(self._note_tree_items.pop(note_id))
                structure_changed = True

            # 2. Drop stale folders from deepest to shallowest, keeping any
            # surviving children that will be re-parented below.
            surviving_folder_ids = {
                id(item) for path, item in self._folder_tree_items.items() if path in desired_folders
            }
            stale_paths = sorted(
                (path for path in self._folder_tree_items if path not in desired_folders),
                key=lambda value: value.count("/"),
                reverse=True,
            )
            for path in stale_paths:
                item = self._folder_tree_items.pop(path)
                for index in range(item.childCount() - 1, -1, -1):
                    child = item.child(index)
                    kind = child.data(0, _ROLE_KIND)
                    keep = False
                    if kind == "note":
                        keep = child.data(0, _ROLE_NOTE_ID) in notes
                    elif kind == "folder":
                        keep = id(child) in surviving_folder_ids
                    if keep:
                        taken = item.takeChild(index)
                        tree.addTopLevelItem(taken)
                    else:
                        item.takeChild(index)
                detach(item)
                structure_changed = True

            # 3. Reuse or create folder items.
            def ensure_folder(path: str) -> QTreeWidgetItem | None:
                if not path:
                    return None
                item = self._folder_tree_items.get(path)
                if item is not None:
                    return item
                parent_item = ensure_folder(folder_parents.get(path, ""))
                folder_id, name = folders.get(path, (None, PurePosixPath(path).name))
                item = QTreeWidgetItem([name])
                item.setData(0, _ROLE_NOTE_ID, folder_id)
                item.setData(0, _ROLE_KIND, "folder")
                if parent_item is not None:
                    parent_item.addChild(item)
                else:
                    tree.addTopLevelItem(item)
                self._folder_tree_items[path] = item
                return item

            for path in sorted(desired_folders, key=lambda value: (value.count("/"), value.casefold())):
                ensure_folder(path)
            for path in sorted(desired_folders, key=lambda value: (value.count("/"), value.casefold())):
                item = self._folder_tree_items[path]
                folder_id, name = folders.get(path, (None, PurePosixPath(path).name))
                if item.text(0) != name:
                    item.setText(0, name)
                if item.data(0, _ROLE_NOTE_ID) != folder_id:
                    item.setData(0, _ROLE_NOTE_ID, folder_id)

            # 4. Reuse or create note items.
            sorted_notes = sorted(
                snapshot.visible_notes,
                key=lambda item: (item.source_path or item.title).casefold(),
            )
            for note in sorted_notes:
                if not isinstance(note.id, int):
                    continue
                item = self._note_tree_items.get(note.id)
                if item is None:
                    item = self._make_note_item(note)
                    self._note_tree_items[note.id] = item
                    parent_item = self._folder_tree_items.get(note_parent[note.id])
                    if parent_item is not None:
                        parent_item.addChild(item)
                    else:
                        tree.addTopLevelItem(item)
                    structure_changed = True
                else:
                    if item.text(0) != note.title:
                        item.setText(0, note.title)
                    tooltip = note.source_path or ""
                    if item.toolTip(0) != tooltip:
                        item.setToolTip(0, tooltip)

            # 5. Place every item in its desired parent and sibling order.
            children: dict[str, list[QTreeWidgetItem]] = {}
            for path in sorted(desired_folders, key=lambda value: (value.count("/"), value.casefold())):
                parent_path = folder_parents.get(path, "")
                children.setdefault(parent_path, []).append(self._folder_tree_items[path])
            for note in sorted_notes:
                if not isinstance(note.id, int):
                    continue
                children.setdefault(note_parent[note.id], []).append(self._note_tree_items[note.id])

            for parent_path, desired_items in children.items():
                parent_item = self._folder_tree_items.get(parent_path) if parent_path else None
                for index, child in enumerate(desired_items):
                    current_parent = child.parent()
                    if current_parent is not parent_item:
                        if current_parent is not None:
                            current_parent.removeChild(child)
                        else:
                            top_index = tree.indexOfTopLevelItem(child)
                            if top_index >= 0:
                                tree.takeTopLevelItem(top_index)
                        if parent_item is not None:
                            parent_item.insertChild(index, child)
                        else:
                            tree.insertTopLevelItem(index, child)
                        structure_changed = True
                    else:
                        current_index = (
                            parent_item.indexOfChild(child) if parent_item is not None
                            else tree.indexOfTopLevelItem(child)
                        )
                        if current_index != index:
                            if parent_item is not None:
                                taken = parent_item.takeChild(current_index)
                                parent_item.insertChild(index, taken)
                            else:
                                taken = tree.takeTopLevelItem(current_index)
                                tree.insertTopLevelItem(index, taken)
                            structure_changed = True

            current_item = self._note_tree_items.get(self._current_note_id)
            if tree.currentItem() is not current_item:
                tree.setCurrentItem(current_item)
            for path in expanded.intersection(self._folder_tree_items):
                item = self._folder_tree_items[path]
                if not item.isExpanded():
                    item.setExpanded(True)
            if structure_changed:
                tree.doItemsLayout()
            if scrollbar.value() != scroll_value or not same_vault:
                scrollbar.setValue(scroll_value)
        finally:
            tree.blockSignals(False)
            tree.setUpdatesEnabled(True)
        self._tree_vault_path = snapshot.vault_path
        self._tree_folders = folders
        self._tree_notes = notes

    def _drain_pending_open_request(self) -> None:
        return self._coordinator._drain_pending_open_request()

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
        if not self._current_note_id:
            signature = (None, ())
        else:
            from app.content.wiki_links import extract_headings

            signature = (
                self._current_note_id,
                tuple(extract_headings(self._draft_content)),
            )
        self._outline_dirty = False
        if signature == self._outline_signature:
            return
        self._outline_signature = signature
        self._outline_list.clear()
        if not self._current_note_id:
            return

        parents: list[QTreeWidgetItem] = []
        occurrences: dict[str, int] = {}
        for level, heading in signature[1]:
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
        return self._coordinator._restore_tabs(
            notes, first_note_item, active_note=active_note,
        )

    def _apply_external_note(self, note: Note | None) -> None:
        return self._coordinator._apply_external_note(note)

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
        if index == 2 and self._outline_dirty:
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
        return self._coordinator._request_open_note(
            note_id, new_tab=new_tab, close_after=close_after,
        )

    def _finish_open_note(
        self,
        snapshot: dict | None,
        note_id: int,
        mode: str,
        close_after: int | None,
    ) -> None:
        return self._coordinator._finish_open_note(snapshot, note_id, mode, close_after)

    def _begin_note_load(self, note_id: int, mode: str, close_after: int | None) -> None:
        return self._coordinator._begin_note_load(note_id, mode, close_after)

    def _finish_note_load(
        self,
        request_id: int,
        mode: str,
        close_after: int | None,
        result: Note | Exception | None,
    ) -> None:
        return self._coordinator._finish_note_load(
            request_id, mode, close_after, result,
        )

    def _apply_open_note(self, note: Note, mode: str, close_after: int | None = None) -> None:
        return self._coordinator._apply_open_note(note, mode, close_after)

    def _restore_active_tab(self) -> None:
        return self._coordinator._restore_active_tab()

    def _snapshot_and_save(self, callback, *, on_failure=None) -> None:
        return self._coordinator._snapshot_and_save(callback, on_failure=on_failure)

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
        return self._coordinator._load_note(note_id)

    def _display_note(self, note: Note) -> None:
        return self._coordinator._display_note(note)

    def _clear_note(self) -> None:
        return self._coordinator._clear_note()

    def _on_editor_content_changed(
        self,
        content: str,
        revision: int,
        document_generation: int | None = None,
    ) -> None:
        return self._coordinator._on_editor_content_changed(
            content, revision, document_generation,
        )

    def _autosave_current(self) -> None:
        return self._coordinator._autosave_current()

    def _finish_autosave(self, result: Note | Exception, content: str, revision: int) -> None:
        return self._coordinator._finish_autosave(result, content, revision)

    def _save_current(self, title_override: str | None = None) -> bool:
        return self._coordinator._save_current(title_override)

    def _publish_saved_note(self, saved: Note, content_to_save: str, revision: int) -> None:
        return self._coordinator._publish_saved_note(saved, content_to_save, revision)

    def _on_save_failed(self, message: str) -> None:
        self._status.setText(message or t("notes.workspace.saveFailed"))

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
        return self._coordinator._reload_external_note()

    def _overwrite_external_note(self) -> None:
        return self._coordinator._overwrite_external_note()

    def _new_note(self) -> None:
        if self._note_move_pending:
            return
        if self._worker is not None:
            self._status.setText(t("notes.agent.activeNoteLocked"))
            return

        def create() -> None:
            try:
                title = self._mgr.suggest_untitled_title(t("notes.untitled"), folder_id=None)
                note = self._mgr.create(title, "", "note", folder_id=None)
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
        self._assistant.hide_conversation_list()
        self._assistant.hide_new_conversation_confirm()
        self._assistant.clear_history()
        for message in self._conversation:
            self._assistant.append_message(
                message["role"], message["content"], attachments=message.get("attachments")
            )

    def _show_note_conversations(self) -> None:
        """Show saved note conversations inside the assistant sidebar."""
        if self._assistant.is_conversation_list_visible():
            self._assistant.hide_conversation_list()
            return
        conversations: list[tuple[Note, str]] = []
        for note in self._note_summaries.values():
            if note.id is None:
                continue
            messages = self._conversation_store.load(note.id)
            if not messages:
                continue
            first_message = ""
            for message in messages:
                content = str(message.get("content", "")).strip()
                if content:
                    first_message = " ".join(content.split())
                    break
            if not first_message:
                for message in messages:
                    names = [
                        str(entry.get("file_name") or "").strip()
                        for entry in message.get("attachments", [])
                        if isinstance(entry, dict)
                    ]
                    names = [name for name in names if name]
                    if names:
                        first_message = ", ".join(names)
                        break
            conversations.append((note, first_message))
        conversations.sort(key=lambda item: item[0].updated_at or "", reverse=True)
        entries = [
            (
                note.id,
                first_message or note.title or t("notes.untitled"),
                note.title or t("notes.untitled"),
            )
            for note, first_message in conversations
            if isinstance(note.id, int)
        ]
        self._assistant.show_conversation_list(
            entries,
            empty_text=t("notes.workspace.noConversations"),
        )

    def _persist_conversation(self) -> None:
        if self._current_note_id is not None:
            try:
                self._conversation_store.save(self._current_note_id, self._conversation)
            except OSError:
                logger.exception("Could not save note conversation %s", self._current_note_id)
                self._status.setText(t("notes.workspace.saveFailed"))

    def _start_new_note_conversation(self) -> None:
        if (
            self._worker is not None
            or self._note_move_pending
            or self._current_note_id is None
        ):
            return
        note_id = self._current_note_id
        self._assistant.hide_conversation_list()
        self._assistant.hide_new_conversation_confirm()
        self._assistant.clear_history()
        self._assistant.clear_prompt()
        self._assistant.take_pending_attachments()
        self._assistant.set_status("")
        self._conversation = []
        self._prompt_by_note[note_id] = ""
        self._queued_prompt = ""
        self._queued_attachments = []
        self._agent_snapshot_note_id = None
        try:
            self._conversation_store.clear(note_id)
        except OSError:
            logger.exception("Could not clear note conversation %s", note_id)
            self._status.setText(t("notes.workspace.saveFailed"))
        self._assistant.focus_input()

    def _submit_agent_prompt(self, prompt: str) -> None:
        if self._worker is not None or self._note_move_pending or self._current_note_id is None:
            return
        prompt = prompt.strip()
        attachments = self._assistant.take_pending_attachments()
        if not prompt and not attachments:
            return
        self._queued_prompt = prompt
        self._queued_attachments = attachments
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
        attachments = self._queued_attachments
        self._queued_prompt = ""
        self._queued_attachments = []
        if not prompt and not attachments:
            return
        note = self._mgr.get(note_id)
        if note is None:
            return
        message = {"role": "user", "content": prompt}
        if attachments:
            message["attachments"] = [attachment.to_dict() for attachment in attachments]
        self._conversation.append(message)
        self._persist_conversation()
        self._assistant.append_message("user", prompt, attachments=attachments)
        self._assistant.clear_prompt()
        self._assistant.set_running(True)
        self._assistant.set_status(t("notes.agent.working"))
        self._worker_note_id = note_id
        self._create_agent_worker(note, prompt, content, revision, attachments)

    def _create_agent_worker(
        self, note, prompt: str, content: str, revision: int, attachments=None
    ) -> None:
        from app.ui.note_agent_runtime import NoteAgentRuntime

        runtime = NoteAgentRuntime(
            self._mgr,
            get_current_snapshot=self._agent_current_snapshot,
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
        vision_enabled = app_config.current_vision_enabled()
        for message in self._conversation[:-1]:
            role = message.get("role")
            if role not in {"user", "assistant"}:
                continue
            if role == "user" and message.get("attachments"):
                api_messages.append({
                    "role": role,
                    "content": message_api_content(message, vision_enabled=vision_enabled),
                })
            else:
                api_messages.append({"role": role, "content": message.get("content", "")})
        request_content = build_attachment_content(
            prompt, attachments or [], vision_enabled=vision_enabled
        )
        note_context = (
            f"Active note ID: {note.id}\nTitle: {note.title}\n"
            f"Current editor revision: {revision}\n\n"
            f"Current Markdown note:\n```markdown\n{content}\n```\n\n"
            f"Request:\n"
        )
        api_messages.append({
            "role": "user",
            "content": prepend_text_to_content(note_context, request_content),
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
        self._persist_assistant_visible(False)
        self._update_panes()

    def _focus_agent(self) -> None:
        self._assistant_expanded = True
        self._compact_assistant_open = True
        self._persist_assistant_visible(True)
        self._update_panes()
        self._assistant.focus_input()

    def toggle_assistant(self) -> None:
        if self._assistant.isHidden():
            self._focus_agent()
        else:
            self._collapse_agent()

    def is_assistant_visible(self) -> bool:
        return not self._assistant.isHidden()

    @staticmethod
    def _persist_assistant_visible(visible: bool) -> None:
        try:
            cfg.set(cfg.notesAssistantVisible, bool(visible))
            cfg.save()
        except OSError:
            logger.exception("Could not persist note assistant visibility")

    def toggle_list(self) -> None:
        self._sidebar_expanded = self._sidebar.isHidden()
        if self._sidebar_expanded:
            self._compact_assistant_open = False
        self._update_panes()

    def is_list_visible(self) -> bool:
        return not self._sidebar.isHidden() and not self._sidebar_drag_collapsed

    def _allocate_side_pane_sizes(
        self, requests: list[int], floors: list[int], budget: int,
    ) -> list[int]:
        if not requests:
            return []
        if len(requests) == 1:
            return [min(max(requests[0], floors[0]), budget)]
        allocation = [0] * len(requests)
        remaining = list(range(len(requests)))
        remaining_budget = budget
        while remaining:
            total_request = sum(requests[i] for i in remaining) or len(remaining)
            clamped = []
            for i in remaining:
                share = remaining_budget * requests[i] / total_request
                if share < floors[i]:
                    allocation[i] = floors[i]
                    remaining_budget -= floors[i]
                    clamped.append(i)
            if not clamped:
                for i in remaining:
                    allocation[i] = int(remaining_budget * requests[i] / total_request)
                break
            remaining = [i for i in remaining if i not in clamped]
        return allocation

    def _rebalance_splitter(self, show_sidebar: bool, show_assistant: bool) -> None:
        """Share splitter width so side panes cannot starve the editor pane."""
        if self._sidebar_dragging or self._splitter.width() <= 0:
            return
        visible = (bool(show_sidebar), True, bool(show_assistant))
        visible_count = sum(visible)
        gaps = max(0, visible_count - 1) * self._splitter.handleWidth()
        available = max(0, self._splitter.width() - gaps)
        saved = [int(value) for value in self._saved_splitter_sizes]
        editor_floor = max(
            _EDITOR_MIN_USABLE_WIDTH,
            self._editor_pane.minimumSizeHint().width(),
        )
        editor_min_hint = max(0, self._editor_pane.minimumSizeHint().width())
        sidebar_floor = max(0, self._sidebar.minimumSizeHint().width())
        assistant_floor = max(210, self._assistant.minimumWidth())

        side_indices = [i for i in (0, 2) if visible[i]]
        side_requests = [
            max(saved[i], sidebar_floor if i == 0 else assistant_floor)
            for i in side_indices
        ]
        side_floors = [
            sidebar_floor if i == 0 else assistant_floor for i in side_indices
        ]
        side_saved_total = sum(side_requests)

        sizes = [0, 0, 0]
        if available >= side_saved_total + editor_floor:
            for index, request in zip(side_indices, side_requests):
                sizes[index] = request
            sizes[1] = available - side_saved_total
        elif available >= sum(side_floors):
            if available >= sum(side_floors) + editor_floor:
                side_budget = available - editor_floor
            elif available >= sum(side_floors) + editor_min_hint:
                side_budget = available - editor_min_hint
            else:
                side_budget = sum(side_floors)
            allocation = self._allocate_side_pane_sizes(
                side_requests, side_floors, side_budget,
            )
            for index, width in zip(side_indices, allocation):
                sizes[index] = width
            sizes[1] = available - sum(allocation)
        else:
            floor_total = sum(side_floors) + editor_floor
            if floor_total > 0:
                sizes[0] = int(available * sidebar_floor / floor_total) if visible[0] else 0
                sizes[2] = int(available * assistant_floor / floor_total) if visible[2] else 0
                sizes[1] = available - sizes[0] - sizes[2]
        if self._splitter.sizes() != sizes:
            self._rebalancing_splitter = True
            try:
                self._splitter.setSizes(sizes)
            finally:
                self._rebalancing_splitter = False

    def _update_panes(self) -> None:
        compact = self.width() < 650
        show_assistant = self._assistant_expanded and (not compact or self._compact_assistant_open)
        show_sidebar = self._sidebar_expanded and not (compact and show_assistant)
        if show_assistant == self._assistant.isHidden() or show_sidebar == self._sidebar.isHidden():
            self._assistant.setVisible(show_assistant)
            self._sidebar.setVisible(show_sidebar)
        self._rebalance_splitter(show_sidebar, show_assistant)
        self._reopen_agent_button.setVisible(not show_assistant)
        if self._assistant_shown != show_assistant:
            self._assistant_shown = show_assistant
            self.assistantVisibilityChanged.emit(show_assistant)
        if self._sidebar_shown != show_sidebar:
            self._sidebar_shown = show_sidebar
            self.sidebarVisibilityChanged.emit(show_sidebar)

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
        return self._coordinator._save_current_snapshot_sync()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._refresh_on_show:
            self._refresh_on_show = False
            self._show_refresh_timer.start(0)
        self._refresh_timer.start()
        self._sync_vault_watches()

    def hideEvent(self, event) -> None:
        self._refresh_timer.stop()
        self._watch_debounce_timer.stop()
        self._show_refresh_timer.stop()
        self._refresh_on_show = True
        watched = self._vault_watcher.directories()
        if watched:
            self._vault_watcher.removePaths(watched)
        super().hideEvent(event)

    def _refresh_after_show(self) -> None:
        if not self.isVisible():
            self._refresh_on_show = True
            return
        if self._current_note_id is None:
            self._refresh_select_first = True
            self._request_workspace_refresh()
        else:
            self._request_workspace_refresh(force_sync=False)
