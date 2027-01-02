import unittest

from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from app.models.message import Message, MessageRole
from app.ui.chat_widget import ChatWidget

_app = QApplication.instance() or QApplication([])


def _conversation(count: int) -> list[Message]:
    messages = []
    for index in range(count):
        if index % 2 == 0:
            messages.append(Message(role=MessageRole.USER, content=f"question {index}"))
        else:
            messages.append(
                Message(role=MessageRole.ASSISTANT, content=f"answer {index}")
            )
    return messages


def _label(message: Message) -> str:
    return message.content


class _ChatWindowTestCase(unittest.TestCase):
    def make_chat(self) -> ChatWidget:
        chat = ChatWidget()
        chat.resize(520, 420)
        chat.show()
        QApplication.processEvents()
        self.addCleanup(self._delete_chat, chat)
        return chat

    @staticmethod
    def _delete_chat(chat: ChatWidget) -> None:
        chat.close()
        chat.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    @staticmethod
    def _flush_deferred_deletes() -> None:
        for _ in range(3):
            QApplication.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    @staticmethod
    def _wait_idle(chat: ChatWidget, timeout_ms: int = 8000) -> None:
        elapsed = 0
        while elapsed < timeout_ms:
            QApplication.processEvents()
            if (
                not chat._session_load_timer.isActive()
                and not chat._session_view_timer.isActive()
                and chat._build_operation is None
            ):
                return
            QTest.qWait(1)
            elapsed += 1
        raise AssertionError("session window operation did not finish")

    @staticmethod
    def _scroll_to(chat: ChatWidget, value: int) -> None:
        sb = chat._scroll.verticalScrollBar()
        sb.setValue(max(sb.minimum(), min(int(value), sb.maximum())))
        QApplication.processEvents()

    def _load_and_settle(self, chat: ChatWidget, count: int) -> list[Message]:
        messages = _conversation(count)
        chat.load_session(messages)
        self._wait_idle(chat)
        self._flush_deferred_deletes()
        return messages

    def _load_older(self, chat: ChatWidget) -> None:
        sb = chat._scroll.verticalScrollBar()
        self._scroll_to(chat, min(sb.maximum(), max(320, sb.maximum() // 2)))
        self._scroll_to(chat, 40)
        self._wait_idle(chat)

    def _load_newer(self, chat: ChatWidget) -> None:
        sb = chat._scroll.verticalScrollBar()
        self._scroll_to(chat, max(0, sb.maximum() // 2))
        self._scroll_to(chat, sb.maximum())
        self._wait_idle(chat)


class ChatWidgetWindowedHistoryTest(_ChatWindowTestCase):
    def test_long_session_builds_newest_window_in_batches_of_four(self):
        chat = self.make_chat()
        messages = _conversation(300)
        chat.load_session(messages)

        self.assertEqual(chat._loaded_start, 220)
        self.assertEqual(chat._loaded_end, 300)
        self.assertEqual(chat._build_queue, list(range(220, 300)))
        self.assertEqual(chat._layout.count(), 0)

        chat._session_load_timer.stop()
        chat._load_session_batch()
        self.assertEqual(
            [bubble.text for bubble in chat._bubbles],
            [_label(messages[i]) for i in range(220, 224)],
        )
        self.assertEqual(len(chat._bubbles), 4)
        chat._session_load_timer.start(1)

        self._wait_idle(chat)
        self.assertEqual(len(chat._bubbles), 80)
        self.assertEqual(len(chat._entry_bubbles), 80)
        self.assertEqual(chat._layout.count(), 80)
        self.assertEqual(
            [bubble.text for bubble in chat._bubbles],
            [_label(messages[i]) for i in range(220, 300)],
        )
        anchors = chat._anchor_rail.anchors()
        self.assertEqual([key for key, _ in anchors], list(range(0, 300, 2)))
        positions = chat._anchor_rail.anchor_positions()
        self.assertEqual(len(positions), 150)
        loaded = [
            key for key, text in zip(
                (key for key, _ in anchors), positions
            ) if text is not None
        ]
        self.assertEqual(loaded, list(range(220, 300, 2)))
        self.assertTrue(
            all(
                position is None
                for key, position in zip(
                    (key for key, _ in anchors), positions
                )
                if key < 220
            )
        )

    def test_scrolling_near_top_prepends_forty_and_preserves_viewport(self):
        chat = self.make_chat()
        messages = self._load_and_settle(chat, 300)
        sb = chat._scroll.verticalScrollBar()
        self.assertGreater(sb.maximum(), 600)

        self._scroll_to(chat, 500)
        self._scroll_to(chat, 180)
        chat._suppress_scroll_loading = True
        try:
            self._scroll_to(chat, 60)
            before = chat._capture_viewport_anchor()
        finally:
            chat._suppress_scroll_loading = False
        self.assertIsNotNone(before)
        before_index, before_offset = before

        chat._request_older_entries()
        self._wait_idle(chat)

        self.assertEqual(chat._loaded_start, 180)
        self.assertEqual(chat._loaded_end, 300)
        self.assertEqual(len(chat._bubbles), 120)
        self.assertEqual(
            [bubble.text for bubble in chat._bubbles],
            [_label(messages[i]) for i in range(180, 300)],
        )
        after = chat._capture_viewport_anchor()
        self.assertIsNotNone(after)
        self.assertEqual(after[0], before_index)
        self.assertLessEqual(abs(after[1] - before_offset), 1)

        positions = dict(
            zip(
                (key for key, _ in chat._anchor_rail.anchors()),
                chat._anchor_rail.anchor_positions(),
            )
        )
        self.assertIsNone(positions[178])
        self.assertIsNotNone(positions[180])
        self.assertIsNotNone(positions[298])

    def test_trimming_keeps_most_recent_160_and_releases_widgets(self):
        chat = self.make_chat()
        self._load_and_settle(chat, 300)

        self._load_older(chat)
        self.assertEqual((chat._loaded_start, chat._loaded_end), (180, 300))
        self.assertEqual(len(chat._bubbles), 120)

        self._load_older(chat)
        self.assertEqual((chat._loaded_start, chat._loaded_end), (140, 300))
        self.assertEqual(len(chat._bubbles), 160)

        newest_bubble = chat._entry_bubbles[299]
        self._load_older(chat)
        self.assertEqual((chat._loaded_start, chat._loaded_end), (100, 260))
        self.assertEqual(len(chat._bubbles), 160)
        self.assertNotIn(299, chat._entry_bubbles)
        self.assertNotIn(newest_bubble, chat._bubbles)
        self.assertTrue(sip.isdeleted(newest_bubble) or newest_bubble.isHidden())
        self._flush_deferred_deletes()
        self.assertTrue(sip.isdeleted(newest_bubble))
        self.assertEqual(
            [bubble.text for bubble in chat._bubbles][-1],
            "answer 259",
        )

        oldest_bubble = chat._entry_bubbles[100]
        self._load_newer(chat)
        self.assertEqual((chat._loaded_start, chat._loaded_end), (140, 300))
        self.assertEqual(len(chat._bubbles), 160)
        self.assertNotIn(100, chat._entry_bubbles)
        self.assertNotIn(oldest_bubble, chat._bubbles)
        self._flush_deferred_deletes()
        self.assertTrue(sip.isdeleted(oldest_bubble))
        self.assertEqual(
            [bubble.text for bubble in chat._bubbles][-1],
            "answer 299",
        )
        self.assertEqual(
            [bubble.text for bubble in chat._bubbles][0],
            "question 140",
        )

    def test_clicking_unloaded_anchor_loads_range_and_loaded_anchor_scrolls(self):
        chat = self.make_chat()
        messages = self._load_and_settle(chat, 300)
        rail = chat._anchor_rail
        anchors = rail.anchors()
        self.assertEqual(len(anchors), 150)
        self.assertTrue(all(isinstance(key, int) for key, _ in anchors))

        chat._scroll_to_anchor(10)
        self._wait_idle(chat)
        self.assertEqual(chat._loaded_start, 20)
        self.assertEqual(chat._loaded_end, 180)
        self.assertEqual(len(chat._bubbles), 160)
        self.assertEqual(
            [bubble.text for bubble in chat._bubbles],
            [_label(messages[i]) for i in range(20, 180)],
        )
        self.assertFalse(chat._auto_follow_stream)
        sb = chat._scroll.verticalScrollBar()
        target = chat._entry_bubbles[20]
        expected = target.mapTo(chat._inner, target.rect().topLeft()).y() - 12
        self.assertLessEqual(abs(sb.value() - expected), 1)
        self.assertIsNone(chat._session_load_callback)

        # Clicking an anchor whose bubble is loaded scrolls without reloading.
        generation = chat._session_load_generation
        loaded_before = list(chat._bubbles)
        chat._scroll_to_anchor(15)
        custom_bar = chat._scroll.delegate.vScrollBar
        QTest.qWait(custom_bar.ani.duration() + 50)
        QApplication.processEvents()
        self.assertEqual(chat._session_load_generation, generation)
        self.assertEqual(chat._bubbles, loaded_before)
        self.assertFalse(chat._session_load_timer.isActive())
        target = chat._entry_bubbles[30]
        expected = target.mapTo(chat._inner, target.rect().topLeft()).y() - 12
        self.assertLessEqual(abs(sb.value() - expected), 2)

        chat._on_panel_row_clicked(10)
        self._wait_idle(chat)
        self.assertEqual(chat._loaded_start, 20)

    def test_rapid_switch_cancels_batches_and_releases_old_bubbles(self):
        chat = self.make_chat()
        self._load_and_settle(chat, 300)
        old_bubbles = list(chat._bubbles)
        self.assertEqual(len(old_bubbles), 80)
        windows_before = set(QApplication.topLevelWidgets())

        chat.load_session(_conversation(300), on_complete=None)
        chat._session_load_timer.stop()
        chat._load_session_batch()
        chat._session_load_timer.stop()
        chat._load_session_batch()
        partial_bubbles = list(chat._bubbles)
        self.assertEqual(len(partial_bubbles), 8)

        completed = []
        third = _conversation(20)
        chat.load_session(third, on_complete=lambda: completed.append("third"))
        self._wait_idle(chat)

        self.assertEqual(completed, ["third"])
        self.assertEqual(len(chat._bubbles), 20)
        self.assertEqual(chat._layout.count(), 20)
        self.assertEqual(
            [bubble.text for bubble in chat._bubbles],
            [_label(message) for message in third],
        )
        self.assertEqual(
            [key for key, _ in chat._anchor_rail.anchors()],
            list(range(0, 20, 2)),
        )
        self.assertEqual(len(chat._anchor_rail.anchor_positions()), 10)
        self._flush_deferred_deletes()
        for bubble in old_bubbles + partial_bubbles:
            self.assertTrue(sip.isdeleted(bubble))
        promoted = [
            widget
            for widget in QApplication.topLevelWidgets()
            if widget not in windows_before
        ]
        self.assertEqual(promoted, [])

    def test_live_messages_append_to_window_entries_after_long_load(self):
        chat = self.make_chat()
        self._load_and_settle(chat, 200)
        self.assertEqual((chat._loaded_start, chat._loaded_end), (120, 200))
        self.assertEqual(len(chat._bubbles), 80)

        live_user = Message(role=MessageRole.USER, content="live question")
        user_bubble = chat.add_message(live_user)
        self.assertEqual(len(chat._session_entries), 201)
        self.assertEqual((chat._loaded_start, chat._loaded_end), (120, 201))
        self.assertEqual(len(chat._bubbles), 81)
        self.assertIs(chat._entry_bubbles[200], user_bubble)
        QTest.qWait(40)
        QApplication.processEvents()
        anchors = chat._anchor_rail.anchors()
        self.assertEqual(anchors[-1], (200, "live question"))
        self.assertIsNotNone(chat._anchor_rail.anchor_positions()[-1])
        self.assertEqual(len(anchors), 101)

        live_assistant = Message(role=MessageRole.ASSISTANT, content="live answer")
        assistant_bubble = chat.add_message(live_assistant)
        QTest.qWait(40)
        QApplication.processEvents()
        self.assertEqual(len(chat._session_entries), 202)
        self.assertIs(chat.last_bubble(), assistant_bubble)
        self.assertEqual(len(chat._bubbles), 82)
        self.assertEqual(chat._anchor_rail.anchors()[-1], (200, "live question"))
        self.assertIs(chat._anchor_rail.anchor_positions()[-1] is not None, True)

    def test_thousand_message_session_keeps_window_small(self):
        chat = self.make_chat()
        messages = self._load_and_settle(chat, 1000)
        self.assertEqual((chat._loaded_start, chat._loaded_end), (920, 1000))
        self.assertEqual(len(chat._bubbles), 80)
        self.assertEqual(len(chat._entry_bubbles), 80)
        self.assertEqual(
            [bubble.text for bubble in chat._bubbles],
            [_label(messages[i]) for i in range(920, 1000)],
        )
        anchors = chat._anchor_rail.anchors()
        self.assertEqual(len(anchors), 500)
        positions = chat._anchor_rail.anchor_positions()
        self.assertEqual(sum(position is not None for position in positions), 40)
        self.assertTrue(all(isinstance(key, int) for key, _ in anchors))

        old_bubbles = list(chat._bubbles)
        chat._scroll_to_anchor(0)
        self._wait_idle(chat)
        self.assertEqual((chat._loaded_start, chat._loaded_end), (0, 160))
        self.assertEqual(len(chat._bubbles), 160)
        self.assertEqual(
            [bubble.text for bubble in chat._bubbles],
            [_label(messages[i]) for i in range(0, 160)],
        )
        self._flush_deferred_deletes()
        for bubble in old_bubbles:
            self.assertTrue(sip.isdeleted(bubble))
        self.assertEqual(len(chat._anchor_rail.anchors()), 500)


if __name__ == "__main__":
    unittest.main()
