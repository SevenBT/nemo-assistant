from PyQt6.QtCore import Qt

from app.config.runtime_paths import BUNDLE_DIR
from app.storage.canvas_store import CanvasDocumentStore
from app.ui.canvas_window import CanvasLibrary


def _save_rectangle(store, title, element_id, color):
    document = store.create(title)
    document.elements = [{
        "id": element_id,
        "type": "geometry",
        "shape": "rectangle",
        "points": [[4100, 4050], [4360, 4170]],
        "fill": color,
        "strokeColor": color,
        "strokeWidth": 2,
    }]
    document.viewport = {"zoom": 2, "offset": [0, 0]}
    return store.save(document)


def test_library_uses_bundled_drawnix_for_read_only_preview(qtbot, tmp_path):
    store = CanvasDocumentStore(tmp_path / "documents")
    roadmap = _save_rectangle(store, "Product Roadmap", "roadmap-shape", "#177f98")
    release = _save_rectangle(store, "Release Plan", "release-shape", "#558037")

    library = CanvasLibrary(store=store, dist_dir=BUNDLE_DIR / "drawnix")
    qtbot.addWidget(library)
    library.resize(850, 510)
    library.show()
    library._search.setText("Release")
    preview = library._preview
    qtbot.waitUntil(lambda: preview._view is not None, timeout=10000)
    page = preview._view.page()

    def evaluate(script):
        results = []
        page.runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=5000)
        return results[0]

    def renders_visible_shape(element_id):
        return evaluate(f"""
            (() => {{
                const board = document.querySelector('.nemo-canvas-preview .readonly');
                const shape = board?.querySelector('[plait-data-id="{element_id}"]');
                if (!shape) return false;
                const bounds = shape.getBoundingClientRect();
                return bounds.width > 0 && bounds.height > 0
                    && bounds.left >= 0 && bounds.right <= window.innerWidth
                    && bounds.top >= 0 && bounds.bottom <= window.innerHeight;
            }})()
        """) is True

    qtbot.waitUntil(lambda: renders_visible_shape("release-shape"), timeout=20000)
    assert evaluate("document.querySelectorAll('.nemo-canvas-preview button').length") == 0
    assert evaluate("document.querySelector('.nemo-canvas-preview').inert") is True
    qtbot.mouseClick(preview._view, Qt.MouseButton.LeftButton)
    qtbot.keyClick(preview._view, Qt.Key.Key_Delete)
    assert renders_visible_shape("release-shape")
    assert store.load(release.document_id) == release

    assert evaluate("window.previewProbe = document.querySelector('.nemo-canvas-preview'); true")
    library._refresh(release.document_id)
    assert evaluate("window.previewProbe === document.querySelector('.nemo-canvas-preview')")

    library._search.setText("PRODUCT")
    qtbot.waitUntil(lambda: renders_visible_shape("roadmap-shape"), timeout=10000)
    assert not renders_visible_shape("release-shape")
    assert library._editors == {}
    assert store.load(roadmap.document_id) == roadmap
