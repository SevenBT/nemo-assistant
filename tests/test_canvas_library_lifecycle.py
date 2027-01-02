"""Canvas editor idle-shutdown lifecycle tests (timers, retries, stale callbacks)."""
import time
from unittest.mock import Mock

from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, Qt
from PyQt6.QtWidgets import QApplication, QWidget

import app.ui.canvas_library as canvas_library
from app.storage.canvas_store import CanvasDocumentStore
from app.ui.canvas_library import CanvasLibrary


class _TestEditor(QWidget):
    def __init__(self, *, flush=True, close_result=True):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._bridge = Mock()
        self._bridge.flush.return_value = flush
        self.close_calls = 0
        self.close_result = close_result

    def close(self):
        self.close_calls += 1
        if not self.close_result:
            return False
        return super().close()


def _make_library(qtbot, tmp_path):
    library = CanvasLibrary(
        store=CanvasDocumentStore(tmp_path / "documents"),
        dist_dir=tmp_path / "missing",
    )
    qtbot.addWidget(library)
    return library


def _make_editor(library, document_id: str, *, flush=True, close_result=True):
    editor = _TestEditor(flush=flush, close_result=close_result)
    library._editors[document_id] = editor
    library._pages.addWidget(editor)
    return editor


def _wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.002)
    QApplication.processEvents()
    return predicate()


def _flush_deferred_deletes():
    for _ in range(10):
        QApplication.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        time.sleep(0.002)
        if True:
            QApplication.processEvents()


def test_returning_to_library_schedules_exactly_one_timer(
    qtbot, tmp_path, monkeypatch
):
    monkeypatch.setattr(canvas_library, "_CANVAS_EDITOR_IDLE_TIMEOUT_MS", 10_000)
    library = _make_library(qtbot, tmp_path)
    editor = _make_editor(library, "doc")
    library._show_embedded_editor(editor)

    library.show_library()

    assert list(library._editor_shutdown_timers) == ["doc"]
    timer = library._editor_shutdown_timers["doc"]
    assert timer.isActive()
    assert timer.interval() == 10_000
    assert timer.remainingTime() > 9_000
    assert library._pages.currentWidget() is library._splitter
    assert "doc" in library._editors
    assert editor.close_calls == 0


def test_reopening_within_countdown_cancels_timer_and_reschedules_fresh(
    qtbot, tmp_path, monkeypatch
):
    monkeypatch.setattr(canvas_library, "_CANVAS_EDITOR_IDLE_TIMEOUT_MS", 10_000)
    library = _make_library(qtbot, tmp_path)
    editor = _make_editor(library, "doc")

    library._show_embedded_editor(editor)
    library.show_library()
    first_timer = library._editor_shutdown_timers["doc"]
    first_sequence = library._editor_shutdown_sequences["doc"]

    # Returning to the editor cancels the countdown and clears the timer.
    library._show_embedded_editor(editor)
    assert "doc" not in library._editor_shutdown_timers
    assert not first_timer.isActive()
    assert library._pages.currentWidget() is editor
    assert editor.close_calls == 0

    # Returning to the library again starts a fresh full interval.
    library.show_library()
    second_timer = library._editor_shutdown_timers["doc"]
    assert second_timer is not first_timer
    assert second_timer.isActive()
    assert second_timer.remainingTime() > 9_000
    assert library._editor_shutdown_sequences["doc"] > first_sequence
    assert editor.close_calls == 0


def test_expiry_flushes_closes_removes_and_releases_editor(
    qtbot, tmp_path, monkeypatch
):
    monkeypatch.setattr(canvas_library, "_CANVAS_EDITOR_IDLE_TIMEOUT_MS", 20)
    library = _make_library(qtbot, tmp_path)
    editor = _make_editor(library, "doc")

    library._show_embedded_editor(editor)
    library.show_library()

    assert _wait_until(lambda: "doc" not in library._editors)
    assert library._editor_shutdown_timers == {}
    assert editor.close_calls == 1
    editor._bridge.flush.assert_called_once_with()
    assert library._pages.indexOf(editor) < 0
    assert library.close_editors() is True

    _flush_deferred_deletes()
    assert sip.isdeleted(editor)


def test_two_editors_keep_independent_timers_and_close_together(
    qtbot, tmp_path, monkeypatch
):
    monkeypatch.setattr(canvas_library, "_CANVAS_EDITOR_IDLE_TIMEOUT_MS", 25)
    library = _make_library(qtbot, tmp_path)
    first = _make_editor(library, "first")
    second = _make_editor(library, "second")

    library._show_embedded_editor(first)
    library.show_library()
    library._show_embedded_editor(second)
    library.show_library()
    # Both documents have their own timer; closing one does not cancel the other.
    assert set(library._editor_shutdown_timers) == {"first", "second"}
    assert (
        library._editor_shutdown_timers["first"]
        is not library._editor_shutdown_timers["second"]
    )

    assert _wait_until(lambda: not library._editors)
    assert first.close_calls == 1
    assert second.close_calls == 1
    assert library._editor_shutdown_timers == {}
    _flush_deferred_deletes()
    assert sip.isdeleted(first) and sip.isdeleted(second)


def test_switching_to_another_module_does_not_schedule_shutdown(
    qtbot, tmp_path, monkeypatch
):
    monkeypatch.setattr(canvas_library, "_CANVAS_EDITOR_IDLE_TIMEOUT_MS", 20)
    library = _make_library(qtbot, tmp_path)
    editor = _make_editor(library, "doc")
    library._show_embedded_editor(editor)
    library.hide()  # leaves Canvas module without pressing back
    assert _wait_until(lambda: False, timeout=0.06) is False
    assert library._editor_shutdown_timers == {}
    assert library._editors.get("doc") is editor
    assert editor.close_calls == 0
    library._show_embedded_editor(editor)
    assert library._pages.currentWidget() is editor


def test_save_failure_keeps_single_retry_timer_and_never_force_closes(
    qtbot, tmp_path, monkeypatch
):
    monkeypatch.setattr(canvas_library, "_CANVAS_EDITOR_IDLE_TIMEOUT_MS", 15)
    library = _make_library(qtbot, tmp_path)
    editor = _make_editor(library, "doc", flush=False, close_result=False)

    library._show_embedded_editor(editor)
    library.show_library()
    first_timer = library._editor_shutdown_timers["doc"]

    assert _wait_until(lambda: editor._bridge.flush.call_count >= 2)
    assert editor.close_calls == 0
    assert len(library._editor_shutdown_timers) == 1
    retry_timer = library._editor_shutdown_timers["doc"]
    assert retry_timer is not first_timer
    assert retry_timer.isActive()
    assert library._editors.get("doc") is editor

    # Once flushing succeeds but close is rejected, it still keeps the pending
    # editor and retries without forcing the user's document closed.
    editor._bridge.flush.return_value = True
    assert _wait_until(lambda: editor.close_calls >= 1)
    assert editor.close_calls == 1
    assert len(library._editor_shutdown_timers) == 1
    assert library._editors.get("doc") is editor
    assert library._pages.indexOf(editor) >= 0

    # A later successful close removes and releases the editor exactly once.
    editor.close_result = True
    assert _wait_until(lambda: "doc" not in library._editors)
    assert editor.close_calls >= 2
    assert library._editor_shutdown_timers == {}
    _flush_deferred_deletes()
    assert sip.isdeleted(editor)


def test_stale_callback_cannot_remove_or_touch_replacement_instance(
    qtbot, tmp_path, monkeypatch
):
    monkeypatch.setattr(canvas_library, "_CANVAS_EDITOR_IDLE_TIMEOUT_MS", 80)
    library = _make_library(qtbot, tmp_path)
    old_editor = _make_editor(library, "doc")
    library._show_embedded_editor(old_editor)
    library.show_library()
    old_sequence = library._editor_shutdown_sequences["doc"]
    old_timer = library._editor_shutdown_timers["doc"]

    new_editor = _make_editor(library, "doc")
    library._show_embedded_editor(new_editor)
    library.show_library()
    new_timer = library._editor_shutdown_timers["doc"]
    assert library._editors["doc"] is new_editor
    assert new_timer is not old_timer
    assert library._editor_shutdown_sequences["doc"] > old_sequence

    # Late timeout callbacks from the previous timer/instance are ignored.
    library._shutdown_editor_after_idle("doc", old_editor, old_sequence)
    library._shutdown_editor_after_idle("doc", old_editor)
    assert library._editors.get("doc") is new_editor
    assert library._pages.indexOf(new_editor) >= 0
    assert library._editor_shutdown_timers["doc"] is new_timer
    assert new_timer.isActive()
    assert new_editor.close_calls == 0
    assert old_editor.close_calls == 0

    # A callback for a valid sequence but stale instance is also rejected.
    new_sequence = library._editor_shutdown_sequences["doc"]
    library._shutdown_editor_after_idle("doc", old_editor, new_sequence)
    assert library._editors.get("doc") is new_editor
    assert library._editor_shutdown_timers["doc"] is new_timer

    assert _wait_until(lambda: "doc" not in library._editors)
    assert new_editor.close_calls == 1
    library.close_editors()
    old_editor.deleteLater()
    _flush_deferred_deletes()
