"""Regression coverage for pending AI requests and changing canvas contents."""

import json
from threading import Event

import pytest

from app.i18n import t
from app.storage.canvas_store import CanvasDocumentStore
from app.ui.canvas_window import CanvasWindow, _drawnix_file_payload, _summarize_canvas_element

pytestmark = pytest.mark.usefixtures("isolate_canvas_editor_geometry")


class _WaitingGateway:
    def __init__(self):
        self.started = Event()
        self.release = Event()

    def chat_stream(self, messages, **kwargs):
        self.started.set()
        if self.release.wait(timeout=5):
            response = {
                "kind": "response",
                "message": "Moved the node.",
                "operations": [{"type": "move", "id": "node-1", "x": 40, "y": 80}],
            }
            yield {"type": "text", "delta": json.dumps(response)}
            yield {"type": "done"}


@pytest.fixture
def editor(qtbot, tmp_path):
    dist = tmp_path / "drawnix"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")
    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Test Canvas")
    document.elements = [{"id": "node-1", "type": "geometry", "points": [[10, 20], [90, 80]]}]
    store.save(document)
    gateway = _WaitingGateway()
    window = CanvasWindow(document, store, dist, gateway)
    qtbot.addWidget(window)
    with qtbot.waitSignal(window._view.loadFinished, timeout=15000):
        window.show()
    yield window, gateway
    gateway.release.set()


def _request_move(window, gateway, qtbot):
    window._bridge.selectionChanged(json.dumps([window._document.elements[0]]))
    window._submit_canvas_prompt("Move this node")
    qtbot.waitUntil(gateway.started.is_set, timeout=3000)


@pytest.mark.parametrize("change", ["manual edit", "import", "reload"])
def test_canvas_rejects_pending_operations_after_element_changes(editor, qtbot, change, tmp_path, monkeypatch):
    window, gateway = editor
    sent_batches = []
    window._bridge.aiOperationsRequested.connect(sent_batches.append)
    _request_move(window, gateway, qtbot)
    snapshot = window._bridge.currentSnapshot()
    if change == "manual edit":
        snapshot["elements"] = [{**snapshot["elements"][0], "points": [[12, 12], [92, 72]]}]
        window._bridge.documentChanged(json.dumps(snapshot))
    elif change == "import":
        path = tmp_path / "same-elements.drawnix"
        path.write_text(_drawnix_file_payload(snapshot), encoding="utf-8")
        monkeypatch.setattr(
            "app.ui.canvas_window.QFileDialog.getOpenFileName",
            lambda *_args: (str(path), ""),
        )
        window._import_drawnix()
        assert not window._selected_elements
    else:
        window._canvas_loading()
        assert not window._selected_elements

    gateway.release.set()
    qtbot.waitUntil(lambda: window._ai_worker is None, timeout=3000)
    assert not sent_batches
    assert window._document.conversation[-1]["content"] == t("canvas.ai.canvasChanged")


def test_canvas_applies_after_viewport_change_and_matches_acknowledgement(editor, qtbot):
    window, gateway = editor
    sent_batches = []
    window._bridge.aiOperationsRequested.connect(lambda payload: sent_batches.append(json.loads(payload)))
    _request_move(window, gateway, qtbot)
    window._bridge.documentChanged(
        json.dumps({**window._bridge.currentSnapshot(), "viewport": {"zoom": 2}, "elementRevision": 3})
    )
    gateway.release.set()
    qtbot.waitUntil(lambda: window._ai_worker is None and bool(sent_batches), timeout=3000)

    assert sent_batches[0]["expectedElementRevision"] == 3
    window._bridge.aiOperationsApplied(json.dumps({"ok": False, "message": "stale", "requestId": "old"}))
    assert window._applying_ai_operations
    assert window._document.conversation[-1]["role"] == "user"

    request_id = sent_batches[0]["requestId"]
    window._bridge.aiOperationsApplied(
        json.dumps(
            {
                "ok": True,
                "message": "",
                "requestId": request_id,
                "expectedElementRevision": 3,
            }
        )
    )
    assert not window._applying_ai_operations
    assert window._document.conversation[-1]["content"] == "Moved the node."


def test_canvas_invalid_prompt_recovers_without_starting_worker(editor):
    window, gateway = editor
    window._submit_canvas_prompt("x" * 8001)

    assert window._ai_worker is None
    assert not gateway.started.is_set()
    assert "8000" in window._document.conversation[-1]["content"]


def test_canvas_legacy_scope_metadata_does_not_wait_for_selection(editor):
    window, _ = editor
    window._document.conversation.append(
        {"role": "assistant", "content": "Choose a scope.", "awaiting": "selection"}
    )
    window._canvas_loading()
    window._bridge.selectionChanged(json.dumps(window._document.elements))
    assert window._ai_worker is None


def test_canvas_summary_keeps_parent_and_mind_node_text_separate():
    summary = _summarize_canvas_element(
        {
            "id": "root",
            "type": "mind",
            "data": {"topic": "Root topic"},
            "strokeColor": "#123456",
            "children": [{"id": "child", "type": "mind_child", "data": {"topic": "Child topic"}}],
        }
    )

    assert summary["text"] == "Root topic"
    assert summary["children"][0]["text"] == "Child topic"
    assert summary["strokeColor"] == "#123456"
