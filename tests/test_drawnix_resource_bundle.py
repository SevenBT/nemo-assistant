import json
import sys
from threading import Event
from uuid import uuid4

import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtWebEngineCore import QWebEngineDownloadRequest, QWebEngineScript
from PyQt6.QtWidgets import QApplication, QFileDialog, QToolButton

from app import i18n
from app.canvas.agent_tools import summarize_element
from app.canvas.tool_contract import CANVAS_CONTRACT_VERSION
from app.config.runtime_paths import BUNDLE_DIR
from app.i18n import t
from app.storage.canvas_store import CanvasDocumentStore
from app.ui.canvas_window import CanvasWindow


@pytest.mark.usefixtures("isolate_canvas_editor_geometry")
def test_canvas_creation_refines_the_new_geometry_in_one_undo(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", i18n.current_language())
    i18n.init_language("en")
    store = CanvasDocumentStore(tmp_path / "canvas")
    document = store.create("New diagram")

    class Gateway:
        def __init__(self):
            self.tools = []

        def chat_stream(self, messages, tools, **_kwargs):
            self.tools.append({tool["function"]["name"] for tool in (tools or [])})
            if len(self.tools) == 1:
                state = json.loads(messages[-1]["content"].split("[Nemo canvas context]\n")[-1])
                yield {
                    "type": "tool_call", "id": "create", "name": "create_diagram",
                    "arguments": {"base_revision": state["revision"], "format": "mermaid",
                                  "definition": "flowchart TD\nA[Start] --> B[Finish]"},
                }
            elif len(self.tools) == 2:
                result = json.loads(messages[-1]["content"])
                assert "Review" in result["data"]["refinement"]
                state = result["data"]["canvas"]
                node = next(node for node in state["elements"] if node.get("text") == "Start")
                yield {
                    "type": "tool_call", "id": "refine", "name": "edit_canvas",
                    "arguments": {"base_revision": state["revision"], "operations": [
                        {"type": "resize", "id": node["id"], "width": 220, "height": 80},
                    ]},
                }
            else:
                assert json.loads(messages[-1]["content"])["status"] == "success"
                yield {"type": "text", "delta": "The new diagram is ready."}
            yield {"type": "done"}

    gateway = Gateway()
    window = CanvasWindow(document, store, BUNDLE_DIR / "drawnix", gateway)
    qtbot.addWidget(window)
    window.show()
    bridge = window._bridge
    qtbot.waitUntil(lambda: window._renderer_ready, timeout=15000)
    window._submit_canvas_prompt("Draw a two-step flowchart")
    qtbot.waitUntil(lambda: window._ai_worker is None, timeout=20000)

    assert gateway.tools == [
        {"create_diagram", "get_canvas_state", "edit_canvas", "search_canvas_library"},
        {"get_canvas_state", "edit_canvas"},
        set(),
    ]
    arranged = bridge.currentSnapshot()["elements"]
    start = next(node for node in arranged if summarize_element(node).get("text") == "Start")
    assert start["points"][1][0] - start["points"][0][0] == pytest.approx(220)
    assert len(arranged) == 3
    _trigger_history(window, qtbot, "Undo")
    qtbot.waitUntil(lambda: not bridge.currentSnapshot()["elements"], timeout=5000)
    _trigger_history(window, qtbot, "Redo")
    qtbot.waitUntil(lambda: bridge.currentSnapshot()["elements"] == arranged, timeout=5000)
    window.close()


@pytest.mark.usefixtures("isolate_canvas_editor_geometry")
def test_canvas_library_ai_search_builds_and_undoes_an_editable_grouped_diagram(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", i18n.current_language())
    i18n.init_language("en")
    original = [{"id": "original", "type": "geometry", "shape": "rectangle", "points": [[40, 40], [140, 100]]}]
    store = CanvasDocumentStore(tmp_path / "canvas")
    document = store.create("Canvas library", elements=original)
    narrow_label = "Label " + "i" * 28
    wide_label = "Label " + "W" * 28

    class Gateway:
        def __init__(self):
            self.revision = ""
            self.results = []

        def chat_stream(self, messages, tools, **_kwargs):
            if not self.revision:
                self.revision = json.loads(messages[-1]["content"].split("[Nemo canvas context]\n")[-1])["revision"]
                yield {
                    "type": "tool_call", "id": "lookup", "name": "search_canvas_library",
                    "arguments": {"query": "database", "kind": "symbol"},
                }
            else:
                result = json.loads(messages[-1]["content"])
                self.results.append(result)
                if len(self.results) == 1:
                    assert result["status"] == "success"
                    symbol = result["data"]["items"][0]
                    yield {
                        "type": "tool_call", "id": "generate", "name": "create_diagram",
                        "arguments": {"base_revision": self.revision, "format": "library", "diagram": {
                            "category": symbol["categories"][0],
                            "groups": [{"id": "cloud", "label": "Cloud"}, {
                                "id": "subnet", "label": "Subnet", "parent": "cloud",
                            }],
                            "nodes": [
                                {"id": "source", "label": narrow_label, "symbol_id": symbol["id"], "group": "cloud"},
                                {"id": "target", "label": wide_label, "symbol_id": symbol["id"], "group": "subnet"},
                            ],
                            "edges": [{"source": "source", "target": "target", "label": "replicate"}],
                        }},
                    }
                else:
                    yield {"type": "text", "delta": "The new diagram is ready."}
            yield {"type": "done"}

    gateway = Gateway()
    window = CanvasWindow(document, store, BUNDLE_DIR / "drawnix", gateway)
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    qtbot.addWidget(window)
    window.show()
    bridge = window._bridge
    qtbot.waitUntil(lambda: window._renderer_ready, timeout=15000)
    original = bridge.currentSnapshot()["elements"]
    window._submit_canvas_prompt("Draw a network with a source database replicating to a private subnet.")
    qtbot.waitUntil(lambda: window._ai_worker is None, timeout=20000)

    assert len(gateway.results) == 2, gateway.results
    result = gateway.results[-1]
    assert result["status"] == "success", result
    elements = bridge.currentSnapshot()["elements"]
    assert any(element["id"] == "original" for element in elements)
    nodes = {summarize_element(node)["text"]: node for node in elements if "nemoSymbol" in node}
    assert set(nodes) == {narrow_label, wide_label}
    assert {node["id"] for node in nodes.values()} <= set(result["data"]["inserted_ids"])
    assert nodes[narrow_label]["groupId"] != nodes[wide_label]["groupId"]
    widths = {
        label: node["points"][1][0] - node["points"][0][0]
        for label, node in nodes.items()
    }
    assert widths[wide_label] > widths[narrow_label]
    regions = {node["groupId"]: node for node in elements if "nemoRegion" in node}
    for node in nodes.values():
        (x, y), (right, bottom) = node["points"]
        (left, top), (region_right, region_bottom) = regions[node["groupId"]]["points"]
        assert left < x < right < region_right
        assert top < y < bottom < region_bottom
    edge = next(node for node in elements if node.get("source", {}).get("boundId") == nodes[narrow_label]["id"])
    assert edge["target"]["boundId"] == nodes[wide_label]["id"]
    _trigger_history(window, qtbot, "Undo")
    qtbot.waitUntil(lambda: bridge.currentSnapshot()["elements"] == original, timeout=5000)
    _trigger_history(window, qtbot, "Redo")
    qtbot.waitUntil(lambda: bridge.currentSnapshot()["elements"] == elements, timeout=5000)
    window.close()


def _trigger_history(window, qtbot, label):
    script = f"""
        (() => {{
            const button = document.querySelector('button[aria-label="{label}"]');
            if (!button || button.disabled) return false;
            const pointer = {{ bubbles:true,cancelable:true,pointerId:1,pointerType:'mouse',
                               isPrimary:true,button:0,buttons:1 }};
            button.dispatchEvent(new PointerEvent('pointerdown', pointer));
            button.dispatchEvent(new PointerEvent('pointerup', pointer));
            return true;
        }})()
    """
    result = [False]
    pending = [False]

    def try_button():
        if not pending[0] and not result[0]:
            pending[0] = True
            window._page.runJavaScript(script, complete)
        return result[0]

    def complete(done):
        result[0] = bool(done)
        pending[0] = False

    qtbot.waitUntil(try_button, timeout=5000)


@pytest.mark.usefixtures("isolate_canvas_editor_geometry")
def test_ai_write_batches_are_one_step_and_block_manual_changes_until_done(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", i18n.current_language())
    i18n.init_language("en")
    store = CanvasDocumentStore(tmp_path / "canvas")
    document = store.create("History steps")
    waiting_for_second_batch = Event()
    release_second_batch = Event()

    class Gateway:
        def __init__(self):
            self.turn = 0

        def chat_stream(self, messages, tools, **_kwargs):
            self.turn += 1
            if self.turn == 1:
                state = json.loads(messages[-1]["content"].split("[Nemo canvas context]\n")[-1])
            else:
                result = json.loads(messages[-1]["content"])
                assert result["status"] == "success"
                state = result["data"]["canvas"]
            if self.turn == 2:
                waiting_for_second_batch.set()
                assert release_second_batch.wait(10)
            if self.turn <= 2:
                yield {
                    "type": "tool_call", "id": f"edit-{self.turn}", "name": "edit_canvas",
                    "arguments": {
                        "base_revision": state["revision"], "operations": [{
                            "type": "add_shape", "shape": "rectangle", "text": f"Node {self.turn}",
                            "x": 200 * self.turn, "y": 0, "width": 100, "height": 60,
                        }],
                    },
                }
            else:
                yield {"type": "text", "delta": "Both nodes are ready."}
            yield {"type": "done"}

    window = CanvasWindow(document, store, BUNDLE_DIR / "drawnix", Gateway())
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    qtbot.addWidget(window)
    window.show()
    bridge = window._bridge
    qtbot.waitUntil(lambda: window._renderer_ready, timeout=15000)

    def script(source):
        values = []
        window._page.runJavaScript(source, values.append)
        qtbot.waitUntil(lambda: bool(values), timeout=5000)
        return values[0]

    locked = "Boolean(document.querySelector('[data-nemo-ai-editing]'))"
    try:
        window._submit_canvas_prompt("Add two separate notes")
        qtbot.waitUntil(waiting_for_second_batch.is_set, timeout=10000)
        assert script(locked)
        assert window._manual_canvas_edit_locked
        assert not window._import_action.isEnabled()
        original_zoom = bridge.currentSnapshot()["viewport"]["zoom"]
        _trigger_history(window, qtbot, "Undo")
        assert script("""
            (() => {
        const zoom = document.querySelector('.zoom-out-button');
                if (!zoom) return false;
                const options = {bubbles:true,cancelable:true,isPrimary:true,pointerId:2,
                                 pointerType:'mouse',button:0,buttons:1};
                zoom.dispatchEvent(new PointerEvent('pointerdown', options));
                zoom.dispatchEvent(new PointerEvent('pointerup', options));
                return true;
            })()
        """)
        qtbot.waitUntil(lambda: bridge.currentSnapshot()["viewport"]["zoom"] != original_zoom, timeout=5000)
        assert len(bridge.currentSnapshot()["elements"]) == 1

        release_second_batch.set()
        qtbot.waitUntil(lambda: window._ai_worker is None, timeout=10000)
        qtbot.waitUntil(lambda: not script(locked), timeout=5000)
        assert window._import_action.isEnabled()
        complete = bridge.currentSnapshot()["elements"]
        assert len(complete) == 2
        _trigger_history(window, qtbot, "Undo")
        qtbot.waitUntil(lambda: not bridge.currentSnapshot()["elements"], timeout=5000)
        _trigger_history(window, qtbot, "Redo")
        qtbot.waitUntil(lambda: bridge.currentSnapshot()["elements"] == complete, timeout=5000)
    finally:
        release_second_batch.set()
        window.close()


@pytest.mark.usefixtures("isolate_canvas_editor_geometry")
@pytest.mark.parametrize("cancel", [False, True])
def test_whole_canvas_layout_keeps_the_elk_result_when_refinement_stops(
    qtbot, tmp_path, monkeypatch, cancel,
):
    monkeypatch.setattr(i18n, "_current_lang", i18n.current_language())
    i18n.init_language("en")
    store = CanvasDocumentStore(tmp_path / "canvas")
    document = store.create("ELK fallback")
    started = Event()

    class Gateway:
        def chat_stream(self, messages, tools, *, cancel_token, **_kwargs):
            assert {tool["function"]["name"] for tool in tools} == {"get_canvas_state", "edit_canvas"}
            started.set()
            if cancel:
                assert cancel_token.wait(5)
            else:
                yield {"type": "error", "message": "Backend unavailable during refinement."}

    window = CanvasWindow(document, store, BUNDLE_DIR / "drawnix", Gateway())
    qtbot.addWidget(window)
    window.show()
    bridge = window._bridge
    qtbot.waitUntil(lambda: window._renderer_ready, timeout=15000)
    with qtbot.waitSignal(bridge.aiApplicationCompleted, timeout=15000) as created:
        bridge.aiOperationsRequested.emit(json.dumps({
            "protocolVersion": CANVAS_CONTRACT_VERSION,
            "requestId": "seed-flowchart", "expectedElementRevision": bridge.renderer_element_revision,
            "operations": [{"type": "create_flowchart",
                            "mermaid": "flowchart TD\nA[Start] --> B[Continue] --> C[Finish]"}],
        }))
    assert created.args[0]["ok"], created.args[0]["message"]
    original = bridge.currentSnapshot()["elements"]
    window._layout_action.trigger()
    qtbot.waitUntil(started.is_set, timeout=15000)
    arranged = bridge.currentSnapshot()["elements"]
    assert arranged != original
    if cancel:
        window._cancel_ai_request()
    qtbot.waitUntil(lambda: window._ai_worker is None, timeout=5000)
    assert bridge.currentSnapshot()["elements"] == arranged
    expected = i18n.t("canvas.ai.refinementCancelled" if cancel else "canvas.ai.refinementFailed")
    if cancel:
        assert window._ai_panel._status.text() == expected
        cancelled_prompt = next(
            message for message in reversed(window._document.conversation) if message.get("role") == "user"
        )
        assert cancelled_prompt["canvas_cancelled"] is True
    else:
        assert window._document.conversation[-1]["content"] == expected
    _trigger_history(window, qtbot, "Undo")
    qtbot.waitUntil(lambda: bridge.currentSnapshot()["elements"] == original, timeout=5000)
    window.close()


def test_pinned_drawnix_build_is_available_in_bundle_resources():
    drawnix_dir = BUNDLE_DIR / "drawnix"
    metadata = json.loads((drawnix_dir / "NEMO_DRAWNIX_RESOURCES.json").read_text(encoding="utf-8"))

    assert (drawnix_dir / "index.html").is_file()
    assert (drawnix_dir / "assets").is_dir()
    assert (drawnix_dir / "LICENSE.txt").is_file()
    assert metadata["upstream_commit"] == "b138ff867943ddff6c4c79560e10ab6ee3b5600e"
    assert metadata["nemo_adapter"] is True
    assert metadata["file_count"] == len(metadata["files"])
    index_html = (drawnix_dir / "index.html").read_text(encoding="utf-8")
    assert "cloud.umami.is" not in index_html
    assert "qrc:///qtwebchannel/qwebchannel.js" in index_html
    bundled_javascript = "\n".join(
        path.read_text(encoding="utf-8", errors="ignore")
        for path in (drawnix_dir / "assets").glob("*.js")
    )
    assert "nativeCanvas" in bundled_javascript
    assert "thumbnailRequested" in bundled_javascript
    assert "thumbnailRendered" in bundled_javascript
    assert "2400/Math.max(" in bundled_javascript
    assert "documentChanged" in bundled_javascript
    assert "exportPngRequested" in bundled_javascript
    assert "selectionChanged" in bundled_javascript
    assert "aiOperationsRequested" in bundled_javascript
    assert "aiOperationsApplied" in bundled_javascript
    assert "protocolVersion" in bundled_javascript
    assert "add_mind_child" in bundled_javascript
    assert "insertNodes" in bundled_javascript
    assert "expectedElementRevision" in bundled_javascript
    assert "elementRevision" in bundled_javascript
    assert "nemoConvertDiagram" in bundled_javascript
    assert any(name.startswith("assets/elk-worker") for name in metadata["files"])
    assert (drawnix_dir / "assets" / "elkjs-LICENSE.md").is_file()


@pytest.mark.usefixtures("isolate_canvas_editor_geometry")
def test_renderer_layout_and_followup_edit_share_a_single_undo(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", i18n.current_language())
    i18n.init_language("en")
    store = CanvasDocumentStore(tmp_path / "canvas")
    document = store.create("Layout transaction")
    window = CanvasWindow(document, store, BUNDLE_DIR / "drawnix")
    qtbot.addWidget(window)
    with qtbot.waitSignal(window._view.loadFinished, timeout=30000) as loaded:
        window.show()
    assert loaded.args == [True]
    bridge = window._bridge
    window._page.runJavaScript(
        "window.__nemoCanvasErrors=[]; "
        "addEventListener('error', event => window.__nemoCanvasErrors.push(event.error?.stack || event.message)); "
        "addEventListener('unhandledrejection', event => window.__nemoCanvasErrors.push(String(event.reason?.stack || event.reason)));"
    )
    qtbot.waitUntil(lambda: bridge.renderer_element_revision is not None, timeout=15000)

    def apply_operations(*operations, transaction=""):
        request_id = uuid4().hex
        with qtbot.waitSignal(bridge.aiApplicationCompleted, timeout=12000) as finished:
            bridge.aiOperationsRequested.emit(json.dumps({
                "protocolVersion": CANVAS_CONTRACT_VERSION,
                "requestId": request_id,
                "expectedElementRevision": bridge.renderer_element_revision,
                "transactionId": transaction,
                "operations": operations,
            }))
        result = finished.args[0]
        assert result["requestId"] == request_id
        return result

    def elements():
        return bridge.currentSnapshot()["elements"]

    created = apply_operations(
        {"type": "create_flowchart", "mermaid": "flowchart TD\nA[First] --> B[Second]"},
    )
    assert created["ok"], created["message"]
    original = elements()
    nodes = [node for node in original if node["type"] == "geometry"]
    assert len(nodes) == 2
    assert len([edge for edge in original if edge["type"] == "arrow-line"]) == 1
    node_id = nodes[0]["id"]

    graph_layout = apply_operations({"type": "layout", "direction": "RIGHT"}, transaction="layout")
    assert graph_layout["ok"], graph_layout["message"]
    assert set(graph_layout["snapshot"]) == {"elements", "theme", "viewport"}
    assert elements() != original
    resized = apply_operations(
        {"type": "resize", "id": node_id, "width": 220, "height": 80}, transaction="layout",
    )
    assert resized["ok"], resized["message"]
    arranged = elements()
    node = next(node for node in arranged if node["id"] == node_id)
    assert node["points"][1][0] - node["points"][0][0] == pytest.approx(220)

    rejected = apply_operations(
        {"type": "move", "id": node_id, "x": 35, "y": 100},
        {"type": "delete_edge", "id": node_id},
        transaction="layout",
    )
    assert not rejected["ok"]
    assert elements() == arranged
    _trigger_history(window, qtbot, "Undo")
    qtbot.waitUntil(lambda: elements() == original, timeout=5000)
    _trigger_history(window, qtbot, "Redo")
    qtbot.waitUntil(lambda: elements() == arranged, timeout=5000)

    edge = next(element for element in arranged if element["type"] == "arrow-line")
    refined_edge = apply_operations(
        {
            "type": "update_edge",
            "id": edge["id"],
            "text": "Yes",
            "arrow": "sharp-arrow",
            "stroke": "#123456",
            "stroke_width": 2,
            "line_style": "dashed",
            "shape": "curve",
        }
    )
    assert refined_edge["ok"], refined_edge["message"]
    edge = next(element for element in elements() if element["id"] == edge["id"])
    assert edge["texts"][0]["position"] == 0.5
    assert edge["target"]["marker"] == "sharp-arrow"
    assert edge["strokeStyle"] == "dashed"
    error_state = [None]
    window._page.runJavaScript("window.__nemoCanvasErrors", lambda value: error_state.__setitem__(0, value))
    qtbot.waitUntil(lambda: error_state[0] is not None, timeout=2000)
    assert not error_state[0], error_state[0]

    deleted = apply_operations({"type": "delete", "id": node_id})
    assert deleted["ok"], deleted["message"]
    assert all(element["id"] != edge["id"] for element in elements())
    _trigger_history(window, qtbot, "Undo")
    qtbot.waitUntil(
        lambda: any(element["id"] == edge["id"] for element in elements()), timeout=5000
    )
    _trigger_history(window, qtbot, "Undo")
    qtbot.waitUntil(lambda: elements() == arranged, timeout=5000)


@pytest.mark.usefixtures("isolate_canvas_editor_geometry")
@pytest.mark.parametrize(
    ("language", "menu_label", "item_labels"),
    [
        ("en", "App Menu", ["Open", "Save As", "Export Image", "Clear Board"]),
        ("zh", "应用菜单", ["打开", "另存为", "导出图片", "清除画布"]),
    ],
)
def test_drawnix_menu_follows_nemo_language(qtbot, monkeypatch, language, menu_label, item_labels):
    monkeypatch.setattr(i18n, "_current_lang", i18n.current_language())
    i18n.init_language(language)
    window = CanvasWindow(dist_dir=BUNDLE_DIR / "drawnix")
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    qtbot.addWidget(window)
    try:
        other_language = "zh" if language == "en" else "en"
        browser_language = QWebEngineScript()
        browser_language.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        browser_language.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld.value)
        browser_language.setSourceCode(
            f"Object.defineProperty(navigator, 'language', {{value: '{other_language}'}});"
            f"localStorage.setItem('drawnix-language', '{other_language}');"
        )
        window._page.scripts().insert(browser_language)
        with qtbot.waitSignal(window._view.loadFinished, timeout=30000) as loaded:
            window.show()
        assert loaded.args == [True]

        def run_javascript(script):
            results = []
            window._page.runJavaScript(script, results.append)
            qtbot.waitUntil(lambda: bool(results), timeout=5000)
            return results[0]

        assert run_javascript(
            "[navigator.language, localStorage.getItem('drawnix-language')]"
        ) == [other_language, other_language]
        qtbot.waitUntil(
            lambda: run_javascript("!!document.querySelector('.app-toolbar button')"),
            timeout=30000,
        )
        assert run_javascript(
            "document.querySelector('.app-toolbar button').getAttribute('aria-label')"
        ) == menu_label
        run_javascript(
            "document.querySelector('.app-toolbar button').dispatchEvent("
            "new PointerEvent('pointerdown', {bubbles: true, button: 0, buttons: 1}))"
        )
        menu_items = (
            "Array.from(document.querySelectorAll('[data-testid=menu] .menu-container > *'),"
            "element => element.getAttribute('aria-label') ?? '')"
        )
        qtbot.waitUntil(lambda: len(run_javascript(menu_items)) > 0, timeout=5000)
        assert run_javascript(menu_items) == item_labels
    finally:
        window.close()


def test_embedded_canvas_library_and_history_follow_the_toolbar_layout(qtbot, tmp_path, monkeypatch):
    store = CanvasDocumentStore(tmp_path / "canvas")
    window = CanvasWindow(store.create("Toolbar"), store, BUNDLE_DIR / "drawnix", embedded=True)
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    qtbot.addWidget(window)
    window.resize(1400, 780)
    if sys.platform == "win32" and QApplication.platformName() == "windows":
        window._view.show()
        expected_library_origin = [12, 72]
    else:
        window.show()
        expected_library_origin = [36, 36]
    export, clear, undo, redo = window._editor_actions
    qtbot.waitUntil(export.isEnabled, timeout=15000)

    def run_javascript(script):
        results = []
        window._page.runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=5000)
        return results[0]

    try:
        assert [action.text() for action in window._editor_actions] == [
            t(f"canvas.action.{name}") for name in ("exportImage", "clear", "undo", "redo")
        ]
        left_labels = [action.text() for action in window._title_bar.file_actions]
        assert t("canvas.action.open") in left_labels
        assert t("canvas.action.saveAs") in left_labels
        assert t("canvas.action.exportPng") not in left_labels
        assert run_javascript("""(() => {
            const library = document.querySelector('.nemo-library-trigger');
            const { x, y } = library.getBoundingClientRect();
            return [x, y, getComputedStyle(library).fontSize, library.querySelector('svg').getAttribute('width')];
        })()""") == [*expected_library_origin, "14px", "16"]
        assert not run_javascript("document.querySelector('.app-toolbar--native button') !== null")
        redo_button = next(widget for widget in redo.associatedObjects() if isinstance(widget, QToolButton))
        bar = window._title_bar
        file_buttons = [
            next(widget for widget in action.associatedObjects() if isinstance(widget, QToolButton))
            for action in bar.file_actions
        ]
        left_actions_right = max(
            button.mapTo(bar, QPoint()).x() + button.width() for button in file_buttons
        )
        panel_open_x = redo_button.mapTo(window, QPoint()).x()
        assert panel_open_x > left_actions_right
        assert panel_open_x < bar.width() // 2
        assert abs(bar.width() - window._view.width()) <= 1
        assert window._ai_panel.mapTo(window, QPoint()).y() == bar.mapTo(window, QPoint()).y()
        window.centralWidget().set_sidebar_visible(False)
        qtbot.waitUntil(lambda: window._ai_panel.isHidden())
        assert redo_button.mapTo(window, QPoint()).x() == panel_open_x
        window.centralWidget().set_sidebar_visible(True)
        qtbot.waitUntil(lambda: not window._ai_panel.isHidden())
        assert not clear.isEnabled() and not undo.isEnabled() and not redo.isEnabled()

        run_javascript("document.querySelector('.nemo-library-trigger').click()")
        qtbot.waitUntil(lambda: run_javascript("!!document.querySelector('.nemo-library-symbol button')"), timeout=5000)
        run_javascript("document.querySelector('.nemo-library-symbol button').click()")
        qtbot.waitUntil(undo.isEnabled, timeout=5000)
        elements = window._bridge.currentSnapshot()["elements"]
        assert len(elements) == 1

        undo.trigger()
        qtbot.waitUntil(redo.isEnabled, timeout=5000)
        assert not undo.isEnabled()
        assert window._bridge.currentSnapshot()["elements"] == []
        redo.trigger()
        qtbot.waitUntil(undo.isEnabled, timeout=5000)
        assert not redo.isEnabled()
        assert window._bridge.currentSnapshot()["elements"] == elements

        approvals = iter((False, True))
        monkeypatch.setattr("app.ui.canvas_window.ask_confirmation", lambda *_args, **_kwargs: next(approvals))
        assert clear.isEnabled()
        with qtbot.assertNotEmitted(window._bridge.toolbarActionRequested):
            clear.trigger()
        assert window._bridge.currentSnapshot()["elements"] == elements
        clear.trigger()
        qtbot.waitUntil(lambda: window._bridge.currentSnapshot()["elements"] == [], timeout=5000)
        assert not clear.isEnabled()
        undo.trigger()
        qtbot.waitUntil(lambda: window._bridge.currentSnapshot()["elements"] == elements, timeout=5000)
    finally:
        window.close()


def test_embedded_image_export_opens_to_the_left_and_saves_both_formats(qtbot, tmp_path, monkeypatch):
    elements = [{"id": "box", "type": "geometry", "shape": "rectangle", "points": [[40, 40], [140, 100]]}]
    store = CanvasDocumentStore(tmp_path / "canvas")
    window = CanvasWindow(store.create("Export", elements=elements), store, BUNDLE_DIR / "drawnix", embedded=True)
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    qtbot.addWidget(window)
    window.resize(1400, 780)
    window.show()
    image_export = window._editor_actions[0]
    qtbot.waitUntil(image_export.isEnabled, timeout=15000)
    button = next(widget for widget in image_export.associatedObjects() if isinstance(widget, QToolButton))
    menu = window._image_export_menu

    try:
        for index, extension in enumerate(("png", "svg")):
            path = tmp_path / f"canvas.{extension}"
            monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(path), ""))
            qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
            assert menu.isVisible()
            button_origin = button.mapToGlobal(QPoint(0, 0))
            assert menu.geometry().top() >= button_origin.y() + button.height()
            assert window._transparent_export.isCheckable()
            window._transparent_export.setChecked(extension == "svg")
            with qtbot.waitSignal(window._profile.downloadRequested, timeout=10000) as requested:
                qtbot.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(menu.actions()[index]).center())
            download = requested.args[0]
            qtbot.waitUntil(download.isFinished, timeout=10000)
            assert download.state() == QWebEngineDownloadRequest.DownloadState.DownloadCompleted
            content = path.read_bytes()
            if extension == "png":
                assert content.startswith(b"\x89PNG\r\n\x1a\n")
            else:
                assert b"<svg" in content
    finally:
        window.close()


@pytest.mark.usefixtures("isolate_canvas_editor_geometry")
def test_renderer_adds_many_mind_children_to_a_nested_node_in_one_batch(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", i18n.current_language())
    i18n.init_language("en")
    store = CanvasDocumentStore(tmp_path / "canvas")
    document = store.create("Mind map child batch")
    window = CanvasWindow(document, store, BUNDLE_DIR / "drawnix")
    qtbot.addWidget(window)
    with qtbot.waitSignal(window._view.loadFinished, timeout=30000):
        window.show()
    bridge = window._bridge
    qtbot.waitUntil(lambda: bridge.renderer_element_revision is not None, timeout=15000)

    def apply_operations(*operations):
        request_id = uuid4().hex
        with qtbot.waitSignal(bridge.aiApplicationCompleted, timeout=12000) as finished:
            bridge.aiOperationsRequested.emit(json.dumps({
                "protocolVersion": CANVAS_CONTRACT_VERSION,
                "requestId": request_id,
                "expectedElementRevision": bridge.renderer_element_revision,
                "operations": operations,
            }))
        result = finished.args[0]
        assert result["requestId"] == request_id
        return result

    created = apply_operations({
        "type": "create_mindmap",
        "markdown": "# 我开始了\n\n- Java",
    })
    assert created["ok"], created["message"]

    def find_node(elements, text):
        for element in elements:
            if summarize_element(element).get("text") == text:
                return element
            nested = find_node(element.get("children", []), text)
            if nested:
                return nested
        return None

    parent = find_node(bridge.currentSnapshot()["elements"], "Java")
    assert parent is not None
    additions = [
        {"type": "add_mind_child", "parent_id": parent["id"], "text": f"Stack {index}"}
        for index in range(8)
    ]
    added = apply_operations(*additions)
    assert added["ok"], added["message"]

    parent_after = find_node(bridge.currentSnapshot()["elements"], "Java")
    assert parent_after is not None
    assert len(parent_after["children"]) == 8
    assert [summarize_element(child)["text"] for child in parent_after["children"]] == [
        f"Stack {index}" for index in range(8)
    ]
    window.close()
