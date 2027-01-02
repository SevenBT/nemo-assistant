import os
from pathlib import Path
import subprocess
import sys

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QImage

from app.config.runtime_paths import BUNDLE_DIR
from app.i18n import t
from app.storage.canvas_store import CanvasDocumentStore
from app.ui.canvas_library import CanvasLibrary


def _save_rectangle(store, title, element_id, color):
    return store.create(title, elements=[{
        "id": element_id,
        "type": "geometry",
        "shape": "rectangle",
        "points": [[4100, 4050], [4360, 4170]],
        "fill": color,
        "strokeColor": color,
        "strokeWidth": 2,
    }])


def test_library_does_not_load_webengine(qtbot, tmp_path):
    store = CanvasDocumentStore(tmp_path)
    _save_rectangle(store, "Product Roadmap", "roadmap-shape", "#177f98")
    code = """
import sys
from PyQt6.QtWidgets import QApplication
from app.storage.canvas_store import CanvasDocumentStore
from app.ui.canvas_library import CanvasLibrary
app = QApplication([])
library = CanvasLibrary(store=CanvasDocumentStore(sys.argv[1]))
library.resize(850, 510)
library.show()
app.processEvents()
assert library._documents.count() == 1
assert 'app.ui.canvas_window' not in sys.modules
assert not any(name.startswith('PyQt6.QtWebEngine') for name in sys.modules)
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr


def test_library_reads_saved_image_or_placeholder(qtbot, tmp_path):
    store = CanvasDocumentStore(tmp_path)
    roadmap = _save_rectangle(store, "Product Roadmap", "roadmap-shape", "#177f98")
    _save_rectangle(store, "Release Plan", "release-shape", "#558037")
    image = QImage(64, 32, QImage.Format.Format_RGB32)
    image.fill(QColor("#177f98"))
    img_path = tmp_path / "input.png"
    assert image.save(str(img_path))
    assert store.save_thumbnail(roadmap.document_id, img_path.read_bytes())

    library = CanvasLibrary(store=store)
    qtbot.addWidget(library)
    library.resize(850, 510)
    library.show()
    library._search.setText("Release")
    assert library._preview.text() == t("canvas.preview.needsEditor")
    library._search.setText("PRODUCT")
    assert not library._preview.pixmap().isNull()
    assert library._preview.pixmap().toImage().pixelColor(0, 0) == QColor("#177f98")
    assert library._editors == {}
    assert store.delete(roadmap.document_id)
    assert store.load_thumbnail(roadmap.document_id) is None


def test_thumbnail_storage_accepts_the_2400_pixel_preview_limit(tmp_path):
    store = CanvasDocumentStore(tmp_path / "canvases")
    document = store.create("Preview size")
    image = QImage(2400, 1200, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    image_path = tmp_path / "thumbnail.png"
    assert image.save(str(image_path))

    assert store.save_thumbnail(document.document_id, image_path.read_bytes())

    oversized = QImage(2401, 1, QImage.Format.Format_RGB32)
    oversized.fill(QColor("white"))
    oversized_path = tmp_path / "oversized.png"
    assert oversized.save(str(oversized_path))
    assert not store.save_thumbnail(document.document_id, oversized_path.read_bytes())


def test_editor_saves_full_canvas_thumbnail(qtbot, tmp_path, isolate_canvas_editor_geometry):
    from app.ui.canvas_window import CanvasWindow

    store = CanvasDocumentStore(tmp_path)
    document = _save_rectangle(store, "Product Roadmap", "roadmap-shape", "#177f98")
    editor = CanvasWindow(document, store, dist_dir=BUNDLE_DIR / "drawnix")
    editor.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    qtbot.addWidget(editor)
    editor.resize(900, 650)
    with qtbot.waitSignal(editor.thumbnailSaved, timeout=15_000) as thumbnail_saved:
        editor.show()
    assert thumbnail_saved.args == [document.document_id]
    first = store.load_thumbnail(document.document_id)
    image = QImage.fromData(first)
    assert not image.isNull()
    assert image.width() > image.height() > 0
    assert image.pixelColor(image.width() // 2, image.height() // 2) == QColor("#177f98")

    snapshot = {**editor._bridge.currentSnapshot(), "elements": [{
        **document.elements[0], "fill": "#558037", "strokeColor": "#558037",
    }]}
    with qtbot.waitSignal(editor.thumbnailSaved, timeout=15_000) as thumbnail_saved:
        editor._bridge.replaceDocument(snapshot)
    assert thumbnail_saved.args == [document.document_id]
    assert editor._bridge.currentSnapshot()["elements"] == snapshot["elements"]
    assert editor.close()
    saved = store.load_thumbnail(document.document_id)
    assert saved is not None and saved != first
    image = QImage.fromData(saved)
    assert image.pixelColor(image.width() // 2, image.height() // 2) == QColor("#558037")


def test_canvas_preview_reuses_thumbnail_until_the_file_changes(
    qtbot, tmp_path, monkeypatch
):
    from app.ui.canvas_preview import CanvasPreview

    store = CanvasDocumentStore(tmp_path)
    document = _save_rectangle(store, "Roadmap", "shape", "#177f98")
    image = QImage(64, 32, QImage.Format.Format_RGB32)
    image.fill(QColor("#177f98"))
    image_path = tmp_path / "first.png"
    assert image.save(str(image_path))
    assert store.save_thumbnail(document.document_id, image_path.read_bytes())
    loads = []
    original_load = store.load_thumbnail
    monkeypatch.setattr(
        store, "load_thumbnail",
        lambda document_id: (loads.append(document_id), original_load(document_id))[1],
    )
    preview = CanvasPreview(store)
    qtbot.addWidget(preview)
    preview.resize(200, 120)
    preview.show()

    preview.set_document(store.get(document.document_id))
    assert loads == [document.document_id]
    assert not preview.pixmap().isNull()
    preview.set_document(store.get(document.document_id))
    assert loads == [document.document_id]

    replacement = QImage(64, 32, QImage.Format.Format_RGB32)
    replacement.fill(QColor("#558037"))
    replacement_path = tmp_path / "second.png"
    assert replacement.save(str(replacement_path))
    assert store.save_thumbnail(document.document_id, replacement_path.read_bytes())
    preview.set_document(store.get(document.document_id))
    assert len(loads) == 2
    assert preview.pixmap().toImage().pixelColor(0, 0) == QColor("#558037")


def test_thumbnail_cache_detects_replacement_with_unchanged_timestamp(tmp_path):
    store = CanvasDocumentStore(tmp_path)
    document = _save_rectangle(store, "Roadmap", "shape", "#177f98")
    first_image = QImage(64, 32, QImage.Format.Format_RGB32)
    first_image.fill(QColor("#177f98"))
    first_path = tmp_path / "first.png"
    assert first_image.save(str(first_path))
    assert store.save_thumbnail(document.document_id, first_path.read_bytes())
    thumbnail_path = tmp_path / f"{document.document_id}.png"
    before = thumbnail_path.stat()
    first_signature = store.thumbnail_signature(document.document_id)

    replacement = QImage(64, 32, QImage.Format.Format_RGB32)
    replacement.fill(QColor("#558037"))
    replacement_path = tmp_path / "second.png"
    assert replacement.save(str(replacement_path))
    assert store.save_thumbnail(document.document_id, replacement_path.read_bytes())
    os.utime(thumbnail_path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = thumbnail_path.stat()
    assert (after.st_mtime_ns, after.st_size) == (before.st_mtime_ns, before.st_size)
    assert store.thumbnail_signature(document.document_id) != first_signature
