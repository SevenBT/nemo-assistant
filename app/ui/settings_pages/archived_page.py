"""归档会话设置页 — 查看 / 恢复 / 彻底删除已归档（软删除）的会话。

删除会话默认归档而非物理删除：从会话列表移除但数据保留，在此页可恢复回
列表，或确认后彻底删除。恢复 / 删除后通过 on_changed 回调让主窗列表同步。

确认对话框用标准 QMessageBox（不用 qfluentwidgets 的 MessageBox）：本页嵌在
SettingsWindow 的 QStackedWidget 中，MaskDialogBase 要求 parent 为顶层窗口，
嵌入式面板里连续弹出会卡死（见 CLAUDE.md 经验）。
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QElapsedTimer, QSize, Qt, QTimer
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    ListWidget,
    PushButton,
    StrongBodyLabel,
    TransparentToolButton,
    FluentIcon,
)

from app.models.session import SOURCE_READING
from app.i18n import t
from app.ui.components.elided_label import ElidedLabel
from app.ui.message_boxes import ask_confirmation


class ArchivedPage(QWidget):
    """已归档会话列表，支持恢复与彻底删除。"""

    _INITIAL_ROWS = 2
    _ROW_BATCH_SIZE = 12
    _ROW_TIME_BUDGET_MS = 5
    _ESTIMATED_ROW_HEIGHT = 38

    def __init__(self, session_mgr, on_changed: Callable | None = None, parent=None,
                 on_session_deleted: Callable[[str], None] | None = None):
        super().__init__(parent)
        self._sessions = session_mgr
        self._on_changed = on_changed
        self._on_session_deleted = on_session_deleted
        self._pending_rows: list[tuple[QListWidgetItem, object]] = []
        self._row_height = self._ESTIMATED_ROW_HEIGHT
        self._row_timer = QTimer(self)
        self._row_timer.setSingleShot(True)
        self._row_timer.setInterval(1)
        self._row_timer.timeout.connect(self._add_next_rows)
        self._build()
        self.reload()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.addWidget(StrongBodyLabel(t("settings.archived.title"), self))
        header.addStretch()
        layout.addLayout(header)

        hint = BodyLabel(t("settings.archived.hint"), self)
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self._empty = BodyLabel(t("settings.archived.empty"), self)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._empty, 1)

        self._list = ListWidget(self)
        layout.addWidget(self._list, 1)

    def reload(self):
        """从管理器重新拉取归档列表并增量渲染。"""
        self._row_timer.stop()
        self._pending_rows = []
        self._list.clear()
        if hasattr(self._sessions, "get_archived_session_summaries"):
            archived = self._sessions.get_archived_session_summaries()
        else:
            archived = self._sessions.get_archived_sessions()
        self._empty.setVisible(not archived)
        self._list.setVisible(bool(archived))
        if not archived:
            return
        for session in archived:
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, self._row_height))
            self._list.addItem(item)
            self._pending_rows.append((item, session))
        self._add_next_rows(initial=True)

    def _add_next_rows(self, *, initial: bool = False) -> None:
        if not self._pending_rows:
            self._row_timer.stop()
            return
        limit = self._INITIAL_ROWS if initial else self._ROW_BATCH_SIZE
        elapsed = QElapsedTimer()
        elapsed.start()
        added = 0
        while self._pending_rows and added < limit:
            item, session = self._pending_rows.pop(0)
            self._add_row(session, item)
            added += 1
            if not initial and elapsed.elapsed() >= self._ROW_TIME_BUDGET_MS:
                break
        if self._pending_rows and self.isVisible():
            self._row_timer.start()

    def _add_row(self, session, item: QListWidgetItem | None = None):
        if item is None:
            item = QListWidgetItem()
            self._list.addItem(item)
        widget = self._make_row(session)
        height = widget.sizeHint().height()
        if height > 0:
            self._row_height = height
        item.setSizeHint(QSize(0, height))
        self._list.setItemWidget(item, widget)

    def showEvent(self, event):
        super().showEvent(event)
        if self._pending_rows and not self._row_timer.isActive():
            self._row_timer.start()

    def hideEvent(self, event):
        self._row_timer.stop()
        super().hideEvent(event)

    def _make_row(self, session) -> QWidget:
        row = QWidget(self)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)

        tag = t("settings.archived.tag_reading") if session.source == SOURCE_READING else t("settings.archived.tag_session")
        title = session.title or t("common.untitled")
        label = ElidedLabel(t("settings.archived.row", title=title, tag=tag), row)
        label.setToolTip(title)
        layout.addWidget(label, 1)

        restore_btn = TransparentToolButton(FluentIcon.RETURN, row)
        restore_btn.setToolTip(t("settings.archived.restore_tip"))
        restore_btn.clicked.connect(lambda: self._restore(session.id))
        layout.addWidget(restore_btn)

        delete_btn = TransparentToolButton(FluentIcon.DELETE, row)
        delete_btn.setToolTip(t("common.purge"))
        delete_btn.clicked.connect(lambda: self._purge(session.id, title))
        layout.addWidget(delete_btn)

        return row

    def _restore(self, sid: str):
        self._sessions.unarchive(sid)
        self.reload()
        if self._on_changed:
            self._on_changed()

    def _purge(self, sid: str, title: str):
        if not ask_confirmation(
            self,
            t("common.purge"),
            t("common.purge_confirm", title=title),
            confirm_text=t("common.purge"),
            destructive=True,
        ):
            return
        self._sessions.delete(sid)
        if self._on_session_deleted:
            self._on_session_deleted(sid)
        self.reload()
        if self._on_changed:
            self._on_changed()
