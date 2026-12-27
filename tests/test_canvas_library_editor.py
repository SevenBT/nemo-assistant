import json
from itertools import combinations
from uuid import uuid4

import pytest
from PyQt6.QtGui import QImage

from app import i18n
from app.canvas.agent_tools import summarize_element
from app.canvas.tool_contract import CANVAS_CONTRACT_VERSION
from app.config.runtime_paths import BUNDLE_DIR
from app.storage.canvas_store import CanvasDocumentStore
from app.ui import canvas_window
from app.ui.canvas_window import CanvasWindow


def _script(window, qtbot, expression):
    results = []
    window._page.runJavaScript(expression, results.append)
    qtbot.waitUntil(lambda: bool(results), timeout=5000)
    return results[0]


@pytest.mark.usefixtures("isolate_canvas_editor_geometry")
def test_library_symbol_renders_connects_and_exports(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", i18n.current_language())
    i18n.init_language("en")
    store = CanvasDocumentStore(tmp_path / "canvas")
    document = store.create("Symbol export")
    window = CanvasWindow(document, store, BUNDLE_DIR / "drawnix")
    qtbot.addWidget(window)

    def script(expression):
        return _script(window, qtbot, expression)

    def apply_operations(*operations):
        request_id = uuid4().hex
        with qtbot.waitSignal(bridge.aiApplicationCompleted, timeout=12000) as finished:
            bridge.aiOperationsRequested.emit(json.dumps({
                "protocolVersion": CANVAS_CONTRACT_VERSION,
                "requestId": request_id,
                "expectedElementRevision": bridge.renderer_element_revision,
                "transactionId": "",
                "operations": operations,
            }))
        result = finished.args[0]
        assert result["requestId"] == request_id
        assert result["ok"], result["message"]

    def elements():
        return bridge.currentSnapshot()["elements"]

    with qtbot.waitSignal(window._view.loadFinished, timeout=30000) as loaded:
        window.show()
    assert loaded.args == [True]
    bridge = window._bridge
    qtbot.waitUntil(lambda: bridge.renderer_element_revision is not None, timeout=15000)

    script("document.querySelector('.nemo-library-trigger').click()")
    qtbot.waitUntil(
        lambda: script("!!document.querySelector('.nemo-library-category option[value=architecture]')"),
        timeout=10000,
    )
    for label, symbol_id in (("Server", "infra.server"), ("Database", "infra.database")):
        script(f"""(() => {{
            const input = document.querySelector('.nemo-library-search input');
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(
                input, {json.dumps(label)}
            );
            input.dispatchEvent(new Event('input', {{bubbles: true}}));
        }})()""")
        selector = json.dumps(f'.nemo-library-grid button[aria-label="Insert {label}"]')
        qtbot.waitUntil(
            lambda: script(f"!!document.querySelector({selector} + ':enabled')"),
            timeout=10000,
        )
        script(f"document.querySelector({selector}).click()")
        qtbot.waitUntil(
            lambda: any(element.get("nemoSymbol", {}).get("id") == symbol_id for element in elements()),
            timeout=10000,
        )
    assert len(elements()) == 2
    server, database = elements()
    assert [summarize_element(item)["text"] for item in (server, database)] == ["Server", "Database"]
    qtbot.waitUntil(
        lambda: script("document.querySelectorAll('.nemo-symbol-glyph').length") == 2,
        timeout=10000,
    )
    assert script("""Array.from(document.querySelectorAll('.nemo-symbol-glyph')).every(glyph => {
        const icon = glyph.getBoundingClientRect();
        const label = glyph.parentNode.querySelector('foreignObject')?.getBoundingClientRect();
        return label && icon.width > 0 && label.height > 0 && icon.bottom <= label.top + 1;
    })""")

    png = tmp_path / "export.png"
    monkeypatch.setattr(canvas_window.QFileDialog, "getSaveFileName", lambda *args: (str(png), ""))
    window._request_png_export()
    qtbot.waitUntil(lambda: png.is_file() and not QImage(str(png)).isNull(), timeout=10000)
    image = QImage(str(png))
    assert image.width() > 100 and image.height() > 70

    apply_operations({
        "type": "add_edge", "source_id": server["id"], "target_id": database["id"], "shape": "elbow",
    })
    edge = next(item for item in elements() if item["type"] == "arrow-line")
    assert edge["source"]["boundId"] == server["id"]
    assert edge["target"]["boundId"] == database["id"]
    apply_operations({"type": "replace_symbol", "id": server["id"], "symbol_id": "infra.load-balancer"})
    edited_server = next(item for item in elements() if item["id"] == server["id"])
    assert edited_server["nemoSymbol"]["id"] == "infra.load-balancer"
    assert edited_server["points"] == server["points"]
    assert summarize_element(edited_server)["text"] == "Server"

    export_file = tmp_path / "compatibility.drawnix"
    monkeypatch.setattr(canvas_window.QFileDialog, "getSaveFileName", lambda *args: (str(export_file), ""))
    window._export_drawnix()
    qtbot.waitUntil(export_file.is_file, timeout=5000)
    compatible = canvas_window._read_drawnix_file(export_file)["elements"]
    assert not any("nemoSymbol" in item for item in compatible)
    assert {item["id"] for item in compatible if item["type"] == "geometry"} >= {
        server["id"], database["id"],
    }
    assert next(item for item in compatible if item["id"] == edge["id"]) == edge
    images = [item for item in compatible if item["type"] == "image"]
    assert len(images) == 2
    assert all(item["url"].startswith("data:image/svg+xml;base64,") for item in images)
    assert len(elements()) == 3

    nemo_file = tmp_path / "nemo-copy.nemo-canvas"
    monkeypatch.setattr(canvas_window.QFileDialog, "getSaveFileName", lambda *args: (str(nemo_file), ""))
    window._export_nemo_drawnix()
    assert canvas_window._read_drawnix_file(nemo_file)["elements"] == elements()


@pytest.mark.usefixtures("isolate_canvas_editor_geometry")
def test_library_templates_insert_independent_copies_and_create_a_document(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", i18n.current_language())
    i18n.init_language("en")
    store = CanvasDocumentStore(tmp_path / "canvas")
    document = store.create("Append templates")
    window = CanvasWindow(document, store, BUNDLE_DIR / "drawnix")
    qtbot.addWidget(window)

    def script(expression):
        return _script(window, qtbot, expression)

    def elements():
        return window._bridge.currentSnapshot()["elements"]

    def symbol_count():
        return sum("nemoSymbol" in item for item in elements())

    def click_named(selector, name):
        return script(f"""Array.from(document.querySelectorAll({json.dumps(selector)}))
            .some(button => {{
                if (button.textContent.trim() !== {json.dumps(name)} || button.disabled) return false;
                button.click();
                return true;
            }})""")

    with qtbot.waitSignal(window._view.loadFinished, timeout=30000) as loaded:
        window.show()
    assert loaded.args == [True]
    qtbot.waitUntil(lambda: window._renderer_ready, timeout=15000)

    script("document.querySelector('.nemo-library-trigger').click()")
    assert click_named(".nemo-library-tabs button", "Templates")
    qtbot.waitUntil(
        lambda: click_named(".nemo-library-template-list button", "Three-tier web application"), timeout=10000
    )
    assert script("document.querySelector('.nemo-library-template-graph').childElementCount") > 0
    assert click_named(".nemo-library-actions button", "Insert into canvas")
    qtbot.waitUntil(lambda: symbol_count() == 5, timeout=10000)
    first = elements()
    first_ids = {item["id"] for item in first}
    regions = {item["groupId"]: item for item in first if item.get("nemoRegion")}
    assert len(regions) == 3
    assert len([item for item in first if item["type"] == "arrow-line"]) == 4
    symbols = [item for item in first if "nemoSymbol" in item]
    for symbol in symbols:
        (x, y), (right, bottom) = symbol["points"]
        (left, top), (region_right, region_bottom) = regions[symbol["groupId"]]["points"]
        assert left < x < right < region_right
        assert top < y < bottom < region_bottom
    for first_symbol, second_symbol in combinations(symbols, 2):
        (x, y), (right, bottom) = first_symbol["points"]
        (other_x, other_y), (other_right, other_bottom) = second_symbol["points"]
        assert right <= other_x or other_right <= x or bottom <= other_y or other_bottom <= y

    qtbot.waitUntil(lambda: click_named(".nemo-library-actions button", "Insert into canvas"), timeout=10000)
    qtbot.waitUntil(lambda: symbol_count() == 10, timeout=10000)
    second = [item for item in elements() if item["id"] not in first_ids]
    second_ids = {item["id"] for item in second}
    assert len(second) == len(second_ids) == len(first)
    for item in second:
        if item.get("groupId"):
            assert item["groupId"] in second_ids
        if item["type"] == "arrow-line":
            assert {item["source"]["boundId"], item["target"]["boundId"]} <= second_ids

    assert script("""(() => {
        const button = document.querySelector('button[aria-label="Undo"]');
        if (!button || button.disabled) return false;
        const options = {
            bubbles: true, cancelable: true, pointerId: 1,
            pointerType: 'mouse', isPrimary: true, button: 0, buttons: 1,
        };
        button.dispatchEvent(new PointerEvent('pointerdown', options));
        button.dispatchEvent(new PointerEvent('pointerup', options));
        return true;
    })()""")
    qtbot.waitUntil(lambda: elements() == first, timeout=5000)

    qtbot.waitUntil(
        lambda: script(f"""Array.from(document.querySelectorAll({json.dumps('.nemo-library-actions button')}))
            .some(button => button.textContent.trim() === {json.dumps('New from template')} && !button.disabled)"""),
        timeout=10000,
    )
    with qtbot.waitSignal(window.templateDocumentCreated, timeout=12000) as created:
        assert click_named(".nemo-library-actions button", "New from template")
    (new_document_id,) = created.args
    assert new_document_id != document.document_id
    saved = store.load(new_document_id)
    assert saved.title == "Three-tier web application"
    assert len(saved.elements) == len(first)
    assert {item["id"] for item in saved.elements}.isdisjoint(first_ids)
    assert elements() == first

    reopened = CanvasWindow(saved, store, BUNDLE_DIR / "drawnix")
    qtbot.addWidget(reopened)
    with qtbot.waitSignal(reopened._view.loadFinished, timeout=30000) as loaded:
        reopened.show()
    assert loaded.args == [True]
    qtbot.waitUntil(lambda: reopened._renderer_ready, timeout=15000)
    assert reopened._bridge.currentSnapshot()["elements"] == saved.elements
    qtbot.waitUntil(
        lambda: _script(reopened, qtbot, "document.querySelectorAll('.nemo-symbol-glyph').length") == 5,
        timeout=10000,
    )
