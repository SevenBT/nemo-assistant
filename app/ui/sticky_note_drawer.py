"""Browse and manage desktop sticky notes from the main window."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from PyQt6.QtCore import QPoint, QTimer, QSize, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut, QTextDocumentFragment
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton,
    QScrollArea, QSizePolicy, QTextBrowser, QVBoxLayout, QWidget,
)
from qfluentwidgets import FluentIcon, SearchLineEdit, StrongBodyLabel, ToolButton, TransparentToolButton

from app.i18n import t
from app.ui.components.sticky_editor import is_sticky_html
from app.ui.style import get_current_theme, menu_stylesheet, theme_text_color

if TYPE_CHECKING:
    from app.storage.note_manager import NoteManager
    from app.ui.sticky_note_controller import StickyNoteController


@dataclass(frozen=True)
class _StickyEntry:
    note_id: int
    title: str
    body: str
    content: str
    on_desktop: bool


def _plain_body(content: str) -> str:
    if is_sticky_html(content):
        # No resource document is supplied: only the fragment's text is used.
        content = QTextDocumentFragment.fromHtml(content).toPlainText().replace("\ufffc", " ")
    return " ".join(content.split())


class _ElidedLabel(QLabel):
    def __init__(self, text: str, parent: QWidget):
        super().__init__(text, parent)
        self._full_text = text
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, self.contentsRect().width(),
        ))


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

    def __init__(self, content: str, parent: QWidget):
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
        if is_sticky_html(content):
            self.setHtml(content)
        else:
            self.setPlainText(content)
        self._syncing_height = False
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


class StickyNoteDrawer(QWidget):
    """The embedded list surface for opening and managing desktop stickies."""

    close_requested = pyqtSignal()

    def __init__(self, note_mgr: NoteManager, controller: StickyNoteController, parent=None):
        super().__init__(parent)
        self._notes = note_mgr
        self._controller = controller
        self._entries: list[_StickyEntry] = []
        self._expanded_note_id: int | None = None
        self._refresh_generation = 0
        self._pending_rows: list[_StickyEntry] = []
        self._pending_row_index = 0
        self._pending_scroll_position = 0
        self._data_dirty = True
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._refresh_after_show)
        self._rows_timer = QTimer(self)
        self._rows_timer.setSingleShot(True)
        self._rows_timer.timeout.connect(self._build_rows_batch)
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
        self._search.textChanged.connect(
            lambda _text: self._filter_notes(defer_rows=True)
        )
        layout.addWidget(self._search)

        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("stickyDrawerScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setAccessibleName(t("sticky.filter.all"))
        rows = QWidget(self._scroll)
        rows.setObjectName("stickyDrawerRows")
        self._rows_layout = QVBoxLayout(rows)
        self._rows_layout.setContentsMargins(0, 0, 3, 0)
        self._rows_layout.setSpacing(6)
        self._rows_layout.addStretch(1)
        self._scroll.setWidget(rows)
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
        QApplication.instance().paletteChanged.connect(self._apply_theme)
        self._apply_theme()

    @staticmethod
    def _tool_button(icon: FluentIcon, label: str, name: str, parent: QWidget) -> TransparentToolButton:
        button = TransparentToolButton(icon, parent)
        button.setObjectName(name)
        button.setFixedSize(30, 30)
        button.setIconSize(QSize(15, 15))
        button.setToolTip(label)
        button.setAccessibleName(label)
        return button

    def focus_search(self) -> None:
        self._search.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def showEvent(self, event):
        super().showEvent(event)
        if self._data_dirty:
            self._refresh_timer.start(0)

    def _refresh_after_show(self) -> None:
        if self.isVisible() and self._data_dirty:
            self.refresh(defer_rows=True)

    def _on_notes_changed(self) -> None:
        self._data_dirty = True
        if self.isVisible():
            self.refresh()

    def refresh(self, *, defer_rows: bool = False) -> None:
        self._refresh_timer.stop()
        self._entries = [
            _StickyEntry(
                note.id, note.title, _plain_body(note.content),
                note.content, self._controller.is_note_visible(note.id),
            )
            for note in self._notes.get_notes_by_type("sticky")
        ]
        if self._expanded_note_id not in {entry.note_id for entry in self._entries}:
            self._expanded_note_id = None
        self._data_dirty = False
        self._filter_notes(defer_rows=defer_rows)

    def _filter_notes(self, *, defer_rows: bool = False) -> None:
        self._refresh_generation += 1
        self._rows_timer.stop()
        terms = self._search.text().casefold().split()
        visible = [
            entry for entry in self._entries
            if all(term in f"{entry.title}\n{entry.body}".casefold() for term in terms)
        ]
        if self._expanded_note_id not in {entry.note_id for entry in visible}:
            self._expanded_note_id = None
        scrollbar = self._scroll.verticalScrollBar()
        position = scrollbar.value()
        self._pending_scroll_position = position
        while self._rows_layout.count() > 1:
            widget = self._rows_layout.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()

        self._pending_rows = visible
        self._pending_row_index = 0
        has_rows = bool(visible)
        self._scroll.setVisible(has_rows)
        self._empty.setText(t("sticky.drawer.noMatches" if terms else "sticky.drawer.noNotes"))
        self._empty.setVisible(not has_rows)
        if defer_rows and visible:
            self._rows_timer.start(0)
            return
        self._build_rows_batch()

    def _toggle_expanded(self, note_id: int) -> None:
        self._expanded_note_id = None if self._expanded_note_id == note_id else note_id
        self._filter_notes(defer_rows=True)

    def _build_rows_batch(self) -> None:
        batch_end = min(self._pending_row_index + 12, len(self._pending_rows))
        for entry in self._pending_rows[self._pending_row_index:batch_end]:
            index = self._rows_layout.count() - 1
            self._rows_layout.insertWidget(index, self._build_row(entry))
        self._pending_row_index = batch_end
        if batch_end < len(self._pending_rows):
            self._rows_timer.start(0)
            return
        self._pending_rows = []
        self._pending_row_index = 0
        self._scroll.verticalScrollBar().setValue(self._pending_scroll_position)

    def _build_row(self, entry: _StickyEntry) -> QFrame:
        expanded = entry.note_id == self._expanded_note_id
        row = QFrame(self._scroll.widget())
        row.setObjectName("stickyDrawerRow")
        row.setProperty("noteId", entry.note_id)
        row.setProperty("expanded", expanded)
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(1, 1, 1, 1)
        row_layout.setSpacing(0)

        display_title = entry.title or t("notes.defaultSticky")
        open_button = _StickyEntryButton(row)
        open_button.setObjectName("stickyDrawerOpenButton")
        open_button.setCursor(Qt.CursorShape.PointingHandCursor)
        accessible_key = "sticky.drawer.collapseNamed" if expanded else "sticky.drawer.previewNamed"
        open_button.setAccessibleName(t(accessible_key, title=display_title))
        open_button.clicked.connect(lambda: self._toggle_expanded(entry.note_id))
        open_layout = QVBoxLayout(open_button)
        open_layout.setContentsMargins(8, 7, 5, 7)
        open_layout.setSpacing(3)
        heading = QHBoxLayout()
        heading.setSpacing(6)
        title = _ElidedLabel(display_title, open_button)
        title.setObjectName("stickyDrawerTitle")
        heading.addWidget(title, 1)
        if entry.on_desktop:
            status = QLabel(t("sticky.filter.visible"), open_button)
            status.setObjectName("stickyDrawerState")
            status.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            heading.addWidget(status)
        open_layout.addLayout(heading)
        if entry.body and not expanded:
            preview = _ElidedLabel(entry.body[:110], open_button)
            preview.setObjectName("stickyDrawerPreview")
            open_layout.addWidget(preview)
        row_layout.addWidget(open_button)
        self._bind_row_context_menu(row, entry)
        self._bind_row_context_menu(open_button, entry)

        if expanded:
            section = QWidget(row)
            section.setObjectName("stickyDrawerExpanded")
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(10, 0, 8, 8)
            section_layout.setSpacing(7)
            divider = QFrame(section)
            divider.setObjectName("stickyDrawerDivider")
            divider.setFixedHeight(1)
            section_layout.addWidget(divider)
            content = entry.content.strip()
            has_visible_content = bool(entry.body) or "<img" in content.casefold()
            if not content or not has_visible_content:
                display = QLabel(t("sticky.drawer.emptyContent"), section)
                display.setObjectName("stickyDrawerEmptyContent")
            else:
                display = _StickyContentView(entry.content, section)
            if isinstance(display, _StickyContentView):
                self._bind_row_context_menu(display, entry)
            section_layout.addWidget(display)
            footer = QHBoxLayout()
            footer.setContentsMargins(0, 0, 0, 0)
            footer.addStretch(1)
            label = t("sticky.drawer.showOnDesktop")
            pin = ToolButton(FluentIcon.PIN, section)
            pin.setObjectName("stickyDrawerShowOnDesktopButton")
            pin.setAccessibleName(label)
            pin.setToolTip(label)
            pin.setCursor(Qt.CursorShape.PointingHandCursor)
            pin.setFixedSize(32, 28)
            pin.clicked.connect(lambda: self._controller.show_note(entry.note_id))
            footer.addWidget(pin)
            section_layout.addLayout(footer)
            row_layout.addWidget(section)
        return row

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

    def _bind_row_context_menu(self, widget: QWidget, entry: _StickyEntry) -> None:
        widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        widget.customContextMenuRequested.connect(
            lambda pos, source=widget, current=entry: self._show_row_menu(
                current, source.mapToGlobal(pos),
            )
        )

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

    def _apply_theme(self) -> None:
        theme = get_current_theme()
        ink = theme_text_color("text", theme)
        secondary = theme_text_color("text_secondary", theme)
        accent = theme_text_color("accent", theme)
        self.setStyleSheet(f"""
            QWidget#stickyNoteDrawer {{ background: {theme['surface_solid']};
                border-left: 1px solid {theme['border_solid']}; }}
            QScrollArea#stickyDrawerScroll, QWidget#stickyDrawerRows {{ background: transparent; border: 0; }}
            QFrame#stickyDrawerRow {{ background: {theme['accent_subtle']};
                border: 1px solid {theme['border']}; border-radius: 7px; }}
            QFrame#stickyDrawerRow[expanded="true"] {{ background: {theme['surface_raised']};
                border: 1px solid {accent}; }}
            QPushButton#stickyDrawerOpenButton {{ background: transparent;
                border: 1px solid transparent; border-radius: 5px; }}
            QPushButton#stickyDrawerOpenButton:hover {{ background: {theme['hover']}; }}
            QPushButton#stickyDrawerOpenButton:focus {{ border-color: {accent}; }}
            QPushButton#stickyDrawerOpenButton:pressed {{ background: {theme['selected']}; }}
            QLabel#stickyDrawerHeading, QLabel#stickyDrawerTitle {{ color: {ink}; font-weight: 600; }}
            QLabel#stickyDrawerPreview, QLabel#stickyDrawerEmpty {{ color: {secondary}; }}
            QLabel#stickyDrawerEmptyContent {{ color: {secondary}; padding: 4px 0 2px; }}
            QLabel#stickyDrawerState {{ color: {secondary}; font-size: 11px; }}
            QFrame#stickyDrawerDivider {{ background: {theme['border_solid']}; border: none; }}
            QTextBrowser#stickyDrawerContent {{ background: transparent; border: none; padding: 0; color: {ink}; }}
        """)
