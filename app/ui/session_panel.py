from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QListWidgetItem,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CaptionLabel,
    FluentIcon,
    LineEdit,
    ListWidget,
    PrimaryPushButton,
    SearchLineEdit,
    SegmentedWidget,
    TransparentToolButton,
    ToolTipFilter,
    ToolTipPosition,
    MessageBox,
)
from app.ui.components.context_menu import ContextMenu
from app.ui.sidebar_metrics import LIST_SIDEBAR_MAX_WIDTH
from app.i18n import t

from app.models.session import (
    SOURCE_MANUAL,
    SOURCE_READING,
)
from app.storage.session_manager import SessionSummary


class SessionPanel(QFrame):
    """Left sidebar – session list with Fluent Design components."""

    session_selected = pyqtSignal(str)
    session_create_requested = pyqtSignal(str)  # 当前 tab 的来源（manual / reading）
    session_delete_requested = pyqtSignal(str)
    session_rename_requested = pyqtSignal(str, str)
    session_settings_requested = pyqtSignal(str)
    session_pin_requested = pyqtSignal(str, bool)   # sid, pinned
    session_reorder_requested = pyqtSignal(list)    # ordered list[str] of pinned ids
    session_activate_reading_requested = pyqtSignal(str)  # 设为连续阅读目标

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sessionPanel")
        self.setMinimumWidth(0)
        self.setMaximumWidth(LIST_SIDEBAR_MAX_WIDTH)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self._sessions: list[SessionSummary] = []
        self._search_keyword = ""
        self._current_tab = SOURCE_MANUAL  # 当前 Tab 过滤的来源
        self._active_reading_id = ""       # 激活中的阅读会话 id（● 标记）
        self._build()

        from app.config.config import cfg
        from app.ui.components.font_delegate import FontAwareListDelegate
        self._list.setItemDelegate(FontAwareListDelegate(self._list))
        self._apply_font_size()
        cfg.navigationFontSize.valueChanged.connect(self._apply_font_size)

    def _apply_font_size(self, _value=None):
        from app.config.config import cfg
        size = cfg.get(cfg.navigationFontSize)
        font = QFont(QApplication.font())
        font.setPixelSize(size)
        self._list.setFont(font)

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 0, 8, 8)
        layout.setSpacing(8)

        # header row
        header = QHBoxLayout()
        header.setSpacing(6)
        title = CaptionLabel(t("session.title"))
        title.setObjectName("panelTitle")
        title.setFont(QApplication.font())
        header.addWidget(title)

        self._search = SearchLineEdit(self)
        self._search.setObjectName("sessionPanelSearch")
        self._search.setPlaceholderText(t("titlebar.searchSessions"))
        self._search.setAccessibleName(t("titlebar.searchSessions"))
        self._search.setFixedHeight(28)
        self._search.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._apply_search_from_field)
        self._search.textChanged.connect(lambda _text: self._search_timer.start())
        self._search.searchSignal.connect(lambda text: self._apply_search_now(text))
        self._search.clearSignal.connect(lambda: self._apply_search_now(""))
        header.addWidget(self._search, 1)

        new_btn = TransparentToolButton(FluentIcon.ADD)
        new_btn.setFixedSize(30, 30)
        new_btn.setToolTip(t("session.new"))
        new_btn.installEventFilter(
            ToolTipFilter(new_btn, showDelay=400, position=ToolTipPosition.BOTTOM)
        )
        new_btn.clicked.connect(
            lambda: self.session_create_requested.emit(self._current_tab)
        )
        header.addWidget(new_btn)
        layout.addLayout(header)

        # 来源 Tab：我的会话（手动） / 划词速记（划词气泡续聊）
        self._pivot = SegmentedWidget()
        self._pivot.setFont(QApplication.font())
        self._pivot.addItem(SOURCE_MANUAL, t("session.tab.mine"))
        self._pivot.addItem(SOURCE_READING, t("session.tab.quick"))
        self._pivot.setCurrentItem(SOURCE_MANUAL)
        self._pivot.currentItemChanged.connect(self._on_tab_changed)
        layout.addWidget(self._pivot)

        # list – Fluent ListWidget with drag-drop for reordering
        self._list = ListWidget()
        self._list.setObjectName("sessionList")
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._list.currentItemChanged.connect(self._on_change)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._context_menu)
        self._list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self._list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._list.model().rowsMoved.connect(self._on_rows_moved)
        layout.addWidget(self._list)

    # ------------------------------------------------------------------ search
    def _apply_search_from_field(self) -> None:
        self._apply_search_now(self._search.text())

    def _apply_search_now(self, text: str) -> None:
        self._search_timer.stop()
        self.apply_search(text.strip())

    def apply_search(self, keyword: str):
        self._search_keyword = keyword
        self._reload_list()

    def _on_tab_changed(self, key: str):
        """切换来源 Tab：仅改变过滤的来源，重渲染列表。"""
        self._current_tab = key
        self._reload_list()

    def _visible_sessions(self) -> list[SessionSummary]:
        """当前 Tab 来源 + 搜索关键字过滤后的会话。"""
        kw = self._search_keyword.lower()
        result = []
        for s in self._sessions:
            if s.source != self._current_tab:
                continue
            if kw and kw not in s.title.lower():
                continue
            result.append(s)
        return result

    def _reload_list(self):
        """Reload list applying current tab + search filter, preserving selection."""
        current_id = ""
        cur = self._list.currentItem()
        if cur:
            current_id = cur.data(Qt.ItemDataRole.UserRole)

        self._list.blockSignals(True)
        self._list.clear()
        for s in self._visible_sessions():
            item = self._make_item(s)
            self._list.addItem(item)
            if s.id == current_id:
                self._list.setCurrentItem(item)
        self._list.blockSignals(False)

    # ------------------------------------------------------------------ data
    def load(self, sessions: list[SessionSummary], selected_id: str = ""):
        self._sessions = sessions
        # 若选中的会话属于另一个 Tab，自动切到它所在的 Tab
        if selected_id:
            sel = next((s for s in sessions if s.id == selected_id), None)
            if sel is not None and sel.source != self._current_tab:
                self._current_tab = sel.source
                self._pivot.setCurrentItem(sel.source)

        self._list.blockSignals(True)
        self._list.clear()
        for s in self._visible_sessions():
            item = self._make_item(s)
            self._list.addItem(item)
            if s.id == selected_id:
                self._list.setCurrentItem(item)
        self._list.blockSignals(False)

    def _make_item(self, s: SessionSummary) -> QListWidgetItem:
        title = self._short(s.title)
        if s.pinned:
            title = f"📌 {title}"
        # 阅读会话：激活中的前面加 ● 标记（连续解释的当前接续目标）。
        if s.source == SOURCE_READING and s.id == self._active_reading_id:
            title = f"● {title}"
        item = QListWidgetItem(title)
        item.setData(Qt.ItemDataRole.UserRole, s.id)
        item.setData(Qt.ItemDataRole.UserRole + 1, s.pinned)
        item.setToolTip(s.title)
        return item

    def set_active_reading(self, sid: str):
        """更新激活的阅读会话 id 并重渲染列表（刷新 ● 标记）。"""
        self._active_reading_id = sid or ""
        self._reload_list()

    def update_title(self, session_id: str, title: str):
        for i in range(self._list.count()):
            item = self._list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == session_id:
                pinned = item.data(Qt.ItemDataRole.UserRole + 1)
                display = self._short(title)
                if pinned:
                    display = f"📌 {display}"
                if session_id == self._active_reading_id:
                    display = f"● {display}"
                item.setText(display)
                item.setToolTip(title)
                break

    def select(self, session_id: str):
        self._list.blockSignals(True)
        for i in range(self._list.count()):
            item = self._list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == session_id:
                self._list.setCurrentItem(item)
                break
        self._list.blockSignals(False)

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _short(title: str) -> str:
        return title[:20] + "…" if len(title) > 20 else title

    def _on_change(self, current, _previous):
        if current:
            self.session_selected.emit(current.data(Qt.ItemDataRole.UserRole))

    def _on_rows_moved(self, *_):
        """Emit new order of all sessions after drag-drop reorder."""
        ordered_ids = []
        for i in range(self._list.count()):
            item = self._list.item(i)
            sid = item.data(Qt.ItemDataRole.UserRole)
            pinned = item.data(Qt.ItemDataRole.UserRole + 1)
            if pinned:
                ordered_ids.append(sid)
        if ordered_ids:
            self.session_reorder_requested.emit(ordered_ids)

    def _context_menu(self, pos):
        item = self._list.itemAt(pos)
        if not item:
            return
        sid = item.data(Qt.ItemDataRole.UserRole)
        pinned = item.data(Qt.ItemDataRole.UserRole + 1)

        menu = ContextMenu(parent=self)

        # 阅读会话：可设为「连续阅读」激活目标（已激活的不再重复显示）。
        source = next(
            (s.source for s in self._sessions if s.id == sid), None
        )
        if source == SOURCE_READING and sid != self._active_reading_id:
            menu.addAction(Action(
                FluentIcon.PLAY, t("session.menu.setReading"),
                triggered=lambda: self.session_activate_reading_requested.emit(sid),
            ))
            menu.addSeparator()

        pin_icon = FluentIcon.UNPIN if pinned else FluentIcon.PIN
        pin_text = t("session.menu.unpin") if pinned else t("session.menu.pin")
        menu.addAction(Action(pin_icon, pin_text,
                              triggered=lambda: self.session_pin_requested.emit(sid, not pinned)))

        menu.addAction(Action(FluentIcon.SETTING, t("session.menu.settings"),
                              triggered=lambda: self.session_settings_requested.emit(sid)))
        menu.addSeparator()

        menu.addAction(Action(FluentIcon.EDIT, t("session.menu.rename"),
                              triggered=lambda: self._do_rename(sid, item)))

        menu.addAction(Action(FluentIcon.DELETE, t("session.menu.delete"),
                              triggered=lambda: self.session_delete_requested.emit(sid)))

        menu.exec(self._list.mapToGlobal(pos))

    def _do_rename(self, sid: str, item: QListWidgetItem):
        from qfluentwidgets import MessageBoxBase, SubtitleLabel, LineEdit

        class RenameBox(MessageBoxBase):
            def __init__(self, title: str, parent=None):
                super().__init__(parent)
                self.titleLabel = SubtitleLabel(t("session.rename.title"))
                self.viewLayout.addWidget(self.titleLabel)
                self.lineEdit = LineEdit()
                self.lineEdit.setText(title)
                self.lineEdit.selectAll()
                self.viewLayout.addWidget(self.lineEdit)
                self.yesButton.setText(t("common.ok"))
                self.cancelButton.setText(t("common.cancel"))

        box = RenameBox(item.toolTip(), self.window())
        if box.exec():
            text = box.lineEdit.text().strip()
            if text:
                self.session_rename_requested.emit(sid, text)
