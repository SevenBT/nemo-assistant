"""Browse saved Canvas documents and host their embedded Drawnix editors."""

from __future__ import annotations

from datetime import datetime
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QDateTime, QEvent, QLocale, QPoint, QRect, QSignalBlocker, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QCursor, QFont, QFontMetrics
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QInputDialog, QLabel, QListWidget,
    QListWidgetItem, QMenu, QMessageBox, QSizePolicy, QSplitter, QStyle,
    QStackedWidget, QStyledItemDelegate, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    FluentIcon, PrimaryPushButton, SearchLineEdit, SubtitleLabel, ToolButton, TransparentToolButton,
)

from app.i18n import current_language, t
from app.storage.canvas_store import CanvasDocument, CanvasDocumentStore
from app.ui.canvas_preview import CanvasPreview
from app.ui.message_boxes import ask_confirmation, show_message
from app.ui.sidebar_metrics import (
    LIST_SIDEBAR_COLLAPSE_WIDTH,
    LIST_SIDEBAR_DEFAULT_WIDTH,
    LIST_SIDEBAR_MAX_WIDTH,
    LIST_SIDEBAR_MIN_WIDTH,
    normalize_sidebar_width,
)
from app.ui.style import get_current_theme, menu_stylesheet, style_primary_button, theme_text_color

if TYPE_CHECKING:
    from app.ui.canvas_window import CanvasWindow


_CANVAS_TITLE_ROLE = Qt.ItemDataRole.UserRole + 1
_CANVAS_DATE_ROLE = Qt.ItemDataRole.UserRole + 2
_CANVAS_EDITOR_IDLE_TIMEOUT_MS = 10_000


class _CanvasListDelegate(QStyledItemDelegate):
    """Paint the title and modification date as independently elided lines."""

    def __init__(self, parent: QListWidget):
        super().__init__(parent)
        self.update_theme(get_current_theme())

    def update_theme(self, theme: dict) -> None:
        self._surface = QColor(theme["surface_raised"])
        self._border = QColor(theme["border_solid"])
        self._accent = QColor(theme["accent"])
        self._hover = QColor(theme["text"])
        self._hover.setAlpha(15)
        self._colors = {}
        for selected, background in ((False, "bg_solid"), (True, "surface_raised")):
            color = QColor(theme_text_color("text", theme, background=theme[background]))
            secondary = QColor(theme_text_color("text_secondary", theme, background=theme[background]))
            self._colors[selected] = color, secondary, FluentIcon.DOCUMENT.icon(color=color)

    def sizeHint(self, option, index):
        return QSize(0, option.fontMetrics.height() * 2 + 17)

    def paint(self, painter, option, index):
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        row = option.rect.adjusted(0, 2, -1, -2)
        painter.save()
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        if selected:
            painter.setBrush(self._surface)
            painter.setPen(self._border)
            painter.drawRoundedRect(row, 6, 6)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._accent)
            painter.drawRoundedRect(QRect(row.x() + 1, row.y() + 8, 3, row.height() - 16), 1, 1)
        elif hovered:
            painter.setBrush(self._hover)
            painter.drawRoundedRect(row, 6, 6)
        else:
            painter.setPen(self._border)
            painter.drawLine(row.bottomLeft() + QPoint(7, 0), row.bottomRight() - QPoint(7, 0))

        left = row.left() + 10
        color, secondary, icon = self._colors[selected]
        if row.width() >= 170:
            icon.paint(painter, QRect(left, row.center().y() - 8, 16, 16))
            left += 25

        width = max(0, row.right() - left - 8)
        title_font = QFont(option.font)
        if selected:
            title_font.setWeight(QFont.Weight.DemiBold)
        date_font = QFont(option.font)
        if date_font.pointSizeF() > 0:
            date_font.setPointSizeF(max(8, date_font.pointSizeF() - 1))
        else:
            date_font.setPixelSize(max(10, date_font.pixelSize() - 2))

        title_metrics = QFontMetrics(title_font)
        date_metrics = QFontMetrics(date_font)
        title_top = row.center().y() - (title_metrics.height() + date_metrics.height() + 2) // 2
        painter.setPen(color)
        painter.setFont(title_font)
        painter.drawText(
            QRect(left, title_top, width, title_metrics.height()),
            Qt.AlignmentFlag.AlignVCenter,
            title_metrics.elidedText(index.data(_CANVAS_TITLE_ROLE), Qt.TextElideMode.ElideRight, width),
        )
        painter.setPen(secondary)
        painter.setFont(date_font)
        painter.drawText(
            QRect(left, title_top + title_metrics.height() + 2, width, date_metrics.height()),
            Qt.AlignmentFlag.AlignVCenter,
            date_metrics.elidedText(index.data(_CANVAS_DATE_ROLE), Qt.TextElideMode.ElideRight, width),
        )
        painter.restore()


class CanvasLibrary(QWidget):
    """Browse saved canvases and switch to their embedded editor pages."""

    search_changed = pyqtSignal(str)
    currentEditorChanged = pyqtSignal(object)
    sidebarVisibilityChanged = pyqtSignal(bool)

    def __init__(
        self,
        store: CanvasDocumentStore | None = None,
        dist_dir: Path | str | None = None,
        llm_gateway=None,
        parent=None,
    ):
        super().__init__(parent)
        self._store = store or CanvasDocumentStore()
        self._dist_dir = dist_dir
        self._llm_gateway = llm_gateway
        self._editors: dict[str, CanvasWindow] = {}
        self._editor_shutdown_timers: dict[str, QTimer] = {}
        self._editor_shutdown_sequences: dict[str, int] = {}
        self._records: dict[str, CanvasDocument] = {}
        self._preview_document: CanvasDocument | None = None
        self._updated_date = ""
        self._items_by_id: dict[str, QListWidgetItem] = {}
        self._item_signatures: dict[str, tuple[str, str, str]] = {}
        self._date_cache: dict[tuple[str, str], str] = {}
        self._metadata_key = None
        self._theme_signature = None
        self._saved_sidebar_width = LIST_SIDEBAR_DEFAULT_WIDTH
        self._sidebar_collapsed = False
        self._sidebar_dragging = False
        self._sidebar_drag_applying = False
        self._sidebar_drag_start_x = 0.0
        self._sidebar_drag_start_width = 0.0
        self._sidebar_drag_timer = QTimer(self)
        self._sidebar_drag_timer.setInterval(16)
        self._sidebar_drag_timer.timeout.connect(self._poll_sidebar_drag)
        self._show_refresh_timer = QTimer(self)
        self._show_refresh_timer.setSingleShot(True)
        self._show_refresh_timer.timeout.connect(self._refresh_after_show)
        self._refresh_on_show = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._pages = QStackedWidget(self)
        self._pages.setObjectName("canvasLibraryPages")
        self._pages.setStyleSheet(
            "QStackedWidget#canvasLibraryPages { background: transparent; border: none; }"
        )
        layout.addWidget(self._pages)
        self._splitter = QSplitter(Qt.Orientation.Horizontal, self._pages)
        self._splitter.setChildrenCollapsible(False)

        sidebar = QWidget(self._splitter)
        sidebar.setObjectName("canvasLibrarySidebar")
        sidebar.setMinimumWidth(0)
        sidebar.setMaximumWidth(LIST_SIDEBAR_MAX_WIDTH)
        sidebar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(10, 11, 10, 10)
        sidebar_layout.setSpacing(9)
        sidebar_header = QHBoxLayout()
        sidebar_header.setSpacing(6)
        self._new_button = TransparentToolButton(FluentIcon.ADD, sidebar)
        self._new_button.setObjectName("canvasNewButton")
        self._new_button.setFixedSize(30, 30)
        self._new_button.setIconSize(QSize(16, 16))
        self._new_button.setAccessibleName(t("canvas.library.new"))
        self._new_button.setToolTip(t("canvas.library.new"))
        self._new_button.clicked.connect(self._create_document)

        self._search = SearchLineEdit(sidebar)
        self._search.setFixedHeight(28)
        self._search.setTextMargins(0, 0, 29, 0)
        self._search.setPlaceholderText(t("canvas.library.search"))
        self._search.setAccessibleName(t("canvas.library.search"))
        self._search.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._search.textChanged.connect(self._filter_documents)
        self._search.textChanged.connect(self._adjust_search_margin)
        self._search.textChanged.connect(self.search_changed)
        sidebar_header.addWidget(self._new_button)
        sidebar_header.addWidget(self._search, 1)
        sidebar_layout.addLayout(sidebar_header)
        self._documents = QListWidget(sidebar)
        self._documents.setObjectName("canvasDocumentList")
        self._documents.setAccessibleName(t("canvas.library.title"))
        self._documents.setFrameShape(QFrame.Shape.NoFrame)
        self._documents.setMouseTracking(True)
        self._documents.setUniformItemSizes(True)
        self._documents.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._documents.setItemDelegate(_CanvasListDelegate(self._documents))
        self._documents.currentItemChanged.connect(self._update_details)
        self._documents.itemDoubleClicked.connect(lambda _item: self._open_selected())
        self._documents.installEventFilter(self)
        sidebar_layout.addWidget(self._documents, 1)
        self._list_empty = QLabel(sidebar)
        self._list_empty.setTextFormat(Qt.TextFormat.PlainText)
        self._list_empty.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self._list_empty.setWordWrap(True)
        sidebar_layout.addWidget(self._list_empty, 1)
        self._splitter.addWidget(sidebar)
        self._sidebar = sidebar

        self._details = QFrame(self._splitter)
        self._details.setObjectName("canvasLibraryDetails")
        self._details.setMinimumWidth(166)
        detail_layout = QVBoxLayout(self._details)
        detail_layout.setContentsMargins(12, 11, 12, 12)
        detail_layout.setSpacing(8)
        self._header = QWidget(self._details)
        self._header_layout = QHBoxLayout(self._header)
        self._header_layout.setContentsMargins(0, 0, 0, 0)
        self._header_layout.setSpacing(6)
        metadata = QVBoxLayout()
        metadata.setSpacing(1)
        self._detail_title = SubtitleLabel(self._header)
        self._updated = QLabel(self._header)
        for label in (self._detail_title, self._updated):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            metadata.addWidget(label)
        self._header_layout.addLayout(metadata, 1)

        self._open_button = PrimaryPushButton(FluentIcon.EDIT, t("canvas.library.open"), self._header)
        style_primary_button(self._open_button)
        self._open_button.clicked.connect(self._open_selected)
        self._more_button = ToolButton(FluentIcon.MORE, self._header)
        self._more_button.setAccessibleName(t("canvas.library.more"))
        self._more_button.setToolTip(t("canvas.library.more"))
        self._more_menu = QMenu(self._more_button)
        self._more_menu.addAction(t("canvas.library.rename"), self._rename_selected)
        self._more_menu.addAction(t("canvas.library.delete"), self._delete_selected)
        self._more_button.clicked.connect(self._show_more_menu)
        self._header_layout.addWidget(self._open_button)
        self._header_layout.addWidget(self._more_button)
        detail_layout.addWidget(self._header)

        self._preview_frame = QFrame(self._details)
        self._preview_frame.setObjectName("canvasPreviewFrame")
        preview_layout = QVBoxLayout(self._preview_frame)
        preview_layout.setContentsMargins(2, 2, 2, 2)
        self._preview = CanvasPreview(self._store, self._preview_frame)
        preview_layout.addWidget(self._preview)
        detail_layout.addWidget(self._preview_frame, 1)
        self._footer = QWidget(self._details)
        self._footer_layout = QHBoxLayout(self._footer)
        self._footer_layout.setContentsMargins(0, 0, 0, 0)
        self._footer_layout.addStretch()
        self._footer.hide()
        detail_layout.addWidget(self._footer)
        self._splitter.addWidget(self._details)
        self._pages.addWidget(self._splitter)
        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setSizes([self._saved_sidebar_width, 350])
        self._splitter.splitterMoved.connect(self._on_splitter_moved)
        self._sidebar_handle = self._splitter.handle(1)
        self._sidebar_handle.installEventFilter(self)
        if QApplication.instance() is not None:
            QApplication.instance().installEventFilter(self)
        self._details.installEventFilter(self)
        self._sidebar.installEventFilter(self)
        self._detail_title.installEventFilter(self)
        self._updated.installEventFilter(self)
        QApplication.instance().paletteChanged.connect(self._apply_library_theme)
        self._apply_library_theme()
        self._refresh()

    def _apply_library_theme(self) -> None:
        theme = get_current_theme()
        text = theme_text_color("text", theme, background=theme["bg_solid"])
        secondary = theme_text_color("text_secondary", theme, background=theme["bg_solid"])
        signature = (
            theme.get("name"),
            text,
            secondary,
            theme["surface_raised"],
            theme["surface_solid"],
            theme["border_solid"],
            theme.get("accent"),
        )
        if signature == self._theme_signature:
            return
        self._theme_signature = signature
        sidebar = theme["surface_raised"]
        self._sidebar.setStyleSheet(f"QWidget#canvasLibrarySidebar {{ background: {sidebar}; }}")
        self._detail_title.setStyleSheet(f"color: {text}; background: transparent;")
        self._updated.setStyleSheet(f"color: {secondary}; background: transparent;")
        self._list_empty.setStyleSheet(f"color: {secondary}; background: transparent;")
        self._documents.setStyleSheet(
            "QListWidget#canvasDocumentList { background: transparent; border: 0; }"
        )
        self._preview_frame.setStyleSheet(
            f"QFrame#canvasPreviewFrame {{ background: {theme['surface_solid']};"
            f" border: 1px solid {theme['border_solid']}; border-radius: 7px; }}"
        )
        self._more_menu.setStyleSheet(menu_stylesheet(theme))
        self._documents.itemDelegate().update_theme(theme)
        self._documents.viewport().update()

    def eventFilter(self, watched, event):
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
        if event.type() == QEvent.Type.Resize:
            if watched is self._details:
                self._position_open_button(event.size().width())
            elif watched is self._detail_title or watched is self._updated:
                self._elide_label(watched, event.size().width())
        elif watched is self._documents and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._open_selected()
                return True
        elif watched is getattr(self, "_sidebar_handle", None):
            if event.type() in (QEvent.Type.Enter, QEvent.Type.HoverEnter):
                if not self._sidebar_dragging:
                    self._sidebar_handle.setCursor(Qt.CursorShape.SplitHCursor)
            elif event.type() == QEvent.Type.MouseButtonPress:
                self._sidebar_dragging = True
                self._sidebar_handle.setCursor(Qt.CursorShape.SplitHCursor)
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

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._refresh_on_show:
            self._refresh_on_show = False
            self._show_refresh_timer.start(0)
        self._position_open_button(self._details.width())
        self._update_metadata_text()
        self._preview.set_document(self._preview_document)

    def hideEvent(self, event) -> None:
        self._show_refresh_timer.stop()
        self._refresh_on_show = True
        super().hideEvent(event)

    def _refresh_after_show(self) -> None:
        if not self.isVisible():
            self._refresh_on_show = True
            return
        self._refresh()

    def _position_open_button(self, width: int) -> None:
        # The details pane can also change width when the splitter is dragged.
        compact = width < 345
        target = self._footer if compact else self._header
        if self._open_button.parentWidget() is not target:
            if compact:
                self._header_layout.removeWidget(self._open_button)
                self._footer_layout.addWidget(self._open_button)
            else:
                self._footer_layout.removeWidget(self._open_button)
                self._header_layout.insertWidget(1, self._open_button)
        has_document = self._preview_document is not None
        self._open_button.setVisible(has_document)
        self._footer.setVisible(compact and has_document)

    @staticmethod
    def _format_date(value: str) -> str:
        try:
            timestamp = datetime.fromisoformat(value).astimezone()
        except (ValueError, OSError, OverflowError):
            return value
        locale = QLocale("zh_CN" if current_language() == "zh" else "en_US")
        return locale.toString(
            QDateTime(timestamp), t("canvas.library.dateFormat")
        )

    def _adjust_search_margin(self, text: str) -> None:
        self._search.setTextMargins(0, 0, 59 if text else 29, 0)

    def _refresh(self, selected_id: str | None = None) -> None:
        self._records = {document.document_id: document for document in self._store.list_documents()}
        self._filter_documents(self._search.text(), selected_id)

    def _filter_documents(self, query: str, selected_id: str | None = None) -> None:
        if selected_id is None:
            selected_id = self._selected_id()
        query = query.strip().casefold()
        language = current_language()
        date_cache = self._date_cache
        visible_ids: list[str] = []
        with QSignalBlocker(self._documents):
            for document in self._records.values():
                if query and query not in document.title.casefold():
                    continue
                date_key = (document.updated_at, language)
                date = date_cache.get(date_key)
                if date is None:
                    date = self._format_date(document.updated_at)
                    date_cache[date_key] = date
                item = self._items_by_id.get(document.document_id)
                if item is None:
                    item = QListWidgetItem(f"{document.title}    {document.updated_at}")
                    item.setData(Qt.ItemDataRole.UserRole, document.document_id)
                    self._items_by_id[document.document_id] = item
                    signature = None
                else:
                    signature = self._item_signatures.get(document.document_id)
                new_signature = (document.title, document.updated_at, date)
                if signature != new_signature:
                    if signature is not None:
                        item.setText(f"{document.title}    {document.updated_at}")
                    item.setData(_CANVAS_TITLE_ROLE, document.title)
                    item.setData(_CANVAS_DATE_ROLE, date)
                    item.setData(
                        Qt.ItemDataRole.AccessibleTextRole, f"{document.title}, {date}"
                    )
                    item.setToolTip(escape(document.title))
                    self._item_signatures[document.document_id] = new_signature
                visible_ids.append(document.document_id)
            visible_set = set(visible_ids)
            row = self._documents.count() - 1
            while row >= 0:
                item_id = self._documents.item(row).data(Qt.ItemDataRole.UserRole)
                if item_id not in visible_set:
                    self._documents.takeItem(row)
                row -= 1
            for index, document_id in enumerate(visible_ids):
                item = self._items_by_id[document_id]
                count = self._documents.count()
                if index < count and self._documents.item(index) is item:
                    continue
                current_index = None
                for row in range(index + 1, count):
                    if self._documents.item(row) is item:
                        current_index = row
                        break
                if current_index is not None:
                    self._documents.insertItem(index, self._documents.takeItem(current_index))
                else:
                    self._documents.insertItem(index, item)
            while self._documents.count() > len(visible_ids):
                self._documents.takeItem(self._documents.count() - 1)
            for document_id in list(self._items_by_id):
                if document_id not in self._records:
                    self._items_by_id.pop(document_id, None)
                    self._item_signatures.pop(document_id, None)
            if visible_ids:
                target_id = selected_id if selected_id in visible_set else visible_ids[0]
                target_row = visible_ids.index(target_id)
                if (
                    self._documents.currentItem() is not self._items_by_id[target_id]
                    or self._documents.currentRow() != target_row
                ):
                    self._documents.setCurrentRow(target_row)
            elif self._documents.currentRow() != -1:
                self._documents.setCurrentRow(-1)
        has_results = bool(visible_ids)
        self._documents.setVisible(has_results)
        self._list_empty.setVisible(not has_results)
        empty_text = t("canvas.library.noMatches" if self._records else "canvas.library.noDocuments")
        if self._list_empty.text() != empty_text:
            self._list_empty.setText(empty_text)
        self._update_details()

    def set_search_text(self, query: str) -> None:
        if self._pages.currentWidget() is not self._splitter:
            self.show_library()
        if self._search.text() != query:
            self._search.setText(query)

    def toggle_sidebar(self) -> None:
        was_editor = self._pages.currentWidget() is not self._splitter
        if was_editor:
            self.show_library()
            if self._sidebar_collapsed:
                self._expand_sidebar()
            return

        if self._sidebar_collapsed:
            self._expand_sidebar()
        else:
            self._collapse_sidebar()

    def is_sidebar_visible(self) -> bool:
        return (
            self._pages.currentWidget() is self._splitter
            and not self._sidebar_collapsed
        )

    def _notify_sidebar_visibility(self) -> None:
        self.sidebarVisibilityChanged.emit(self.is_sidebar_visible())

    def _collapse_sidebar(self, *, remember: bool = True) -> None:
        sizes = self._splitter.sizes()
        total = max(sum(sizes), self._splitter.width())
        sidebar_width = sizes[0] if sizes else 0
        if remember and sidebar_width > 0:
            self._saved_sidebar_width = normalize_sidebar_width(
                sidebar_width, default=self._saved_sidebar_width,
            )
        self._sidebar_collapsed = True
        self._sidebar.setMinimumWidth(0)
        self._splitter.setChildrenCollapsible(True)
        self._splitter.setSizes([0, total])
        self._sidebar.setVisible(False)
        self._notify_sidebar_visibility()

    def _expand_sidebar(self) -> None:
        sizes = self._splitter.sizes()
        total = max(sum(sizes), self._splitter.width(), self.width())
        if total <= 0:
            total = self._saved_sidebar_width + 400
        self._sidebar_collapsed = False
        self._sidebar.setMinimumWidth(0)
        self._splitter.setChildrenCollapsible(False)
        self._sidebar.setVisible(True)
        width = min(
            self._saved_sidebar_width,
            max(1, total - self._details.minimumWidth()),
        )
        self._splitter.setSizes([width, max(0, total - width)])
        self._notify_sidebar_visibility()

    def _on_splitter_moved(self, pos: int = 0, _index: int = 0) -> None:
        sizes = self._splitter.sizes()
        if not sizes:
            return
        if sizes[0] > LIST_SIDEBAR_MAX_WIDTH:
            total = sum(sizes)
            self._set_sidebar_drag_sizes([
                LIST_SIDEBAR_MAX_WIDTH, max(0, total - LIST_SIDEBAR_MAX_WIDTH),
            ])
            sizes = self._splitter.sizes()
        sidebar_width = sizes[0]
        if self._sidebar_dragging:
            if self._sidebar_drag_applying:
                return
            self._apply_sidebar_drag_width(float(pos))
            return
        if sidebar_width <= LIST_SIDEBAR_COLLAPSE_WIDTH:
            self._collapse_sidebar(remember=False)
            return
        if sidebar_width > 0:
            self._saved_sidebar_width = normalize_sidebar_width(
                sidebar_width, default=self._saved_sidebar_width,
            )
            self._sidebar_collapsed = False
        self._notify_sidebar_visibility()

    def _apply_sidebar_drag_width(self, pointer_width: float) -> None:
        sizes = self._splitter.sizes()
        if not sizes:
            return
        if pointer_width <= LIST_SIDEBAR_COLLAPSE_WIDTH:
            if not self._sidebar_collapsed:
                total = sum(sizes)
                self._sidebar_collapsed = True
                self._splitter.setChildrenCollapsible(True)
                self._set_sidebar_drag_sizes([0, total])
                self._notify_sidebar_visibility()
            return
        target = int(round(min(
            LIST_SIDEBAR_MAX_WIDTH,
            max(LIST_SIDEBAR_MIN_WIDTH, pointer_width),
        )))
        sidebar_width = sizes[0]
        was_collapsed = self._sidebar_collapsed
        if was_collapsed:
            self._sidebar_collapsed = False
        if pointer_width <= LIST_SIDEBAR_MIN_WIDTH:
            if was_collapsed or abs(sidebar_width - target) > 2:
                adjusted = list(sizes)
                delta = target - adjusted[0]
                adjusted[0] = target
                adjusted[1] = max(0, adjusted[1] - delta)
                self._set_sidebar_drag_sizes(adjusted)
            self._saved_sidebar_width = LIST_SIDEBAR_MIN_WIDTH
            self._notify_sidebar_visibility()
            return
        if was_collapsed or abs(sidebar_width - target) > 2:
            adjusted = list(sizes)
            delta = target - adjusted[0]
            adjusted[0] = target
            adjusted[1] = max(0, adjusted[1] - delta)
            self._set_sidebar_drag_sizes(adjusted)
            sizes = self._splitter.sizes()
            sidebar_width = sizes[0]
        if sidebar_width > 0:
            self._saved_sidebar_width = normalize_sidebar_width(
                sidebar_width, default=self._saved_sidebar_width,
            )
        self._notify_sidebar_visibility()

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
        if self._sidebar_collapsed != collapsed_target or abs(current_width - target) > 2:
            self._apply_sidebar_drag_width(pointer_width)

    def _finish_sidebar_drag(self) -> None:
        self._sidebar_dragging = False
        self._sidebar_drag_timer.stop()
        self._sidebar_handle.setCursor(Qt.CursorShape.ArrowCursor)
        if self._sidebar.isHidden():
            self._sidebar_collapsed = True
            return
        sizes = self._splitter.sizes()
        if not sizes:
            return
        sidebar_width = sizes[0]
        if self._sidebar_collapsed:
            self._splitter.setChildrenCollapsible(True)
            self._splitter.setSizes([0, max(sum(sizes), self._splitter.width())])
            self._sidebar.setVisible(False)
            self._notify_sidebar_visibility()
            return
        if sidebar_width <= LIST_SIDEBAR_COLLAPSE_WIDTH:
            self._splitter.setChildrenCollapsible(True)
            self._splitter.setSizes([0, max(sum(sizes), self._splitter.width())])
            self._sidebar.setVisible(False)
            self._notify_sidebar_visibility()
            return
        self._splitter.setChildrenCollapsible(False)
        if sidebar_width < LIST_SIDEBAR_MIN_WIDTH:
            total = sum(sizes)
            self._splitter.setSizes([
                LIST_SIDEBAR_MIN_WIDTH,
                max(0, total - LIST_SIDEBAR_MIN_WIDTH),
            ])
            self._saved_sidebar_width = LIST_SIDEBAR_MIN_WIDTH
            self._notify_sidebar_visibility()

    def _update_details(self) -> None:
        self._preview_document = self._records.get(self._selected_id())
        has_document = self._preview_document is not None
        if self._header.isHidden() == has_document:
            self._header.setVisible(has_document)
        if self._open_button.isEnabled() != has_document:
            self._open_button.setEnabled(has_document)
        if self._more_button.isEnabled() != has_document:
            self._more_button.setEnabled(has_document)
        self._position_open_button(self._details.width())
        self._update_metadata_text()
        if self.isVisible():
            self._preview.set_document(self._preview_document)

    def _update_metadata_text(self) -> None:
        document = self._preview_document
        language = current_language()
        key = (document.document_id, document.title, document.updated_at, language) if document else None
        if key != self._metadata_key:
            self._metadata_key = key
            if document is None:
                self._updated_date = ""
                texts = ("", "")
            else:
                date_key = (document.updated_at, language)
                date = self._date_cache.get(date_key)
                if date is None:
                    date = self._format_date(document.updated_at)
                    self._date_cache[date_key] = date
                self._updated_date = date
                texts = (
                    document.title,
                    t("canvas.library.updated", date=date),
                )
            for label, text in zip((self._detail_title, self._updated), texts):
                label.setAccessibleName(text)
                label.setToolTip(escape(text))
        self._elide_label(self._detail_title, self._detail_title.width())
        self._elide_label(self._updated, self._updated.width())

    def _elide_label(self, label: QLabel, width: int) -> None:
        metrics = label.fontMetrics()
        text = label.accessibleName()
        if label is self._updated and metrics.horizontalAdvance(text) > width:
            text = self._updated_date
        label.setText(metrics.elidedText(text, Qt.TextElideMode.ElideRight, width))

    def _show_more_menu(self) -> None:
        position = self._more_button.mapToGlobal(QPoint(self._more_button.width(), self._more_button.height()))
        position.setX(position.x() - self._more_menu.sizeHint().width())
        self._more_menu.popup(position)

    def _selected_id(self) -> str | None:
        item = self._documents.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _create_document(self) -> None:
        document = self._store.create(t("canvas.untitled"))
        with QSignalBlocker(self._search):
            self._search.clear()
        self._adjust_search_margin("")
        self._refresh(document.document_id)
        self._open_document(document)

    def _open_selected(self) -> None:
        document_id = self._selected_id()
        editor = self._editors.get(document_id)
        if editor is not None:
            self._show_embedded_editor(editor)
            return
        document = self._store.load(document_id) if document_id else None
        if document is not None:
            self._open_document(document)

    def open_document(self, document_id: str) -> bool:
        """Select and open a document linked from another Nemo surface."""
        try:
            document = self._store.load(document_id)
        except (OSError, ValueError):
            return False
        if document is None:
            return False
        with QSignalBlocker(self._search):
            self._search.clear()
        self._adjust_search_margin("")
        self._refresh(document_id)
        self._open_document(document)
        return True

    def _open_document(self, document: CanvasDocument) -> None:
        editor = self._editors.get(document.document_id)
        if editor is None:
            from app.ui.canvas_window import CanvasWindow

            editor = CanvasWindow(
                document=document,
                store=self._store,
                dist_dir=self._dist_dir,
                llm_gateway=self._llm_gateway,
                parent=self._pages,
                embedded=True,
            )
            self._editors[document.document_id] = editor
            self._pages.addWidget(editor)
            editor.backRequested.connect(self.show_library)
            if editor._bridge is not None:
                editor._bridge.documentSaved.connect(
                    lambda: self._refresh(self._selected_id())
                )
            editor.thumbnailSaved.connect(self._refresh_preview)
            editor.templateDocumentCreated.connect(self.open_document)

            def forget_editor():
                self._cancel_editor_shutdown(document.document_id)
                if self._editors.get(document.document_id) is editor:
                    self._editors.pop(document.document_id)

            editor.destroyed.connect(forget_editor)
        self._show_embedded_editor(editor)

    def _show_embedded_editor(self, editor: CanvasWindow) -> None:
        document_id = self._editor_id(editor)
        if document_id is not None:
            self._cancel_editor_shutdown(document_id)
        self._pages.setCurrentWidget(editor)
        self._notify_sidebar_visibility()
        self.currentEditorChanged.emit(editor)

    def _editor_id(self, editor: CanvasWindow) -> str | None:
        for document_id, current in self._editors.items():
            if current is editor:
                return document_id
        return None

    def _cancel_editor_shutdown(self, document_id: str) -> None:
        timer = self._editor_shutdown_timers.pop(document_id, None)
        if timer is None:
            return
        timer.stop()
        timer.deleteLater()

    def _schedule_editor_shutdown(self, editor: CanvasWindow) -> None:
        document_id = self._editor_id(editor)
        if document_id is None:
            return
        sequence = self._editor_shutdown_sequences.get(document_id, 0) + 1
        self._cancel_editor_shutdown(document_id)
        self._editor_shutdown_sequences[document_id] = sequence
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(
            lambda document_id=document_id, editor=editor, sequence=sequence: (
                self._shutdown_editor_after_idle(document_id, editor, sequence)
            )
        )
        self._editor_shutdown_timers[document_id] = timer
        timer.start(_CANVAS_EDITOR_IDLE_TIMEOUT_MS)

    def _shutdown_editor_after_idle(
        self,
        document_id: str,
        editor: CanvasWindow | None = None,
        sequence: int | None = None,
    ) -> None:
        timer = self._editor_shutdown_timers.get(document_id)
        if sequence is not None and self._editor_shutdown_sequences.get(document_id) != sequence:
            return
        if editor is not None and self._editors.get(document_id) is not editor:
            return
        if timer is None:
            return
        self._editor_shutdown_timers.pop(document_id, None)
        timer.stop()
        timer.deleteLater()
        current = self._editors.get(document_id)
        if editor is not None and current is not editor:
            return
        if current is None or self._pages.currentWidget() is current:
            return
        bridge = getattr(current, "_bridge", None)
        if bridge is not None and not bridge.flush():
            self._schedule_editor_shutdown(current)
            return
        try:
            closed = current.close()
        except RuntimeError:
            self._forget_editor_reference(document_id, current)
            return
        if not closed:
            self._schedule_editor_shutdown(current)
            return
        self._forget_editor_reference(document_id, current)

    def _forget_editor_reference(self, document_id: str, editor: CanvasWindow) -> None:
        if self._editors.get(document_id) is editor:
            self._editors.pop(document_id, None)
        if not isinstance(editor, QWidget):
            return
        try:
            if self._pages.indexOf(editor) >= 0:
                self._pages.removeWidget(editor)
        except RuntimeError:
            pass

    def current_editor(self):
        widget = self._pages.currentWidget()
        if widget is None or widget is self._splitter:
            return None
        return widget

    @staticmethod
    def _show_editor(editor: CanvasWindow) -> None:
        if editor.isMinimized() and editor.isMaximized() and QApplication.platformName() == "windows":
            normal_geometry = editor.normalGeometry()
            editor.hide()
            editor.setWindowState(Qt.WindowState.WindowNoState)
            editor.setGeometry(normal_geometry)
            editor.show()
            editor.showMaximized()
        elif editor.isMinimized():
            editor.setWindowState(editor.windowState() & ~Qt.WindowState.WindowMinimized)
        editor.show()
        editor.raise_()
        editor.activateWindow()

    def show_library(self) -> None:
        current = self._pages.currentWidget()
        was_editor = current is not self._splitter
        self._pages.setCurrentWidget(self._splitter)
        self._update_details()
        self._notify_sidebar_visibility()
        if was_editor and current is not None:
            self._schedule_editor_shutdown(current)
            self.currentEditorChanged.emit(None)

    def _rename_selected(self) -> None:
        document_id = self._selected_id()
        document = self._store.get(document_id) if document_id else None
        if document is None:
            return
        title, accepted = QInputDialog.getText(
            self,
            t("canvas.dialog.renameTitle"),
            t("canvas.dialog.renameLabel"),
            text=document.title,
        )
        if accepted:
            editor = self._editors.get(document_id)
            if editor is not None and editor._bridge is not None and not editor._bridge.flush():
                return
            try:
                renamed = self._store.rename(document_id, title)
            except (TypeError, ValueError) as exc:
                show_message(
                    self,
                    t("canvas.error.renameTitle"),
                    t("canvas.error.renameInvalid"),
                    icon=QMessageBox.Icon.Warning,
                )
                return
            if editor is not None:
                if editor._document is not None:
                    editor._document.title = renamed.title
                editor.setWindowTitle(renamed.title)
            self._refresh(document_id)

    def _delete_selected(self) -> None:
        document_id = self._selected_id()
        document = self._store.get(document_id) if document_id else None
        if document is None:
            return
        confirmed = ask_confirmation(
            self,
            t("canvas.dialog.deleteTitle"),
            t("common.purge_confirm", title=document.title),
            confirm_text=t("common.purge"),
            destructive=True,
        )
        if not confirmed:
            return
        editor = self._editors.get(document_id)
        self._cancel_editor_shutdown(document_id)
        if editor is not None and not editor.close():
            return
        if editor is not None:
            self._forget_editor_reference(document_id, editor)
        else:
            self._editors.pop(document_id, None)
        self._store.delete(document_id)
        self._refresh()

    def _refresh_preview(self, document_id: str) -> None:
        if self.isVisible() and document_id == self._selected_id():
            self._preview.set_document(self._preview_document)

    def close_editors(self) -> bool:
        for document_id in tuple(self._editor_shutdown_timers):
            self._cancel_editor_shutdown(document_id)
        for document_id, editor in tuple(self._editors.items()):
            try:
                closed = editor.close()
            except RuntimeError:
                closed = True
            if not closed:
                return False
            self._forget_editor_reference(document_id, editor)
        return True
