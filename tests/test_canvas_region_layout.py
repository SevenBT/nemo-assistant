import json

import pytest
from PyQt6.QtGui import QImage

from app import i18n
from app.canvas.tool_contract import CANVAS_CONTRACT_VERSION
from app.config.runtime_paths import BUNDLE_DIR
from app.storage.canvas_store import CanvasDocumentStore
from app.ui import canvas_window
from app.ui.canvas_window import CanvasWindow


@pytest.mark.usefixtures("isolate_canvas_editor_geometry")
def test_whole_layout_routes_from_nested_region_around_sibling_node(qtbot, tmp_path):
    store = CanvasDocumentStore(tmp_path / "canvas")
    document = store.create("Nested region routing", elements=[
        {"id": "region", "type": "group"},
        {"id": "nested", "type": "group", "groupId": "region"},
        {"id": "outline", "type": "geometry", "shape": "roundRectangle", "groupId": "region",
         "nemoRegion": {"label": "Region"}, "points": [[0, 0], [400, 200]]},
        {"id": "nested-outline", "type": "geometry", "shape": "roundRectangle", "groupId": "nested",
         "nemoRegion": {"label": "Nested"}, "points": [[20, 40], [140, 160]]},
        {"id": "source", "type": "geometry", "shape": "rectangle", "groupId": "nested",
         "points": [[40, 70], [120, 130]]},
        {"id": "obstacle", "type": "geometry", "shape": "rectangle", "groupId": "region",
         "points": [[170, 50], [290, 150]]},
        {"id": "target", "type": "geometry", "shape": "rectangle", "points": [[500, 70], [580, 130]]},
        {"id": "edge", "type": "arrow-line", "shape": "elbow", "texts": [],
         "source": {"boundId": "source", "connection": [1, 0.5], "marker": "none"},
         "target": {"boundId": "target", "connection": [0, 0.5], "marker": "none"},
         "points": [[120, 100], [500, 100]]},
    ])
    window = CanvasWindow(document, store, BUNDLE_DIR / "drawnix")
    qtbot.addWidget(window)
    window.show()
    bridge = window._bridge
    qtbot.waitUntil(lambda: window._renderer_ready, timeout=15000)
    with qtbot.waitSignal(bridge.aiApplicationCompleted, timeout=15000) as applied:
        bridge.aiOperationsRequested.emit(json.dumps({
            "protocolVersion": CANVAS_CONTRACT_VERSION,
            "requestId": "arrange-nested-region",
            "expectedElementRevision": bridge.renderer_element_revision,
            "operations": [{"type": "layout", "direction": "RIGHT"}],
        }))

    result = applied.args[0]
    assert result["ok"], result["message"]
    drawn = {element["id"]: element for element in result["snapshot"]["elements"]}
    route = drawn["edge"]["points"]
    (left, top), (right, bottom) = drawn["obstacle"]["points"]
    assert drawn["edge"]["source"]["boundId"] == "source"
    assert drawn["edge"]["target"]["boundId"] == "target"
    assert len(route) >= 4
    for (x1, y1), (x2, y2) in zip(route, route[1:]):
        if x1 == pytest.approx(x2):
            assert not (left < x1 < right and min(y1, y2) < bottom and max(y1, y2) > top)
        else:
            assert y1 == pytest.approx(y2)
            assert not (top < y1 < bottom and min(x1, x2) < right and max(x1, x2) > left)


@pytest.mark.usefixtures("isolate_canvas_editor_geometry")
def test_shared_resource_edges_use_elk_label_positions(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", i18n.current_language())
    i18n.init_language("en")
    store = CanvasDocumentStore(tmp_path / "canvas")
    document = store.create("Shared resources")
    window = CanvasWindow(document, store, BUNDLE_DIR / "drawnix")
    qtbot.addWidget(window)
    window.show()
    bridge = window._bridge
    qtbot.waitUntil(lambda: window._renderer_ready, timeout=15000)

    diagram = {
        "category": "architecture",
        "direction": "RIGHT",
        "groups": [
            {"id": "az-a", "label": "Availability zone A"},
            {"id": "az-b", "label": "Availability zone B"},
            {"id": "shared", "label": "Shared data layer"},
        ],
        "nodes": [
            {"id": "app-a", "label": "Application instance 1", "symbol_id": "infra.service", "group": "az-a"},
            {"id": "app-b", "label": "Application instance 2", "symbol_id": "infra.service", "group": "az-b"},
            {"id": "cache", "label": "Shared cache", "symbol_id": "infra.cache", "group": "shared"},
            {"id": "database", "label": "Shared database", "symbol_id": "infra.database", "group": "shared"},
        ],
        "edges": [
            {"source": "app-a", "target": "cache", "label": "Read and write cache"},
            {"source": "app-b", "target": "cache", "label": "Read and write cache"},
            {"source": "app-a", "target": "database", "label": "Read and write data"},
            {"source": "app-b", "target": "database", "label": "Read and write data"},
        ],
    }
    with qtbot.waitSignal(bridge.aiApplicationCompleted, timeout=15000) as applied:
        bridge.aiOperationsRequested.emit(json.dumps({
            "protocolVersion": CANVAS_CONTRACT_VERSION,
            "requestId": "shared-resource-diagram",
            "expectedElementRevision": bridge.renderer_element_revision,
            "operations": [{"type": "create_library_diagram", "diagram": diagram, "mode": "replace"}],
        }))

    result = applied.args[0]
    assert result["ok"], result["message"]
    edges = [element for element in result["snapshot"]["elements"] if element["type"] == "arrow-line"]
    assert len(edges) == 4
    assert sum(bool(edge["texts"]) for edge in edges) == 2
    assert sum(bool(edge.get("nemoRelationLabel")) for edge in edges) == 2
    assert {edge["texts"][0]["text"]["children"][0]["text"] for edge in edges if edge["texts"]} == {
        "Read and write cache", "Read and write data",
    }
    assert {edge["nemoRelationLabel"] for edge in edges if edge.get("nemoRelationLabel")} == {
        "Read and write cache", "Read and write data",
    }
    serialized = []
    window._page.runJavaScript("window.nemoCompatibleElements()", serialized.append)
    qtbot.waitUntil(lambda: bool(serialized), timeout=5000)
    compatible_edges = [element for element in serialized[0] if element["type"] == "arrow-line"]
    assert len(compatible_edges) == 4
    assert all(edge["texts"] and "nemoRelationLabel" not in edge for edge in compatible_edges)
    image_path = tmp_path / "shared-resources.png"
    monkeypatch.setattr(canvas_window.QFileDialog, "getSaveFileName", lambda *args: (str(image_path), ""))
    window._request_png_export()
    qtbot.waitUntil(lambda: image_path.is_file() and not QImage(str(image_path)).isNull(), timeout=10000)
    image_path = tmp_path / "shared-resources.png"
    monkeypatch.setattr(canvas_window.QFileDialog, "getSaveFileName", lambda *args: (str(image_path), ""))
    window._request_png_export()
    qtbot.waitUntil(lambda: image_path.is_file() and not QImage(str(image_path)).isNull(), timeout=10000)
