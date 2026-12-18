import json

import pytest
from PyQt6.QtWebEngineCore import QWebEngineScript

from app import i18n
from app.config.runtime_paths import BUNDLE_DIR
from app.ui.canvas_window import CanvasWindow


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
    assert "nativePreview" in bundled_javascript
    assert "snapshotChanged" in bundled_javascript
    assert "documentChanged" in bundled_javascript
    assert "exportPngRequested" in bundled_javascript
    assert "selectionChanged" in bundled_javascript
    assert "aiOperationsRequested" in bundled_javascript
    assert "aiOperationsApplied" in bundled_javascript
    assert "add_mind_child" in bundled_javascript
    assert "insertNodes" in bundled_javascript
    assert "expectedElementRevision" in bundled_javascript
    assert "elementRevision" in bundled_javascript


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
