import unittest
from unittest.mock import patch

from PyQt6.QtCore import QAbstractAnimation, QCoreApplication, QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from app.models.message import Message, MessageRole
from app.ui.chat_widget import ChatWidget, MessageBubble
from app.ui.tool_card import ToolSummaryWidget

_app = QApplication.instance() or QApplication([])


class _QtWidgetTestCase(unittest.TestCase):
    def make_widget(self, widget_type, *args, **kwargs):
        widget = widget_type(*args, **kwargs)
        self.addCleanup(self._delete_widget, widget)
        return widget

    @staticmethod
    def _delete_widget(widget):
        # Keep Python wrappers alive until Qt removes child event filters.
        # Cyclic GC must not choose the native widget destruction order.
        widget.close()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class MessageBubbleStreamingRenderTest(_QtWidgetTestCase):
    """流式去抖渲染：窗口内多次 chunk 只重渲染一次，终态立即落地。"""

    def _ai_bubble(self) -> MessageBubble:
        return self.make_widget(MessageBubble, Message(role=MessageRole.ASSISTANT, content=""))

    def test_user_bubble_uses_tight_text_height_for_vertical_centering(self):
        bubble = self.make_widget(
            MessageBubble,
            Message(role=MessageRole.USER, content="你是谁"),
        )
        bubble.show()
        QApplication.processEvents()

        content = bubble._content
        self.assertEqual(content.height(), max(20, content._tight_document_height()))
        self.assertLess(content.height(), int(content.document().size().height()))
        margins = bubble._frame.layout().contentsMargins()
        self.assertEqual(margins.top(), margins.bottom())
        self.assertEqual(
            bubble._frame.height(),
            content.height() + margins.top() + margins.bottom(),
        )

    def test_user_bubble_tight_height_keeps_multiline_text_unclipped(self):
        bubble = self.make_widget(
            MessageBubble,
            Message(role=MessageRole.USER, content="第一行\n第二行\n第三行"),
        )
        bubble.show()
        QApplication.processEvents()

        content = bubble._content
        document = content.document()
        bottom = 0.0
        block = document.begin()
        while block.isValid():
            bottom = max(
                bottom,
                document.documentLayout().blockBoundingRect(block).bottom(),
            )
            block = block.next()
        self.assertGreater(bottom, 0)
        self.assertGreaterEqual(content.height(), bottom)
        self.assertEqual(content.height(), content._tight_document_height())

    def test_streaming_defers_render_and_coalesces(self):
        bubble = self._ai_bubble()
        with patch.object(bubble._content, "set_text") as set_text:
            # 连续多个 chunk 到达，均在去抖窗口内。
            bubble.set_content_streaming("a")
            bubble.set_content_streaming("ab")
            bubble.set_content_streaming("abc")
            # 尚未 flush：一次真正的重渲染都没发生。
            set_text.assert_not_called()
            self.assertEqual(bubble._pending_text, "abc")
            # 渲染层只维护展示状态；持久化 Message 由控制器唯一写入。
            self.assertEqual(bubble.message.content, "")

            # 定时器触发后，只渲染最后一次的合并文本。
            bubble._flush_pending_render()
            set_text.assert_called_once_with("abc")
            self.assertIsNone(bubble._pending_text)

    def test_streaming_flush_requests_scroll_after_layout(self):
        bubble = self._ai_bubble()
        scroll_requests = []
        bubble.content_rendered.connect(lambda: scroll_requests.append(True))
        bubble.set_content_streaming("new content")

        bubble._flush_pending_render()

        self.assertEqual(scroll_requests, [True])

    def test_set_content_forces_immediate_render_and_cancels_pending(self):
        bubble = self._ai_bubble()
        bubble.set_content_streaming("partial")
        self.assertTrue(bubble._render_timer.isActive())

        with patch.object(bubble._content, "set_text") as set_text:
            bubble.set_content("final text")
            # 终态立即渲染。
            set_text.assert_called_once_with("final text")
        # 挂起的去抖被取消，不会再补一帧旧内容。
        self.assertIsNone(bubble._pending_text)
        self.assertFalse(bubble._render_timer.isActive())
        self.assertEqual(bubble.message.content, "")

    def test_bind_message_changes_action_target(self):
        bubble = self._ai_bubble()
        current = Message(role=MessageRole.ASSISTANT, content="final")

        bubble.bind_message(current)

        self.assertIs(bubble.message, current)

    def test_clear_text_cancels_pending_render(self):
        bubble = self._ai_bubble()
        bubble.set_content_streaming("half-streamed")
        self.assertTrue(bubble._render_timer.isActive())

        bubble.clear_text()
        self.assertIsNone(bubble._pending_text)
        self.assertFalse(bubble._render_timer.isActive())

    def test_final_render_skips_text_already_rendered_by_stream(self):
        bubble = self._ai_bubble()

        with patch.object(bubble._content, "setHtml") as set_html:
            bubble.set_content_streaming("final answer")
            bubble._flush_pending_render()
            bubble.set_content("final answer")

        set_html.assert_called_once()
        self.assertEqual(bubble.text, "final answer")
        self.assertEqual(bubble._rendered_text, "final answer")

    def test_tool_summary_updates_existing_detail_row_in_place(self):
        bubble = self._ai_bubble()
        bubble.add_tool_card("call-1", "search", {})
        summary = bubble._tool_summary
        self.assertIsInstance(summary, ToolSummaryWidget)

        detail_label = summary._detail_layout.itemAt(0).widget()
        with patch.object(summary, "_rebuild_detail") as rebuild_detail:
            bubble.update_tool_card("call-1", {"status": "success"})

        rebuild_detail.assert_not_called()
        self.assertIs(summary._detail_layout.itemAt(0).widget(), detail_label)
        self.assertIn("✓", detail_label.text())

    def test_tool_summary_keeps_duplicate_call_ids_on_separate_rows(self):
        summary = self.make_widget(ToolSummaryWidget)
        summary.add_tool("duplicate", "first")
        summary.add_tool("duplicate", "second")

        summary.update_tool("duplicate", {"status": "success"})

        rows = [
            summary._detail_layout.itemAt(index).widget()
            for index in range(summary._detail_layout.count())
        ]
        self.assertIn("✓ first", rows[0].text())
        self.assertIn("⟳ second", rows[1].text())

    def test_message_bubble_refreshes_tool_summary_theme(self):
        bubble = self._ai_bubble()
        bubble.add_tool_card("call-1", "search", {})
        summary = bubble._tool_summary

        with patch.object(summary, "refresh_theme") as refresh_theme:
            bubble.refresh_theme()

        refresh_theme.assert_called_once_with()


class ChatWidgetSessionLoadBatchingTest(_QtWidgetTestCase):
    """会话加载分批执行，并且新请求可以取消旧请求。"""

    @staticmethod
    def _conversation() -> list[Message]:
        return [
            Message(role=MessageRole.USER, content="question 1"),
            Message(role=MessageRole.ASSISTANT, content="answer 1"),
            Message(role=MessageRole.USER, content="question 2"),
            Message(role=MessageRole.ASSISTANT, content="answer 2"),
        ]

    @staticmethod
    def _drain_session_load(chat: ChatWidget) -> None:
        for _ in range(120):
            QApplication.processEvents()
            if (
                not chat._session_load_timer.isActive()
                and not chat._session_view_timer.isActive()
            ):
                return
            QTest.qWait(1)
        raise AssertionError("session load did not finish")

    def test_load_session_refreshes_action_targets_once(self):
        chat = self.make_widget(ChatWidget)

        with patch.object(
            chat,
            "_refresh_action_targets",
            wraps=chat._refresh_action_targets,
        ) as refresh_action_targets:
            chat.load_session(self._conversation())
            self._drain_session_load(chat)

        refresh_action_targets.assert_called_once_with()

    def test_load_session_defers_view_refresh_until_the_final_batch(self):
        chat = self.make_widget(ChatWidget)
        chat.load_session(self._conversation())
        self.assertEqual(chat._layout.count(), 0)
        chat._session_load_timer.stop()
        chat._load_session_batch()
        self.assertEqual(len(chat._bubbles), 4)
        self.assertTrue(chat._session_view_timer.isActive())

    def test_load_session_presents_only_after_final_layout(self):
        chat = self.make_widget(ChatWidget)
        chat.show()
        completed = []

        chat.load_session(
            self._conversation(),
            on_complete=lambda: completed.append(
                chat._session_loading_cover.isVisible()
            ),
        )

        self.assertTrue(chat._session_loading_cover.isVisible())
        self.assertFalse(chat._layout.isEnabled())
        chat._session_load_timer.stop()
        chat._load_session_batch()
        self.assertTrue(chat._session_loading_cover.isVisible())
        self.assertEqual(completed, [])

        chat._session_view_timer.stop()
        chat._finish_session_view_update()

        self.assertFalse(chat._session_loading_cover.isVisible())
        self.assertTrue(chat._layout.isEnabled())
        self.assertEqual(completed, [False])

    def test_add_message_keeps_realtime_refresh_and_scheduling(self):
        chat = self.make_widget(ChatWidget)
        message = Message(role=MessageRole.USER, content="live question")

        with patch.object(
            chat,
            "_refresh_action_targets",
            wraps=chat._refresh_action_targets,
        ) as refresh_action_targets:
            bubble = chat.add_message(message)

        self.assertIs(chat.last_bubble(), bubble)
        refresh_action_targets.assert_called_once_with()
        self.assertTrue(chat._scroll_timer.isActive())
        self.assertTrue(chat._anchor_timer.isActive())

    def test_clear_removes_old_bubbles_from_layout_immediately(self):
        chat = self.make_widget(ChatWidget)
        chat.load_session(self._conversation())
        self._drain_session_load(chat)
        self.assertEqual(chat._layout.count(), 4)

        chat.clear()

        self.assertEqual(chat._layout.count(), 0)
        self.assertEqual(chat._bubbles, [])

    def test_new_load_cancels_old_batches_and_keeps_layout_stable(self):
        chat = self.make_widget(ChatWidget)
        first = [
            Message(role=MessageRole.USER, content=f"old {i}")
            for i in range(12)
        ]
        second = [
            Message(role=MessageRole.USER, content=f"new {i}")
            for i in range(2)
        ]
        completed = []

        chat.load_session(first, on_complete=lambda: completed.append("old"))
        first_generation = chat._session_load_generation
        chat.load_session(second, on_complete=lambda: completed.append("new"))
        second_generation = chat._session_load_generation
        self.assertGreater(second_generation, first_generation)
        self.assertEqual(chat._layout.count(), 0)

        self._drain_session_load(chat)

        self.assertEqual(chat._layout.count(), 2)
        self.assertEqual([bubble.text for bubble in chat._bubbles], ["new 0", "new 1"])
        self.assertEqual(completed, ["new"])

    def test_reloading_session_does_not_promote_old_bubbles_to_windows(self):
        chat = self.make_widget(ChatWidget)
        chat.show()
        chat.load_session(self._conversation())
        self._drain_session_load(chat)

        existing_windows = set(QApplication.topLevelWidgets())
        chat.load_session(self._conversation())

        promoted = [
            widget
            for widget in QApplication.topLevelWidgets()
            if widget not in existing_windows
        ]
        self.assertEqual(promoted, [])


class ChatWidgetAutoFollowTest(_QtWidgetTestCase):
    """用户主动指定滚动位置后，流式自动跟随应让出控制权。"""

    def test_custom_scrollbar_handle_press_pauses_auto_follow(self):
        chat = self.make_widget(ChatWidget)
        custom_bar = chat._scroll.delegate.vScrollBar
        custom_bar.setRange(0, 100)
        custom_bar.resize(12, 200)
        custom_bar.show()
        custom_bar.handle.show()

        QTest.mousePress(
            custom_bar.handle,
            Qt.MouseButton.LeftButton,
            pos=custom_bar.handle.rect().center(),
        )

        self.assertFalse(chat._auto_follow_stream)
        QTest.mouseRelease(
            custom_bar.handle,
            Qt.MouseButton.LeftButton,
            pos=custom_bar.handle.rect().center(),
        )

    def test_custom_scrollbar_arrow_click_pauses_auto_follow(self):
        chat = self.make_widget(ChatWidget)
        custom_bar = chat._scroll.delegate.vScrollBar
        native_bar = chat._scroll.verticalScrollBar()
        native_bar.setRange(0, 100)
        native_bar.setValue(50)
        custom_bar.setValue(50, useAni=False)

        QTest.mouseClick(
            custom_bar.groove.upButton,
            Qt.MouseButton.LeftButton,
            pos=custom_bar.groove.upButton.rect().center(),
        )
        QApplication.processEvents()

        self.assertFalse(chat._auto_follow_stream)

    def test_scrollbar_release_before_up_animation_keeps_auto_follow_paused(self):
        chat = self.make_widget(ChatWidget)
        custom_bar = chat._scroll.delegate.vScrollBar
        native_bar = chat._scroll.verticalScrollBar()
        native_bar.setRange(0, 100)
        native_bar.setValue(100)
        chat._auto_follow_stream = False
        scheduled = []

        # release 事件处理完成后，箭头 clicked 会先启动动画；零延迟回调执行时，
        # 原生滚动条仍可能停在底部，动画首帧尚未向上移动。
        release = QEvent(QEvent.Type.MouseButtonRelease)
        with patch(
            "app.ui.chat_widget.QTimer.singleShot",
            side_effect=lambda _delay, callback: scheduled.append(callback),
        ):
            chat.eventFilter(custom_bar.groove.upButton, release)
        custom_bar.setValue(50)
        self.assertEqual(native_bar.value(), 100)

        scheduled[0]()
        custom_bar.ani.stop()

        self.assertFalse(chat._auto_follow_stream)

    def test_anchor_jump_pauses_auto_follow(self):
        chat = self.make_widget(ChatWidget)
        bubble = chat.add_message(
            Message(role=MessageRole.USER, content="earlier question")
        )

        chat._scroll_to_bubble(bubble)

        self.assertFalse(chat._auto_follow_stream)

    def test_rendered_bubble_requests_controlled_scroll(self):
        chat = self.make_widget(ChatWidget)
        with patch.object(chat, "scroll_bottom") as scroll_bottom:
            bubble = chat.add_message(
                Message(role=MessageRole.ASSISTANT, content="answer")
            )
            bubble.content_rendered.emit()

        scroll_bottom.assert_called_once_with()

    def test_wheel_event_pauses_auto_follow(self):
        chat = self.make_widget(ChatWidget)
        bar = chat._scroll.verticalScrollBar()
        bar.setRange(0, 100)
        bar.setValue(50)
        event = QWheelEvent(
            QPointF(5, 5),
            QPointF(5, 5),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )

        chat.eventFilter(chat._scroll.viewport(), event)

        self.assertFalse(chat._auto_follow_stream)

    def test_wheel_without_scroll_range_keeps_auto_follow(self):
        chat = self.make_widget(ChatWidget)
        event = QWheelEvent(
            QPointF(5, 5),
            QPointF(5, 5),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )

        chat.eventFilter(chat._scroll.viewport(), event)

        self.assertTrue(chat._auto_follow_stream)

    def test_wheel_down_at_bottom_keeps_auto_follow(self):
        chat = self.make_widget(ChatWidget)
        bar = chat._scroll.verticalScrollBar()
        bar.setRange(0, 100)
        bar.setValue(100)
        event = QWheelEvent(
            QPointF(5, 5),
            QPointF(5, 5),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )

        chat.eventFilter(chat._scroll.viewport(), event)

        self.assertTrue(chat._auto_follow_stream)

    def test_returning_to_bottom_restores_auto_follow(self):
        chat = self.make_widget(ChatWidget)
        chat._auto_follow_stream = False
        bar = chat._scroll.verticalScrollBar()
        bar.setRange(0, 100)
        bar.setValue(100)

        chat._on_scroll_changed()

        self.assertTrue(chat._auto_follow_stream)

    def test_pending_auto_scroll_does_not_override_user_position(self):
        chat = self.make_widget(ChatWidget)
        bar = chat._scroll.verticalScrollBar()
        bar.setRange(0, 100)
        bar.setValue(20)
        chat._auto_follow_stream = False

        # 模拟用户操作前已经由上一 chunk 排队的延迟回底任务。
        chat._scroll_bottom()

        self.assertEqual(bar.value(), 20)

    def test_scroll_bottom_stops_conflicting_smooth_animation(self):
        chat = self.make_widget(ChatWidget)
        native_bar = chat._scroll.verticalScrollBar()
        custom_bar = chat._scroll.delegate.vScrollBar
        native_bar.setRange(0, 100)
        custom_bar.setRange(0, 100)
        custom_bar.setValue(100, useAni=False)
        custom_bar.setValue(0)
        self.assertEqual(
            custom_bar.ani.state(), QAbstractAnimation.State.Running
        )

        chat._scroll_bottom()
        QTest.qWait(custom_bar.ani.duration() + 50)

        self.assertEqual(
            custom_bar.ani.state(), QAbstractAnimation.State.Stopped
        )
        self.assertEqual(native_bar.value(), native_bar.maximum())


if __name__ == "__main__":
    unittest.main()
