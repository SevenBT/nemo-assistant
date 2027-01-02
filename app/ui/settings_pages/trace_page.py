"""Runtime history, usage, provider-reported charges and diagnostic export."""

from __future__ import annotations

import json
from pathlib import Path
from collections.abc import Callable

from PyQt6.QtCore import QElapsedTimer, QEvent, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import (
    QBoxLayout, QDialog, QDialogButtonBox, QFileDialog, QMessageBox, QPlainTextEdit,
    QHBoxLayout,
    QListWidgetItem,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets.common.color import autoFallbackThemeColor
from qfluentwidgets.common.style_sheet import isDarkTheme
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    InfoBadge,
    ListWidget,
    SegmentedWidget,
    SimpleCardWidget,
    SingleDirectionScrollArea,
    StrongBodyLabel,
    PushButton,
    FluentIcon,
    HyperlinkButton,
    setFont,
)
from app.ui.components.elided_label import ElidedLabel
from app.ui.message_boxes import show_message

from app.i18n import t
from app.ui.style import contrasting_text, get_current_theme, theme_text_color
from app.llm.billing import normalize_provider_cost, validate_billing_url

# 状态 → (i18n key, 主题语义色)。
# 文案存 key，在 _status_meta 运行时取（语言启动后才锁定）。
_STATUS = {
    "ok": ("settings.trace.status_ok", "success"),
    "error": ("settings.trace.status_error", "error"),
    "cancelled": ("settings.trace.status_cancelled", "text_muted"),
    "running": ("settings.trace.status_running", "accent"),
}

_MAX_TURNS = 100


def _status_meta(status: str) -> tuple[str, str]:
    entry = _STATUS.get(status)
    if entry is None:
        return (status or "?", get_current_theme()["text_muted"])
    return (t(entry[0]), get_current_theme()[entry[1]])


class TracePage(QWidget):
    """运行记录列表 + 单次运行的全链路回放。"""

    _LIST_WIDTH = 240
    _INITIAL_ROWS = 1
    _ROW_BATCH_SIZE = 12
    _ROW_TIME_BUDGET_MS = 5
    _ESTIMATED_ROW_HEIGHT = 56

    def __init__(self, trace_store=None, session_mgr=None, parent=None):
        super().__init__(parent)
        self._store = trace_store
        self._session_mgr = session_mgr
        self._traces: list[dict] = []
        self._vertical_layout: bool | None = None
        self._updating_layout = False
        self._pending_rows: list[tuple[QListWidgetItem, dict]] = []
        self._row_height = self._ESTIMATED_ROW_HEIGHT
        self._pending_detail = False
        self._row_timer = QTimer(self)
        self._row_timer.setSingleShot(True)
        self._row_timer.setInterval(1)
        self._row_timer.timeout.connect(self._add_next_rows)
        self._detail_timer = QTimer(self)
        self._detail_timer.setSingleShot(True)
        self._detail_timer.timeout.connect(self._load_selected_detail)
        self._build()
        self.reload()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.addWidget(StrongBodyLabel(t("settings.trace.title"), self))
        header.addStretch()
        self._export_btn = PushButton(FluentIcon.SAVE, t("settings.trace.export"), self)
        self._export_btn.clicked.connect(self._on_export)
        self._export_btn.setEnabled(False)
        header.addWidget(self._export_btn)
        self._refresh_btn = PushButton(FluentIcon.SYNC, t("settings.trace.refresh"), self)
        self._refresh_btn.clicked.connect(self.reload)
        header.addWidget(self._refresh_btn)
        layout.addLayout(header)

        hint = CaptionLabel(
            t("settings.trace.hint"), self
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self._empty = BodyLabel(t("settings.trace.empty"), self)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setWordWrap(True)
        layout.addWidget(self._empty, 1)

        self._body_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._body_layout.setSpacing(12)

        self._list = ListWidget(self)
        self._list.setFixedWidth(self._LIST_WIDTH)
        self._list.currentRowChanged.connect(self._on_select)
        self._body_layout.addWidget(self._list)

        self._detail = _TraceDetailView(self)
        self._detail.installEventFilter(self)
        self._body_layout.addWidget(self._detail, 1)

        self._body_container = QWidget(self)
        self._body_container.setLayout(self._body_layout)
        layout.addWidget(self._body_container, 1)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_responsive_layout()

    def eventFilter(self, watched, event) -> bool:
        if watched is self._detail and event.type() in (
            QEvent.Type.LayoutRequest, QEvent.Type.FontChange,
        ):
            self._update_responsive_layout()
        return super().eventFilter(watched, event)

    def _update_responsive_layout(self) -> None:
        """Keep list and detail readable when the page is narrower than both side by side."""
        if (
            self._updating_layout
            or not hasattr(self, "_body_layout")
            or not hasattr(self, "_body_container")
            or not hasattr(self, "_detail")
        ):
            return
        self._updating_layout = True
        try:
            margins = self._body_layout.contentsMargins()
            content_width = (
                self._body_container.width() - margins.left() - margins.right()
            )
            if content_width <= 0:
                return
            detail_width = max(0, self._detail.preferred_minimum_width())
            vertical = (
                content_width
                < self._LIST_WIDTH + self._body_layout.spacing() + detail_width
            )
            if vertical != self._vertical_layout:
                self._vertical_layout = vertical
                self._body_layout.setDirection(
                    QBoxLayout.Direction.TopToBottom if vertical
                    else QBoxLayout.Direction.LeftToRight
                )
                if vertical:
                    self._list.setMinimumWidth(0)
                    self._list.setMaximumWidth(16777215)
                else:
                    self._list.setFixedWidth(self._LIST_WIDTH)
                    self._list.setMinimumHeight(0)
                    self._list.setMaximumHeight(16777215)
            if vertical:
                usable_height = max(
                    0,
                    self._body_container.height() - margins.top() - margins.bottom(),
                )
                detail_height = max(
                    self._detail.minimumSizeHint().height(),
                    self._detail.minimum_layout_height(),
                )
                list_height = max(
                    60,
                    min(
                        128,
                        usable_height // 3 if usable_height > 0 else 108,
                        usable_height - detail_height - self._body_layout.spacing(),
                    ),
                )
                if self._list.height() != list_height:
                    self._list.setFixedHeight(list_height)
        finally:
            self._updating_layout = False

    def reload(self):
        """从 TraceStore 重新拉取最近的 Trace 列表并增量渲染。"""
        self._row_timer.stop()
        self._detail_timer.stop()
        self._pending_rows = []
        self._pending_detail = False
        self._list.clear()
        self._detail.clear()
        if self._store is None or not getattr(self._store, "enabled", False):
            self._traces = []
            self._set_empty(True, t("settings.trace.disabled"))
            return
        self._traces = self._store.list_traces(limit=_MAX_TURNS)
        self._set_empty(not self._traces)
        if not self._traces:
            return
        for trace in self._traces:
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, self._row_height))
            self._list.addItem(item)
            self._pending_rows.append((item, trace))
        self._add_next_rows(initial=True)
        self._list.setCurrentRow(0)

    def _add_next_rows(self, *, initial: bool = False) -> None:
        if not self._pending_rows:
            self._row_timer.stop()
            return
        limit = self._INITIAL_ROWS if initial else self._ROW_BATCH_SIZE
        elapsed = QElapsedTimer()
        elapsed.start()
        added = 0
        while self._pending_rows and added < limit:
            item, trace = self._pending_rows.pop(0)
            self._add_row(trace, item)
            added += 1
            if not initial and elapsed.elapsed() >= self._ROW_TIME_BUDGET_MS:
                break
        if self._pending_rows and self.isVisible():
            self._row_timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        if self._pending_rows and not self._row_timer.isActive():
            self._row_timer.start()
        if self._pending_detail and not self._detail_timer.isActive():
            self._detail_timer.start()

    def hideEvent(self, event):
        self._row_timer.stop()
        self._detail_timer.stop()
        super().hideEvent(event)

    def _set_empty(self, is_empty: bool, message: str = ""):
        self._empty.setText(message or t("settings.trace.empty"))
        self._empty.setVisible(is_empty)
        self._body_container.setVisible(not is_empty)

    def _add_row(self, trace: dict, item: QListWidgetItem | None = None):
        if item is None:
            item = QListWidgetItem()
            self._list.addItem(item)
        widget = _make_trace_row(trace, self)
        height = widget.sizeHint().height()
        if height > 0:
            self._row_height = height
        item.setSizeHint(QSize(0, height))
        self._list.setItemWidget(item, widget)

    def _on_select(self, index: int):
        if index < 0 or index >= len(self._traces):
            self._detail_timer.stop()
            self._pending_detail = False
            self._detail.clear()
            self._export_btn.setEnabled(False)
            return
        self._export_btn.setEnabled(True)
        trace_id = self._traces[index].get("trace_id")
        if not trace_id:
            self._detail_timer.stop()
            self._pending_detail = False
            return
        self._pending_detail = True
        if self.isVisible():
            self._detail_timer.start(0)

    def _load_selected_detail(self) -> None:
        if not self._pending_detail:
            return
        self._pending_detail = False
        index = self._list.currentRow()
        if index < 0 or index >= len(self._traces):
            return
        trace_id = self._traces[index].get("trace_id")
        if not trace_id:
            return
        data = self._store.get_trace(trace_id)
        if index != self._list.currentRow() or index >= len(self._traces):
            return
        self._detail.set_data(data)
        self._update_responsive_layout()

    def _on_export(self):
        from app.observability.diagnostics import build_diagnostic
        row = self._list.currentRow()
        if self._store is None or not (0 <= row < len(self._traces)):
            return
        data = self._store.get_trace(self._traces[row]["trace_id"])
        if data is None:
            return
        from app.ui.style import ThemedDialog
        dialog = ThemedDialog(self)
        dialog.setWindowTitle(t("settings.trace.export_preview"))
        dialog.resize(720, 520)
        layout = QVBoxLayout(dialog)
        hint = CaptionLabel(t("settings.trace.export_hint"), dialog)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        editor = QPlainTextEdit(dialog)
        editor.setPlainText(json.dumps(build_diagnostic(data), ensure_ascii=False, indent=2))
        layout.addWidget(editor)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel, dialog)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            payload = json.loads(editor.toPlainText())
            filename, _ = QFileDialog.getSaveFileName(self, t("settings.trace.export"), "diagnostic.json", "JSON (*.json)")
            if filename:
                Path(filename).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except (ValueError, OSError) as exc:
            show_message(
                self,
                t("settings.trace.export"),
                str(exc),
                icon=QMessageBox.Icon.Warning,
            )


# ── 列表行 ──────────────────────────────────────────────────────────────

def _make_trace_row(trace: dict, parent: QWidget) -> QWidget:
    row = QWidget(parent)
    col = QVBoxLayout(row)
    col.setContentsMargins(8, 6, 8, 6)
    col.setSpacing(3)

    top = QHBoxLayout()
    top.setSpacing(6)
    label, color = _status_meta(trace.get("status", ""))
    top.addWidget(_Dot(color, row))
    name = BodyLabel(label, row)
    top.addWidget(name)
    top.addStretch()
    col.addLayout(top)

    started = (trace.get("started_at") or "")[:19].replace("T", " ")
    meta_bits = [started]
    if trace.get("total_tokens"):
        meta_bits.append(f"{trace['total_tokens']} tok")
    if trace.get("duration_ms"):
        meta_bits.append(f"{trace['duration_ms'] / 1000:.1f}s")
    meta = ElidedLabel("  ·  ".join(meta_bits), row)
    setFont(meta, 12)
    meta.setStyleSheet(
        f"color: {theme_text_color('text_secondary', get_current_theme())};"
    )
    col.addWidget(meta)
    return row


class _Dot(QWidget):
    """状态色点。"""

    def __init__(self, color: str, parent=None):
        super().__init__(parent)
        self._color = color
        self.setFixedSize(10, 10)

    def paintEvent(self, _event):
        from PyQt6.QtGui import QPainter

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._color))
        p.drawEllipse(1, 1, 8, 8)


# ── 右侧详情：概览卡 + 分段切换 ──────────────────────────────────────────

class _AdaptiveSegmentedWidget(SegmentedWidget):
    """Segmented control that keeps full labels visible by wrapping to extra rows."""

    _ROW_GAP = 2

    def __init__(self, parent=None):
        super().__init__(parent)
        self._relayouting = False
        self._layout_height = 0
        # Items are positioned manually so narrow layouts can wrap instead of
        # clipping the trailing categories past the right edge.
        self.hBoxLayout.setEnabled(False)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setSizePolicy(policy)

    def insertItem(self, index: int, routeKey: str, text: str, onClick=None, icon=None):
        item = super().insertItem(index, routeKey, text, onClick, icon)
        if item is not None:
            self.hBoxLayout.removeWidget(item)
            item.installEventFilter(self)
            item.ensurePolished()
        self._relayout()
        return item

    def eventFilter(self, watched, event) -> bool:
        if watched in self.items.values() and event.type() in (
            QEvent.Type.FontChange, QEvent.Type.LayoutRequest, QEvent.Type.Resize,
        ):
            self._relayout()
        return super().eventFilter(watched, event)

    def setItemFontSize(self, size: int) -> None:
        super().setItemFontSize(size)
        self._relayout()

    def setCurrentItem(self, routeKey: str) -> None:
        if routeKey not in self.items or routeKey == self.currentRouteKey():
            return
        self._currentRouteKey = routeKey
        for key, item in self.items.items():
            item.setSelected(key == routeKey)
        self.update()
        self.currentItemChanged.emit(routeKey)

    def preferred_width(self) -> int:
        total = 0
        for item in self.items.values():
            item.ensurePolished()
            total += max(1, item.sizeHint().width())
        return total

    def _item_hints(self) -> list[tuple[QWidget, int, int]]:
        hints = []
        for item in self.items.values():
            item.ensurePolished()
            hint = item.sizeHint()
            hints.append((item, max(1, hint.width()), max(1, hint.height())))
        return hints

    def _rows(self, hints, width: int):
        rows: list[list[tuple[QWidget, int, int]]] = []
        row: list[tuple[QWidget, int, int]] = []
        row_width = 0
        for entry in hints:
            _item, item_width, _height = entry
            if row and row_width + item_width > width:
                rows.append(row)
                row = []
                row_width = 0
            row.append(entry)
            row_width += item_width
        if row:
            rows.append(row)
        return rows

    def sizeHint(self) -> QSize:
        hints = self._item_hints()
        if not hints:
            return QSize(0, 0)
        width = sum(item_width for _, item_width, _ in hints)
        height = max(item_height for _, _, item_height in hints)
        return QSize(width, height)

    def minimumSizeHint(self) -> QSize:
        hints = self._item_hints()
        if not hints:
            return QSize(0, 0)
        return QSize(
            max(item_width for _, item_width, _ in hints),
            max(item_height for _, _, item_height in hints),
        )

    def _relayout(self) -> None:
        if self._relayouting:
            return
        self._relayouting = True
        try:
            hints = self._item_hints()
            if not hints:
                self._layout_height = 0
                return
            width = max(1, self.width())
            total_width = sum(item_width for _, item_width, _ in hints)
            if total_width <= width:
                count = len(hints)
                base, extra = divmod(width, count)
                row_height = max(height for _, _, height in hints)
                x = 0
                for index, (item, _item_width, _height) in enumerate(hints):
                    item_width = base + (1 if index < extra else 0)
                    item.setGeometry(x, 0, item_width, row_height)
                    x += item_width
                height = row_height
            else:
                rows = self._rows(hints, width)
                y = 0
                for row in rows:
                    row_height = max(height for _, _, height in row)
                    x = 0
                    for item, item_width, _height in row:
                        item.setGeometry(x, y, item_width, row_height)
                        x += item_width
                    y += row_height + self._ROW_GAP
                height = y - self._ROW_GAP
            if height != self._layout_height or self.height() != height:
                self._layout_height = height
                self.setFixedHeight(height)
                page = self.parentWidget()
                while page is not None and not hasattr(page, "_update_responsive_layout"):
                    page = page.parentWidget()
                if page is not None:
                    page._update_responsive_layout()
            self.update()
        finally:
            self._relayouting = False

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()

    def paintEvent(self, event) -> None:
        QWidget.paintEvent(self, event)
        item = self.currentItem()
        if item is None:
            return
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing)
        if isDarkTheme():
            painter.setPen(QColor(255, 255, 255, 14))
            painter.setBrush(QColor(255, 255, 255, 15))
        else:
            painter.setPen(QColor(0, 0, 0, 19))
            painter.setBrush(QColor(255, 255, 255, 179))
        geometry = item.geometry()
        painter.drawRoundedRect(
            QRectF(geometry.x() + 1, geometry.y() + 1, geometry.width() - 2, geometry.height() - 2),
            5, 5,
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(autoFallbackThemeColor(self.lightIndicatorColor, self.darkIndicatorColor))
        painter.drawRoundedRect(
            QRectF(
                geometry.x() + geometry.width() / 2 - 8,
                geometry.y() + geometry.height() - 3.5,
                16, 3,
            ),
            1.5, 1.5,
        )


class _TraceDetailView(QWidget):
    """单次运行详情：顶部概览卡，下方 SegmentedWidget 分页。"""

    _TABS = [
        ("llm", "settings.trace.tab_llm"),
        ("tools", "settings.trace.tab_tools"),
        ("security", "settings.trace.tab_security"),
        ("state", "settings.trace.tab_state"),
    ]
    _STACK_MIN_HEIGHT = 32

    def __init__(self, parent=None):
        super().__init__(parent)
        self._build()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        self._overview = _OverviewCard(self)
        layout.addWidget(self._overview)

        self._pivot = _AdaptiveSegmentedWidget(self)
        layout.addWidget(self._pivot)

        self._stack = QStackedWidget(self)
        self._stack.setMinimumHeight(self._STACK_MIN_HEIGHT)
        layout.addWidget(self._stack, 1)

        self._pages: dict[str, _CardListPage] = {}
        for key, text in self._TABS:
            page = _CardListPage(self)
            self._pages[key] = page
            self._stack.addWidget(page)
            self._pivot.addItem(key, t(text), lambda *_, k=key: self._show(k))

        self._placeholder = BodyLabel(t("settings.trace.placeholder"), self)
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setWordWrap(True)
        layout.addWidget(self._placeholder, 1)
        self.clear()

    def _show(self, key: str):
        self._stack.setCurrentWidget(self._pages[key])

    def clear(self):
        self._overview.setVisible(False)
        self._pivot.setVisible(False)
        self._stack.setVisible(False)
        self._placeholder.setVisible(True)

    def set_data(self, data: dict | None):
        if data is None:
            self._overview.setVisible(False)
            self._pivot.setVisible(False)
            self._stack.setVisible(False)
            self._placeholder.setText(t("settings.trace.gone"))
            self._placeholder.setVisible(True)
            return

        self._placeholder.setVisible(False)
        self._overview.setVisible(True)
        self._pivot.setVisible(True)
        self._stack.setVisible(True)

        trace = data.get("trace") or {}
        self._overview.set_trace(trace, data.get("cost"))
        counts = _fill_pages(self._pages, data)
        # 分段标题带计数；首个非空分页设为当前。
        first_key = None
        for key, text in self._TABS:
            n = counts.get(key, 0)
            label = t(text)
            self._pivot.widget(key).setText(f"{label} {n}" if n else label)
            if first_key is None and n:
                first_key = key
        first_key = first_key or self._TABS[0][0]
        self._pivot.setCurrentItem(first_key)
        self._pivot._relayout()
        self._show(first_key)
        update_layout = getattr(self.parentWidget(), "_update_responsive_layout", None)
        if callable(update_layout):
            update_layout()

    def preferred_minimum_width(self) -> int:
        return max(
            self._pivot.preferred_width(),
            self._overview.minimumSizeHint().width(),
            self._stack.minimumSizeHint().width(),
        )

    def minimum_layout_height(self) -> int:
        layout = self.layout()
        if layout is None:
            return 0
        margins = layout.contentsMargins()
        heights: list[int] = []
        if not self._overview.isHidden():
            overview_layout = self._overview.layout()
            if (
                self._overview.width() > 0
                and overview_layout is not None
                and overview_layout.hasHeightForWidth()
            ):
                overview_height = overview_layout.heightForWidth(
                    self._overview.width()
                )
            else:
                overview_height = self._overview.sizeHint().height()
            heights.append(
                max(overview_height, self._overview.minimumSizeHint().height())
            )
        if not self._pivot.isHidden():
            heights.append(
                max(self._pivot.height(), self._pivot.minimumSizeHint().height())
            )
        if not self._stack.isHidden():
            heights.append(self._STACK_MIN_HEIGHT)
        if not heights:
            return 0
        return (
            sum(heights)
            + layout.spacing() * (len(heights) - 1)
            + margins.top() + margins.bottom()
        )


class _OverviewCard(SimpleCardWidget):
    """顶部概览：状态徽章 + 关键指标。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(10)
        self._badge = InfoBadge.info("—", self)
        top.addWidget(self._badge)
        self._title = StrongBodyLabel("—", self)
        top.addWidget(self._title)
        top.addStretch()
        layout.addLayout(top)

        self._metrics = CaptionLabel("", self)
        self._metrics.setWordWrap(True)
        layout.addWidget(self._metrics)

        self._error = CaptionLabel("", self)
        self._error.setWordWrap(True)
        error_color = theme_text_color("error", get_current_theme())
        self._error.setTextColor(QColor(error_color), QColor(error_color))
        layout.addWidget(self._error)

    def set_trace(self, trace: dict, cost: dict | None = None):
        """设置 Trace 概览数据。"""
        status = trace.get("status", "")
        label, color = _status_meta(status)
        # 重建徽章以套用语义色。
        self._badge.setText(label)
        self._badge.setCustomBackgroundColor(QColor(color), QColor(color))
        self._badge.setStyleSheet(f"color: {contrasting_text(color)};")

        sid = trace.get("session_id") or "—"
        self._title.setText(t("settings.trace.session", sid=sid))

        bits = [t("settings.trace.turns", n=trace.get('turn_count', 0))]
        if trace.get("duration_ms"):
            bits.append(f"{trace['duration_ms'] / 1000:.2f}s")
        total = trace.get("total_tokens") or 0
        if total:
            bits.append(
                t("settings.trace.tokens_io", total=total,
                  prompt=trace.get('prompt_tokens', 0),
                  completion=trace.get('completion_tokens', 0))
            )
        bits.append(t("settings.trace.trace_id", id=trace.get('trace_id', '')[:12]))
        if cost is not None:
            for currency, amount in sorted(cost.get("reported_totals", {}).items()):
                bits.append(t("settings.trace.reported_cost", currency=currency, amount=f"{amount:.12g}"))
            if cost.get("unknown_calls"):
                bits.append(t("settings.trace.unreported_calls", n=cost["unknown_calls"]))
        bits.append(t("settings.trace.billing_hint"))
        self._metrics.setText("　·　".join(bits))

        err = trace.get("error")
        self._error.setText(t("settings.trace.error", err=err) if err else "")
        self._error.setVisible(bool(err))


class _CardListPage(SingleDirectionScrollArea):
    """一个可滚动的卡片列表分页。"""

    def __init__(self, parent=None):
        super().__init__(parent, orient=Qt.Orientation.Vertical)
        self.setWidgetResizable(True)
        self.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        self._container = QWidget(self)
        self._container.setStyleSheet("background: transparent;")
        self._vbox = QVBoxLayout(self._container)
        self._vbox.setContentsMargins(2, 2, 8, 2)
        self._vbox.setSpacing(8)
        self._vbox.addStretch()
        self.setWidget(self._container)

    def clear(self):
        while self._vbox.count() > 1:  # 保留末尾 stretch
            item = self._vbox.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def add_card(self, card: QWidget):
        self._vbox.insertWidget(self._vbox.count() - 1, card)

    def add_empty(self, text: str):
        label = CaptionLabel(text, self)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        self.add_card(label)


def _fill_pages(pages: dict, data: dict) -> dict[str, int]:
    """把各分类数据填进对应分页，返回每页条数（供分段标题计数）。"""
    counts: dict[str, int] = {}

    llm = data.get("llm_calls") or []
    tools = data.get("tool_calls") or []
    sec = data.get("security_events") or []
    states = data.get("state_trace") or []

    for key, items, builder, empty in [
        ("llm", llm, _llm_card, t("settings.trace.empty_llm")),
        ("tools", tools, _tool_card, t("settings.trace.empty_tools")),
        ("security", sec, _security_card, t("settings.trace.empty_security")),
    ]:
        page = pages[key]
        page.clear()
        counts[key] = len(items)
        if items:
            for it in items:
                page.add_card(builder(it, page))
        else:
            page.add_empty(empty)

    state_page = pages["state"]
    state_page.clear()
    # 状态机是单条流转链，分段标题不计数（置 0 即不显示数字）。
    counts["state"] = 0
    if states:
        state_page.add_card(_state_card(states, state_page))
    else:
        state_page.add_empty(t("settings.trace.empty_state"))
    return counts


# ── 各类记录卡片 ─────────────────────────────────────────────────────────

def _row_card(parent: QWidget) -> tuple[CardWidget, QVBoxLayout]:
    card = CardWidget(parent)
    col = QVBoxLayout(card)
    col.setContentsMargins(12, 10, 12, 10)
    col.setSpacing(4)
    return card, col


def _title_row(col: QVBoxLayout, card: QWidget, *, dot: str | None,
               title: str, right: str = ""):
    top = QHBoxLayout()
    top.setSpacing(8)
    if dot:
        top.addWidget(_Dot(dot, card))
    name = ElidedLabel(title, card)
    setFont(name, 14)
    top.addWidget(name, 1)
    if right:
        right_label = CaptionLabel(right, card)
        right_label.setMinimumWidth(right_label.sizeHint().width())
        top.addWidget(right_label)
    col.addLayout(top)


def _llm_card(c: dict, parent: QWidget) -> QWidget:
    card, col = _row_card(parent)
    ok = (c.get("status") or "ok") == "ok"
    metrics = []
    if c.get("latency_ms"):
        metrics.append(f"{c['latency_ms'] / 1000:.2f}s")
    if c.get("total_tokens"):
        metrics.append(f"{c['total_tokens']} tok")
    title = f"#{c.get('seq', 0)}  {c.get('model') or c.get('provider') or '?'}"
    theme = get_current_theme()
    _title_row(col, card, dot=(theme["success"] if ok else theme["error"]),
               title=title, right="　·　".join(metrics))
    cost = normalize_provider_cost({"amount": c.get("reported_cost_amount"),
                                    "currency": c.get("reported_cost_currency")})
    if cost is not None:
        text = t("settings.trace.reported_cost", currency=cost["currency"], amount=f"{cost['amount']:.12g}")
    else:
        text = t("settings.trace.unreported_cost")
    cost_label = CaptionLabel(text, card)
    cost_label.setWordWrap(True)
    col.addWidget(cost_label)
    if c.get("cost_usd") is not None:
        legacy_label = CaptionLabel(t("settings.trace.legacy_cost", amount=f"{c['cost_usd']:.12g}"), card)
        legacy_label.setWordWrap(True)
        col.addWidget(legacy_label)
    url = validate_billing_url(c.get("provider"), c.get("billing_url"))
    if url:
        col.addWidget(HyperlinkButton(url, t("settings.trace.billing_console"), card))
    if c.get("error_message"):
        err = CaptionLabel(c["error_message"], card)
        err.setWordWrap(True)
        error_color = theme_text_color("error", get_current_theme())
        err.setTextColor(QColor(error_color), QColor(error_color))
        col.addWidget(err)
    return card


def _tool_card(tc: dict, parent: QWidget) -> QWidget:
    card, col = _row_card(parent)
    ok = tc.get("status") != "error"
    right = f"{tc['duration_ms']:.0f}ms" if tc.get("duration_ms") else ""
    theme = get_current_theme()
    _title_row(col, card, dot=(theme["success"] if ok else theme["error"]),
               title=tc.get("name", "?"), right=right)
    if tc.get("arguments"):
        args = CaptionLabel(t("settings.trace.tool_args", args=tc['arguments']), card)
        args.setWordWrap(True)
        col.addWidget(args)
    return card


def _security_card(e: dict, parent: QWidget) -> QWidget:
    card, col = _row_card(parent)
    rejected = e.get("decision") == "reject"
    right = t("settings.trace.sec_rejected") if rejected else t("settings.trace.sec_allowed")
    theme = get_current_theme()
    _title_row(col, card, dot=(theme["error"] if rejected else theme["text_secondary"]),
               title=e.get("tool_name", "?"), right=right)
    if e.get("reason"):
        reason = CaptionLabel(e["reason"], card)
        reason.setWordWrap(True)
        col.addWidget(reason)
    return card


def _state_card(states: list, parent: QWidget) -> QWidget:
    card, col = _row_card(parent)
    flow = "  →  ".join(s.get("state", "") for s in states if s.get("state"))
    _title_row(col, card, dot=None, title=t("settings.trace.state_flow"))
    body = CaptionLabel(flow, card)
    body.setWordWrap(True)
    col.addWidget(body)
    return card
