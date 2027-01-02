"""笔记回收站设置页 — 查看 / 恢复 / 彻底删除已软删除的笔记与便签。

笔记/便签删除默认移入回收站（is_deleted=1）而非物理删除：从笔记列表移除但数据
保留，在此页可恢复回列表，或确认后彻底删除。恢复 / 删除后通过 on_changed 回调让
笔记面板列表同步。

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

from app.storage.note_manager import NoteManager
from app.i18n import t
from app.ui.components.elided_label import ElidedLabel
from app.ui.message_boxes import ask_confirmation


class TrashPage(QWidget):
    """笔记回收站列表，支持恢复、彻底删除与清空。"""

    _INITIAL_ROWS = 2
    _ROW_BATCH_SIZE = 12
    _ROW_TIME_BUDGET_MS = 5
    _ESTIMATED_ROW_HEIGHT = 38

    def __init__(self, note_mgr: NoteManager, on_changed: Callable | None = None, parent=None):
        super().__init__(parent)
        self._mgr = note_mgr
        self._on_changed = on_changed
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
        header.addWidget(StrongBodyLabel(t("settings.trash.title"), self))
        header.addStretch()
        self._purge_all_btn = PushButton(FluentIcon.BROOM, t("settings.trash.purge_all"), self)
        self._purge_all_btn.clicked.connect(self._purge_all)
        header.addWidget(self._purge_all_btn)
        layout.addLayout(header)

        hint = BodyLabel(t("settings.trash.hint"), self)
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self._empty = BodyLabel(t("settings.trash.empty"), self)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._empty, 1)

        self._list = ListWidget(self)
        layout.addWidget(self._list, 1)

    def reload(self):
        """从管理器重新拉取回收站列表并增量渲染。"""
        self._row_timer.stop()
        self._pending_rows = []
        self._list.clear()
        trash = self._mgr.get_trash()
        self._empty.setVisible(not trash)
        self._list.setVisible(bool(trash))
        self._purge_all_btn.setEnabled(bool(trash))
        if not trash:
            return
        for note in trash:
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, self._row_height))
            self._list.addItem(item)
            self._pending_rows.append((item, note))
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
            item, note = self._pending_rows.pop(0)
            self._add_row(note, item)
            added += 1
            if not initial and elapsed.elapsed() >= self._ROW_TIME_BUDGET_MS:
                break
        if self._pending_rows and self.isVisible():
            self._row_timer.start()

    def _add_row(self, note, item: QListWidgetItem | None = None):
        if item is None:
            item = QListWidgetItem()
            self._list.addItem(item)
        widget = self._make_row(note)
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

    def _make_row(self, note) -> QWidget:
        row = QWidget(self)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)

        tag = t("settings.trash.tag_sticky") if note.note_type == "sticky" else t("settings.trash.tag_note")
        title = note.title or t("common.untitled")
        label = ElidedLabel(t("settings.trash.row", title=title, tag=tag), row)
        label.setToolTip(title)
        layout.addWidget(label, 1)

        restore_btn = TransparentToolButton(FluentIcon.RETURN, row)
        restore_btn.setToolTip(t("settings.trash.restore_tip"))
        restore_btn.clicked.connect(lambda: self._restore(note.id))
        layout.addWidget(restore_btn)

        delete_btn = TransparentToolButton(FluentIcon.DELETE, row)
        delete_btn.setToolTip(t("common.purge"))
        delete_btn.clicked.connect(lambda: self._purge(note.id, title))
        layout.addWidget(delete_btn)

        return row

    def _restore(self, note_id):
        self._mgr.restore(note_id)
        self.reload()
        if self._on_changed:
            self._on_changed()

    def _purge(self, note_id, title: str):
        if not ask_confirmation(
            self,
            t("common.purge"),
            t("common.purge_confirm", title=title),
            confirm_text=t("common.purge"),
            destructive=True,
        ):
            return
        self._mgr.purge(note_id)
        self.reload()
        if self._on_changed:
            self._on_changed()

    def _purge_all(self):
        tc = self._mgr.trash_count()
        if tc == 0:
            return
        if not ask_confirmation(
            self,
            t("settings.trash.purge_all"),
            t("settings.trash.purge_all_confirm", n=tc),
            confirm_text=t("common.purge"),
            destructive=True,
        ):
            return
        self._mgr.purge_all()
        self.reload()
        if self._on_changed:
            self._on_changed()
