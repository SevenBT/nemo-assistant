"""Three-pane file-backed Markdown workspace with a note-scoped Agent."""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from PyQt6.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon, TransparentToolButton

from app.agent.agent_context import AgentContext
from app.desktop.agent_thread import AgentThread
from app.config.config import cfg
from app.i18n import t
from app.models.note import Note
from app.storage.note_conversation_store import NoteConversationStore
from app.storage.note_manager import NoteManager
from app.ui.note_ai_panel import NoteAIPanel
from app.ui.note_editor_host import NoteEditorHost
from app.ui.message_boxes import show_message
from app.ui.style import set_text_role

logger = logging.getLogger(__name__)
_ROLE_NOTE_ID = Qt.ItemDataRole.UserRole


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
        self._keyword = ""
        self._assistant_expanded = True
        self._sidebar_expanded = True
        self._compact_assistant_open = False
        self._build_ui()
        self._agent_edit_requested.connect(self._apply_agent_edit)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self._save_current)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(1600)
        self._refresh_timer.timeout.connect(self._check_external_changes)
        for sequence, callback in (
            ("Ctrl+N", self._new_note),
            ("Ctrl+Shift+N", self._new_folder),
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
        for button in (
            self._new_note_button, self._new_folder_button, self._open_vault_button,
            self._change_vault_button,
        ):
            toolbar_layout.addWidget(button)
        toolbar_layout.addStretch(1)
        sidebar_layout.addWidget(toolbar)
        self._note_list = QTreeWidget(self._sidebar)
        self._note_list.setObjectName("notesWorkspaceList")
        self._note_list.setHeaderHidden(True)
        self._note_list.setIndentation(16)
        self._note_list.currentItemChanged.connect(self._on_note_selected)
        sidebar_layout.addWidget(self._note_list, 1)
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
        self._title = QLineEdit(editor_pane)
        self._title.setObjectName("notesWorkspaceTitle")
        self._title.setPlaceholderText(t("notes.title.placeholder"))
        self._path_label = QLabel(editor_pane)
        self._path_label.setObjectName("notesWorkspacePath")
        self._path_label.setTextFormat(Qt.TextFormat.PlainText)
        self._path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._status = QLabel(editor_pane)
        self._status.setObjectName("notesWorkspaceStatus")
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._reopen_agent_button = self._toolbar_button(
            FluentIcon.ROBOT, t("notes.workspace.ai"), self._focus_agent, editor_pane,
        )
        editor_header = QHBoxLayout()
        editor_header.addWidget(self._title, 1)
        editor_header.addWidget(self._reopen_agent_button)
        editor_layout.addLayout(editor_header)
        editor_layout.addWidget(self._path_label)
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

        self._title.textChanged.connect(self._on_title_changed)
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
            self.refresh()

    def refresh(self) -> None:
        self._refresh_notes()

    def start_editor_loading(self) -> None:
        """Load the editor while the workspace is hidden."""
        self._editor.start_loading()

    def _refresh_notes(self, *, select_first: bool = False) -> None:
        selected_id = self._current_note_id
        keyword = self._keyword
        try:
            folder_names = {folder.path: folder.name for folder in self._mgr.get_folders() if folder.path}
            notes = (
                self._mgr.search_notes(keyword, note_types=["note", "todo", "daily"])
                if keyword
                else self._mgr.get_note_summaries(note_types=["note", "todo", "daily"])
            )
        except (OSError, ValueError):
            logger.exception("Could not scan Markdown vault")
            folder_names = {}
            notes = []
        self._note_list.blockSignals(True)
        self._note_list.clear()
        selected_item = None
        first_note_item = None
        folder_items: dict[str, QTreeWidgetItem] = {}

        def ensure_folder(relative_path: str) -> QTreeWidgetItem | None:
            parent_item = None
            current_path = ""
            for part in PurePosixPath(relative_path).parts:
                if part in {"", "."}:
                    continue
                current_path = f"{current_path}/{part}".lstrip("/") if current_path else part
                folder_item = folder_items.get(current_path)
                if folder_item is None:
                    folder_item = QTreeWidgetItem([folder_names.get(current_path, part)])
                    folder_item.setData(0, _ROLE_NOTE_ID, None)
                    folder_items[current_path] = folder_item
                    if parent_item is None:
                        self._note_list.addTopLevelItem(folder_item)
                    else:
                        parent_item.addChild(folder_item)
                parent_item = folder_item
            return parent_item

        for relative_path in sorted(folder_names, key=lambda value: (value.count("/"), value.casefold())):
            ensure_folder(relative_path)
        for note in sorted(notes, key=lambda item: (item.source_path or item.title).casefold()):
            relative_path = PurePosixPath(note.source_path or f"{note.title}.md")
            parent_item = ensure_folder(relative_path.parent.as_posix())
            note_item = QTreeWidgetItem([note.title])
            note_item.setData(0, _ROLE_NOTE_ID, note.id)
            note_item.setToolTip(0, note.source_path or "")
            if parent_item is None:
                self._note_list.addTopLevelItem(note_item)
            else:
                parent_item.addChild(note_item)
            if first_note_item is None:
                first_note_item = note_item
            if note.id == selected_id:
                selected_item = note_item
        self._note_list.setCurrentItem(selected_item)
        self._note_list.blockSignals(False)
        vault_dir = self._mgr.vault_dir
        self._vault_label.setText(vault_dir.name or str(vault_dir))
        self._vault_label.setToolTip(str(vault_dir))
        if select_first and selected_id is None and not keyword and first_note_item is not None:
            self._note_list.setCurrentItem(first_note_item)

    def _set_note_available(self, available: bool) -> None:
        self._title.setVisible(available)
        self._path_label.setVisible(available)
        self._editor.setVisible(available)
        self._placeholder.setVisible(not available)
        self._assistant.set_note_available(available)

    def _on_note_selected(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None) -> None:
        if current is None:
            return
        note_id = current.data(0, _ROLE_NOTE_ID)
        if note_id is None:
            return
        if self._worker is not None and note_id != self._worker_note_id:
            self._status.setText(t("notes.agent.activeNoteLocked"))
            self._select_note_id(self._worker_note_id)
            return
        if note_id == self._current_note_id:
            return
        if not self._save_current():
            self._select_note_id(self._current_note_id)
            return
        self._load_note(int(note_id))

    def _select_note_id(self, note_id: int | None) -> None:
        pending = [self._note_list.topLevelItem(index) for index in range(self._note_list.topLevelItemCount())]
        while pending:
            item = pending.pop()
            if item.data(0, _ROLE_NOTE_ID) == note_id:
                self._note_list.setCurrentItem(item)
                return
            pending.extend(item.child(index) for index in range(item.childCount()))
        self._note_list.setCurrentItem(None)

    def _load_note(self, note_id: int) -> None:
        note = self._mgr.get(note_id)
        if note is None or note.note_type not in {"note", "todo", "daily"}:
            self._refresh_notes()
            return
        self._display_note(note)

    def _display_note(self, note: Note) -> None:
        self._current_note_id = note.id
        self._loaded_content = note.content
        self._loaded_title = note.title
        self._loaded_source_path = note.source_path or ""
        self._saved_content = note.content
        self._draft_content = note.content
        self._editor_dirty = False
        self._external_conflict = False
        self._overwrite_external = False
        self._conflict_bar.hide()
        self._title.blockSignals(True)
        self._title.setText(note.title)
        self._title.blockSignals(False)
        self._path_label.setText(note.source_path or "")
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
        self._title.clear()
        self._path_label.clear()
        self._editor.set_document("", "", 0, vault_root=self._mgr.vault_dir)
        self._conversation = []
        self._render_conversation()
        self._set_note_available(False)

    def _on_title_changed(self, _text: str) -> None:
        if self._current_note_id is None:
            return
        self._editor_dirty = True
        self._save_timer.start()

    def _on_editor_content_changed(self, content: str, revision: int) -> None:
        if self._current_note_id is None:
            return
        if revision < self._editor_revision:
            return
        self._editor_revision = revision
        self._revision_by_note[self._current_note_id] = revision
        self._draft_content = content
        self._editor_dirty = (
            content != self._saved_content or self._title.text().strip() != self._loaded_title
        )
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
            self._save_timer.start()

    def _save_current(self) -> bool:
        if not self._editor_dirty:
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
        intended_title = self._title.text().strip() or t("notes.untitled")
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
        try:
            saved = self._mgr.update(note_id, title, self._draft_content)
        except (OSError, ValueError):
            logger.exception("Could not save Markdown note %s", note_id)
            self._status.setText(t("notes.workspace.saveFailed"))
            return False
        if saved is None:
            self._status.setText(t("notes.workspace.saveFailed"))
            return False
        self._save_timer.stop()
        self._loaded_content = saved.content
        self._loaded_title = saved.title
        self._loaded_source_path = saved.source_path or ""
        self._saved_content = saved.content
        self._draft_content = saved.content
        self._editor_dirty = False
        self._external_conflict = False
        self._overwrite_external = False
        self._conflict_bar.hide()
        self._path_label.setText(saved.source_path or "")
        try:
            self._editor.set_markdown_path(
                self._mgr.vault_dir,
                self._mgr.note_file_path(saved.id),
            )
        except (OSError, TypeError, ValueError):
            logger.exception("Could not update the Markdown editor path for note %s", saved.id)
        self._editor.mark_saved(self._editor_revision)
        self._status.setText(t("notes.status.saved"))
        self._refresh_notes()
        self.note_updated.emit(saved.id, saved.title, saved.content)
        return True

    def _on_save_failed(self, message: str) -> None:
        self._status.setText(message or t("notes.workspace.saveFailed"))

    def _check_external_changes(self, *, refresh_tree: bool = False) -> None:
        if self._worker is not None:
            if refresh_tree:
                self._refresh_notes()
            return
        try:
            self._mgr.sync_vault()
        except (OSError, ValueError):
            logger.exception("Could not rescan Markdown vault")
            return
        if self._current_note_id is None:
            self._refresh_notes(select_first=True)
            return
        if refresh_tree:
            self._refresh_notes()
        note = self._mgr.get(self._current_note_id)
        if note is None:
            if not self._editor_dirty:
                self._clear_note()
            if not refresh_tree:
                self._refresh_notes()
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
        if self._worker is not None:
            self._status.setText(t("notes.agent.activeNoteLocked"))
            return
        if not self._save_current():
            return
        try:
            note = self._mgr.create(t("notes.defaultNote"), "", "note", folder_id=None)
        except (OSError, ValueError):
            logger.exception("Could not create Markdown note")
            self._status.setText(t("notes.workspace.saveFailed"))
            return
        self._refresh_notes()
        self._load_note(note.id)
        self._select_note_id(note.id)
        self._title.setFocus()
        self._title.selectAll()

    def _new_folder(self) -> None:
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
        if self._worker is not None:
            self._status.setText(t("notes.agent.activeNoteLocked"))
            return
        if not self._save_current():
            return
        selected = QFileDialog.getExistingDirectory(
            self, t("notes.workspace.changeVault"), str(self._mgr.vault_dir),
        )
        if not selected:
            return
        try:
            self._mgr.set_vault_dir(selected)
            self._conversation_store = NoteConversationStore(self._mgr.vault_dir)
            self._current_note_id = None
            self._clear_note()
            self._refresh_notes()
        except (OSError, ValueError):
            logger.exception("Could not open Markdown vault")
            self._status.setText(t("notes.workspace.saveFailed"))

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
        self._select_note_id(linked.id)
        self._load_note(linked.id)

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
        if self._worker is not None or self._current_note_id is None:
            return
        self._queued_prompt = prompt.strip()
        if not self._queued_prompt:
            return
        self._editor.request_snapshot(self._start_agent_with_snapshot)

    def _start_agent_with_snapshot(self, snapshot: dict | None) -> None:
        note_id = self._current_note_id
        if note_id is None or self._worker is not None:
            return
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("content"), str):
            self._status.setText(t("notes.workspace.saveFailed"))
            return
        content = snapshot["content"]
        revision = snapshot.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int):
            return
        self._on_editor_content_changed(content, revision)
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
            "title": self._title.text().strip() or self._loaded_title,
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
        if not self._save_current():
            return False
        self._refresh_timer.stop()
        self._save_timer.stop()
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
        return True

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._current_note_id is None:
            self._refresh_notes(select_first=True)
        else:
            self._check_external_changes(refresh_tree=True)
        self._refresh_timer.start()

    def hideEvent(self, event) -> None:
        self._refresh_timer.stop()
        super().hideEvent(event)
