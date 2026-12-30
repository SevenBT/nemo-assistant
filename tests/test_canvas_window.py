from pathlib import Path
from copy import deepcopy
import json
from unittest.mock import Mock

import pytest

from PyQt6.QtCore import QEvent, Qt, QUrl
from app.canvas.agent_tools import _text as _element_text
from app.canvas.tool_contract import CANVAS_CONTRACT_VERSION
from app.ui.canvas_library import CanvasLibrary

from app.ui.canvas_window import (
    _EMPTY_SNAPSHOT,
    _BoundedHandler,
    _CanvasDocumentBridge,
    _drawnix_file_payload,
    _is_allowed_canvas_request,
    _read_drawnix_file,
    _LocalPage,
    CanvasWindow,
    resolve_drawnix_dist,
)

pytestmark = pytest.mark.usefixtures("isolate_canvas_editor_geometry")


def _canvas_context(messages):
    user_message = next(message for message in reversed(messages) if message["role"] == "user")
    return json.loads(user_message["content"].split("[Nemo canvas context]\n")[-1])


def _scripted_canvas_stream(gateway, messages, tools, cancel_token):
    gateway.requests.append({"messages": messages, "tools": tools, "cancel_token": cancel_token})
    if messages[-1]["role"] == "tool":
        assert json.loads(messages[-1]["content"])["status"] == "success"
        yield {"type": "text", "delta": gateway.current_response["message"]}
    else:
        response = gateway.current_response = gateway.responses.pop(0)
        revision = _canvas_context(messages)["revision"]
        operations = response["operations"]
        if operations[0]["type"] == "create_mindmap":
            name = "create_diagram"
            arguments = {"base_revision": revision, "format": "markdown", "definition": operations[0]["markdown"]}
        elif operations[0]["type"] == "create_flowchart":
            name = "create_diagram"
            arguments = {"base_revision": revision, "format": "mermaid", "definition": operations[0]["mermaid"]}
        else:
            name = "edit_canvas"
            arguments = {"base_revision": revision, "operations": operations}
        yield {"type": "tool_call", "id": f"call-{len(gateway.requests)}", "name": name, "arguments": arguments}
    yield {"type": "done"}


def _trigger_canvas_undo(window, qtbot):
    outcome = []
    window._page.runJavaScript("""
        (() => {
            const button = document.querySelector('button[aria-label="Undo"]');
            if (!button || button.disabled) return false;
            const pointer = {bubbles:true,cancelable:true,pointerId:1,pointerType:'mouse',
                             isPrimary:true,button:0,buttons:1};
            button.dispatchEvent(new PointerEvent('pointerdown', pointer));
            button.dispatchEvent(new PointerEvent('pointerup', pointer));
            return true;
        })()
    """, outcome.append)
    qtbot.waitUntil(lambda: outcome == [True], timeout=5000)


def test_resolve_drawnix_dist_uses_explicit_directory(tmp_path):
    dist = tmp_path / "drawnix"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")

    assert resolve_drawnix_dist(dist) == dist.resolve()


def test_resolve_drawnix_dist_rejects_missing_index(tmp_path, monkeypatch):
    import app.ui.canvas_window as canvas_window

    monkeypatch.delenv(canvas_window.DRAWNIX_DIST_ENV, raising=False)
    monkeypatch.setattr(canvas_window, "BUNDLE_DIR", tmp_path / "bundle")
    assert resolve_drawnix_dist(tmp_path / "missing") is None


def test_bounded_handler_rejects_parent_traversal(tmp_path):
    root = tmp_path / "dist"
    root.mkdir()
    handler = _BoundedHandler.__new__(_BoundedHandler)
    handler._root = root.resolve()

    inside = Path(handler.translate_path("/index.html"))
    outside = Path(handler.translate_path("/%2e%2e/secret.txt"))

    assert inside == root / "index.html"
    assert outside.parent == root
    assert outside.name == "__nemo_missing_resource__"


def test_drawnix_http_host_serves_files_without_a_console(tmp_path, monkeypatch):
    from functools import partial
    from http.server import ThreadingHTTPServer
    from threading import Thread
    from urllib.request import urlopen

    (tmp_path / "index.html").write_text("canvas bundle", encoding="utf-8")
    monkeypatch.setattr("sys.stderr", None)
    handler = partial(_BoundedHandler, directory=str(tmp_path))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        worker.start()
        try:
            with urlopen(f"http://127.0.0.1:{server.server_port}/index.html", timeout=3) as page:
                assert page.read() == b"canvas bundle"
        finally:
            server.shutdown()
            worker.join(timeout=1)


def test_canvas_window_without_dist_shows_recoverable_message(qapp, qtbot, tmp_path, monkeypatch):
    import app.ui.canvas_window as canvas_window

    monkeypatch.delenv(canvas_window.DRAWNIX_DIST_ENV, raising=False)
    monkeypatch.setattr(canvas_window, "BUNDLE_DIR", tmp_path / "bundle")
    window = CanvasWindow(dist_dir=tmp_path / "missing")
    qtbot.addWidget(window)

    assert window._view is None
    assert "NEMO_DRAWNIX_DIST" in window.centralWidget().text()
    window.close()


def test_drawnix_exchange_round_trip(tmp_path):
    payload = {
        "type": "drawnix",
        "version": 1,
        "source": "web",
        "elements": [{"id": "node-1", "type": "text"}],
        "viewport": {"zoom": 1, "offset": [0, 0]},
        "theme": {"themeColorMode": "dark"},
    }
    path = tmp_path / "map.drawnix"
    path.write_text(json.dumps(payload), encoding="utf-8")

    snapshot = _read_drawnix_file(path)
    exported = json.loads(_drawnix_file_payload(snapshot))

    assert exported["type"] == "drawnix"
    assert exported["version"] == 1
    assert exported["elements"] == payload["elements"]
    assert exported["viewport"] == payload["viewport"]
    assert exported["theme"] == payload["theme"]


def test_nemo_canvas_copy_uses_a_distinct_extension_and_format_marker(tmp_path):
    snapshot = {
        "elements": [{"id": "symbol", "type": "geometry", "nemoSymbol": {"id": "infra.server"}}],
        "viewport": None,
        "theme": None,
    }
    path = tmp_path / "server.nemo-canvas"
    path.write_text(_drawnix_file_payload(snapshot, nemo_native=True), encoding="utf-8")

    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["type"] == "drawnix"
    assert payload["nemo_canvas"] == {"version": 1}
    assert _read_drawnix_file(path) == snapshot


@pytest.mark.parametrize("marker", [None, {}, {"version": 2}, {"version": True}, {"version": 1, "extra": True}])
def test_nemo_canvas_copy_rejects_missing_or_invalid_format_marker(tmp_path, marker):
    from app.ui.canvas_window import NEMO_CANVAS_EXTENSION

    payload = {
        "type": "drawnix",
        "version": 1,
        "elements": [],
        "viewport": None,
        "nemo_canvas": marker,
    }
    if marker is None:
        del payload["nemo_canvas"]
    path = tmp_path / f"invalid{NEMO_CANVAS_EXTENSION}"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError):
        _read_drawnix_file(path)


def test_drawnix_import_normalizes_legacy_mind_topics(tmp_path):
    path = tmp_path / "legacy.drawnix"
    path.write_text(
        json.dumps(
            {
                "type": "drawnix",
                "version": 1,
                "elements": [
                    {
                        "id": "root",
                        "type": "mind",
                        "data": {"topic": "Legacy root"},
                        "children": [],
                    }
                ],
                "viewport": None,
            }
        ),
        encoding="utf-8",
    )

    snapshot = _read_drawnix_file(path)

    assert snapshot["elements"][0]["data"]["topic"] == {
        "type": "paragraph",
        "children": [{"text": "Legacy root"}],
    }


def test_empty_canvas_exchange_round_trip_allows_null_viewport(tmp_path):
    path = tmp_path / "empty.drawnix"
    path.write_text(_drawnix_file_payload(_EMPTY_SNAPSHOT), encoding="utf-8")

    assert _read_drawnix_file(path) == _EMPTY_SNAPSHOT


def test_drawnix_export_reports_memory_pressure(monkeypatch):
    import app.ui.canvas_window as canvas_window
    from app.i18n import t

    def fail_to_encode(*_args, **_kwargs):
        raise MemoryError

    monkeypatch.setattr(canvas_window.json, "dumps", fail_to_encode)
    with pytest.raises(ValueError) as error:
        _drawnix_file_payload(_EMPTY_SNAPSHOT)
    assert str(error.value) == t("canvas.error.exportTooLarge")


def test_drawnix_import_reports_memory_pressure(tmp_path, monkeypatch):
    from app.i18n import t

    path = tmp_path / "large.drawnix"
    path.write_text("{}", encoding="utf-8")

    def fail_to_read(*_args, **_kwargs):
        raise MemoryError

    monkeypatch.setattr(Path, "read_bytes", fail_to_read)
    with pytest.raises(ValueError) as error:
        _read_drawnix_file(path)
    assert str(error.value) == t("canvas.error.fileTooLarge")


def test_drawnix_import_rejects_oversized_file_before_reading(tmp_path, monkeypatch):
    import app.ui.canvas_window as canvas_window
    from app.i18n import t

    path = tmp_path / "large.drawnix"
    path.write_bytes(b"x" * 33)
    monkeypatch.setattr(canvas_window, "MAX_DRAWNIX_FILE_BYTES", 32)
    monkeypatch.setattr(Path, "read_bytes", Mock(side_effect=AssertionError("file was read")))

    with pytest.raises(ValueError) as error:
        _read_drawnix_file(path)

    assert str(error.value) == t("canvas.error.fileTooLarge")


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "other", "version": 1, "elements": [], "viewport": {}},
        {"type": "drawnix", "version": 2, "elements": [], "viewport": {}},
        {"type": "drawnix", "version": 1, "elements": "bad", "viewport": {}},
        {"type": "drawnix", "version": 1, "elements": []},
        {"type": "drawnix", "version": 1, "elements": [], "viewport": "bad"},
    ],
)
def test_rejects_invalid_drawnix_exchange_file(tmp_path, payload):
    path = tmp_path / "invalid.drawnix"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError):
        _read_drawnix_file(path)


def test_canvas_bridge_persists_latest_snapshot(qapp, qtbot, tmp_path):
    from app.storage.canvas_store import CanvasDocumentStore

    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Bridge")
    bridge = _CanvasDocumentBridge(document, store)
    saved = []
    bridge.documentSaved.connect(lambda: saved.append(True))
    snapshot = {
        "elements": [{"id": "node-1", "type": "text"}],
        "viewport": {"zoom": 1.5, "offset": [6, 9]},
        "theme": {"themeColorMode": "dark"},
    }
    bridge.documentChanged(json.dumps(snapshot))
    bridge.flush()

    loaded = store.load(document.document_id)
    assert loaded.elements == snapshot["elements"]
    assert loaded.viewport == snapshot["viewport"]
    assert loaded.theme == snapshot["theme"]
    assert saved == [True]
    bridge.deleteLater()


def test_canvas_bridge_clear_conversation_persists_without_changing_elements(
    qapp, qtbot, tmp_path,
):
    from app.storage.canvas_store import CanvasDocumentStore

    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Bridge")
    document.elements = [{"id": "node-1", "type": "text"}]
    document.conversation = [
        {"role": "user", "content": "Old prompt"},
        {"role": "assistant", "content": "Old reply"},
    ]
    store.save(document)
    bridge = _CanvasDocumentBridge(document, store)

    assert bridge.clear_conversation() is True

    loaded = store.load(document.document_id)
    assert loaded.conversation == []
    assert loaded.elements == [{"id": "node-1", "type": "text"}]
    bridge.deleteLater()


def test_canvas_bridge_keeps_pending_snapshot_after_save_failure(qapp, qtbot, tmp_path, monkeypatch):
    from app.storage.canvas_store import CanvasDocumentStore

    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Bridge")
    bridge = _CanvasDocumentBridge(document, store)
    snapshot = {
        "elements": [{"id": "pending-node", "type": "text"}],
        "viewport": None,
        "theme": None,
    }
    bridge.documentChanged(json.dumps(snapshot))
    monkeypatch.setattr(store, "save", Mock(side_effect=OSError("disk unavailable")))

    assert bridge.flush() is False
    assert bridge.currentSnapshot() == snapshot

    bridge.deleteLater()


def test_canvas_bridge_import_replaces_and_persists_document(qapp, qtbot, tmp_path):
    from app.storage.canvas_store import CanvasDocumentStore

    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Import")
    bridge = _CanvasDocumentBridge(document, store)
    imported = []
    bridge.documentImported.connect(imported.append)
    snapshot = {
        "elements": [{"id": "imported-node", "type": "text"}],
        "viewport": {"zoom": 2, "offset": [1, 1]},
        "theme": None,
    }

    bridge.replaceDocument(snapshot)

    loaded = store.load(document.document_id)
    assert loaded.elements == snapshot["elements"]
    assert loaded.viewport == snapshot["viewport"]
    assert loaded.theme is None
    assert json.loads(imported[0]) == snapshot
    bridge.deleteLater()


def test_canvas_library_create_and_reopen_uses_embedded_document(qapp, qtbot, tmp_path):
    from app.storage.canvas_store import CanvasDocumentStore

    dist = tmp_path / "drawnix"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>host test</title>", encoding="utf-8")
    store = CanvasDocumentStore(tmp_path / "documents")
    library = CanvasLibrary(store=store, dist_dir=dist)
    qtbot.addWidget(library)

    library._create_document()
    assert library._documents.count() == 1
    document_id = library._selected_id()
    first_editor = library._editors[document_id]
    assert not first_editor.isWindow()
    assert first_editor.parentWidget() is library._pages
    assert library._pages.currentWidget() is first_editor
    first_editor._back_action.trigger()
    assert library._pages.currentWidget() is library._splitter
    assert library.open_document(document_id)
    assert library._editors[document_id] is first_editor
    assert library._pages.currentWidget() is first_editor
    assert first_editor._profile.isOffTheRecord()
    other_document = store.create("Other canvas")
    library._refresh(other_document.document_id)
    snapshot = {
        "elements": [{"id": "node-1", "type": "text"}],
        "viewport": {"zoom": 1, "offset": [3, 4]},
        "theme": {"themeColorMode": "default"},
    }
    first_editor._bridge.documentChanged(json.dumps(snapshot))
    first_editor._bridge.flush()
    saved_document = store.get(document_id)
    assert library._selected_id() == other_document.document_id
    item = next(
        library._documents.item(row)
        for row in range(library._documents.count())
        if library._documents.item(row).data(Qt.ItemDataRole.UserRole) == document_id
    )
    assert item.text().endswith(saved_document.updated_at)

    first_editor._back_action.trigger()
    assert library._pages.currentWidget() is library._splitter
    assert library.close_editors()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    library._refresh(document_id)
    library._open_selected()
    reopened_editor = library._editors[document_id]
    assert reopened_editor._profile.isOffTheRecord()
    assert json.loads(reopened_editor._bridge.loadDocument()) == snapshot
    assert library.close_editors()


def test_local_page_rejects_navigation_outside_exact_origin(qapp):
    from PyQt6.QtWebEngineCore import QWebEngineProfile

    profile = QWebEngineProfile("test-origin", qapp)
    page = _LocalPage(profile, QUrl("http://127.0.0.1:43123"))

    assert page.acceptNavigationRequest(QUrl("http://127.0.0.1:43123/index.html"), None, True)
    assert not page.acceptNavigationRequest(QUrl("http://127.0.0.1:43123.evil.test/"), None, True)
    assert not page.acceptNavigationRequest(QUrl("https://127.0.0.1:43123/"), None, True)
    page.deleteLater()
    profile.deleteLater()


def test_canvas_request_allowlist_accepts_only_loopback_and_webchannel_resource():
    origin = QUrl("http://127.0.0.1:43123")
    allowed = (
        QUrl("http://127.0.0.1:43123/index.html"),
        QUrl("http://127.0.0.1:43123/assets/app.js?cache=1"),
        QUrl("qrc:///qtwebchannel/qwebchannel.js"),
    )
    blocked = (
        QUrl("http://127.0.0.1:43124/index.html"),
        QUrl("http://localhost:43123/index.html"),
        QUrl("http://127.0.0.1:43123.evil.test/index.html"),
        QUrl("https://127.0.0.1:43123/index.html"),
        QUrl("file:///C:/private/data.json"),
        QUrl("qrc:///qtwebchannel/other.js"),
        QUrl("qrc:///qtwebchannel/qwebchannel.js?unexpected=1"),
        QUrl("http://user:pass@127.0.0.1:43123/index.html"),
    )

    assert all(_is_allowed_canvas_request(url, origin) for url in allowed)
    assert not any(_is_allowed_canvas_request(url, origin) for url in blocked)


def test_download_uses_native_save_path(qapp, qtbot, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QFileDialog

    target = tmp_path / "board.png"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(target), ""))
    download = Mock()
    download.suggestedFileName.return_value = "drawnix-123.png"
    window = CanvasWindow(dist_dir=tmp_path / "missing")
    qtbot.addWidget(window)

    window._handle_download(download)

    download.setDownloadDirectory.assert_called_once_with(str(tmp_path))
    download.setDownloadFileName.assert_called_once_with("board.png")
    download.accept.assert_called_once_with()
    download.cancel.assert_not_called()
    window.close()


def test_canvas_close_is_blocked_until_pending_snapshot_saves(qapp, qtbot, tmp_path, monkeypatch):
    from app.storage.canvas_store import CanvasDocumentStore

    dist = tmp_path / "drawnix"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")
    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Save failure")
    window = CanvasWindow(document=document, store=store, dist_dir=dist)
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    qtbot.addWidget(window)
    snapshot = {
        "elements": [{"id": "pending-node", "type": "text"}],
        "viewport": None,
        "theme": None,
    }
    window._bridge.documentChanged(json.dumps(snapshot))
    original_save = store.save
    monkeypatch.setattr(store, "save", Mock(side_effect=OSError("disk unavailable")))
    window._bridge.errorRaised.disconnect()

    assert window.close() is False
    assert window._bridge is not None
    assert window._bridge.currentSnapshot() == snapshot

    monkeypatch.setattr(store, "save", original_save)
    assert window.close() is True
    assert store.load(document.document_id).elements == snapshot["elements"]


def test_canvas_rename_stops_when_editor_save_fails(qapp, qtbot, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QInputDialog
    from app.storage.canvas_store import CanvasDocumentStore

    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Original")
    library = CanvasLibrary(store=store, dist_dir=tmp_path / "missing")
    qtbot.addWidget(library)
    library._refresh(document.document_id)
    editor = Mock()
    editor._bridge = Mock()
    editor._bridge.flush.return_value = False
    library._editors[document.document_id] = editor
    monkeypatch.setattr(QInputDialog, "getText", lambda *_args, **_kwargs: ("Renamed", True))

    library._rename_selected()

    assert store.get(document.document_id).title == "Original"
    editor._bridge.flush.assert_called_once_with()
    assert library.close_editors()


def test_canvas_delete_stops_when_editor_save_fails(qapp, qtbot, tmp_path, monkeypatch):
    import app.ui.canvas_library as canvas_library
    from app.storage.canvas_store import CanvasDocumentStore

    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Keep on save failure")
    library = CanvasLibrary(store=store, dist_dir=tmp_path / "missing")
    qtbot.addWidget(library)
    library._refresh(document.document_id)
    editor = Mock()
    editor._bridge.flush.return_value = False
    editor.close.side_effect = lambda: editor._bridge.flush()
    library._editors[document.document_id] = editor
    monkeypatch.setattr(
        canvas_library,
        "ask_confirmation",
        lambda *_args, **_kwargs: True,
    )

    library._delete_selected()

    assert store.get(document.document_id) is not None
    assert library._editors[document.document_id] is editor
    editor._bridge.flush.assert_called_once_with()

    editor._bridge.flush.return_value = True
    assert library.close_editors()


def test_application_quit_stops_when_canvas_editor_cannot_close(qtbot, tmp_path, monkeypatch):
    import app.ui.main_window as main_window
    from app.storage.canvas_store import CanvasDocumentStore

    app = Mock()
    main = Mock()
    main.isVisible.return_value = False
    main.cleanup.side_effect = lambda: main_window.MainWindow.cleanup(main)
    library = CanvasLibrary(store=CanvasDocumentStore(tmp_path / "documents"))
    qtbot.addWidget(library)
    main._canvas_library = library
    editor = Mock()
    editor.close.return_value = False
    library._editors["open-document"] = editor
    monkeypatch.setattr(main_window.QApplication, "instance", lambda: app)
    monkeypatch.setattr(main_window.cfg, "save", Mock())

    main_window.MainWindow._on_quit(main)

    editor.close.assert_called_once_with()
    assert library._editors["open-document"] is editor
    main._hotkey_mgr.stop.assert_not_called()
    app.quit.assert_not_called()

    editor.close.return_value = True
    main_window.MainWindow._on_quit(main)
    assert not library._editors
    app.quit.assert_called_once_with()


@pytest.mark.parametrize("select_node", [False, True])
def test_canvas_ai_sends_current_context_in_one_request(qtbot, tmp_path, select_node):
    from app.storage.canvas_store import CanvasDocumentStore

    answer = "Which color?\nA dark fill works well here.\nA brighter fill can highlight the node."

    class FakeGateway:
        def __init__(self):
            self.requests = []

        def chat_stream(self, messages, tools, **kwargs):
            self.requests.append({"messages": messages, "tools": tools})
            yield {
                "type": "text",
                "delta": answer,
            }
            yield {"type": "done"}

    dist = tmp_path / "drawnix"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")
    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Quarterly plan")
    document.elements = [
        {
            "id": "node-1",
            "type": "geometry",
            "shape": "rectangle",
            "points": [[10, 20], [120, 80]],
            "text": {"children": [{"text": "Quarterly plan"}]},
        },
        {
            "id": "mind-root",
            "type": "mind",
            "data": {"topic": "Another part of the canvas"},
            "children": [{"id": "mind-child", "type": "mind_child", "data": {"topic": "Metrics"}}],
        },
        {"id": "image", "type": "image", "url": "data:image/png;base64,private-pixels"},
    ]
    store.save(document)
    gateway = FakeGateway()
    window = CanvasWindow(document=document, store=store, dist_dir=dist, llm_gateway=gateway)
    qtbot.addWidget(window)

    with qtbot.waitSignal(window._view.loadFinished, timeout=15000):
        window.show()
    window._bridge.documentChanged(json.dumps({**window._bridge.currentSnapshot(), "elementRevision": 0}))
    if select_node:
        window._bridge.selectionChanged(json.dumps([{"id": "node-1"}]))
    window._submit_canvas_prompt("Change the rectangle's fill")
    qtbot.waitUntil(lambda: window._ai_worker is None, timeout=5000)

    assert len(gateway.requests) == 1
    request = gateway.requests[0]
    context = request["messages"][-1]["content"]
    assert "node-1" in context
    assert "Quarterly plan" in context
    assert "mind-child" in context
    assert "Metrics" in context
    selected = _canvas_context(request["messages"])["selection"]
    assert bool(selected) is select_node
    assert "private-pixels" not in context
    assert {tool["function"]["name"] for tool in request["tools"]} == {
        "create_diagram", "get_canvas_state", "edit_canvas", "search_canvas_library",
    }
    assert window._ai_panel._history.toPlainText().count(answer) == 1
    assert not window._ai_panel._status.text()
    assert [(item["role"], item["content"]) for item in store.load(document.document_id).conversation] == [
        ("user", "Change the rectangle's fill"),
        ("assistant", answer),
    ]
    window.close()


def test_canvas_new_conversation_clears_transcript_and_keeps_document(qtbot, tmp_path):
    from app.storage.canvas_store import CanvasDocumentStore

    dist = tmp_path / "drawnix"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")
    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Board")
    document.elements = [{"id": "node-1", "type": "text"}]
    document.conversation = [
        {"role": "user", "content": "Old prompt"},
        {"role": "assistant", "content": "Old reply"},
        {"role": "tool", "content": "hidden tool output"},
    ]
    store.save(document)
    window = CanvasWindow(document=document, store=store, dist_dir=dist)
    qtbot.addWidget(window)
    with qtbot.waitSignal(window._view.loadFinished, timeout=15000):
        window.show()
    panel = window._ai_panel
    assert "Old prompt" in panel._history.toPlainText()
    panel._prompt.setPlainText("draft")

    qtbot.mouseClick(panel._new_conversation_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(panel.is_new_conversation_confirm_visible)
    qtbot.mouseClick(panel._reset_confirm._accept, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not window._document.conversation)

    assert panel._history.toPlainText() == ""
    assert panel._prompt.toPlainText() == ""
    assert panel._status.text() == ""
    saved = store.load(document.document_id)
    assert saved.conversation == []
    assert saved.elements == [{"id": "node-1", "type": "text"}]

    window._document.conversation.append({"role": "user", "content": "keep while busy"})
    window._ai_worker = Mock()
    window._start_new_canvas_conversation()
    assert window._document.conversation == [{"role": "user", "content": "keep while busy"}]
    window._ai_worker = None
    window.close()


def test_canvas_window_closes_webengine_and_local_server(qapp, qtbot, tmp_path):
    dist = tmp_path / "drawnix"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>host test</title>", encoding="utf-8")
    window = CanvasWindow(dist_dir=dist)
    qtbot.addWidget(window)

    assert window._view is not None
    assert window._server is not None
    assert window._request_interceptor is not None
    server = window._server
    server_thread = window._server_thread
    with qtbot.waitSignal(window._view.loadFinished, timeout=15000) as loaded:
        window.show()
    assert loaded.args == [True]

    window.close()

    assert window._view is None
    assert window._page is None
    assert window._profile is None
    assert window._request_interceptor is None
    assert window._server is None
    assert server.socket.fileno() == -1
    qtbot.waitUntil(lambda: not server_thread.is_alive(), timeout=2500)


def test_bundled_drawnix_loads_and_connects_native_channel(qapp, qtbot, tmp_path, monkeypatch):
    from app.config.runtime_paths import BUNDLE_DIR
    from app.storage.canvas_store import CanvasDocumentStore
    from PyQt6.QtWebEngineCore import QWebEngineDownloadRequest
    from PyQt6.QtWidgets import QFileDialog

    class FakeGateway:
        def __init__(self):
            self.requests = []
            self.responses = [
                {
                    "kind": "response",
                    "message": "Added an ellipse and a note.",
                    "operations": [
                        {
                            "type": "add_shape",
                            "shape": "ellipse",
                            "x": 250,
                            "y": 260,
                            "width": 80,
                            "height": 60,
                        },
                        {
                            "type": "add_shape",
                            "shape": "parallelogram",
                            "x": 380,
                            "y": 250,
                            "width": 130,
                            "height": 70,
                            "text": "Labeled shape",
                        },
                        {"type": "add_text", "text": "AI note", "x": 400, "y": 250},
                    ],
                },
                {
                    "kind": "response",
                    "message": "Updated the selected rectangle.",
                    "operations": [
                        {"type": "update_text", "id": "", "text": "Updated plan"},
                        {"type": "move", "id": "", "x": 250, "y": 260},
                        {"type": "set_style", "id": "", "fill": "#abc123", "opacity": 0.7},
                    ],
                },
                {
                    "kind": "response",
                    "message": "Deleted the selected rectangle.",
                    "operations": [{"type": "delete", "id": ""}],
                },
            ]

        def chat_stream(self, messages, tools, *, cancel_token, **kwargs):
            yield from _scripted_canvas_stream(self, messages, tools, cancel_token)

    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Bundled Drawnix")
    gateway = FakeGateway()
    window = CanvasWindow(
        document=document,
        store=store,
        dist_dir=BUNDLE_DIR / "drawnix",
        llm_gateway=gateway,
    )
    qtbot.addWidget(window)

    with qtbot.waitSignal(window._view.loadFinished, timeout=30000) as loaded:
        window.show()
    assert loaded.args == [True]
    from app.i18n import current_language

    assert window._view.url().query() == f"lang={current_language()}"

    result = [None]
    query_pending = [False]

    def canvas_is_ready():
        if not query_pending[0]:
            query_pending[0] = True
            window._page.runJavaScript(
                "({channel: typeof QWebChannel === 'function' && !!qt.webChannelTransport, "
                "canvas: !!document.querySelector('.drawnix')})",
                lambda value: (result.__setitem__(0, value), query_pending.__setitem__(0, False)),
            )
        return result[0] == {"channel": True, "canvas": True}

    qtbot.waitUntil(canvas_is_ready, timeout=30000)

    acknowledgements = []
    window._bridge.aiApplicationCompleted.connect(acknowledgements.append)
    window._bridge.aiOperationsRequested.emit(json.dumps({
        "protocolVersion": CANVAS_CONTRACT_VERSION,
        "requestId": "stale-renderer-revision",
        "expectedElementRevision": 7,
        "operations": [{"type": "add_text", "text": "must not be added", "x": 10, "y": 10}],
    }))
    qtbot.waitUntil(lambda: bool(acknowledgements), timeout=5000)
    assert acknowledgements[0]["requestId"] == "stale-renderer-revision"
    assert acknowledgements[0]["expectedElementRevision"] == 7
    assert not acknowledgements[0]["ok"]
    assert "canvas changed" in acknowledgements[0]["message"].lower()
    assert not store.load(document.document_id).elements

    window._bridge.aiOperationsRequested.emit(json.dumps({
        "protocolVersion": CANVAS_CONTRACT_VERSION + 1,
        "requestId": "unsupported-contract-version",
        "expectedElementRevision": window._bridge.renderer_element_revision,
        "operations": [{"type": "add_text", "text": "ignored", "x": 10, "y": 10}],
    }))
    qtbot.waitUntil(lambda: len(acknowledgements) == 2, timeout=5000)
    assert not acknowledgements[1]["ok"]
    assert "contract version" in acknowledgements[1]["message"].lower()

    window._bridge.aiOperationsRequested.emit(json.dumps({
        "protocolVersion": CANVAS_CONTRACT_VERSION,
        "requestId": "unsupported-operation-field",
        "expectedElementRevision": window._bridge.renderer_element_revision,
        "operations": [{
            "type": "move", "id": "missing-node", "x": 10, "y": 10, "unrecognized": True,
        }],
    }))
    qtbot.waitUntil(lambda: len(acknowledgements) == 3, timeout=5000)
    assert not acknowledgements[2]["ok"]
    assert "unsupported" in acknowledgements[2]["message"].lower()

    def run_javascript(script):
        value = [None]
        window._page.runJavaScript(script, lambda result: value.__setitem__(0, result))
        qtbot.waitUntil(lambda: value[0] is not None, timeout=5000)
        return value[0]

    assert run_javascript(
        "(() => {"
        "const button = document.querySelector('button[aria-label=\"Shape\"]');"
        "if (!button) return false;"
        "button.dispatchEvent(new PointerEvent('pointerdown', {bubbles:true,cancelable:true," 
        "pointerId:1,pointerType:'mouse',isPrimary:true,button:0,buttons:1}));"
        "return true;"
        "})()"
    )
    qtbot.waitUntil(
        lambda: run_javascript(
            "!!document.querySelector('button[aria-label^=\"Rectangle\"]')"
        ),
        timeout=5000,
    )
    assert run_javascript(
        "(() => {"
        "const button = document.querySelector('button[aria-label^=\"Rectangle\"]');"
        "if (!button) return false;"
        "button.dispatchEvent(new PointerEvent('pointerup', {bubbles:true,cancelable:true," 
        "pointerId:1,pointerType:'mouse',isPrimary:true,button:0,buttons:0}));"
        "return true;"
        "})()"
    )
    assert run_javascript(
        "(() => {"
        "const options = (clientX, clientY, buttons) => ({bubbles:true,cancelable:true," 
        "pointerId:1,pointerType:'mouse',isPrimary:true,pressure:buttons ? 0.5 : 0," 
        "button:0,buttons,clientX,clientY});"
        "const target = document.elementFromPoint(400,300);"
        "if (!target) return false;"
        "target.dispatchEvent(new PointerEvent('pointerdown', options(400,300,1)));"
        "target.dispatchEvent(new PointerEvent('pointermove', options(520,400,1)));"
        "target.dispatchEvent(new PointerEvent('pointerup', options(520,400,0)));"
        "return true;"
        "})()"
    )
    qtbot.waitUntil(
        lambda: bool(store.load(document.document_id).elements),
        timeout=5000,
    )
    saved_document = store.load(document.document_id)
    assert saved_document.elements[0]["type"] == "geometry"
    assert saved_document.elements[0]["shape"] == "rectangle"

    window._submit_canvas_prompt("Add an ellipse beside the rectangle")
    qtbot.waitUntil(
        lambda: (
            window._ai_worker is None
            and not window._applying_ai_operations
            and len(store.load(document.document_id).elements) == 4
        ),
        timeout=10000,
    )
    saved_document = store.load(document.document_id)
    assert saved_document.elements[1]["type"] == "geometry"
    assert saved_document.elements[1]["shape"] == "ellipse"
    assert "Labeled shape" in json.dumps(saved_document.elements[2])
    assert gateway.requests[0]["tools"]

    undo_result = run_javascript(
        "(() => {"
        "const button = Array.from(document.querySelectorAll('button')).find((item) => {"
        "const label = `${item.getAttribute('aria-label') || ''} ${item.title || ''}`;"
        "return /undo|撤销/i.test(label);"
        "});"
        "if (!button || button.disabled) return false;"
        "const pointer = {bubbles:true,cancelable:true,pointerId:1,pointerType:'mouse',"
        "isPrimary:true,button:0,buttons:1};"
        "button.dispatchEvent(new PointerEvent('pointerdown', pointer));"
        "button.dispatchEvent(new PointerEvent('pointerup', pointer));"
        "return true;"
        "})()"
    )
    assert undo_result is True
    qtbot.waitUntil(
        lambda: len(store.load(document.document_id).elements) == 1,
        timeout=5000,
    )
    saved_document = store.load(document.document_id)
    assert saved_document.elements[0]["shape"] == "rectangle"

    rectangle_id = saved_document.elements[0]["id"]
    for response in gateway.responses:
        for operation in response["operations"]:
            if "id" in operation:
                operation["id"] = rectangle_id
    window._bridge.selectionChanged(json.dumps([{"id": rectangle_id}]))
    window.centralWidget().focus_composer()
    prompt = window._ai_panel._prompt
    prompt.setPlainText("Move and recolor the selected rectangle")
    qtbot.keyClick(prompt, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: window._ai_worker is None, timeout=5000)
    qtbot.waitUntil(
        lambda: (
            window._ai_worker is None
            and not window._applying_ai_operations
            and "Updated plan" in json.dumps(store.load(document.document_id).elements)
        ),
        timeout=10000,
    )
    edited_rectangle = store.load(document.document_id).elements[0]
    assert _canvas_context(gateway.requests[2]["messages"])["selection"][0]["id"] == rectangle_id
    assert edited_rectangle["points"][0] == [250.0, 260.0]
    assert edited_rectangle["fill"] == "#abc123"
    assert edited_rectangle["opacity"] == 0.7

    window._submit_canvas_prompt("Delete the selected rectangle")
    qtbot.waitUntil(
        lambda: (
            window._ai_worker is None
            and not window._applying_ai_operations
            and len(store.load(document.document_id).elements) == 0
        ),
        timeout=10000,
    )
    delete_undo_result = run_javascript(
        "(() => {"
        "const button = document.querySelector('button[aria-label=\"Undo\"]');"
        "if (!button || button.disabled) return false;"
        "const pointer = {bubbles:true,cancelable:true,pointerId:1,pointerType:'mouse',"
        "isPrimary:true,button:0,buttons:1};"
        "button.dispatchEvent(new PointerEvent('pointerdown', pointer));"
        "button.dispatchEvent(new PointerEvent('pointerup', pointer));"
        "return true;"
        "})()"
    )
    assert delete_undo_result is True
    qtbot.waitUntil(
        lambda: len(store.load(document.document_id).elements) == 1,
        timeout=5000,
    )
    restored_rectangle = store.load(document.document_id).elements[0]
    assert restored_rectangle["points"][0] == [250.0, 260.0]
    assert restored_rectangle["fill"] == "#abc123"
    assert "Updated plan" in json.dumps(restored_rectangle)
    assert all(request["tools"] for request in gateway.requests)
    assert [message["role"] for message in store.load(document.document_id).conversation] == [
        "user", "assistant", "tool", "assistant",
    ] * 3
    saved_document = store.load(document.document_id)

    exported_path = tmp_path / "upstream-round-trip.drawnix"
    exported_path.write_text(_drawnix_file_payload({
        "elements": saved_document.elements,
        "viewport": saved_document.viewport,
        "theme": saved_document.theme,
    }), encoding="utf-8")
    assert _read_drawnix_file(exported_path)["elements"] == saved_document.elements

    png_path = tmp_path / "canvas.png"
    downloads = []
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(png_path), ""))
    window._profile.downloadRequested.connect(downloads.append)
    window._request_png_export()
    qtbot.waitUntil(lambda: bool(downloads), timeout=10000)
    qtbot.waitUntil(lambda: downloads[0].isFinished(), timeout=10000)
    assert downloads[0].state() == QWebEngineDownloadRequest.DownloadState.DownloadCompleted
    png_data = png_path.read_bytes()
    assert png_data[:8] == b"\x89PNG\r\n\x1a\n"
    assert int.from_bytes(png_data[16:20], "big") > 0
    assert int.from_bytes(png_data[20:24], "big") > 0
    window.close()

    reopened_document = store.load(document.document_id)
    reopened = CanvasWindow(document=reopened_document, store=store, dist_dir=BUNDLE_DIR / "drawnix")
    qtbot.addWidget(reopened)
    with qtbot.waitSignal(reopened._view.loadFinished, timeout=30000) as reopened_page:
        reopened.show()
    assert reopened_page.args == [True]
    assert json.loads(reopened._bridge.loadDocument())["elements"] == saved_document.elements
    reopened.close()


def test_canvas_delete_batch_skips_descendants_removed_by_parent(qapp, qtbot, tmp_path):
    from app.config.runtime_paths import BUNDLE_DIR
    from app.storage.canvas_store import CanvasDocumentStore

    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Cascading deletes")
    window = CanvasWindow(
        document=document,
        store=store,
        dist_dir=BUNDLE_DIR / "drawnix",
    )
    qtbot.addWidget(window)

    with qtbot.waitSignal(window._view.loadFinished, timeout=30000) as loaded:
        window.show()
    assert loaded.args == [True]
    qtbot.waitUntil(lambda: window._bridge.renderer_element_revision is not None, timeout=10000)

    acknowledgements = []
    window._bridge.aiApplicationCompleted.connect(acknowledgements.append)

    def apply_operations(request_id, operations):
        expected_count = len(acknowledgements) + 1
        window._bridge.aiOperationsRequested.emit(json.dumps({
            "protocolVersion": CANVAS_CONTRACT_VERSION,
            "requestId": request_id,
            "expectedElementRevision": window._bridge.renderer_element_revision,
            "operations": operations,
        }))
        qtbot.waitUntil(lambda: len(acknowledgements) == expected_count, timeout=10000)
        return acknowledgements[-1]

    created = apply_operations("create-delete-fixture", [{
        "type": "create_mindmap",
        "markdown": "# Root\n## Branch\n"
        + "\n".join(f"### Child {index}" for index in range(1, 95))
        + "\n## Keep",
    }])
    assert created["ok"]
    qtbot.waitUntil(lambda: bool(store.load(document.document_id).elements), timeout=5000)

    def flatten(elements):
        return [
            element
            for parent in elements
            for element in [parent, *flatten(parent.get("children", []))]
        ]

    elements = store.load(document.document_id).elements
    flattened = flatten(elements)
    branch = next(
        element for element in flattened
        if _element_text(element.get("data", {}).get("topic")) == "Branch"
    )
    descendants = [
        element for element in flatten(branch.get("children", []))
        if element.get("id")
    ]
    assert len(descendants) == 94
    delete_operations = [
        {"type": "update_text", "id": element["id"], "text": f"Java overview {index}"}
        for index, element in enumerate(descendants[:4])
    ]
    delete_operations.append({"type": "delete", "id": branch["id"]})
    delete_operations.extend(
        {"type": "delete", "id": element["id"]} for element in descendants
    )
    assert len(delete_operations) == 99

    deleted = apply_operations("delete-branch-and-descendants", delete_operations)
    assert deleted["ok"]
    qtbot.waitUntil(
        lambda: "Branch" not in json.dumps(store.load(document.document_id).elements)
        and "Keep" in json.dumps(store.load(document.document_id).elements),
        timeout=10000,
    )

    rejected = apply_operations("delete-unknown-element", [{
        "type": "delete",
        "id": "missing-element",
    }])
    assert not rejected["ok"]
    assert rejected["failedOperationId"] == "missing-element"
    assert rejected["failedOperationIndex"] == 0
    assert "no longer exists" in rejected["message"]
    _trigger_canvas_undo(window, qtbot)
    qtbot.waitUntil(
        lambda: "Branch" in json.dumps(store.load(document.document_id).elements)
        and "Keep" in json.dumps(store.load(document.document_id).elements),
        timeout=10000,
    )
    window.close()


def test_bundled_drawnix_ai_updates_mind_topics_and_recovers_legacy_documents(
    qapp, qtbot, tmp_path, monkeypatch
):
    import app.ui.canvas_window as canvas_window
    from app.config.runtime_paths import BUNDLE_DIR
    from app.storage.canvas_store import CanvasDocumentStore

    console_errors = []

    class ConsolePage(_LocalPage):
        def javaScriptConsoleMessage(self, level, message, line, source_id):
            console_errors.append(message)

    monkeypatch.setattr(canvas_window, "_LocalPage", ConsolePage)

    class ScriptedGateway:
        def __init__(self):
            self.responses = [
                {
                    "kind": "response",
                    "message": "Created a project roadmap.",
                    "operations": [
                        {
                            "type": "create_mindmap",
                            "markdown": (
                                "# Product roadmap\n"
                                "- Research\n"
                                "- Build\n"
                                "  - Prototype\n"
                                "  - Release"
                            ),
                        }
                    ],
                },
                {
                    "kind": "response",
                    "message": "Created a release flowchart.",
                    "operations": [
                        {
                            "type": "create_flowchart",
                            "mermaid": (
                                "flowchart TD\n"
                                "  A[Start] --> B{Ready?}\n"
                                "  B -->|Yes| C[Ship]\n"
                                "  B -->|No| D[Revise]\n"
                                "  D --> B"
                            ),
                        }
                    ],
                },
            ]
            self.requests = []

        def chat_stream(self, messages, tools, *, cancel_token, **kwargs):
            yield from _scripted_canvas_stream(self, messages, tools, cancel_token)

    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("AI diagram persistence")
    gateway = ScriptedGateway()
    window = CanvasWindow(
        document=document,
        store=store,
        dist_dir=BUNDLE_DIR / "drawnix",
        llm_gateway=gateway,
    )
    qtbot.addWidget(window)

    with qtbot.waitSignal(window._view.loadFinished, timeout=30000) as loaded:
        window.show()
    assert loaded.args == [True]

    ready_state = [None]
    ready_query_pending = [False]

    def page_is_ready():
        if not ready_query_pending[0]:
            ready_query_pending[0] = True
            window._page.runJavaScript(
                "({channel: typeof QWebChannel === 'function' && !!qt.webChannelTransport, "
                "canvas: !!document.querySelector('.drawnix')})",
                lambda value: (
                    ready_state.__setitem__(0, value),
                    ready_query_pending.__setitem__(0, False),
                ),
            )
        return ready_state[0] == {"channel": True, "canvas": True}

    qtbot.waitUntil(page_is_ready, timeout=30000)

    def wait_for_persisted_text(text):
        qtbot.waitUntil(
            lambda: (
                window._ai_worker is None
                and not window._applying_ai_operations
                and text in json.dumps(
                    store.load(document.document_id).elements,
                    ensure_ascii=False,
                )
            ),
            timeout=20000,
        )

    window._submit_canvas_prompt("Create a product roadmap")
    wait_for_persisted_text("Prototype")
    assert window._bridge.renderer_element_revision is not None
    release_flowchart_response = gateway.responses.pop(0)

    saved_document = store.load(document.document_id)
    roadmap_root = None

    def find_roadmap(elements, title="Product roadmap"):
        for element in elements:
            data = element.get("data")
            topic = data.get("topic") if isinstance(data, dict) else None
            if element.get("type") in {"mind", "mindmap"} and _element_text(topic) == title:
                return element
            nested = find_roadmap(element.get("children", []), title)
            if nested is not None:
                return nested
        return None

    roadmap_root = find_roadmap(saved_document.elements)
    assert roadmap_root is not None


    gateway.responses.append(
        {
            "kind": "response",
            "message": "Updated the roadmap title.",
            "operations": [{
                "type": "update_text",
                "id": roadmap_root["id"],
                "text": "学习计划",
            }],
        }
    )
    window._submit_canvas_prompt("Rename Product roadmap to 学习计划")
    wait_for_persisted_text("学习计划")
    saved_document = store.load(document.document_id)
    roadmap_root = find_roadmap(saved_document.elements, "学习计划")
    assert roadmap_root is not None
    assert _element_text(roadmap_root["data"]["topic"]) == "学习计划"

    gateway.responses.append(
        {
            "kind": "response",
            "message": "Added the requested child node.",
            "operations": [{
                "type": "add_mind_child",
                "parent_id": roadmap_root["id"],
                "text": "好好学习",
            }],
        }
    )
    window._submit_canvas_prompt("Add a child node under 学习计划")
    wait_for_persisted_text("好好学习")

    saved_document = store.load(document.document_id)
    roadmap_root = find_roadmap(saved_document.elements, "学习计划")
    assert roadmap_root is not None
    assert any(
        _element_text(child.get("data", {}).get("topic")) == "好好学习"
        for child in roadmap_root.get("children", [])
    )
    serialized_elements = json.dumps(saved_document.elements, ensure_ascii=False)
    assert "学习计划" in serialized_elements
    assert "Research" in serialized_elements
    assert "Prototype" in serialized_elements
    assert len(saved_document.elements) == 1
    assert len(gateway.requests) == 6
    assert all(request["tools"] for request in gateway.requests)
    gateway.responses.append(release_flowchart_response)
    window._submit_canvas_prompt("Create a release flowchart")
    wait_for_persisted_text("Revise")
    flowchart = json.dumps(store.load(document.document_id).elements, ensure_ascii=False)
    assert "学习计划" not in flowchart
    assert "Revise" in flowchart
    assert "Ready?" in flowchart
    _trigger_canvas_undo(window, qtbot)
    qtbot.waitUntil(lambda: find_roadmap(store.load(document.document_id).elements, "学习计划") is not None, timeout=5000)
    saved_document = store.load(document.document_id)
    window.close()

    document_path = store.directory / f"{document.document_id}.json"
    legacy_data = json.loads(document_path.read_text(encoding="utf-8"))
    persisted_root = find_roadmap(legacy_data["elements"], "学习计划")
    assert persisted_root is not None
    persisted_root["data"]["topic"] = "学习计划"
    document_path.write_text(json.dumps(legacy_data, ensure_ascii=False), encoding="utf-8")

    reopened_document = store.load(document.document_id)
    assert reopened_document is not None
    reopened_root = find_roadmap(reopened_document.elements, "学习计划")
    assert reopened_root is not None
    assert _element_text(reopened_root["data"]["topic"]) == "学习计划"
    reopened = CanvasWindow(
        document=reopened_document,
        store=store,
        dist_dir=BUNDLE_DIR / "drawnix",
    )
    qtbot.addWidget(reopened)
    with qtbot.waitSignal(reopened._view.loadFinished, timeout=30000) as reopened_page:
        reopened.show()
    assert reopened_page.args == [True]
    assert json.loads(reopened._bridge.loadDocument())["elements"] == saved_document.elements
    rendered_topic = [None]
    query_pending = [False]

    def topic_is_rendered():
        if not query_pending[0] and rendered_topic[0] is not True:
            query_pending[0] = True
            reopened._page.runJavaScript(
                f"document.querySelector('[plait-data-id=\"{reopened_root['id']}\"]')?.textContent.includes('学习计划')",
                lambda value: (
                    rendered_topic.__setitem__(0, value),
                    query_pending.__setitem__(0, False),
                ),
            )
        return rendered_topic[0] is True

    qtbot.waitUntil(topic_is_rendered, timeout=20000)
    assert not any("can not resolve root container g" in error for error in console_errors)
    reopened.close()


def test_bundled_drawnix_ai_adds_text_shape_and_undoes_as_one_operation(qapp, qtbot, tmp_path):
    from app.config.runtime_paths import BUNDLE_DIR
    from app.storage.canvas_store import CanvasDocumentStore

    class ScriptedGateway:
        def __init__(self):
            self.requests = []

            self.responses = [{
                "kind": "response",
                "message": "Added a budget review shape.",
                "operations": [{
                    "type": "add_shape",
                    "shape": "rectangle",
                    "x": 180,
                    "y": 140,
                    "width": 220,
                    "height": 100,
                    "text": "Quarterly budget review",
                }],
            }]

        def chat_stream(self, messages, tools, *, cancel_token, **kwargs):
            yield from _scripted_canvas_stream(self, messages, tools, cancel_token)

    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Text shape transaction")
    gateway = ScriptedGateway()
    window = CanvasWindow(
        document=document,
        store=store,
        dist_dir=BUNDLE_DIR / "drawnix",
        llm_gateway=gateway,
    )
    qtbot.addWidget(window)
    with qtbot.waitSignal(window._view.loadFinished, timeout=30000) as loaded:
        window.show()
    assert loaded.args == [True]

    ready_state = [None]
    ready_query_pending = [False]

    def page_is_ready():
        if not ready_query_pending[0]:
            ready_query_pending[0] = True
            window._page.runJavaScript(
                "({channel: typeof QWebChannel === 'function' && !!qt.webChannelTransport, "
                "canvas: !!document.querySelector('.drawnix')})",
                lambda value: (
                    ready_state.__setitem__(0, value),
                    ready_query_pending.__setitem__(0, False),
                ),
            )
        return ready_state[0] == {"channel": True, "canvas": True}

    qtbot.waitUntil(page_is_ready, timeout=30000)

    def run_javascript(script):
        result = [None]
        window._page.runJavaScript(script, lambda value: result.__setitem__(0, value))
        qtbot.waitUntil(lambda: result[0] is not None, timeout=5000)
        return result[0]

    def is_text_shape_rendered():
        return run_javascript(
            "Array.from(document.querySelectorAll('[plait-data-id]')).some((element) => "
            "element.textContent.includes('Quarterly budget review'))"
        )

    window._submit_canvas_prompt("Add a rectangle labeled Quarterly budget review")
    qtbot.waitUntil(
        lambda: (
            window._ai_worker is None
            and not window._applying_ai_operations
            and "Quarterly budget review" in json.dumps(
                store.load(document.document_id).elements,
                ensure_ascii=False,
            )
        ),
        timeout=15000,
    )
    saved_elements = store.load(document.document_id).elements
    assert len(saved_elements) == 1
    assert saved_elements[0]["shape"] == "rectangle"
    assert saved_elements[0]["points"] == [[180, 140], [400, 240]]
    assert "Quarterly budget review" in json.dumps(saved_elements[0], ensure_ascii=False)
    qtbot.waitUntil(is_text_shape_rendered, timeout=10000)
    assert len(gateway.requests) == 2
    assert gateway.requests[0]["tools"]

    undo_button_is_enabled = (
        "(() => Array.from(document.querySelectorAll('button')).some((item) => {"
        "const label = `${item.getAttribute('aria-label') || ''} ${item.title || ''}`;"
        "return /undo|撤销/i.test(label) && !item.disabled;"
        "}))()"
    )
    qtbot.waitUntil(lambda: run_javascript(undo_button_is_enabled), timeout=5000)
    undo_result = run_javascript(
        "(() => {"
        "const button = Array.from(document.querySelectorAll('button')).find((item) => {"
        "const label = `${item.getAttribute('aria-label') || ''} ${item.title || ''}`;"
        "return /undo|撤销/i.test(label) && !item.disabled;"
        "});"
        "if (!button) return false;"
        "const pointer = {bubbles:true,cancelable:true,pointerId:1,pointerType:'mouse',"
        "isPrimary:true,button:0,buttons:1};"
        "button.dispatchEvent(new PointerEvent('pointerdown', pointer));"
        "button.dispatchEvent(new PointerEvent('pointerup', pointer));"
        "return true;"
        "})()"
    )
    assert undo_result is True
    qtbot.waitUntil(
        lambda: (
            window._bridge.currentSnapshot()["elements"] == []
            and not is_text_shape_rendered()
        ),
        timeout=10000,
    )
    window._bridge.flush()
    assert store.load(document.document_id).elements == []
    window.close()
