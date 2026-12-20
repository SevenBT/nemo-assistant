"""Browse and manage desktop sticky notes from the main window."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from PyQt6.QtCore import QPoint, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut, QTextDocumentFragment
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)
from qfluentwidgets import FluentIcon, SearchLineEdit, StrongBodyLabel, TransparentToolButton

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


class StickyNoteDrawer(QWidget):
    """The embedded list surface for opening and managing desktop stickies."""

    close_requested = pyqtSignal()

    def __init__(self, note_mgr: NoteManager, controller: StickyNoteController, parent=None):
        super().__init__(parent)
        self._notes = note_mgr
        self._controller = controller
        self._entries: list[_StickyEntry] = []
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
        self._search.textChanged.connect(self._filter_notes)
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
        self._controller.notes_changed.connect(self._refresh_visible)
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
        self.refresh()

    def _refresh_visible(self) -> None:
        if self.isVisible():
            self.refresh()

    def refresh(self) -> None:
        self._entries = [
            _StickyEntry(
                note.id, note.title, _plain_body(note.content),
                self._controller.is_note_visible(note.id),
            )
            for note in self._notes.get_notes_by_type("sticky")
        ]
        scrollbar = self._scroll.verticalScrollBar()
        position = scrollbar.value()
        self._filter_notes()
        scrollbar.setValue(position)

    def _filter_notes(self) -> None:
        terms = self._search.text().casefold().split()
        while self._rows_layout.count() > 1:
            widget = self._rows_layout.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()

        for entry in self._entries:
            searchable = f"{entry.title}\n{entry.body}".casefold()
            if all(term in searchable for term in terms):
                index = self._rows_layout.count() - 1
                self._rows_layout.insertWidget(index, self._build_row(entry))
        has_rows = self._rows_layout.count() > 1
        self._scroll.setVisible(has_rows)
        self._empty.setText(t("sticky.drawer.noMatches" if terms else "sticky.drawer.noNotes"))
        self._empty.setVisible(not has_rows)

    def _build_row(self, entry: _StickyEntry) -> QFrame:
        row = QFrame(self._scroll.widget())
        row.setObjectName("stickyDrawerRow")
        row.setProperty("noteId", entry.note_id)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(1, 1, 4, 1)
        row_layout.setSpacing(1)

        state = t("sticky.filter.visible" if entry.on_desktop else "sticky.filter.hidden")
        display_title = entry.title or t("notes.defaultSticky")
        open_button = _StickyEntryButton(row)
        open_button.setObjectName("stickyDrawerOpenButton")
        open_button.setCursor(Qt.CursorShape.PointingHandCursor)
        open_button.setAccessibleName(t("sticky.drawer.openNamed", title=display_title))
        open_button.setAccessibleDescription(state)
        open_button.clicked.connect(lambda: self._controller.show_note(entry.note_id))
        open_layout = QVBoxLayout(open_button)
        open_layout.setContentsMargins(8, 7, 5, 7)
        open_layout.setSpacing(3)
        heading = QHBoxLayout()
        heading.setSpacing(6)
        title = _ElidedLabel(display_title, open_button)
        title.setObjectName("stickyDrawerTitle")
        status = QLabel(state, open_button)
        status.setObjectName("stickyDrawerState")
        status.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        heading.addWidget(title, 1)
        heading.addWidget(status)
        open_layout.addLayout(heading)
        if entry.body:
            preview = _ElidedLabel(entry.body[:110], open_button)
            preview.setObjectName("stickyDrawerPreview")
            open_layout.addWidget(preview)
        row_layout.addWidget(open_button, 1)

        more = self._tool_button(FluentIcon.MORE, t("sticky.more"), "stickyDrawerMoreButton", row)
        more.clicked.connect(lambda: self._show_row_menu(entry, more))
        row_layout.addWidget(more)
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

    def _show_row_menu(self, entry: _StickyEntry, button: TransparentToolButton) -> None:
        note_id = entry.note_id
        menu = QMenu(button)
        menu.setObjectName("stickyDrawerRowMenu")
        if entry.on_desktop:
            menu.addAction(t("sticky.menu.hide"), lambda: self._controller.hide_note(note_id))
        else:
            menu.addAction(t("sticky.reminder.open"), lambda: self._controller.show_note(note_id))
        reminder = self._notes.get_sticky_reminder(note_id)
        menu.addAction(t("sticky.manageReminder" if reminder else "sticky.reminder"),
                       lambda: self._controller.edit_reminder(note_id))
        menu.addAction(t("sticky.saveTemplate"), lambda: self._controller.save_template(note_id))
        menu.addAction(t("sticky.duplicate"), lambda: self._controller.duplicate(note_id))
        menu.addSeparator()
        menu.addAction(t("sticky.trash"), lambda: self._controller.delete_note(note_id))
        self._popup_menu(menu, button)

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
            QPushButton#stickyDrawerOpenButton {{ background: transparent;
                border: 1px solid transparent; border-radius: 5px; }}
            QPushButton#stickyDrawerOpenButton:hover {{ background: {theme['hover']}; }}
            QPushButton#stickyDrawerOpenButton:focus {{ border-color: {accent}; }}
            QPushButton#stickyDrawerOpenButton:pressed {{ background: {theme['selected']}; }}
            QLabel#stickyDrawerHeading, QLabel#stickyDrawerTitle {{ color: {ink}; font-weight: 600; }}
            QLabel#stickyDrawerPreview, QLabel#stickyDrawerEmpty {{ color: {secondary}; }}
            QLabel#stickyDrawerState {{ color: {secondary}; font-size: 11px; }}
        """)
