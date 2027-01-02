"""Lazy session loading, summaries, eviction and cold-write tests."""
import json
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from app.models.attachment import Attachment
from app.models.message import Message, MessageRole, ToolCall
from app.models.session import Session
from app.storage import session_manager as sm_mod
from app.storage.session_manager import SessionManager, SessionSummary


def _write_session(directory: Path, session: Session) -> None:
    (directory / f"{session.id}.json").write_text(
        json.dumps(session.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _read_json(directory: Path, session_id: str) -> dict:
    return json.loads((directory / f"{session_id}.json").read_text(encoding="utf-8"))


def _rich_session(session_id: str, *, updated_at: float) -> Session:
    session = Session(
        id=session_id,
        title="rich title",
        updated_at=updated_at,
        system_prompt="system rules",
        loaded_tool_ids=["tool_a", "tool_b"],
    )
    session.created_at = 1000.0
    session.messages = [
        Message(
            id="m-user",
            role=MessageRole.USER,
            content="look at this",
            timestamp=1001.0,
            attachments=[
                Attachment(
                    file_path="/tmp/synthetic.png",
                    file_name="synthetic.png",
                    file_type="image",
                    file_size=123,
                )
            ],
        ),
        Message(
            id="m-assistant",
            role=MessageRole.ASSISTANT,
            content="calling tool",
            timestamp=1002.0,
            tool_calls=[
                ToolCall(
                    id="call-1",
                    name="read_file",
                    arguments={"path": "a.txt"},
                    result={"status": "success", "data": {"text": "ok"}},
                    status="success",
                    extra_content={"provider": "x"},
                )
            ],
            reasoning_content="thinking",
            provider_state={"sig": "abc"},
        ),
        Message(
            id="m-tool",
            role=MessageRole.TOOL,
            content="tool output",
            timestamp=1003.0,
            tool_call_id="call-1",
        ),
    ]
    return session


class SessionManagerLazyTest(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self._patcher = mock.patch.object(sm_mod, "SESSIONS_DIR", self.dir)
        self._patcher.start()
        self.addCleanup(self._patcher.stop)

    def test_startup_keeps_only_summaries_and_first_active_session(self):
        for i in range(5):
            session = Session(
                id=f"active-{i}",
                title=f"Active {i}",
                updated_at=100.0 + i,
            )
            session.messages = [
                Message(role=MessageRole.USER, content="x" * 200) for _ in range(20)
            ]
            _write_session(self.dir, session)
        for i in range(3):
            archived = Session(
                id=f"archived-{i}",
                title=f"Archived {i}",
                archived=True,
                updated_at=200.0 + i,
            )
            archived.messages = [Message(role=MessageRole.USER, content="y")]
            _write_session(self.dir, archived)

        mgr = SessionManager()

        summaries = mgr.get_session_summaries()
        self.assertEqual([s.id for s in summaries], [f"active-{i}" for i in range(4, -1, -1)])
        self.assertTrue(all(isinstance(s, SessionSummary) for s in summaries))
        self.assertFalse(any(hasattr(s, "messages") for s in summaries))
        archived = mgr.get_archived_session_summaries()
        self.assertEqual({s.id for s in archived}, {f"archived-{i}" for i in range(3)})
        self.assertTrue(all(s.archived for s in archived))

        # Only the first active session is restored as a full object.
        self.assertEqual(mgr.loaded_count(), 1)
        loaded = mgr.get_loaded("active-4")
        self.assertIsNotNone(loaded)
        self.assertEqual(len(loaded.messages), 20)
        self.assertIsNone(mgr.get_loaded("active-3"))
        self.assertIsNone(mgr.get_loaded("active-0"))
        self.assertIsNone(mgr.get_loaded("archived-0"))

        # Listing never loads or retains message lists.
        mgr.get_sessions()
        mgr.get_archived_sessions()
        self.assertEqual(mgr.loaded_count(), 1)

    def test_protected_session_survives_while_idle_lru_capacity_is_one(self):
        mgr = SessionManager()
        for i in range(5):
            mgr.create(title=f"s{i}")
        self.assertEqual(mgr.loaded_count(), 1)
        ids = [s.id for s in mgr.get_session_summaries()]
        protected = ids[0]
        mgr.set_protected_sessions({protected})

        other = mgr.get(ids[-1])
        self.assertIsNotNone(other)
        self.assertEqual(mgr.loaded_count(), 2)
        self.assertIsNotNone(mgr.get_loaded(protected))
        self.assertIsNotNone(mgr.get_loaded(ids[-1]))

        # Loading another releasable session evicts the older idle one,
        # never the protected or save-failed one.
        mgr.get(ids[-2])
        self.assertEqual(mgr.loaded_count(), 2)
        self.assertIsNotNone(mgr.get_loaded(protected))
        self.assertIsNotNone(mgr.get_loaded(ids[-2]))
        self.assertIsNone(mgr.get_loaded(ids[-1]))

        # Releasing protection allows eviction down to the single idle slot.
        mgr.set_protected_sessions(set())
        self.assertEqual(mgr.loaded_count(), 1)
        self.assertIsNotNone(mgr.get_loaded(ids[-2]))
        self.assertIsNone(mgr.get_loaded(protected))

    def test_cold_mutations_preserve_unrelated_fields_and_message_order(self):
        target = _rich_session("target", updated_at=100.0)
        other = Session(id="other", title="newest", updated_at=500.0)
        other.messages = [Message(role=MessageRole.USER, content="hi")]
        _write_session(self.dir, target)
        _write_session(self.dir, other)

        mgr = SessionManager()
        self.assertEqual(mgr.loaded_count(), 1)
        self.assertIsNone(mgr.get_loaded("target"))
        original = _read_json(self.dir, "target")

        mgr.rename("target", "renamed")
        after = _read_json(self.dir, "target")
        self.assertEqual(after["title"], "renamed")
        self.assertEqual(after["messages"], original["messages"])
        self.assertEqual(after["system_prompt"], original["system_prompt"])
        self.assertEqual(after["loaded_tool_ids"], original["loaded_tool_ids"])
        self.assertEqual(after["created_at"], original["created_at"])
        self.assertEqual(after["updated_at"], original["updated_at"])
        self.assertEqual(after["pinned"], original["pinned"])
        self.assertEqual(after["archived"], original["archived"])
        self.assertEqual(mgr.get_summary("target").title, "renamed")

        mgr.pin_session("target", True)
        pinned = _read_json(self.dir, "target")
        self.assertTrue(pinned["pinned"])
        self.assertEqual(pinned["messages"], original["messages"])
        self.assertEqual(pinned["loaded_tool_ids"], original["loaded_tool_ids"])
        self.assertEqual(pinned["system_prompt"], original["system_prompt"])

        mgr.update_system_prompt("target", "new prompt")
        updated_prompt = _read_json(self.dir, "target")
        self.assertEqual(updated_prompt["system_prompt"], "new prompt")
        self.assertEqual(updated_prompt["messages"], original["messages"])
        self.assertEqual(updated_prompt["loaded_tool_ids"], original["loaded_tool_ids"])

        mgr.archive("target")
        archived = _read_json(self.dir, "target")
        self.assertTrue(archived["archived"])
        self.assertFalse(archived["pinned"])
        self.assertEqual(archived["messages"], original["messages"])
        self.assertEqual(archived["loaded_tool_ids"], original["loaded_tool_ids"])
        self.assertEqual(
            [s.id for s in mgr.get_archived_session_summaries()], ["target"]
        )

        mgr.unarchive("target")
        restored = _read_json(self.dir, "target")
        self.assertFalse(restored["archived"])
        self.assertEqual(restored["messages"], original["messages"])
        self.assertEqual(restored["loaded_tool_ids"], original["loaded_tool_ids"])
        self.assertEqual(restored["system_prompt"], "new prompt")
        self.assertIn("target", [s.id for s in mgr.get_session_summaries()])

    def test_summary_is_not_persistable(self):
        mgr = SessionManager()
        summary = mgr.get_session_summaries()
        session = mgr.create(title="real")
        with self.assertRaises(TypeError):
            mgr._save(SessionSummary(
                id="bad", title="bad", source="manual", pinned=False,
                archived=False, sort_order=0, updated_at=0.0,
            ))
        self.assertFalse((self.dir / "bad.json").exists())
        self.assertIsInstance(mgr.get_summary(session.id), SessionSummary)
        self.assertEqual(summary, [])

    def test_save_failure_keeps_recoverable_data_and_summary_stable(self):
        mgr = SessionManager()
        session = mgr.create(title="stable")
        sid = session.id
        mgr.add_message(sid, Message(role=MessageRole.USER, content="first"))
        before = _read_json(self.dir, sid)
        others = [mgr.create(title=f"other-{i}") for i in range(4)]
        self.assertIsNone(mgr.get_loaded(sid))
        mgr.get(sid)

        real_replace = sm_mod.os.replace

        def fail_target(src, dst):
            if Path(dst).name == f"{sid}.json":
                raise OSError("disk full")
            return real_replace(src, dst)

        with mock.patch.object(sm_mod.os, "replace", side_effect=fail_target):
            with self.assertRaises(OSError):
                mgr.add_message(sid, Message(role=MessageRole.USER, content="second"))
            self.assertEqual(_read_json(self.dir, sid), before)
            self.assertEqual(mgr.get_summary(sid).title, "stable")
            self.assertIn(sid, mgr._save_failed)

            # Other sessions loading does not evict the unsaved session.
            for other in others:
                mgr.get(other.id)
            self.assertIsNotNone(mgr.get_loaded(sid))
            self.assertEqual(len(mgr.get_loaded(sid).messages), 2)

        # Retry succeeds and publishes both memory changes and summary.
        mgr.save_session(sid)
        after = _read_json(self.dir, sid)
        self.assertEqual([m["content"] for m in after["messages"]], ["first", "second"])
        self.assertNotIn(sid, mgr._save_failed)
        self.assertEqual(mgr.get_summary(sid).title, "stable")
        self.assertEqual(mgr.get_summary(sid).updated_at, after["updated_at"])
        self.assertTrue(real_replace is sm_mod.os.replace)

    def test_failed_rename_keeps_old_summary_until_atomic_replace_succeeds(self):
        mgr = SessionManager()
        session = mgr.create(title="before")
        sid = session.id
        before = _read_json(self.dir, sid)

        with mock.patch.object(
            sm_mod.os, "replace", side_effect=OSError("denied")
        ):
            with self.assertRaises(OSError):
                mgr.rename(sid, "after")
        self.assertEqual(_read_json(self.dir, sid), before)
        self.assertEqual(mgr.get_summary(sid).title, "before")

        mgr.rename(sid, "after")
        self.assertEqual(_read_json(self.dir, sid)["title"], "after")
        self.assertEqual(mgr.get_summary(sid).title, "after")

    def test_batch_reorder_processes_every_item_and_reports_failure(self):
        mgr = SessionManager()
        sessions = [mgr.create(title=f"p{i}") for i in range(3)]
        for session in sessions:
            mgr.pin_session(session.id, True)
        s0, s1, s2 = sessions[0].id, sessions[1].id, sessions[2].id
        original_orders = {
            sid: _read_json(self.dir, sid)["sort_order"] for sid in (s0, s1, s2)
        }
        real_replace = sm_mod.os.replace
        failed_target = f"{s0}.json"

        def flaky_replace(src, dst):
            if Path(dst).name == failed_target:
                raise OSError("locked")
            return real_replace(src, dst)

        with mock.patch.object(sm_mod.os, "replace", side_effect=flaky_replace):
            with self.assertRaises(OSError):
                mgr.reorder_sessions([s0, s1, s2])

        # The failing item keeps its old persisted order; later items still apply.
        self.assertEqual(_read_json(self.dir, s0)["sort_order"], original_orders[s0])
        self.assertEqual(_read_json(self.dir, s1)["sort_order"], 1)
        self.assertEqual(_read_json(self.dir, s2)["sort_order"], 2)

    def test_delete_invalidates_late_loads_and_never_resurrects_file(self):
        mgr = SessionManager()
        keep = mgr.create(title="keep")
        gone = mgr.create(title="gone")
        gone_id = gone.id
        path = self.dir / f"{gone_id}.json"
        self.assertTrue(path.exists())
        mgr.delete(gone_id)
        self.assertFalse(path.exists())
        self.assertFalse(mgr.has_summary(gone_id))
        self.assertIsNone(mgr.get_loaded(gone_id))
        self.assertIsNone(mgr.get(gone_id))
        self.assertIsNone(mgr.load_session_with_version(gone_id))
        self.assertFalse(path.exists())
        self.assertIsNotNone(mgr.get(keep.id))

        # A load already in flight when delete arrives must not leave the
        # deleted record cached or recreate its file.
        other = mgr.create(title="other")
        older = Session(id="cold-delete", title="cold", updated_at=1.0)
        older.messages = [Message(role=MessageRole.USER, content="cold")]
        _write_session(self.dir, older)
        self.assertGreater(other.updated_at, 1.0)
        mgr2 = SessionManager()
        self.assertIsNone(mgr2.get_loaded("cold-delete"))

        started = threading.Event()
        release = threading.Event()
        real_load = sm_mod.json.load

        def slow_load(fp, *args, **kwargs):
            started.set()
            release.wait(5)
            return real_load(fp, *args, **kwargs)

        result = []

        def loader():
            result.append(mgr2.load_session("cold-delete"))

        def deleter():
            mgr2.delete("cold-delete")

        with mock.patch.object(sm_mod.json, "load", side_effect=slow_load):
            load_thread = threading.Thread(target=loader)
            load_thread.start()
            self.assertTrue(started.wait(5))
            delete_thread = threading.Thread(target=deleter)
            delete_thread.start()
            # Delete waits for the per-session lock held by the loader.
            time.sleep(0.05)
            self.assertTrue(delete_thread.is_alive())
            release.set()
            load_thread.join(5)
            delete_thread.join(5)

        self.assertFalse(load_thread.is_alive())
        self.assertFalse(delete_thread.is_alive())
        self.assertEqual(len(result), 1)
        self.assertIsNone(mgr2.get_loaded("cold-delete"))
        self.assertFalse(mgr2.has_summary("cold-delete"))
        self.assertFalse((self.dir / "cold-delete.json").exists())
        self.assertIsNone(mgr2.get("cold-delete"))

    def test_concurrent_same_session_loads_share_one_read(self):
        target = Session(id="same", title="same", updated_at=10.0)
        target.messages = [Message(role=MessageRole.USER, content="shared")]
        other = Session(id="newer", title="newer", updated_at=20.0)
        _write_session(self.dir, target)
        _write_session(self.dir, other)
        mgr = SessionManager()
        self.assertIsNone(mgr.get_loaded("same"))

        real_load = sm_mod.json.load
        load_calls = []
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def counting_load(fp, *args, **kwargs):
            load_calls.append(1)
            return real_load(fp, *args, **kwargs)

        def worker():
            try:
                barrier.wait(5)
                results.append(mgr.load_session("same"))
            except Exception as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        with mock.patch.object(sm_mod.json, "load", side_effect=counting_load):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertIs(results[0], results[1])
        self.assertEqual(len(load_calls), 1)
        self.assertEqual(results[0].messages[0].content, "shared")
        self.assertEqual(mgr.loaded_count(), 1)

    def test_concurrent_tool_retention_and_message_append_preserve_both(self):
        mgr = SessionManager()
        session = mgr.create(title="concurrent")
        sid = session.id

        def append_messages():
            for i in range(15):
                mgr.add_message(sid, Message(role=MessageRole.USER, content=f"m{i}"))

        def retain_tools():
            for i in range(15):
                mgr.remember_loaded_tools(sid, (f"tool_{i}",))

        threads = [
            threading.Thread(target=append_messages),
            threading.Thread(target=retain_tools),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)

        data = _read_json(self.dir, sid)
        self.assertEqual(len(data["messages"]), 15)
        self.assertEqual(data["loaded_tool_ids"], [f"tool_{i}" for i in range(15)])


if __name__ == "__main__":
    unittest.main()
