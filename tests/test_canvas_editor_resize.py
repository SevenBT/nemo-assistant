import json

import pytest
from PyQt6.QtWidgets import QMainWindow

from app.canvas.tool_contract import CANVAS_CONTRACT_VERSION
from app.config.config import cfg
from app.config.runtime_paths import BUNDLE_DIR
from app.storage.canvas_store import CanvasDocumentStore
from app.ui.canvas_window import CanvasWindow

pytestmark = pytest.mark.usefixtures("isolate_canvas_editor_geometry")

_BOARD_GEOMETRY = """
(() => {
    const viewport = document.querySelector('.viewport-container');
    const graph = document.querySelector('.element-host');
    if (!viewport || graph?.childElementCount !== 2) return null;
    const area = viewport.getBoundingClientRect();
    const bounds = graph.getBoundingClientRect();
    return {
        width: area.width, height: area.height, graphWidth: bounds.width,
        x: (bounds.left + bounds.right - area.left - area.right) / 2,
        y: (bounds.top + bounds.bottom - area.top - area.bottom) / 2,
    };
})()
"""


def _evaluate(window, qtbot, script):
    results = []
    window._page.runJavaScript(script, results.append)
    qtbot.waitUntil(lambda: bool(results), timeout=5000)
    return results[0]


def _set_initial_normal_geometry(qtbot, screen):
    reference = QMainWindow()
    qtbot.addWidget(reference)
    reference.resize(800, 560)
    bounds = reference.geometry()
    bounds.moveCenter(screen.center())
    reference.setGeometry(bounds)
    cfg.set(cfg.canvasEditorGeometry, bytes(reference.saveGeometry()).hex(), save=False)


def test_editor_resizes_legacy_board_and_preserves_manual_focus(qtbot, qapp, tmp_path):
    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Resize test")
    document.elements = [
        {"id": "left", "type": "geometry", "shape": "rectangle",
         "points": [[4100, 4040], [4320, 4110]]},
        {"id": "right", "type": "geometry", "shape": "ellipse",
         "points": [[4520, 4090], [4720, 4210]]},
    ]
    elements = document.elements
    document.viewport = {"zoom": 0.9, "origination": [3900, 3950]}
    store.save(document)

    screen = qapp.primaryScreen().availableGeometry()
    if screen.width() < 900 or screen.height() < 650:
        pytest.skip("A screen larger than the editor's minimum size is required")
    _set_initial_normal_geometry(qtbot, screen)
    window = CanvasWindow(document, store, dist_dir=BUNDLE_DIR / "drawnix")
    qtbot.addWidget(window)
    surface = window.centralWidget()
    surface.set_sidebar_visible(False)
    window.show()

    def evaluate(script):
        return _evaluate(window, qtbot, script)

    def check_fit(minimum_graph_width=0, expected_area_width=None):
        geometry = evaluate(_BOARD_GEOMETRY)
        assert geometry is not None
        assert abs(geometry["x"]) <= 3, (geometry, window._bridge.currentSnapshot())
        assert abs(geometry["y"]) <= 3, (geometry, window._bridge.currentSnapshot())
        assert geometry["graphWidth"] > minimum_graph_width, (geometry, window.size(), window._view.size())
        if expected_area_width is not None:
            assert geometry["width"] == expected_area_width

    qtbot.waitUntil(check_fit, timeout=15000)
    normal = evaluate(_BOARD_GEOMETRY)
    window.showMaximized()
    qtbot.waitUntil(lambda: check_fit(normal["graphWidth"] * 1.05), timeout=5000)
    window.showNormal()
    qtbot.waitUntil(lambda: check_fit(expected_area_width=normal["width"]), timeout=5000)
    assert evaluate(_BOARD_GEOMETRY)["graphWidth"] == pytest.approx(normal["graphWidth"], abs=2)

    evaluate("""
        document.querySelector('.viewport-container').scrollBy(90, 45);
        true;
    """)

    def manual_viewport():
        snapshot = window._bridge.currentSnapshot()
        assert snapshot["elements"] == elements
        viewport = snapshot["viewport"]
        assert viewport["nemoViewMode"] == "manual"
        return viewport

    def center(geometry, viewport):
        return [
            viewport["origination"][0] + geometry["width"] / (2 * viewport["zoom"]),
            viewport["origination"][1] + geometry["height"] / (2 * viewport["zoom"]),
        ]

    def check_manual_panned():
        manual_viewport()
        assert abs(evaluate(_BOARD_GEOMETRY)["x"]) > 50

    qtbot.waitUntil(check_manual_panned, timeout=5000)
    manual = manual_viewport()
    manual_center = center(normal, manual)
    window.showMaximized()

    def check_manual_scale():
        geometry = evaluate(_BOARD_GEOMETRY)
        assert geometry["width"] > normal["width"]
        viewport = manual_viewport()
        assert viewport["zoom"] > manual["zoom"]
        assert center(geometry, viewport) == pytest.approx(manual_center, abs=2)

    qtbot.waitUntil(check_manual_scale, timeout=5000)

    before_sidebar = evaluate(_BOARD_GEOMETRY)
    history_zoom = manual_viewport()["zoom"]
    surface.set_sidebar_visible(True)

    def check_sidebar_open():
        geometry = evaluate(_BOARD_GEOMETRY)
        assert window._ai_panel._history.isVisible()
        assert geometry["width"] < before_sidebar["width"]
        assert geometry["height"] == before_sidebar["height"]
        viewport = manual_viewport()
        assert center(geometry, viewport) == pytest.approx(manual_center, abs=2)

    qtbot.waitUntil(check_sidebar_open, timeout=5000)
    surface.set_sidebar_visible(False)

    def check_sidebar_closed():
        geometry = evaluate(_BOARD_GEOMETRY)
        assert geometry["height"] == before_sidebar["height"]
        assert geometry["width"] == before_sidebar["width"]
        viewport = manual_viewport()
        assert viewport["zoom"] == pytest.approx(history_zoom, abs=0.01)
        assert center(geometry, viewport) == pytest.approx(manual_center, abs=2)

    qtbot.waitUntil(check_sidebar_closed, timeout=5000)
    evaluate("""
        document.querySelector('.zoom-menu-trigger').dispatchEvent(
            new PointerEvent('pointerup', { bubbles: true, pointerType: 'mouse' }));
        true;
    """)
    selector = "[aria-label='Fit to Screen']:not(.zoom-menu-trigger)"
    qtbot.waitUntil(lambda: evaluate(f'Boolean(document.querySelector("{selector}"))'), timeout=5000)
    evaluate(f'document.querySelector("{selector}").click(); true;')

    def check_fit_restored():
        check_fit()
        assert window._bridge.currentSnapshot()["viewport"]["nemoViewMode"] == "fit"

    qtbot.waitUntil(check_fit_restored, timeout=5000)
    window.showNormal()
    qtbot.waitUntil(lambda: check_fit(expected_area_width=normal["width"]), timeout=5000)
    window.showMaximized()
    qtbot.waitUntil(lambda: check_fit(normal["graphWidth"] * 1.05), timeout=5000)


def test_editor_centers_all_branches_of_asymmetric_mind_map(qtbot, qapp, tmp_path):
    screen = qapp.primaryScreen().availableGeometry()
    if screen.width() < 900 or screen.height() < 650:
        pytest.skip("A screen larger than the editor's minimum size is required")
    _set_initial_normal_geometry(qtbot, screen)
    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Product release plan")
    window = CanvasWindow(document, store, dist_dir=BUNDLE_DIR / "drawnix")
    qtbot.addWidget(window)
    window.centralWidget().set_sidebar_visible(False)
    window.show()
    qtbot.waitUntil(
        lambda: _evaluate(window, qtbot, "Boolean(document.querySelector('.element-host'))"),
        timeout=15000,
    )
    with qtbot.waitSignal(window._bridge.aiApplicationCompleted, timeout=15000) as applied:
        window._bridge.aiOperationsRequested.emit(json.dumps({
            "protocolVersion": CANVAS_CONTRACT_VERSION,
            "requestId": "mind-map-resize",
            "operations": [{
                "type": "create_mindmap",
                "markdown": (
                    "# Product release plan\n"
                    "## Prepare for release\n"
                    "- Confirm scope\n"
                    "- Freeze release candidate\n"
                    "## Validate the product\n"
                    "- Retest core flows\n"
                    "- Verify the installer\n"
                    "## Announce the release\n"
                    "- Finalize release notes\n"
                    "- Publish the announcement\n"
                    "## Follow up\n"
                    "- Monitor metrics\n"
                    "- Collect user feedback"
                ),
            }],
        }))
    assert applied.args[0]["ok"]

    def check_graph(minimum_width=0, expected_area_width=None):
        geometry = _evaluate(window, qtbot, """
            (() => {
                const area = document.querySelector('.viewport-container').getBoundingClientRect();
                const nodes = document.querySelectorAll('.element-host [plait-data-id]');
                const rootLabel = Array.from(nodes[0]?.querySelectorAll('foreignObject') ?? [])
                    .find((label) => label.textContent.includes('Product release plan'));
                const root = rootLabel?.getBoundingClientRect();
                if (!root || nodes.length !== 13) return null;
                const bounds = Array.from(nodes, (node) => node.getBoundingClientRect());
                const left = Math.min(...bounds.map((rectangle) => rectangle.left));
                const top = Math.min(...bounds.map((rectangle) => rectangle.top));
                const right = Math.max(...bounds.map((rectangle) => rectangle.right));
                const bottom = Math.max(...bounds.map((rectangle) => rectangle.bottom));
                return {
                    areaWidth: area.width, width: right - left,
                    x: (left + right - area.left - area.right) / 2,
                    y: (top + bottom - area.top - area.bottom) / 2,
                    rootRight: root.right - (area.left + area.right) / 2,
                };
            })()
        """)
        assert geometry is not None
        assert abs(geometry["x"]) <= 3, geometry
        assert abs(geometry["y"]) <= 3, geometry
        assert geometry["rootRight"] < -10, geometry
        assert geometry["width"] > minimum_width, geometry
        if expected_area_width is not None:
            assert geometry["areaWidth"] == expected_area_width, geometry
        measured.update(geometry)

    measured = {}
    qtbot.waitUntil(check_graph, timeout=5000)
    normal = measured.copy()
    window.showMaximized()
    qtbot.waitUntil(lambda: check_graph(normal["width"] * 1.05), timeout=5000)
    window.showNormal()
    qtbot.waitUntil(
        lambda: check_graph(expected_area_width=normal["areaWidth"]),
        timeout=5000,
    )
    assert measured["width"] == pytest.approx(normal["width"], abs=2)
