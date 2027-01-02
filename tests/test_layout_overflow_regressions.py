"""Regression coverage for narrow-window clipping and single-line elision fixes."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QFont, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget

from app.models.attachment import Attachment
from app.models.message import Message, MessageRole
from app.ui.anchor_rail import AnchorRail, _AnchorPanel
from app.ui.assistant_chat import AssistantConversationHistory
from app.ui.chat_widget import ChatWidget
from app.ui.components.elided_label import ElidedLabel
from app.ui.file_card_widget import FileCardWidget
from app.ui.pending_attachment_bar import PendingAttachmentBar
from app.ui.settings_pages.archived_page import ArchivedPage
from app.ui.settings_pages.trace_page import TracePage, _llm_card, _make_trace_row
from app.ui.settings_pages.trash_page import TrashPage
from app.ui.settings_window import SettingsWindow
from app.ui.toast import Toast


def _attachment(name: str = "long_attachment_name.pdf") -> Attachment:
    return Attachment(
        file_path=f"C:/tmp/{name}",
        file_name=name,
        file_type="text",
        file_size=1024,
    )


def test_settings_navigation_rows_fit_viewport_with_and_without_scrollbar(
    qapp, qtbot, monkeypatch,
):
    monkeypatch.setattr(SettingsWindow, "_create_page", lambda self, page_id: QWidget(self))
    window = SettingsWindow()
    qtbot.addWidget(window)
    window.resize(640, 480)
    window.show()
    qtbot.wait(10)

    nav = window._nav
    assert nav.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert all(
        nav.item(row).sizeHint().width() == 0 for row in range(nav.count())
    )

    def assert_row_inset_symmetric():
        vp_width = nav.viewport().width()
        rect = nav.visualRect(nav.model().index(0, 0))
        assert rect.left() >= 0
        assert rect.x() + rect.width() <= vp_width
        assert rect.left() == vp_width - (rect.x() + rect.width())

    assert_row_inset_symmetric()
    nav.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
    window.resize(640, 300)
    qtbot.wait(10)
    assert nav.verticalScrollBar().isVisible()
    assert_row_inset_symmetric()


def test_elided_label_elides_by_pixels_and_keeps_full_text(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    full = "a_very_long_single_line_title_that_must_not_stretch_its_parent_widget"
    label = ElidedLabel(full, host)
    layout.addWidget(label)
    host.resize(140, 40)
    host.show()
    qtbot.wait(10)

    assert label.minimumSizeHint().width() == 0
    assert label.fullText() == full
    assert label.toolTip() == full
    assert label.text() != full
    assert label.text().endswith("…")
    assert label.fontMetrics().horizontalAdvance(label.text()) <= label.contentsRect().width() + 1


def _archived_page_with_long_title(qtbot):
    title = "A very long archived session title " * 8

    class SessionManager:
        def get_archived_session_summaries(self):
            return [SimpleNamespace(id="sid-1", title=title, source="manual")]

    page = ArchivedPage(SessionManager())
    qtbot.addWidget(page)
    page.resize(640, 420)
    page.show()
    qtbot.wait(10)
    return page, title


def test_archived_page_long_title_elides_without_horizontal_scroll(qtbot):
    page, title = _archived_page_with_long_title(qtbot)
    listing = page._list
    assert listing.horizontalScrollBar().maximum() == 0
    label = listing.itemWidget(listing.item(0)).findChild(ElidedLabel)
    assert label is not None
    assert label.toolTip() == title
    assert label.fullText().count(title) == 1
    assert label.text() != label.fullText()
    assert label.fontMetrics().horizontalAdvance(label.text()) <= label.contentsRect().width() + 1


def test_trash_page_long_title_elides_without_horizontal_scroll(qtbot):
    title = "A very long trashed note title " * 8

    class NoteManager:
        def get_trash(self):
            return [SimpleNamespace(id=1, title=title, note_type="note")]

    page = TrashPage(NoteManager())
    qtbot.addWidget(page)
    page.resize(640, 420)
    page.show()
    qtbot.wait(10)
    listing = page._list
    assert listing.horizontalScrollBar().maximum() == 0
    label = listing.itemWidget(listing.item(0)).findChild(ElidedLabel)
    assert label is not None
    assert label.toolTip() == title
    assert label.text() != title


def test_file_card_long_name_elides_and_does_not_force_parent_wider(qtbot):
    name = "a_very_long_attachment_filename_that_keeps_going_" * 4 + ".pdf"
    host = QWidget()
    qtbot.addWidget(host)
    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    card = FileCardWidget(_attachment(name), host)
    layout.addWidget(card)
    host.resize(320, 120)
    host.show()
    qtbot.wait(10)

    assert card.width() <= host.width()
    label = card.findChild(ElidedLabel, "fileName")
    assert label is not None
    assert label.toolTip() == name
    assert label.text() != name
    assert label.text().endswith("…")


def test_pending_bar_wraps_items_within_narrow_width(qtbot):
    for compact in (False, True):
        host = QWidget()
        qtbot.addWidget(host)
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = PendingAttachmentBar(compact=compact)
        layout.addWidget(bar)
        host.resize(180, 320)
        host.show()
        qtbot.wait(10)

        bar.add([_attachment(f"attachment_number_{index}_with_long_name.pdf") for index in range(4)])
        qtbot.wait(10)
        assert bar.width() <= host.width()
        positions = set()
        for index in range(bar._row.count()):
            widget = bar._row.itemAt(index).widget()
            geometry = widget.geometry()
            assert geometry.right() < bar.width()
            assert geometry.bottom() < bar.height()
            assert widget.findChild(QLabel) is not None
            positions.add(geometry.y())
        assert len(positions) > 1


def test_chat_widget_user_bubble_shrinks_to_narrow_viewport(qtbot):
    chat = ChatWidget()
    qtbot.addWidget(chat)
    chat.resize(320, 480)
    chat.show()
    qtbot.wait(10)
    long_text = "Long message text that should wrap instead of widening the chat column. " * 8
    chat.add_message(Message(role=MessageRole.USER, content=long_text))
    chat.add_message(Message(role=MessageRole.ASSISTANT, content=long_text))
    qtbot.wait(20)

    viewport_width = chat._scroll.viewport().width()
    assert chat._inner.width() <= viewport_width
    for bubble in chat._bubbles:
        geometry = bubble.geometry()
        assert geometry.x() >= 0
        assert geometry.x() + geometry.width() <= chat._inner.width()


def test_assistant_history_bubbles_and_content_stay_inside_column(qtbot):
    history = AssistantConversationHistory()
    qtbot.addWidget(history)
    history.resize(300, 400)
    history.show()
    qtbot.wait(10)
    history.append_message("user", "word " * 120)
    history.append_message("assistant", "reply " * 160)
    qtbot.wait(20)
    for width in (300, 210, 420):
        history.resize(width, 400)
        qtbot.wait(20)
        for message in history._visual_messages:
            bubble = message._bubble
            content = message._content
            assert bubble.geometry().left() >= 0
            assert bubble.geometry().right() < message.width()
            assert content.geometry().left() >= 0
            assert content.geometry().right() < bubble.width()


def test_trace_cards_and_rows_elide_long_single_line_values(qtbot):
    long_model = "model_" * 40
    long_tool = "tool_" * 40
    card = _llm_card(
        {
            "model": long_model,
            "status": "ok",
            "total_tokens": 123456,
            "latency_ms": 123456,
            "provider": "deepseek",
        },
        None,
    )
    qtbot.addWidget(card)
    card.show()
    qtbot.wait(10)
    assert card.minimumSizeHint().width() <= 360
    title_label = card.findChild(ElidedLabel)
    assert title_label is not None
    assert title_label.toolTip() == f"#0  {long_model}"
    assert title_label.text() != title_label.toolTip()

    meta = "2026-01-02 12:34:56  ·  123456 tok  ·  123.5s"
    row = _make_trace_row(
        {
            "status": "ok",
            "started_at": "2026-01-02T12:34:56",
            "total_tokens": 123456,
            "duration_ms": 123500,
        },
        None,
    )
    qtbot.addWidget(row)
    row.resize(200, row.sizeHint().height())
    row.show()
    qtbot.wait(10)
    meta_label = row.findChild(ElidedLabel)
    assert meta_label is not None
    assert meta_label.toolTip() == meta
    assert meta_label.text() != meta

    class TraceSource:
        enabled = True

        def list_traces(self, limit=100):
            return [
                {
                    "trace_id": "trace-1",
                    "status": "ok",
                    "started_at": "2026-01-02T12:34:56",
                    "total_tokens": 123456,
                    "duration_ms": 123500,
                }
            ]

        def get_trace(self, trace_id):
            return None

    page = TracePage(TraceSource())
    qtbot.addWidget(page)
    page.resize(640, 420)
    page.show()
    qtbot.wait(10)
    assert page._list.horizontalScrollBar().maximum() == 0
    widget = page._list.itemWidget(page._list.item(0))
    assert widget.width() <= page._list.viewport().width()


def test_anchor_rail_clamps_dots_and_panel_height_with_scroll(qtbot):
    rail = AnchorRail()
    qtbot.addWidget(rail)
    rail.resize(14, 100)
    rail.set_anchors([(index, f"question {index}") for index in range(30)])
    rail.show()
    qtbot.wait(10)
    assert len(rail._dot_ys) == 30
    assert all(0 <= y <= rail.height() for y in rail._dot_ys)

    panel = _AnchorPanel()
    qtbot.addWidget(panel)
    panel.set_items([f"question {index} " * 5 for index in range(30)], 0, 220, 160)
    panel.show()
    qtbot.wait(10)
    assert panel.height() <= 160
    assert panel._max_scroll > 0
    event = QWheelEvent(
        QPointF(10, 10),
        QPointF(10, 10),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    panel.wheelEvent(event)
    assert panel._scroll_top > 0


def test_toast_grows_for_wrapped_body_and_elides_title(qapp, qtbot):
    title = "A very long toast title that cannot fit on one line at all"
    body = "A long notification body that must wrap across several lines. " * 6
    toast = Toast(title, body, "#336699")
    try:
        qtbot.wait(10)
        assert toast.height() > 72
        title_label = next(
            label for label in toast.findChildren(ElidedLabel) if label.fullText() == title
        )
        assert title_label.toolTip() == title
        assert title_label.text() != title
        assert title_label.text().endswith("…")
    finally:
        toast._closing = True
        toast.hide()
        if toast in Toast._stack:
            Toast._stack.remove(toast)
        toast.deleteLater()
        QTest.qWait(1)


def _file_card_on_host(qtbot, name: str, width: int):
    host = QWidget()
    qtbot.addWidget(host)
    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    attachment = Attachment(
        file_path=f"C:/tmp/{name}", file_name=name, file_type="text", file_size=2048,
    )
    card = FileCardWidget(attachment, host)
    layout.addWidget(card)
    host.resize(width, 110)
    host.show()
    qtbot.wait(10)
    return host, card


def test_file_card_short_names_stay_full_and_long_names_elide_by_space(qtbot):
    for name in ("brief.pdf", "季度报告.pdf"):
        for width in (180, 320, 520):
            host, card = _file_card_on_host(qtbot, name, width)
            label = card.findChild(ElidedLabel, "fileName")
            assert label is not None
            assert label.text() == name
            assert label.toolTip() == name
            assert label.fullText() == name
            assert label.fontMetrics().horizontalAdvance(label.text()) <= label.contentsRect().width()
            assert card.width() <= host.width()
            host.close()

    for name in (
        "关于第三季度财务分析与产品路线图评审会议的最终修订版附件文件名称非常长需要省略显示.pdf",
        "a_very_long_attachment_filename_that_keeps_going_" * 4 + ".pdf",
    ):
        visible_chars = {}
        for width in (180, 320, 520):
            host, card = _file_card_on_host(qtbot, name, width)
            label = card.findChild(ElidedLabel, "fileName")
            assert label is not None
            assert label.fullText() == name
            assert label.toolTip() == name
            assert label.text() != name
            assert label.text().endswith("…")
            assert label.fontMetrics().horizontalAdvance(label.text()) <= label.contentsRect().width() + 1
            assert card.width() <= host.width()
            visible_chars[width] = len(label.text())
            host.close()
        assert visible_chars[180] < visible_chars[320] < visible_chars[520]


def test_file_card_elision_recovers_after_resize_and_font_scaling(qtbot):
    host, card = _file_card_on_host(qtbot, "季度报告.pdf", 520)
    label = card.findChild(ElidedLabel, "fileName")
    assert label.text() == "季度报告.pdf"
    host.resize(180, 110)
    qtbot.wait(10)
    assert label.text() == "季度报告.pdf"
    host.resize(520, 110)
    qtbot.wait(10)
    assert label.text() == "季度报告.pdf"

    host, card = _file_card_on_host(
        qtbot,
        "关于第三季度财务分析与产品路线图评审会议的最终修订版附件文件名称非常长需要省略显示.pdf",
        520,
    )
    label = card.findChild(ElidedLabel, "fileName")
    wide_text = label.text()
    wide_width = label.width()
    host.resize(180, 110)
    qtbot.wait(10)
    narrow_text = label.text()
    assert label.width() < wide_width
    assert narrow_text.endswith("…")
    assert len(narrow_text) < len(wide_text)
    host.resize(520, 110)
    qtbot.wait(10)
    assert label.width() == wide_width
    assert label.text() == wide_text

    base_font = QFont(label.font())
    scaled_font = QFont(base_font)
    if scaled_font.pixelSize() > 0:
        scaled_font.setPixelSize(scaled_font.pixelSize() + 8)
    else:
        scaled_font.setPointSizeF(scaled_font.pointSizeF() + 3)
    label.setFont(scaled_font)
    qtbot.wait(10)
    assert label.text().endswith("…")
    assert label.fontMetrics().horizontalAdvance(label.text()) <= label.contentsRect().width() + 1
    label.setFont(base_font)
    qtbot.wait(10)
    assert label.text() == wide_text


def test_themed_chat_has_no_horizontal_overflow_with_or_without_vertical_scroll(qtbot):
    from app.ui.style import THEMES, _build_custom_qss

    def assert_clean(chat: ChatWidget):
        viewport_width = chat._scroll.viewport().width()
        assert chat._scroll.horizontalScrollBar().maximum() == 0
        assert chat._inner.width() <= viewport_width
        assert chat._inner.width() == viewport_width
        side = chat._layout.contentsMargins().left()
        assert side == chat._layout.contentsMargins().right()
        for bubble in chat._bubbles:
            geometry = bubble.geometry()
            assert geometry.left() >= side
            assert geometry.left() + geometry.width() <= viewport_width - side
            content = bubble._content
            assert content.toPlainText().strip()
            assert content.width() > 0 and content.height() > 0
            assert content.geometry().right() < bubble._frame.width()

    chat = ChatWidget()
    qtbot.addWidget(chat)
    chat.setStyleSheet(_build_custom_qss(THEMES["pure_white"]))
    chat.resize(320, 480)
    chat.show()
    qtbot.wait(20)
    chat.add_message(Message(role=MessageRole.USER, content="请总结项目周报"))
    chat.add_message(Message(role=MessageRole.ASSISTANT, content="已收到，马上处理。"))
    qtbot.wait(30)
    assert chat._scroll.verticalScrollBar().maximum() == 0
    assert not chat._scroll.delegate.vScrollBar.isVisible()
    assert_clean(chat)
    for width in (260, 320, 520, 320):
        chat.resize(width, 480)
        qtbot.wait(30)
        assert_clean(chat)

    chat.clear()
    long_cn = "请帮我总结这份中文项目周报中的关键风险、进度偏差以及下周需要重点跟进的事项，并给出可执行的建议。" * 2
    for index in range(4):
        chat.add_message(Message(role=MessageRole.USER, content=f"第{index}轮：" + long_cn))
        chat.add_message(Message(role=MessageRole.ASSISTANT, content=f"回复{index}：" + long_cn))
    qtbot.wait(100)
    assert chat._scroll.verticalScrollBar().maximum() > 0
    assert chat._scroll.delegate.vScrollBar.isVisible()
    assert_clean(chat)
    for width in (260, 320, 520, 320):
        chat.resize(width, 300)
        qtbot.wait(40)
        assert chat._scroll.verticalScrollBar().maximum() > 0
        assert chat._scroll.delegate.vScrollBar.isVisible()
        assert_clean(chat)


class _TraceFixtureSource:
    enabled = True

    def __init__(self):
        self._trace = {
            "trace_id": "trace-1",
            "session_id": "隔离中文会话",
            "status": "ok",
            "started_at": "2027-01-02T12:34:56",
            "total_tokens": 1801,
            "prompt_tokens": 1234,
            "completion_tokens": 567,
            "turn_count": 1,
            "duration_ms": 1801,
        }

    def list_traces(self, limit=100):
        return [self._trace]

    def get_trace(self, trace_id):
        return {
            "trace": self._trace,
            "cost": {"reported_totals": {"CNY": 0.0123}, "unknown_calls": 1},
            "llm_calls": [
                {
                    "seq": 0,
                    "model": "深度求索合成模型",
                    "status": "ok",
                    "latency_ms": 1234,
                    "total_tokens": 1801,
                }
            ],
            "tool_calls": [
                {
                    "name": "读取合成工具",
                    "status": "ok",
                    "duration_ms": 12,
                    "arguments": "{}",
                }
            ],
            "security_events": [
                {
                    "tool_name": "执行终端命令",
                    "decision": "reject",
                    "reason": "合成拦截原因",
                }
            ],
            "state_trace": [{"state": "接收请求"}, {"state": "调用模型"}],
        }


@pytest.fixture
def chinese_ui():
    from app.i18n import init_language

    init_language("zh")
    yield
    init_language("en")


def test_trace_page_keeps_all_category_tabs_visible_and_clickable_when_narrow(
    qtbot, chinese_ui,
):
    # 472x423 is the TracePage area in a 640x480 SettingsWindow.
    page = TracePage(_TraceFixtureSource())
    qtbot.addWidget(page)
    page.resize(472, 423)
    page.show()
    qtbot.wait(20)

    pivot = page._detail._pivot
    tabs = (
        ("llm", "LLM 调用"),
        ("tools", "工具调用"),
        ("security", "安全审计"),
        ("state", "状态机"),
    )
    assert (
        page._list.mapTo(page, page._list.rect().bottomLeft()).y()
        <= page._detail.mapTo(page, page._detail.rect().topLeft()).y()
    )
    assert page.minimumSizeHint().width() <= 472
    assert page.minimumSizeHint().height() <= 423

    for counts, font_px in (
        ((1, 1, 1), 14),
        ((12, 3, 1234), 18),
        ((9999, 9999, 9999), 24),
    ):
        for (key, base), count in zip(tabs, counts):
            pivot.widget(key).setText(f"{base} {count}" if count else base)
        pivot.setItemFontSize(font_px)
        qtbot.wait(20)

        pivot_origin = pivot.mapTo(page, pivot.rect().topLeft())
        boxes = []
        for key, base in tabs:
            item = pivot.widget(key)
            assert item.isVisible()
            assert item.text().startswith(base)
            origin = item.mapTo(page, item.rect().topLeft())
            assert origin.x() >= pivot_origin.x()
            assert origin.x() + item.width() <= pivot_origin.x() + pivot.width() + 1
            assert origin.x() + item.width() <= page.width()
            assert origin.y() >= pivot_origin.y()
            assert origin.y() + item.height() <= pivot_origin.y() + pivot.height() + 1
            assert origin.y() + item.height() <= page.height()
            boxes.append((origin.x(), origin.y(), item.width(), item.height()))
        for index, first in enumerate(boxes):
            for second in boxes[index + 1:]:
                assert (
                    first[0] + first[2] <= second[0]
                    or second[0] + second[2] <= first[0]
                    or first[1] + first[3] <= second[1]
                    or second[1] + second[3] <= first[1]
                )

        for key, _base in tabs:
            item = pivot.widget(key)
            QTest.mouseClick(
                item, Qt.MouseButton.LeftButton, pos=item.rect().center(),
            )
            qtbot.wait(10)
            assert page._detail._stack.currentWidget() is page._detail._pages[key]
            assert pivot.currentRouteKey() == key
            assert [k for k, tab in pivot.items.items() if tab.isSelected] == [key]
        assert page._list.horizontalScrollBar().maximum() == 0
        assert page._detail._stack.currentWidget().horizontalScrollBar().maximum() == 0
        for button in (page._export_btn, page._refresh_btn):
            assert button.isVisible()
            origin = button.mapTo(page, button.rect().topLeft())
            assert origin.x() >= 0
            assert origin.x() + button.width() <= page.width()
        assert page.minimumSizeHint().height() <= 423

    pivot.setItemFontSize(14)
    for (key, base), count in zip(tabs, (1, 1, 1, 0)):
        pivot.widget(key).setText(f"{base} {count}" if count else base)
    page.resize(900, 620)
    qtbot.wait(20)
    assert page._list.width() == 240
    assert (
        page._list.mapTo(page, page._list.rect().topRight()).x()
        <= page._detail.mapTo(page, page._detail.rect().topLeft()).x()
    )
    row_ys = {
        item.mapTo(page, item.rect().topLeft()).y()
        for item in pivot.items.values()
    }
    assert len(row_ys) == 1


def test_notes_workspace_keeps_editor_usable_in_narrow_windows_and_restores_layout(
    qtbot, qapp, notes, monkeypatch,
):
    from app.ui.notes_workspace import NotesWorkspace

    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    monkeypatch.setattr(workspace, "_request_workspace_refresh", lambda *a, **k: None)
    workspace.resize(1260, 800)
    workspace.show()
    qapp.processEvents()

    editor_pane = workspace._editor.parentWidget()
    saved = list(workspace._saved_splitter_sizes)
    initial_sizes = workspace._splitter.sizes()
    initial_editor_width = editor_pane.width()
    assert initial_editor_width >= 270
    assert workspace._sidebar.isVisible() and workspace._assistant.isVisible()

    for width in (1100, 960, 860, 800, 760, 700, 650, 440):
        workspace.resize(width, 720)
        qapp.processEvents()
        assert editor_pane.width() >= 270, width
        assert workspace._sidebar.isVisible(), width
        if width >= 650:
            assert workspace._assistant.isVisible(), width
        else:
            assert workspace._assistant.isHidden(), width
        assert workspace._saved_splitter_sizes == saved, width

    workspace.resize(320, 720)
    qapp.processEvents()
    assert editor_pane.width() > 100
    assert workspace._saved_splitter_sizes == saved

    workspace.resize(640, 720)
    qapp.processEvents()
    assert workspace._assistant.isHidden()
    assert workspace._sidebar.isVisible()
    assert editor_pane.width() >= 270
    assert workspace._saved_splitter_sizes == saved

    workspace.resize(1260, 800)
    qapp.processEvents()
    restored = workspace._splitter.sizes()
    for actual, expected in zip(restored, initial_sizes):
        assert abs(actual - expected) <= 1
    assert workspace._assistant.isVisible()
    assert workspace._saved_splitter_sizes == saved

    workspace.toggle_assistant()
    qapp.processEvents()
    assert workspace._assistant.isHidden()
    assert editor_pane.width() > initial_editor_width
    assert workspace._saved_splitter_sizes == saved
    workspace.toggle_assistant()
    qapp.processEvents()
    assert workspace._assistant.isVisible()
    assert abs(editor_pane.width() - initial_editor_width) <= 1
    assert workspace._saved_splitter_sizes == saved

    workspace.toggle_list()
    qapp.processEvents()
    assert workspace._sidebar.isHidden()
    assert editor_pane.width() > initial_editor_width
    assert workspace._saved_splitter_sizes == saved
    workspace.toggle_list()
    qapp.processEvents()
    assert workspace._sidebar.isVisible()
    assert abs(editor_pane.width() - initial_editor_width) <= 1
    assert workspace._saved_splitter_sizes == saved

    workspace._splitter.moveSplitter(300, 1)
    qapp.processEvents()
    workspace._splitter.moveSplitter(900, 2)
    qapp.processEvents()
    manual_saved = list(workspace._saved_splitter_sizes)
    assert abs(manual_saved[0] - 300) <= 1
    assert abs(manual_saved[2] - 355) <= 1
    workspace.resize(760, 720)
    qapp.processEvents()
    assert editor_pane.width() >= 270
    assert workspace._sidebar.isVisible() and workspace._assistant.isVisible()
    assert workspace._saved_splitter_sizes == manual_saved
    workspace.resize(1260, 800)
    qapp.processEvents()
    for actual, expected in zip(workspace._splitter.sizes(), manual_saved):
        assert abs(actual - expected) <= 1

    workspace.shutdown()
    workspace.close()
