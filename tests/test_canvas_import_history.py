"""Regression for replacing a canvas through both import entry points."""

import json

import pytest
from PyQt6.QtCore import Qt

from app import i18n
from app.canvas.tool_contract import CANVAS_CONTRACT_VERSION
from app.config.runtime_paths import BUNDLE_DIR
from app.storage.canvas_store import CanvasDocumentStore
from app.ui.canvas_window import CanvasWindow, _drawnix_file_payload


def _run_script(window, qtbot, script):
    values = []
    window._page.runJavaScript(script, values.append)
    qtbot.waitUntil(lambda: bool(values), timeout=5000)
    return values[0]


def _click_toolbar(window, qtbot, label):
    return _run_script(window, qtbot, f"""
        (() => {{
            const button = [...document.querySelectorAll('button[aria-label]')].find(
                candidate => candidate.getAttribute('aria-label').startsWith({json.dumps(label)})
            );
            if (!button) return false;
            if (button.disabled) return false;
            const pointer = {{
                bubbles: true, cancelable: true, isPrimary: true,
                pointerId: 1, pointerType: 'mouse', button: 0, buttons: 1
            }};
            button.dispatchEvent(new PointerEvent('pointerdown', pointer));
            button.dispatchEvent(new PointerEvent('pointerup', pointer));
            return true;
        }})()
    """)


@pytest.mark.usefixtures("isolate_canvas_editor_geometry")
def test_import_from_title_and_drawnix_menu_is_undoable(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", i18n.current_language())
    i18n.init_language("en")
    store = CanvasDocumentStore(tmp_path / "canvases")

    def shape(identifier, x):
        return {"id": identifier, "type": "geometry", "shape": "rectangle",
                "points": [[x, 0], [x + 100, 60]], "fill": "#abcdef"}

    before = [shape("before", 0)]
    document = store.create("Undoable import", elements=before)
    document.theme = {"themeColorMode": "default"}
    store.save(document)
    filenames = iter([tmp_path / "title.drawnix", tmp_path / "menu.drawnix"])
    for name, identifier, theme in (("title", "first", "dark"), ("menu", "second", "retro")):
        (tmp_path / f"{name}.drawnix").write_text(_drawnix_file_payload({
            "elements": [shape(identifier, 200)],
            "viewport": None,
            "theme": {"themeColorMode": theme},
        }), encoding="utf-8")
    monkeypatch.setattr(
        "app.ui.canvas_window.QFileDialog.getOpenFileName",
        lambda *_args: (str(next(filenames)), ""),
    )

    window = CanvasWindow(document, store, BUNDLE_DIR / "drawnix")
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    qtbot.addWidget(window)
    try:
        window.show()
        qtbot.waitUntil(lambda: window._renderer_ready, timeout=15000)

        def current_is(identifier, theme):
            snapshot = window._bridge.currentSnapshot()
            return [node["id"] for node in snapshot["elements"]] == [identifier] and (
                snapshot["theme"] == {"themeColorMode": theme}
            )

        window._import_action.trigger()
        qtbot.waitUntil(lambda: current_is("first", "dark"), timeout=5000)
        qtbot.waitUntil(lambda: _click_toolbar(window, qtbot, "App Menu"), timeout=5000)
        qtbot.waitUntil(lambda: bool(_run_script(window, qtbot, """
            (() => {
                const button = document.querySelector('.menu-container button[data-testid="open-button"]');
                if (!button) return false;
                button.click();
                return true;
            })()
        """)), timeout=5000)
        qtbot.waitUntil(lambda: current_is("second", "retro"), timeout=5000)
        assert window._bridge.currentSnapshot()["elements"][0]["fill"] == "#abcdef"

        for label, identifier, theme in (
            ("Undo", "first", "dark"),
            ("Undo", "before", "default"),
            ("Redo", "first", "dark"),
            ("Redo", "second", "retro"),
        ):
            qtbot.waitUntil(lambda: _click_toolbar(window, qtbot, label), timeout=5000)
            qtbot.waitUntil(lambda: current_is(identifier, theme), timeout=5000)

        assert window._bridge.flush()
        assert store.load(document.document_id).elements == window._bridge.currentSnapshot()["elements"]

        window._bridge.replaceDocument({
            "elements": before, "viewport": None, "theme": {"themeColorMode": "default"},
        })
        assert window._bridge.import_pending
        assert window.close()
        assert store.load(document.document_id).elements == before
    finally:
        if window._bridge is not None:
            window.close()


@pytest.mark.usefixtures("isolate_canvas_editor_geometry")
def test_manual_drag_groups_each_complete_gesture_into_one_step(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", i18n.current_language())
    i18n.init_language("en")
    store = CanvasDocumentStore(tmp_path / "canvases")
    document = store.create("Manual drag history")
    window = CanvasWindow(document, store, BUNDLE_DIR / "drawnix")
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    qtbot.addWidget(window)
    try:
        window.show()
        qtbot.waitUntil(lambda: window._renderer_ready, timeout=15000)
        bridge = window._bridge
        with qtbot.waitSignal(bridge.aiApplicationCompleted, timeout=10000) as ready:
            bridge.aiOperationsRequested.emit(json.dumps({
                "protocolVersion": CANVAS_CONTRACT_VERSION,
                "requestId": "setup",
                "expectedElementRevision": bridge.renderer_element_revision,
                "operations": [{"type": "add_shape", "shape": "rectangle", "text": "Move me",
                                "x": 100, "y": 100, "width": 160, "height": 90}],
            }))
        assert ready.args[0]["ok"]
        assert _run_script(window, qtbot, """
            (() => {
                const board = document.querySelector('.board-host-svg');
                if (!board) return false;
                board.dispatchEvent(new PointerEvent('pointermove', {bubbles: true, clientX: 100, clientY: 180}));
                board.dispatchEvent(new KeyboardEvent('keydown', {bubbles: true, key: 'v', code: 'KeyV'}));
                return true;
            })()
        """)
        qtbot.waitUntil(lambda: _run_script(window, qtbot, """
            Boolean(document.querySelector('.pointer-selection'))
        """), timeout=5000)

        def points():
            return window._bridge.currentSnapshot()["elements"][0]["points"]

        def pointer(phase, x, y):
            return _run_script(window, qtbot, f"""
                (() => {{
                    const host = document.querySelector('.board-host-svg');
                    if (!host) return false;
                    host.dispatchEvent(new PointerEvent({json.dumps(phase)}, {{
                        clientX: {x}, clientY: {y}, bubbles: true, cancelable: true,
                        isPrimary: true, pointerId: 1, pointerType: 'mouse', button: 0,
                        buttons: {0 if phase == "pointerup" else 1}
                    }}));
                    return true;
                }})()
            """)

        def drag(dx, dy):
            center = _run_script(window, qtbot, """
                (() => {
                    const shape = document.querySelector('[plait-data-id]');
                    const box = shape?.getBoundingClientRect();
                    return box ? [box.x + box.width / 2, box.y + box.height / 2] : false;
                })()
            """)
            assert center
            x, y = center
            assert pointer("pointerdown", x, y)
            for step in range(1, 4):
                previous = points()
                assert pointer("pointermove", x + dx * step / 3, y + dy * step / 3)
                qtbot.waitUntil(lambda: points() != previous, timeout=5000)
            assert pointer("pointerup", x + dx, y + dy)

        original = points()
        drag(90, 60)
        first = points()
        drag(-60, -90)
        second = points()
        assert original != first and first != second
        for label, expected in (("Undo", first), ("Undo", original), ("Redo", first), ("Redo", second)):
            qtbot.waitUntil(lambda: _click_toolbar(window, qtbot, label), timeout=5000)
            qtbot.waitUntil(lambda: points() == expected, timeout=5000)
    finally:
        window.close()
