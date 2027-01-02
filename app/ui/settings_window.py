"""
Settings window — PyCharm-style left nav + right stacked pages.
"""

from PyQt6.QtWidgets import (
    QApplication,
    QDialogButtonBox,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from PyQt6.QtCore import QSize, QTimer, Qt
from PyQt6.QtGui import QColor, QPainter

from app.config.config import cfg
from app.i18n import t
from app.ui.style import ThemedDialog


class _SettingsNavigationDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        item_option = QStyleOptionViewItem(option)
        self.initStyleOption(item_option, index)
        item_option.state &= ~QStyle.StateFlag.State_HasFocus

        if item_option.state & QStyle.StateFlag.State_Selected:
            rect = item_option.rect.adjusted(4, 1, -4, -1)
            painter.save()
            painter.setClipRect(item_option.rect)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            for spread in range(4, 0, -1):
                shadow = rect.adjusted(-spread, -spread, spread, spread).translated(0, 1)
                painter.setBrush(QColor(0, 0, 0, 4 + (5 - spread) * 4))
                painter.drawRoundedRect(shadow, 5 + spread, 5 + spread)
            painter.restore()
            item_option.rect = rect

        super().paint(painter, item_option, index)


class SettingsWindow(ThemedDialog):
    """Main settings dialog with left navigation and right content area."""

    # (i18n key, page id) — 导航标签运行时按当前语言取。
    _PAGES = [
        ("settings.nav.appearance", "appearance"),
        ("settings.nav.editor", "editor"),
        ("settings.nav.api", "api"),
        ("settings.nav.tools", "tools"),
        ("settings.nav.hotkeys", "hotkeys"),
        ("settings.nav.window", "window"),
        ("settings.nav.selection", "selection"),
        ("settings.nav.archived", "archived"),
        ("settings.nav.trash", "trash"),
        ("settings.nav.trace", "trace"),
    ]

    def __init__(
        self,
        hotkey_mgr=None,
        registry=None,
        session_mgr=None,
        on_sessions_changed=None,
        note_mgr=None,
        on_notes_changed=None,
        trace_store=None,
        parent=None,
        on_session_deleted=None,
    ):
        super().__init__(parent)
        self._hotkey_mgr = hotkey_mgr
        self._registry = registry
        self._session_mgr = session_mgr
        self._on_sessions_changed = on_sessions_changed
        self._on_session_deleted = on_session_deleted
        self._note_mgr = note_mgr
        self._on_notes_changed = on_notes_changed
        self._trace_store = trace_store
        self._pages: dict[str, QWidget] = {}
        self._placeholder: QWidget | None = None
        self.setWindowTitle(t("settings.title"))
        self.setMinimumSize(640, 480)
        self.resize(cfg.get(cfg.settingsWidth), cfg.get(cfg.settingsHeight))
        self._build()

    def _build(self):
        root = QVBoxLayout(self)

        body = QHBoxLayout()

        # Left nav
        self._nav = QListWidget()
        self._nav.setObjectName("settingsNavigation")
        self._nav.setItemDelegate(_SettingsNavigationDelegate(self._nav))
        self._nav.setFont(QApplication.font())
        self._nav.setFixedWidth(140)
        self._nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._nav.setSpacing(2)
        for label, _ in self._PAGES:
            item = QListWidgetItem(t(label))
            # A zero width lets the view stretch each row to the viewport,
            # keeping the selected bar and its shadow inset symmetrically
            # even when the QSS padding or a vertical scrollbar narrows it.
            item.setSizeHint(QSize(0, 36))
            self._nav.addItem(item)

        body.addWidget(self._nav)

        # Right content
        self._stack = QStackedWidget()
        body.addWidget(self._stack)

        root.addLayout(body)

        # Bottom buttons
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

        # Select last used page
        index = min(max(0, cfg.get(cfg.settingsPage)), len(self._PAGES) - 1)
        self._nav.setCurrentRow(index)
        self._show_page(index)

        self._page_load_timer = QTimer(self)
        self._page_load_timer.setSingleShot(True)
        self._page_load_timer.timeout.connect(
            lambda: self._show_page(self._nav.currentRow())
        )
        self.finished.connect(self._page_load_timer.stop)
        self._nav.currentRowChanged.connect(self._on_nav_changed)

    def _create_page(self, page_id: str) -> QWidget:
        match page_id:
            case "appearance":
                from app.ui.settings_pages.appearance_page import AppearancePage

                return AppearancePage(self)
            case "editor":
                from app.ui.settings_pages.editor_page import EditorPage

                return EditorPage(self)
            case "api":
                from app.ui.settings_pages.api_page import ApiPage

                return ApiPage(self)
            case "tools":
                from app.ui.settings_pages.tools_page import ToolsPage

                return ToolsPage(self._registry, self)
            case "hotkeys":
                from app.ui.settings_pages.hotkeys_page import HotkeysPage

                return HotkeysPage(self._hotkey_mgr, self)
            case "window":
                from app.ui.settings_pages.window_page import WindowPage

                return WindowPage(self)
            case "selection":
                from app.ui.settings_pages.selection_page import SelectionPage

                return SelectionPage(self)
            case "archived":
                from app.ui.settings_pages.archived_page import ArchivedPage

                return ArchivedPage(
                    self._session_mgr, self._on_sessions_changed, self,
                    on_session_deleted=self._on_session_deleted,
                )
            case "trash":
                from app.ui.settings_pages.trash_page import TrashPage

                return TrashPage(self._note_mgr, self._on_notes_changed, self)
            case "trace":
                from app.ui.settings_pages.trace_page import TracePage

                return TracePage(self._trace_store, self._session_mgr, self)
        raise ValueError(f"Unknown settings page: {page_id}")

    @staticmethod
    def _save_page(page: QWidget | None):
        save = getattr(page, "save", None)
        if callable(save):
            save()

    def _show_placeholder(self) -> None:
        if self._placeholder is None:
            self._placeholder = QWidget(self._stack)
            self._placeholder.setObjectName("settingsPagePlaceholder")
            self._placeholder.setStyleSheet("background: transparent;")
        if self._stack.indexOf(self._placeholder) < 0:
            self._stack.addWidget(self._placeholder)
        if self._stack.currentWidget() is not self._placeholder:
            self._stack.setCurrentWidget(self._placeholder)

    def _on_nav_changed(self, index: int) -> None:
        self._page_load_timer.stop()
        if index < 0:
            return
        if self._PAGES[index][1] in self._pages:
            self._show_page(index)
        else:
            # Switch to a lightweight frame synchronously so the click has
            # immediate feedback, then build the first-visit page after the
            # event loop returns. A newer selection supersedes the pending load.
            self._save_page(self._stack.currentWidget())
            self._show_placeholder()
            self._page_load_timer.start(0)

    def _show_page(self, index: int) -> None:
        if index < 0:
            return
        page_id = self._PAGES[index][1]
        page = self._pages.get(page_id)
        current = self._stack.currentWidget()
        if page is not None and page is current:
            return
        self._save_page(current)
        if self._nav.currentRow() != index:
            return
        if page is None:
            page = self._create_page(page_id)
            self._stack.addWidget(page)
            self._pages[page_id] = page
        self._stack.setCurrentWidget(page)
        if self._placeholder is not None:
            placeholder_index = self._stack.indexOf(self._placeholder)
            if placeholder_index >= 0:
                self._stack.removeWidget(self._placeholder)

    def _save_pages(self):
        for page_id in ("api", "tools", "selection", "hotkeys"):
            self._save_page(self._pages.get(page_id))

    def accept(self):
        self._save_pages()
        cfg.save()
        super().accept()

    def closeEvent(self, event):
        self._save_pages()
        cfg.set(cfg.settingsWidth, self.width())
        cfg.set(cfg.settingsHeight, self.height())
        cfg.set(cfg.settingsPage, self._nav.currentRow())
        cfg.save()
        super().closeEvent(event)
