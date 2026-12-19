from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from PyQt6.QtGui import QImage

from app.canvas.chat_creation import CREATE_CANVAS_FROM_CHAT, ConvertedCanvas, CreateCanvasFromChatTool
from app.config.runtime_paths import BUNDLE_DIR
from app.runtime.cancellation import CancellationToken
from app.storage.canvas_store import CanvasDocumentStore
from app.tools.registry import ToolRegistry
from app.ui.canvas_conversion import CanvasConversionHost
from app.ui.tool_card import ToolSummaryWidget


@pytest.mark.parametrize(
    ("kind", "source", "element_type"),
    [
        ("mindmap", "# Release\n\n- Build\n- Review", "mindmap"),
        ("flowchart", "flowchart TD\n  A[Build] --> B[Review]", "arrow-line"),
    ],
)
def test_chat_creates_editable_canvas_with_bundled_converter(qtbot, tmp_path, kind, source, element_type):
    store = CanvasDocumentStore(tmp_path)
    existing = store.create("Existing")
    host = CanvasConversionHost(dist_dir=BUNDLE_DIR / "drawnix")
    registry = ToolRegistry()
    registry.register(CreateCanvasFromChatTool(store, host.convert))
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            run = pool.submit(
                registry.execute, CREATE_CANVAS_FROM_CHAT,
                {"title": "Release plan", "kind": kind, "source": source, "brief": "Build and review"},
            )
            qtbot.waitUntil(run.done, timeout=22_000)
            result = run.result()
        assert result["status"] == "success", result
        created = store.load(result["data"]["document_id"])
        assert created.title == "Release plan"
        assert created.conversation == [{"role": "user", "content": "Build and review"}]
        assert element_type in {element["type"] for element in created.elements}
        thumbnail = QImage.fromData(store.load_thumbnail(created.document_id) or b"")
        assert not thumbnail.isNull()
        assert 0 < thumbnail.width() <= 1200 and 0 < thumbnail.height() <= 1200
        if kind == "mindmap":
            assert len(created.elements[0]["children"]) == 2
        assert store.load(existing.document_id) == existing
    finally:
        host.shutdown()


def test_chat_creation_honors_cancellation_before_saving(tmp_path):
    store = CanvasDocumentStore(tmp_path)
    token = CancellationToken()

    def cancel_during_conversion(kind, source, cancellation):
        assert cancellation is token
        token.cancel()
        return ConvertedCanvas([{"id": "node", "type": "geometry"}])

    registry = ToolRegistry()
    registry.register(CreateCanvasFromChatTool(store, cancel_during_conversion))
    result = registry.execute(
        CREATE_CANVAS_FROM_CHAT, {"title": "Test", "kind": "mindmap", "source": "# Test"},
        cancel_token=token,
    )
    assert result["status"] == "error"
    assert store.list_documents() == []


def test_chat_creation_saves_the_canvas_when_thumbnail_is_unavailable(tmp_path):
    store = CanvasDocumentStore(tmp_path)
    tool = CreateCanvasFromChatTool(store, lambda *_: ConvertedCanvas([{"id": "node", "type": "geometry"}]))
    result = tool.execute({"title": "Test", "kind": "mindmap", "source": "# Test"})
    assert result["status"] == "success", result
    document_id = result["data"]["document_id"]
    assert store.load(document_id).elements == [{"id": "node", "type": "geometry"}]
    assert store.load_thumbnail(document_id) is None


def test_successful_canvas_tool_result_has_an_open_button(qtbot):
    card = ToolSummaryWidget()
    qtbot.addWidget(card)
    card.add_tool("canvas", CREATE_CANVAS_FROM_CHAT)
    document_id = str(uuid4())
    result = {"status": "success", "data": {"document_id": document_id, "title": "Release"}}
    card.update_tool("canvas", result)
    card.update_tool("canvas", result)
    assert card._actions.count() == 1
    button = card._actions.itemAt(0).widget()
    with qtbot.waitSignal(card.open_canvas_requested) as opened:
        button.click()
    assert opened.args == [document_id]
