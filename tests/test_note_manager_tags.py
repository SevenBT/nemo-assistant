"""note_manager 批量标签查询（消除 N+1）正确性测试。"""
import tempfile
import unittest
from pathlib import Path

from app.storage.db_manager import DatabaseManager
from app.storage.note_manager import NoteManager


class BatchTagsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        db = DatabaseManager(Path(self._tmp.name) / "notes.db")
        self.mgr = NoteManager(db)

    def test_get_notes_attaches_correct_tags(self):
        n1 = self.mgr.create(title="A")
        n2 = self.mgr.create(title="B")
        n3 = self.mgr.create(title="C")  # 无标签
        self.mgr.update(n1.id, title="A", content="", tags=["工作", "重要"])
        self.mgr.update(n2.id, title="B", content="", tags=["个人"])

        notes = {n.id: n for n in self.mgr.get_notes()}

        self.assertEqual(sorted(notes[n1.id].tags), ["工作", "重要"])
        self.assertEqual(notes[n2.id].tags, ["个人"])
        self.assertEqual(notes[n3.id].tags, [])

    def test_tag_queries_preserve_counts_search_and_deleted_note_behavior(self):
        first = self.mgr.create(title="First")
        second = self.mgr.create(title="Second")
        self.mgr.update(first.id, title=first.title, content="", tags=["shared", "first-only"])
        self.mgr.update(second.id, title=second.title, content="", tags=["shared"])

        self.assertEqual(self.mgr.get_all_tags(), ["first-only", "shared"])
        self.assertEqual(
            self.mgr.get_all_tags_with_count(),
            [("first-only", 1), ("shared", 2)],
        )
        self.assertEqual(self.mgr.get_tag_count("shared"), 2)
        tagged = {note.id: note.tags for note in self.mgr.search_by_tag("shared")}
        self.assertEqual(tagged, {
            first.id: ["shared", "first-only"],
            second.id: ["shared"],
        })

        self.mgr.delete(first.id)

        self.assertEqual(self.mgr.get_tag_count("shared"), 1)
        self.assertEqual([note.id for note in self.mgr.search_by_tag("shared")], [second.id])
        self.assertEqual(
            self.mgr.get_all_tags_with_count(),
            [("first-only", 0), ("shared", 1)],
        )


if __name__ == "__main__":
    unittest.main()
