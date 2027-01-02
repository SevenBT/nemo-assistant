"""Browse and manage desktop sticky notes from the main window."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from PyQt6.QtCore import QElapsedTimer, QEvent, QPoint, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QKeySequence, QShortcut, QTextDocumentFragment
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton,
    QScrollArea, QSizePolicy, QTextBrowser, QVBoxLayout, QWidget,
)
from qfluentwidgets import FluentIcon, SearchLineEdit, StrongBodyLabel, ToolButton, TransparentToolButton

from app.i18n import t
from app.ui.components.sticky_editor import is_sticky_html
from app.ui.style import (
    content_panel_colors, get_current_theme, menu_stylesheet, theme_text_color,
)

if TYPE_CHECKING:
    from app.storage.note_manager import NoteManager
    from app.ui.sticky_note_controller import StickyNoteController


_PAPER_NAMES = ("yellow", "green", "blue", "pink", "purple", "peach")
_BODY_PREVIEW_LIMIT = 110


@dataclass(frozen=True)
class _StickyEntry:
    note_id: int
    title: str
    body: str
    content: str
    on_desktop: bool
    color: str = "auto"
    search_text: str = ""


def _plain_body(content: str) -> str:
    if is_sticky_html(content):
        # No resource document is supplied: only the fragment's text is used.
        content = QTextDocumentFragment.fromHtml(content).toPlainText().replace("\ufffc", " ")
    return " ".join(content.split())


class _ElidedLabel(QLabel):
    def __init__(self, text: str, parent: QWidget):
        super().__init__("", parent)
        self._full_text = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.set_full_text(text)

    def set_full_text(self, text: str) -> None:
        if text == self._full_text and self.text() == self._elided():
            return
        self._full_text = text
        self.setText(self._elided())

    def _elided(self) -> str:
        width = self.contentsRect().width()
        if width <= 0:
            return self._full_text
        return self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, width,
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        elided = self._elided()
        if self.text() != elided:
            self.setText(elided)


class _StickyEntryButton(QPushButton):
    def sizeHint(self) -> QSize:
        layout = self.layout()
        return layout.sizeHint() if layout is not None else super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        layout = self.layout()
        return layout.minimumSize() if layout is not None else super().minimumSizeHint()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)


class _StickyContentView(QTextBrowser):
    """Read-only rich-text preview that keeps its own height within a cap."""

    MAX_HEIGHT = 220

    def __init__(self, content: str = "", parent: QWidget = None):
        super().__init__(parent)
        self.setObjectName("stickyDrawerContent")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setOpenLinks(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        from app.config.config import NOTES_IMAGES_DIR

        self.document().setBaseUrl(QUrl.fromLocalFile(str(NOTES_IMAGES_DIR.parent) + "/"))
        self.document().setDocumentMargin(0)
        self._content: str | None = None
        self._syncing_height = False
        if content:
            self.set_content(content)
        else:
            self._sync_height()

    def set_content(self, content: str) -> None:
        if content == self._content:
            return
        self._content = content
        if is_sticky_html(content):
            self.setHtml(content)
        else:
            self.setPlainText(content)
        self._sync_height()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_height()

    def _sync_height(self):
        if self._syncing_height:
            return
        self._syncing_height = True
        try:
            width = max(120, self.viewport().width())
            document = self.document()
            document.setTextWidth(width)
            height = int(round(document.size().height())) + 2
            height = min(max(height, 34), self.MAX_HEIGHT)
            if self.height() != height:
                self.setFixedHeight(height)
        finally:
            self._syncing_height = False


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


class _StickyRow(QFrame):
    """Stable per-note row widgets, updated in place when note data changes."""

    def __init__(self, drawer: "StickyNoteDrawer", entry: _StickyEntry):
        super().__init__(drawer._rows_container)
        self._drawer = drawer
        self.entry = entry
        self.section: QWidget | None = None
        self.section_layout: QVBoxLayout | None = None
        self._state_label: QLabel | None = None
        self._state_visible = False
        self.setObjectName("stickyDrawerRow")
        self.setProperty("noteId", entry.note_id)
        self.setProperty("expanded", False)
        self.setProperty("selected", False)
        row_layout = QVBoxLayout(self)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)
        self._row_layout = row_layout

        self.open_button = _StickyEntryButton(self)
        self.open_button.setObjectName("stickyDrawerOpenButton")
        self.open_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_button.setFlat(True)
        self.open_button.clicked.connect(
            lambda: self._drawer._toggle_expanded(entry.note_id)
        )
        self.open_button.installEventFilter(self)
        open_layout = QVBoxLayout(self.open_button)
        open_layout.setContentsMargins(8, 7, 6, 7)
        open_layout.setSpacing(3)
        heading = QHBoxLayout()
        heading.setSpacing(6)
        self.dot = QLabel(self.open_button)
        self.dot.setObjectName("stickyDrawerDot")
        self.dot.setFixedSize(8, 8)
        self.dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        heading.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.title_label = _ElidedLabel("", self.open_button)
        self.title_label.setObjectName("stickyDrawerTitle")
        heading.addWidget(self.title_label, 1)
        self._heading = heading
        self._heading_layout = heading
        open_layout.addLayout(heading)
        self.preview_label = _ElidedLabel("", self.open_button)
        self.preview_label.setObjectName("stickyDrawerPreview")
        open_layout.addWidget(self.preview_label)
        row_layout.addWidget(self.open_button)
        drawer._bind_row_context_menu(self, entry.note_id)
        drawer._bind_row_context_menu(self.open_button, entry.note_id)
        self.apply_entry(entry, expanded=False)

    def eventFilter(self, watched, event):
        if watched is self.open_button:
            if event.type() == QEvent.Type.FocusIn:
                self._drawer._set_selected_row(self.entry.note_id)
            elif event.type() == QEvent.Type.MouseButtonPress:
                self._drawer._set_selected_row(self.entry.note_id)
        return super().eventFilter(watched, event)

    def set_expanded_property(self, expanded: bool) -> None:
        if bool(self.property("expanded")) != bool(expanded):
            self.setProperty("expanded", bool(expanded))
            _repolish(self)
            _repolish(self.open_button)

    def set_selected_property(self, selected: bool) -> None:
        if bool(self.property("selected")) != bool(selected):
            self.setProperty("selected", bool(selected))
            _repolish(self)
            _repolish(self.open_button)

    def apply_entry(self, entry: _StickyEntry, *, expanded: bool) -> None:
        self.entry = entry
        display_title = entry.title or t("notes.defaultSticky")
        self.title_label.set_full_text(display_title)
        accessible_key = "sticky.drawer.collapseNamed" if expanded else "sticky.drawer.previewNamed"
        self.open_button.setAccessibleName(t(accessible_key, title=display_title))
        has_preview = bool(entry.body) and not expanded
        self.preview_label.setVisible(has_preview)
        if has_preview:
            self.preview_label.set_full_text(entry.body[:_BODY_PREVIEW_LIMIT])
        self.dot.setStyleSheet(
            f"background: {self._drawer._paper_color(entry.color, entry.note_id)};"
            " border-radius: 4px; border: none;"
        )
        if entry.on_desktop:
            if self._state_label is None:
                label = QLabel(self.open_button)
                self._state_label = label
                self._heading_layout.addWidget(label)
            self._state_label.setText(t("sticky.filter.visible"))
            self._state_label.setObjectName("stickyDrawerState")
            self._state_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            if not self._state_visible:
                self._state_label.show()
                self._state_visible = True
                _repolish(self._state_label)
        elif self._state_label is not None and self._state_visible:
            self._state_visible = False
            self._state_label.hide()
            self._state_label.setObjectName("")
            _repolish(self._state_label)

    def ensure_section(self) -> tuple[QWidget, QVBoxLayout]:
        if self.section is not None:
            return self.section, self.section_layout
        section = QWidget(self)
        section.setObjectName("stickyDrawerExpanded")
        section_layout = QVBoxLayout(section)
        section_layout.setContentsMargins(10, 0, 8, 8)
        section_layout.setSpacing(7)
        divider = QFrame(section)
        divider.setObjectName("stickyDrawerDivider")
        divider.setFixedHeight(1)
        section_layout.addWidget(divider)
        self.empty_label = QLabel(t("sticky.drawer.emptyContent"), section)
        self.empty_label.setObjectName("stickyDrawerEmptyContent")
        self.empty_label.hide()
        self._pin_button = ToolButton(FluentIcon.PIN, section)
        pin = self._pin_button
        pin.setObjectName("stickyDrawerShowOnDesktopButton")
        label = t("sticky.drawer.showOnDesktop")
        pin.setAccessibleName(label)
        pin.setToolTip(label)
        pin.setCursor(Qt.CursorShape.PointingHandCursor)
        pin.setFixedSize(28, 28)
        pin.setIconSize(QSize(16, 16))
        pin.clicked.connect(lambda: self._drawer._controller.show_note(self.entry.note_id))
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.addStretch(1)
        footer.addWidget(pin)
        section_layout.addLayout(footer)
        self._row_layout.addWidget(section)
        section.hide()
        self.section = section
        self.section_layout = section_layout
        return section, section_layout


class StickyNoteDrawer(QWidget):
    """The embedded list surface for opening and managing desktop stickies."""

    close_requested = pyqtSignal()

    _ROWS_TIMER_MS = 1
    _ROW_BATCH_SIZE = 12
    _ROW_TIME_BUDGET_MS = 5
    _ESTIMATED_ROW_HEIGHT = 48
    _INITIAL_ROWS_MIN = 6
    _INITIAL_ROWS_MAX = 24

    def __init__(self, note_mgr: NoteManager, controller: StickyNoteController, parent=None):
        super().__init__(parent)
        self._notes = note_mgr
        self._controller = controller
        self._entries: list[_StickyEntry] = []
        self._entries_by_id: dict[int, _StickyEntry] = {}
        self._rows_by_id: dict[int, _StickyRow] = {}
        self._row_order: list[int] = []
        self._pending_row_ids: list[int] = []
        self._body_cache: dict[int, tuple[str, str]] = {}
        self._filter_cache: dict[str, list[int]] = {}
        self._filter_version = 0
        self._expanded_note_id: int | None = None
        self._selected_note_id: int | None = None
        self._preview_browser: _StickyContentView | None = None
        self._preview_empty_label: QLabel | None = None
        self._pending_scroll_position = 0
        self._data_dirty = True
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._refresh_after_show)
        self._rows_timer = QTimer(self)
        self._rows_timer.setSingleShot(True)
        self._rows_timer.setInterval(self._ROWS_TIMER_MS)
        self._rows_timer.timeout.connect(self._append_pending_rows)
        self._theme_signature: tuple | None = None
        self.setObjectName("stickyNoteDrawer")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAccessibleName(t("sticky.drawer.title"))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(9)
        header = QHBoxLayout()
        header.setSpacing(3)
        title = StrongBodyLabel(t("sticky.drawer.title"), self)
        title.setObjectName("stickyDrawerHeading")
        header.addWidget(title, 1)
        self._new_button = self._tool_button(FluentIcon.ADD, t("sticky.new"), "stickyDrawerNewButton", self)
        self._new_button.clicked.connect(lambda: self._controller.create_note())
        self._template_button = self._tool_button(
            FluentIcon.DOCUMENT, t("sticky.drawer.createFromTemplate"), "stickyDrawerTemplateButton", self,
        )
        self._template_button.clicked.connect(self._show_template_menu)
        self._close_button = self._tool_button(FluentIcon.CLOSE, t("common.close"), "stickyDrawerCloseButton", self)
        self._close_button.clicked.connect(self.close_requested)
        for button in (self._new_button, self._template_button, self._close_button):
            header.addWidget(button)
        layout.addLayout(header)

        self._search = SearchLineEdit(self)
        self._search.setObjectName("stickyDrawerSearch")
        self._search.setPlaceholderText(t("sticky.drawer.search"))
        self._search.setAccessibleName(t("sticky.drawer.search"))
        self._search.textChanged.connect(lambda _text: self._filter_notes())
        layout.addWidget(self._search)

        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("stickyDrawerScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setAccessibleName(t("sticky.filter.all"))
        self._rows_container = QWidget(self._scroll)
        self._rows_container.setObjectName("stickyDrawerRows")
        self._rows_layout = QVBoxLayout(self._rows_container)
        self._rows_layout.setContentsMargins(0, 0, 3, 0)
        self._rows_layout.setSpacing(4)
        self._rows_layout.addStretch(1)
        self._scroll.setWidget(self._rows_container)
        layout.addWidget(self._scroll, 1)

        self._empty = QLabel(self)
        self._empty.setObjectName("stickyDrawerEmpty")
        self._empty.setTextFormat(Qt.TextFormat.PlainText)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self._empty.setWordWrap(True)
        self._empty.setContentsMargins(9, 14, 9, 0)
        self._empty.hide()
        layout.addWidget(self._empty, 1)

        escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        escape.activated.connect(self.close_requested)
        self._controller.notes_changed.connect(self._on_notes_changed)
        self._controller.note_visibility_changed.connect(self._update_visibility_row)
        QApplication.instance().paletteChanged.connect(self._apply_theme)
        self._apply_theme()

    @staticmethod
    def _tool_button(icon: FluentIcon, label: str, name: str, parent: QWidget) -> TransparentToolButton:
        button = TransparentToolButton(icon, parent)
        button.setObjectName(name)
        button.setFixedSize(28, 28)
        button.setIconSize(QSize(16, 16))
        button.setToolTip(label)
        button.setAccessibleName(label)
        return button

    def focus_search(self) -> None:
        self._search.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_timer.stop()
        if self._data_dirty:
            # Build/update the initial visible rows before the first frame so
            # showing the drawer never presents an empty list while data is
            # already available; remaining rows are filled in afterwards.
            self.refresh()
        if self._pending_row_ids and not self._rows_timer.isActive():
            self._rows_timer.start()

    def hideEvent(self, event):
        self._refresh_timer.stop()
        self._rows_timer.stop()
        super().hideEvent(event)

    def _refresh_after_show(self) -> None:
        if self.isVisible() and self._data_dirty:
            self.refresh()

    def _update_visibility_row(self, note_id: int) -> None:
        """Reflect a single note's desktop visibility without a full refresh."""
        entry = self._entries_by_id.get(note_id)
        if entry is None:
            return
        visible = self._controller.is_note_visible(note_id)
        if entry.on_desktop == visible:
            return
        from dataclasses import replace

        updated = replace(entry, on_desktop=visible)
        self._entries_by_id[note_id] = updated
        self._entries = [
            updated if item.note_id == note_id else item for item in self._entries
        ]
        row = self._rows_by_id.get(note_id)
        if row is not None:
            row.apply_entry(updated, expanded=note_id == self._expanded_note_id)

    def _on_notes_changed(self) -> None:
        self._data_dirty = True
        if self.isVisible():
            # Coalesce bursts of note updates into one incremental refresh.
            if not self._refresh_timer.isActive():
                self._refresh_timer.start(0)

    def refresh(self, *, defer_rows: bool = False) -> None:
        self._refresh_timer.stop()
        notes = self._notes.get_notes_by_type("sticky")
        note_ids = [note.id for note in notes]
        try:
            metadata = self._notes.get_sticky_metadata(note_ids) if note_ids else {}
        except Exception:
            metadata = {}
        entries: list[_StickyEntry] = []
        for note in notes:
            cached = self._body_cache.get(note.id)
            if cached is not None and cached[0] == note.content:
                body = cached[1]
            else:
                body = _plain_body(note.content)
                self._body_cache[note.id] = (note.content, body)
            settings = metadata.get(note.id, ({}, None))[0] if metadata else {}
            color = settings.get("color", "auto") if isinstance(settings, dict) else "auto"
            entry = _StickyEntry(
                note.id,
                note.title,
                body,
                note.content,
                self._controller.is_note_visible(note.id),
                color,
                f"{note.title}\n{body}".casefold(),
            )
            entries.append(entry)
        live_ids = set(note_ids)
        for stale in [key for key in self._body_cache if key not in live_ids]:
            self._body_cache.pop(stale, None)
        if self._entries != entries:
            self._filter_version += 1
            self._filter_cache.clear()
        self._entries = entries
        self._entries_by_id = {entry.note_id: entry for entry in entries}
        if self._expanded_note_id not in self._entries_by_id:
            self._collapse_expanded()
        if self._selected_note_id not in self._entries_by_id:
            self._selected_note_id = None
        self._data_dirty = False
        self._sync_rows()

    def _visible_ids(self, terms: list[str]) -> list[int]:
        if not terms:
            return [entry.note_id for entry in self._entries]
        key = " ".join(terms)
        cached = self._filter_cache.get(key)
        if cached is not None:
            return cached
        ids = [
            entry.note_id for entry in self._entries
            if all(term in entry.search_text for term in terms)
        ]
        self._filter_cache[key] = ids
        return ids

    def _filter_notes(self, *, defer_rows: bool = False) -> None:
        self._sync_rows()

    def _initial_row_limit(self) -> int:
        height = self._scroll.viewport().height() if self._scroll is not None else 0
        if height <= 0:
            height = max(200, self.height() - 96)
        rows = height // self._ESTIMATED_ROW_HEIGHT + 2
        return max(self._INITIAL_ROWS_MIN, min(self._INITIAL_ROWS_MAX, rows))

    def _create_rows_from_pending(
        self, limit: int, *, budget_ms: int | None = None,
    ) -> bool:
        if not self._pending_row_ids:
            return False
        elapsed = QElapsedTimer()
        if budget_ms is not None:
            elapsed.start()
        created = False
        added = 0
        while self._pending_row_ids and added < limit:
            note_id = self._pending_row_ids.pop(0)
            entry = self._entries_by_id.get(note_id)
            if entry is None or note_id in self._rows_by_id:
                continue
            row = _StickyRow(self, entry)
            self._rows_by_id[note_id] = row
            row.set_expanded_property(note_id == self._expanded_note_id)
            row.set_selected_property(note_id == self._selected_note_id)
            row.setVisible(True)
            created = True
            added += 1
            if budget_ms is not None and elapsed.elapsed() >= budget_ms:
                break
        return created

    def _append_pending_rows(self) -> None:
        if not self._pending_row_ids or not self.isVisible():
            return
        self.setUpdatesEnabled(False)
        try:
            created = self._create_rows_from_pending(
                self._ROW_BATCH_SIZE, budget_ms=self._ROW_TIME_BUDGET_MS,
            )
            if created:
                self._reorder_rows()
        finally:
            self.setUpdatesEnabled(True)
        if self._pending_row_ids and self.isVisible():
            self._rows_timer.start()

    def _sync_rows(self) -> None:
        self._rows_timer.stop()
        terms = self._search.text().casefold().split()
        visible_ids = self._visible_ids(terms)
        visible_set = set(visible_ids)
        if self._expanded_note_id is not None and self._expanded_note_id not in visible_set:
            self._collapse_expanded()
        scrollbar = self._scroll.verticalScrollBar()
        position = scrollbar.value()
        self.setUpdatesEnabled(False)
        try:
            # Remove rows for notes that no longer exist.
            for note_id in [key for key in self._rows_by_id if key not in self._entries_by_id]:
                row = self._rows_by_id.pop(note_id)
                self._row_order.remove(note_id)
                self._rows_layout.removeWidget(row)
                row.hide()
                row.deleteLater()
            # Update rows that already exist in place.
            for entry in self._entries:
                row = self._rows_by_id.get(entry.note_id)
                if row is None:
                    continue
                expanded = entry.note_id == self._expanded_note_id
                if row.entry != entry:
                    row.apply_entry(entry, expanded=expanded)
                row.set_expanded_property(expanded)
                row.set_selected_property(entry.note_id == self._selected_note_id)
                wanted_visible = entry.note_id in visible_set
                if row.isHidden() == wanted_visible:
                    row.setVisible(wanted_visible)
            # Build only the rows needed for the initial viewport now; the rest
            # are appended incrementally without clearing what is already shown.
            self._pending_row_ids = [
                entry.note_id
                for entry in self._entries
                if entry.note_id in visible_set and entry.note_id not in self._rows_by_id
            ]
            created = self._create_rows_from_pending(self._initial_row_limit())
            expected_order = [
                entry.note_id
                for entry in self._entries
                if entry.note_id in self._rows_by_id
            ]
            if created or self._row_order != expected_order:
                self._reorder_rows()
            has_rows = bool(visible_ids)
            self._scroll.setVisible(has_rows)
            self._empty.setText(t("sticky.drawer.noMatches" if terms else "sticky.drawer.noNotes"))
            self._empty.setVisible(not has_rows)
        finally:
            self.setUpdatesEnabled(True)
        if self._pending_row_ids and self.isVisible():
            self._rows_timer.start()
        if self._expanded_note_id is not None:
            self._refresh_expanded_content()
        scrollbar.setValue(position)

    def _reorder_rows(self) -> None:
        desired = [
            entry.note_id
            for entry in self._entries
            if entry.note_id in self._rows_by_id
        ]
        for index, note_id in enumerate(desired):
            row = self._rows_by_id.get(note_id)
            if row is None:
                continue
            if self._rows_layout.indexOf(row) != index:
                self._rows_layout.insertWidget(index, row)
        self._row_order = desired

    def _set_selected_row(self, note_id: int | None) -> None:
        if self._selected_note_id == note_id:
            return
        if self._selected_note_id is not None:
            previous = self._rows_by_id.get(self._selected_note_id)
            if previous is not None:
                previous.set_selected_property(False)
        self._selected_note_id = note_id
        if note_id is not None:
            row = self._rows_by_id.get(note_id)
            if row is not None:
                row.set_selected_property(True)

    def _detach_preview(self, row: _StickyRow) -> None:
        for widget in (self._preview_browser, self._preview_empty_label):
            if widget is None:
                continue
            if row.section_layout is not None:
                row.section_layout.removeWidget(widget)
            if widget.parentWidget() is row.section:
                widget.hide()
                widget.setParent(self._rows_container)
                widget.hide()

    def _collapse_expanded(self) -> None:
        note_id = self._expanded_note_id
        self._expanded_note_id = None
        if note_id is None:
            return
        row = self._rows_by_id.get(note_id)
        if row is None:
            return
        self._detach_preview(row)
        if row.section is not None:
            row.section.hide()
        row.set_expanded_property(False)
        current = self._entries_by_id.get(note_id)
        if current is not None:
            row.apply_entry(current, expanded=False)
        row.updateGeometry()

    def _toggle_expanded(self, note_id: int) -> None:
        if self._expanded_note_id == note_id:
            self._collapse_expanded()
            return
        if self._expanded_note_id is not None:
            self._collapse_expanded()
        entry = self._entries_by_id.get(note_id)
        row = self._rows_by_id.get(note_id)
        if entry is None or row is None:
            return
        self._expanded_note_id = note_id
        row.ensure_section()
        row.section.show()
        row.set_expanded_property(True)
        row.apply_entry(entry, expanded=True)
        self._refresh_expanded_content()
        row.updateGeometry()

    def _refresh_expanded_content(self) -> None:
        note_id = self._expanded_note_id
        if note_id is None:
            return
        entry = self._entries_by_id.get(note_id)
        row = self._rows_by_id.get(note_id)
        if entry is None or row is None or row.section is None:
            return
        section, section_layout = row.section, row.section_layout
        content = entry.content.strip()
        has_visible_content = bool(entry.body) or "<img" in content.casefold()
        show_empty = not content or not has_visible_content
        if show_empty:
            if self._preview_empty_label is None:
                label = QLabel(section)
                label.setObjectName("stickyDrawerEmptyContent")
                self._preview_empty_label = label
            empty_label = self._preview_empty_label
            if self._preview_browser is not None:
                section_layout.removeWidget(self._preview_browser)
                if self._preview_browser.parentWidget() is section:
                    self._preview_browser.hide()
                    self._preview_browser.setParent(self._rows_container)
                    self._preview_browser.hide()
            if section_layout.indexOf(empty_label) == -1:
                section_layout.insertWidget(1, empty_label)
            empty_label.setText(t("sticky.drawer.emptyContent"))
            empty_label.show()
        else:
            if self._preview_browser is None:
                browser = _StickyContentView("", section)
                self._preview_browser = browser
            browser = self._preview_browser
            if self._preview_empty_label is not None:
                section_layout.removeWidget(self._preview_empty_label)
                if self._preview_empty_label.parentWidget() is section:
                    self._preview_empty_label.hide()
                    self._preview_empty_label.setParent(self._rows_container)
                    self._preview_empty_label.hide()
            browser.set_content(entry.content)
            if section_layout.indexOf(browser) == -1:
                section_layout.insertWidget(1, browser)
            browser.show()
            self._bind_expanded_context_menu(browser)
            browser._sync_height()

    def _bind_expanded_context_menu(self, widget: QWidget) -> None:
        if getattr(widget, "_sticky_expanded_bound", False):
            return
        widget._sticky_expanded_bound = True
        widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        widget.customContextMenuRequested.connect(
            lambda pos, source=widget: (
                self._show_row_menu_for_id(self._expanded_note_id, source.mapToGlobal(pos))
                if self._expanded_note_id is not None else None
            )
        )

    def _show_template_menu(self) -> None:
        menu = QMenu(self._template_button)
        menu.setObjectName("stickyDrawerTemplateMenu")
        for name in ("today", "meeting", "shopping"):
            menu.addAction(t(f"sticky.template.{name}"),
                           lambda checked=False, key=name: self._controller.create_note(f"template:{key}"))
        saved = self._notes.get_sticky_templates()
        if saved:
            menu.addSeparator()
            for template in saved:
                menu.addAction(template["name"],
                               lambda checked=False, key=template["id"]: self._controller.create_note(f"saved:{key}"))
        self._popup_menu(menu, self._template_button)

    def _bind_row_context_menu(self, widget: QWidget, note_id: int) -> None:
        widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        if getattr(widget, "_sticky_menu_bound", False):
            return
        widget._sticky_menu_bound = True
        widget.customContextMenuRequested.connect(
            lambda pos, source=widget, key=note_id: self._show_row_menu_for_id(
                key, source.mapToGlobal(pos),
            )
        )

    def _show_row_menu_for_id(self, note_id: int, global_pos: QPoint) -> None:
        entry = self._entries_by_id.get(note_id)
        if entry is not None:
            self._show_row_menu(entry, global_pos)

    def _show_row_menu(self, entry: _StickyEntry, global_pos: QPoint) -> None:
        note_id = entry.note_id
        menu = QMenu(self)
        menu.setObjectName("stickyDrawerRowMenu")
        if entry.on_desktop:
            menu.addAction(t("sticky.menu.hide"), lambda: self._controller.hide_note(note_id))
        else:
            menu.addAction(t("sticky.drawer.showOnDesktop"), lambda: self._controller.show_note(note_id))
        reminder = self._notes.get_sticky_reminder(note_id)
        menu.addAction(t("sticky.manageReminder" if reminder else "sticky.reminder"),
                       lambda: self._controller.edit_reminder(note_id))
        menu.addAction(t("sticky.saveTemplate"), lambda: self._controller.save_template(note_id))
        menu.addAction(t("sticky.duplicate"), lambda: self._controller.duplicate(note_id))
        menu.addSeparator()
        menu.addAction(t("sticky.trash"), lambda: self._controller.delete_note(note_id))
        menu.setStyleSheet(menu_stylesheet(get_current_theme()))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(global_pos)

    @staticmethod
    def _popup_menu(menu: QMenu, button: QWidget) -> None:
        menu.setStyleSheet(menu_stylesheet(get_current_theme()))
        menu.aboutToHide.connect(menu.deleteLater)
        anchor = QPoint(button.width() - menu.sizeHint().width(), button.height())
        menu.popup(button.mapToGlobal(anchor))

    @staticmethod
    def _paper_color(color_key: str, note_id: int) -> str:
        from app.ui.sticky_note_window import _note_palette

        palette = _note_palette()
        if color_key in _PAPER_NAMES:
            return palette[_PAPER_NAMES.index(color_key)]
        if color_key == "auto":
            return palette[(note_id or 1) % len(palette)]
        if QColor(color_key).isValid():
            return color_key
        return palette[(note_id or 1) % len(palette)]

    def _apply_theme(self, *_args) -> None:
        theme = get_current_theme()
        ink = theme_text_color("text", theme)
        secondary = theme_text_color("text_secondary", theme)
        accent = theme_text_color("accent", theme)
        panel_bg, frame_border = content_panel_colors(theme)
        signature = (
            panel_bg, frame_border, accent, ink, secondary,
            theme["hover"], theme["selected"], theme["accent_light"],
            theme["accent_subtle"], theme["border_solid"],
            theme.get("mode"), theme.get("name", ""),
        )
        if signature == self._theme_signature:
            return
        self._theme_signature = signature
        self.setStyleSheet(f"""
            QWidget#stickyNoteDrawer {{ background: {panel_bg};
                border-left: 1px solid {frame_border};
                border-top: 1px solid {frame_border};
                border-top-left-radius: 10px; border-bottom-left-radius: 10px; }}
            QScrollArea#stickyDrawerScroll, QWidget#stickyDrawerRows {{ background: transparent; border: 0; }}
            QFrame#stickyDrawerRow {{ background: transparent; border: 0;
                border-left: 3px solid transparent; border-radius: 7px; }}
            QFrame#stickyDrawerRow[expanded="true"] {{ background: {theme['accent_subtle']}; }}
            QFrame#stickyDrawerRow[selected="true"] {{ background: {theme['accent_light']};
                border-left: 3px solid {accent}; }}
            QFrame#stickyDrawerRow[selected="true"][expanded="true"] {{ background: {theme['accent_light']}; }}
            QPushButton#stickyDrawerOpenButton {{ background: transparent;
                border: none; border-radius: 5px; text-align: left; }}
            QPushButton#stickyDrawerOpenButton:hover {{ background: {theme['hover']}; }}
            QPushButton#stickyDrawerOpenButton:focus {{ background: {theme['hover']}; outline: none; }}
            QPushButton#stickyDrawerOpenButton:pressed {{ background: {theme['selected']}; }}
            QLabel#stickyDrawerHeading, QLabel#stickyDrawerTitle {{ color: {ink}; font-weight: 600; }}
            QLabel#stickyDrawerPreview, QLabel#stickyDrawerEmpty {{ color: {secondary}; }}
            QLabel#stickyDrawerEmptyContent {{ color: {secondary}; padding: 4px 0 2px; }}
            QLabel#stickyDrawerState {{ color: {secondary}; font-size: 11px; }}
            QFrame#stickyDrawerDivider {{ background: {theme['border_solid']}; border: none; }}
            QTextBrowser#stickyDrawerContent {{ background: transparent; border: none; padding: 0; color: {ink}; }}
        """)
        for note_id, row in self._rows_by_id.items():
            entry = self._entries_by_id.get(note_id)
            if entry is not None:
                row.dot.setStyleSheet(
                    f"background: {self._paper_color(entry.color, entry.note_id)};"
                    " border-radius: 4px; border: none;"
                )
