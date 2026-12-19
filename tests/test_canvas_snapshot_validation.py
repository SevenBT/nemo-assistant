import pytest

from app.ui.canvas_window import (
    MAX_CANVAS_ELEMENT_DEPTH,
    MAX_CANVAS_ELEMENTS,
    CanvasWindow,
    _validate_snapshot,
)
from app.i18n import t
from app.storage.canvas_store import CanvasDocumentStore

pytestmark = pytest.mark.usefixtures("isolate_canvas_editor_geometry")


def _snapshot(elements):
    return {"elements": elements, "viewport": None, "theme": None}


def test_snapshot_validation_preserves_drawnix_groups_and_embedded_images():
    image = {"type": "image", "data": "data:image/png;base64,AAAA"}
    group = {"id": "group", "children": [{"id": "shape", "children": [image]}]}

    assert _validate_snapshot(_snapshot([group]))["elements"] == [group]


def test_snapshot_validation_normalizes_legacy_mind_topics_without_mutating_input():
    elements = [{
        "id": "root",
        "type": "mind",
        "data": {"topic": "Legacy topic"},
        "children": [],
    }]

    normalized = _validate_snapshot(_snapshot(elements))

    assert elements[0]["data"]["topic"] == "Legacy topic"
    assert normalized["elements"] is not elements
    assert normalized["elements"][0]["data"]["topic"] == {
        "type": "paragraph",
        "children": [{"text": "Legacy topic"}],
    }


@pytest.mark.parametrize(
    "elements",
    [
        ["not an element"],
        [{"id": "bad-children", "children": {"id": "not-a-list"}}],
    ],
)
def test_snapshot_validation_rejects_malformed_nested_elements(elements):
    with pytest.raises(ValueError):
        _validate_snapshot(_snapshot(elements))


def test_snapshot_validation_rejects_element_count_over_limit():
    elements = [{"id": str(index)} for index in range(MAX_CANVAS_ELEMENTS + 1)]

    with pytest.raises(ValueError, match="supported element count"):
        _validate_snapshot(_snapshot(elements))


def test_snapshot_validation_rejects_element_depth_over_limit():
    element = {"id": "deepest"}
    for depth in range(MAX_CANVAS_ELEMENT_DEPTH - 1):
        element = {"id": str(depth), "children": [element]}
    _validate_snapshot(_snapshot([element]))

    element = {"id": "too-deep", "children": [element]}
    with pytest.raises(ValueError, match="supported element count"):
        _validate_snapshot(_snapshot([element]))


def test_canvas_window_rejects_over_limit_stored_document_before_starting_webengine(
    qapp, qtbot, tmp_path
):
    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Oversized canvas")
    document.elements = [{"id": str(index)} for index in range(MAX_CANVAS_ELEMENTS + 1)]
    store.save(document)
    dist = tmp_path / "drawnix"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")

    window = CanvasWindow(document=document, store=store, dist_dir=dist)
    qtbot.addWidget(window)
    window.show()

    assert window._server is None
    assert window._view is None
    assert window.centralWidget().text() == t("canvas.error.elementsTooComplex")
    assert window.centralWidget().isVisible()


def test_canvas_window_persists_topic_repair_for_in_memory_legacy_document(
    qapp, qtbot, tmp_path
):
    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Legacy mind map")
    document.elements = [{
        "id": "root",
        "type": "mind",
        "data": {"topic": "Legacy topic"},
        "children": [],
    }]
    dist = tmp_path / "missing"

    window = CanvasWindow(document=document, store=store, dist_dir=dist)
    qtbot.addWidget(window)

    saved = store.load(document.document_id)
    assert saved is not None
    assert saved.elements[0]["data"]["topic"] == {
        "type": "paragraph",
        "children": [{"text": "Legacy topic"}],
    }
