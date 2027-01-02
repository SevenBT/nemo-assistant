"""Controller behavior with lazy SessionManager summaries and background loads."""
import json
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock
from unittest.mock import Mock, patch

from PyQt6.QtWidgets import QApplication

from app.models.message import Message, MessageRole
from app.models.session import Session
from app.storage import session_manager as sm_mod
from app.storage.session_manager import SessionManager, SessionSummary
from app.ui.chat_session_controller import ChatSessionController

_app = QApplication.instance() or QApplication([])


def _write_session(directory: Path, session: Session) -> None:
    (directory / f"{session.id}.json").write_text(
        json.dumps(session.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _make_session(session_id: str, *, updated_at: float, content: str) -> Session:
    session = Session(id=session_id, title=f"title-{session_id}", updated_at=updated_at)
    session.messages = [Message(role=MessageRole.USER, content=content)]
    return session


def _wait_until(predicate, timeout=3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    QApplication.processEvents()
    return predicate()


class FakeSignal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def emit(self, *args):
        for callback in list(self.callbacks):
            callback(*args)


class FakeWorker:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.text_chunk = FakeSignal()
        self.tool_event = FakeSignal()
        self.need_input = FakeSignal()
        self.new_turn = FakeSignal()
        self.done = FakeSignal()
        self.finished = FakeSignal()
        self.started = False
        self.cancelled = False

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True


class FakeChat:
    def __init__(self):
        self.loaded = []
        self.begin_loading_calls = 0
        self.stop_typing_calls = 0
        self.start_typing_calls = 0

    def load_session(self, messages, *, on_complete=None):
        self.loaded.append(list(messages))
        if on_complete is not None:
            on_complete()

    def begin_session_loading(self):
        self.begin_loading_calls += 1

    def add_message(self, message):
        return None

    def last_bubble(self):
        return None

    def stop_typing(self):
        self.stop_typing_calls += 1

    def start_typing(self):
        self.start_typing_calls += 1

    def scroll_bottom(self):
        pass


class FakeInput:
    def __init__(self):
        self.running = False
        self.focus_calls = 0

    def focus(self):
        self.focus_calls += 1

    def set_running(self, running):
        self.running = running

    def set_cancelling(self, cancelling):
        self.running = not cancelling

    def take_pending_attachments(self):
        return []

    def set_text(self, text):
        self.text = text

    def end_edit(self, clear=False):
        pass

    def begin_edit(self, text, attachments):
        pass

    def add_pending_attachments(self, attachments):
        pass


class FakePanel:
    def __init__(self):
        self.loads = []
        self.selected = []
        self.titles = []
        self.active_reading = ""

    def load(self, sessions, selected_id=""):
        self.loads.append((list(sessions), selected_id))

    def select(self, sid):
        self.selected.append(sid)

    def update_title(self, sid, title):
        self.titles.append((sid, title))

    def set_active_reading(self, sid):
        self.active_reading = sid


class LazySessionControllerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self._patcher = mock.patch.object(sm_mod, "SESSIONS_DIR", self.dir)
        self._patcher.start()
        self.addCleanup(self._patcher.stop)

        # A is the most recent active session -> restored by SessionManager.
        # B and C are cold on disk. Z is archived and never loaded.
        _write_session(self.dir, _make_session("A", updated_at=300.0, content="a"))
        _write_session(self.dir, _make_session("B", updated_at=200.0, content="b"))
        _write_session(self.dir, _make_session("C", updated_at=100.0, content="c"))
        archived = _make_session("Z", updated_at=400.0, content="z")
        archived.archived = True
        _write_session(self.dir, archived)

        self.mgr = SessionManager()
        self.assertEqual(self.mgr.loaded_count(), 1)
        self.assertIsNotNone(self.mgr.get_loaded("A"))
        self.assertIsNone(self.mgr.get_loaded("B"))

        self.chat = FakeChat()
        self.input = FakeInput()
        self.panel = FakePanel()
        self.tool_status = Mock()
        self.registry = Mock()
        self.llm = Mock()
        self.prompt_builder = Mock()
        self.prompt_builder.build.return_value = [{"role": "system", "content": "s"}]
        self.workers = []

        def worker_factory(**kwargs):
            worker = FakeWorker(**kwargs)
            self.workers.append(worker)
            return worker

        self.controller = ChatSessionController(
            parent=None,
            session_mgr=self.mgr,
            llm_gateway=self.llm,
            registry=self.registry,
            prompt_builder=self.prompt_builder,
            chat=self.chat,
            input_widget=self.input,
            session_panel=self.panel,
            tool_status=self.tool_status,
            agent_worker_factory=worker_factory,
        )
        self.controller.init_sessions()

    def tearDown(self):
        # Let any intentionally released background load finish before the
        # temporary session directory is cleaned up.
        self.controller.cleanup()

    def test_init_uses_summaries_without_loading_cold_sessions(self):
        self.controller.cleanup()

        self.mgr = SessionManager()
        self.assertIsNone(self.mgr.get_loaded("B"))
        self.chat = FakeChat()
        self.input = FakeInput()
        self.panel = FakePanel()
        self.controller = ChatSessionController(
            parent=None,
            session_mgr=self.mgr,
            llm_gateway=self.llm,
            registry=self.registry,
            prompt_builder=self.prompt_builder,
            chat=self.chat,
            input_widget=self.input,
            session_panel=self.panel,
            tool_status=self.tool_status,
            agent_worker_factory=lambda **kw: FakeWorker(**kw),
        )
        fake_cfg = SimpleNamespace(
            activeReadingSessionId="active-reading-id",
            get=lambda key: "B",
            set=lambda key, value: None,
        )
        with patch("app.ui.chat_session_controller.cfg", fake_cfg):
            self.controller.init_sessions()

        sessions, selected = self.panel.loads[-1]
        self.assertEqual([s.id for s in sessions], ["A", "B", "C"])
        self.assertTrue(all(isinstance(s, SessionSummary) for s in sessions))
        self.assertEqual(selected, "A")
        self.assertEqual(self.controller.current_session_id, "A")
        self.assertEqual([m.content for m in self.chat.loaded[-1]], ["a"])
        # Active-reading marker check uses summaries, not full loads.
        self.assertEqual(self.panel.active_reading, "B")
        self.assertEqual(self.mgr.loaded_count(), 1)
        self.assertIsNone(self.mgr.get_loaded("B"))

    def test_switch_cold_session_loads_in_background_and_protects_pending(self):
        self.controller.switch_session("B")
        self.assertEqual(self.controller.current_session_id, "B")
        self.assertEqual(self.controller._pending_session_load[0], "B")
        self.assertIn("B", self.mgr.protected_ids)
        # Previous current session stays protected while the cold load runs.
        self.assertIn("A", self.mgr.protected_ids)
        self.assertGreaterEqual(self.chat.begin_loading_calls, 1)
        self.assertTrue(
            _wait_until(lambda: self.controller._pending_session_load is None)
        )
        self.assertEqual([m.content for m in self.chat.loaded[-1]], ["b"])
        self.assertIsNotNone(self.mgr.get_loaded("B"))
        self.assertIn("B", self.mgr.protected_ids)
        self.assertNotIn("A", self.mgr.protected_ids)

    def test_blocked_cold_load_is_ignored_after_newer_switch(self):
        self.assertIsNotNone(self.mgr.get("C"))  # make C warm before switching
        original = self.mgr.load_session_with_version
        started = threading.Event()
        release = threading.Event()

        def wrapped(sid):
            if sid == "B":
                started.set()
                release.wait(5)
            return original(sid)

        self.mgr.load_session_with_version = wrapped
        try:
            self.controller.switch_session("B")
            self.assertTrue(started.wait(3))
            # While B is still loading, user input must not be delivered.
            self.controller.submit("blocked input")
            self.assertEqual(self.workers, [])
            self.assertIn("A", self.mgr.protected_ids)

            self.controller.switch_session("C")
            self.assertEqual(self.controller.current_session_id, "C")
            self.assertIsNone(self.controller._pending_session_load)
            self.assertEqual([m.content for m in self.chat.loaded[-1]], ["c"])
        finally:
            release.set()

        # The stale completion for B is still processed by Qt but ignored.
        time.sleep(0.05)
        for _ in range(10):
            QApplication.processEvents()
            time.sleep(0.005)
        self.assertEqual(self.controller.current_session_id, "C")
        self.assertEqual([m.content for m in self.chat.loaded[-1]], ["c"])
        self.assertEqual(self.workers, [])

    def test_stale_data_version_triggers_background_retry(self):
        original = self.mgr.load_session_with_version
        started = threading.Event()
        release = threading.Event()
        calls = []

        def wrapped(sid):
            calls.append(sid)
            if sid == "B" and len(calls) == 1:
                session, version = original(sid)
                started.set()
                release.wait(5)
                return session, version - 1
            return original(sid)

        self.mgr.load_session_with_version = wrapped
        try:
            self.controller.switch_session("B")
            self.assertTrue(started.wait(3))
            self.mgr.add_message("B", Message(role=MessageRole.USER, content="fresh"))
            release.set()
            self.assertTrue(
                _wait_until(
                    lambda: self.controller._pending_session_load is None
                    and self.chat.loaded
                    and any(m.content == "fresh" for m in self.chat.loaded[-1])
                )
            )
        finally:
            release.set()

        self.assertEqual(self.controller.current_session_id, "B")
        self.assertGreaterEqual(calls.count("B"), 2)
        self.assertIn("fresh", [m.content for m in self.chat.loaded[-1]])

    def test_failed_cold_load_recovers_previous_session_and_never_misroutes(self):
        (self.dir / "B.json").unlink()
        self.controller.switch_session("B")
        # Loading state blocks submission to the not-yet-available session.
        self.controller.submit("blocked input")
        self.assertEqual(self.workers, [])
        self.assertTrue(
            _wait_until(lambda: self.controller.current_session_id == "A")
        )
        self.assertIsNone(self.controller._pending_session_load)
        self.assertIn("A", self.panel.selected)
        self.assertEqual([m.content for m in self.chat.loaded[-1]], ["a"])

        self.controller.submit("allowed input")
        self.assertEqual(len(self.workers), 1)
        self.assertEqual(self.workers[0].kwargs["session_id"], "A")
        self.assertEqual(self.workers[0].kwargs["api_messages"], [{"role": "system", "content": "s"}])
        session_a = self.mgr.get_loaded("A")
        self.assertEqual(session_a.messages[0].content, "a")
        self.assertEqual(session_a.messages[1].content, "allowed input")
        self.assertFalse((self.dir / "B.json").exists())
        self.assertTrue(self.mgr.has_summary("B"))

    def test_worker_pins_session_until_finished_and_edit_settings_are_protected(self):
        self.controller.submit("run")
        self.assertEqual(len(self.workers), 1)
        worker = self.workers[0]
        self.assertIn("A", self.mgr.protected_ids)

        # Switch to an already loaded C; the running worker keeps A pinned.
        self.mgr.get("C")
        self.controller.switch_session("C")
        self.assertIn("C", self.mgr.protected_ids)
        self.assertIn("A", self.mgr.protected_ids)
        self.controller._on_done("A", {"ok": True}, worker)
        self.assertNotIn("A", self.mgr.protected_ids)
        self.assertIn("C", self.mgr.protected_ids)

        # Opening settings for a cold session pins the complete object.
        self.assertIsNone(self.mgr.get_loaded("B"))
        observed = {}
        manager = self.mgr

        class FakeDialog:
            def __init__(self, session, parent):
                observed["sid"] = session.id
                observed["protected"] = set(manager.protected_ids)

            def exec(self):
                return False

        with patch("app.ui.chat_session_controller.SessionSettingsDialog", FakeDialog):
            self.controller.open_session_settings("B")
        self.assertEqual(observed["sid"], "B")
        self.assertIn("B", observed["protected"])
        self.assertNotIn("B", self.mgr.protected_ids)
        self.assertEqual(self.controller._settings_session_id, None)

    def test_switch_to_cancelling_session_restores_cancel_ui(self):
        self.controller.submit("run")
        worker = self.workers[0]
        self.controller.cancel_worker("A")
        self.assertTrue(worker.cancelled)
        self.mgr.get("C")
        self.controller.switch_session("C")
        self.controller.switch_session("A")
        self.assertTrue(_wait_until(lambda: self.controller._loading_session_id is None))
        self.assertFalse(self.input.running)
        self.assertIn("A", self.mgr.protected_ids)
        self.assertEqual(len(self.chat.loaded[-1]), 3)
        self.assertEqual(self.chat.loaded[-1][0].content, "a")
        self.assertEqual(self.chat.loaded[-1][1].content, "run")


if __name__ == "__main__":
    unittest.main()
