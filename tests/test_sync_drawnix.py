import importlib.util
import json
from pathlib import Path
import sys

import pytest

from app.canvas.tool_contract import CANVAS_CONTRACT

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "sync_drawnix.py"
SCRIPT_SPEC = importlib.util.spec_from_file_location("sync_drawnix", SCRIPT_PATH)
sync_drawnix = importlib.util.module_from_spec(SCRIPT_SPEC)
sys.modules[SCRIPT_SPEC.name] = sync_drawnix
SCRIPT_SPEC.loader.exec_module(sync_drawnix)
RESOURCE_MARKER = sync_drawnix.RESOURCE_MARKER
sanitize_index_html = sync_drawnix.sanitize_index_html
sync_drawnix_dist = sync_drawnix.sync_drawnix_dist


def test_sanitize_index_removes_the_upstream_analytics_script():
    source = (
        '<html><head><script defer src="https://cloud.umami.is/script.js" '
        'data-website-id="example"></script></head></html>'
    )

    result = sanitize_index_html(source)

    assert "cloud.umami.is" not in result
    assert '<script src="qrc:///qtwebchannel/qwebchannel.js"></script>' in result
    assert result.endswith("</head></html>")


def test_sanitize_index_requires_the_expected_upstream_script():
    with pytest.raises(ValueError, match="exactly one"):
        sanitize_index_html("<html><head></head></html>")


def test_canvas_library_toolbar_styles_are_bundled():
    root = SCRIPT_PATH.parents[1]
    stylesheet = (root / "resources" / "drawnix-adapter" / "nemo-library.css").read_text(
        encoding="utf-8"
    )
    bundled_styles = "".join(
        path.read_text(encoding="utf-8") for path in (root / "drawnix" / "assets").glob("*.css")
    )

    embedded_position = ".nemo-embedded-canvas .nemo-library {\n  top: 36px;\n  left: 36px;\n}"
    assert embedded_position in stylesheet
    assert ".nemo-embedded-canvas .nemo-library{top:36px;left:36px}" in bundled_styles


def test_sync_copies_runtime_resources_and_writes_pinned_metadata(tmp_path):
    source = tmp_path / "build"
    destination = tmp_path / "bundle" / "drawnix"
    (source / "assets").mkdir(parents=True)
    (source / "product_showcase").mkdir()
    (source / "index.html").write_text(
        '<html><head><script src="https://cloud.umami.is/script.js"></script></head></html>',
        encoding="utf-8",
    )
    (source / "assets" / "app.js").write_text("window.app = true", encoding="utf-8")
    (source / "favicon.ico").write_bytes(b"icon")
    (source / "product_showcase" / "large.png").write_bytes(b"not bundled")

    metadata = sync_drawnix_dist(source, destination)

    assert (destination / "index.html").is_file()
    assert (destination / "assets" / "app.js").is_file()
    assert (destination / "favicon.ico").is_file()
    assert not (destination / "product_showcase").exists()
    assert "cloud.umami.is" not in (destination / "index.html").read_text(encoding="utf-8")
    assert "qrc:///qtwebchannel/qwebchannel.js" in (
        destination / "index.html"
    ).read_text(encoding="utf-8")
    assert (destination / "LICENSE.txt").is_file()
    assert json.loads((destination / RESOURCE_MARKER).read_text(encoding="utf-8")) == metadata


def test_sync_refuses_to_overwrite_an_unmanaged_destination(tmp_path):
    source = tmp_path / "build"
    (source / "assets").mkdir(parents=True)
    (source / "index.html").write_text("<html></html>", encoding="utf-8")
    destination = tmp_path / "bundle" / "drawnix"
    destination.mkdir(parents=True)
    (destination / "keep.txt").write_text("user file", encoding="utf-8")

    with pytest.raises(FileExistsError, match="marker is missing"):
        sync_drawnix_dist(source, destination)

    assert (destination / "keep.txt").read_text(encoding="utf-8") == "user file"


def test_sync_removes_only_previously_managed_stale_files(tmp_path):
    source = tmp_path / "build"
    (source / "assets").mkdir(parents=True)
    (source / "index.html").write_text(
        '<html><head><script src="https://cloud.umami.is/script.js"></script></head></html>',
        encoding="utf-8",
    )
    destination = tmp_path / "bundle" / "drawnix"
    metadata = sync_drawnix_dist(source, destination)
    stale_asset = destination / "assets" / "old.js"
    stale_asset.parent.mkdir(parents=True, exist_ok=True)
    stale_asset.write_text("old build asset", encoding="utf-8")
    (destination / RESOURCE_MARKER).write_text(
        json.dumps({"files": [*metadata["files"], "assets/old.js"]}), encoding="utf-8"
    )

    sync_drawnix_dist(source, destination)

    assert not stale_asset.exists()


def test_install_nemo_adapter_replaces_only_the_web_entry(tmp_path):
    source_tree = tmp_path / "source"
    app_source = source_tree / "apps" / "web" / "src"
    app_source.mkdir(parents=True)
    entry = app_source / "main.tsx"
    entry.write_text("import App from './app/app';\n", encoding="utf-8")

    sync_drawnix.install_nemo_adapter(source_tree)

    assert entry.read_text(encoding="utf-8") == "import './nemo-canvas';\n"
    adapter_source = (app_source / "nemo-canvas.tsx").read_text(encoding="utf-8")
    generated_contract = (app_source / "nemo-canvas-contract.ts").read_text(encoding="utf-8")
    assert "nativeCanvas" in adapter_source
    assert "documentChanged(JSON.stringify(nextSnapshot))" in adapter_source
    assert "saveAsPng(boardRef.current)" in adapter_source
    assert "selectionChanged(JSON.stringify(selection))" in adapter_source
    assert "aiOperationsRequested.connect" in adapter_source
    assert "requestId, expectedElementRevision, ok: true" in adapter_source
    assert "expectedElementRevision !== initialSnapshot.elementRevision" in adapter_source
    assert "elementRevision?: number" in adapter_source
    assert "AlignTransform" not in adapter_source
    assert "cacheSelectedElements" not in adapter_source
    assert "type === 'align'" not in adapter_source
    assert "type === 'distribute'" not in adapter_source
    assert "CANVAS_CONTRACT.editorOperations" in adapter_source
    assert "payload?.protocolVersion !== CANVAS_CONTRACT.version" in adapter_source
    assert "protocolVersion: CANVAS_CONTRACT.version" in adapter_source
    generated_prefix = "export const CANVAS_CONTRACT = "
    generated_json = generated_contract.removeprefix(generated_prefix).removesuffix(" as const;\n")
    assert json.loads(generated_json) == CANVAS_CONTRACT
    assert "CANVAS_CONTRACT.limits.maxCoordinate" in adapter_source
    assert "CANVAS_CONTRACT.limits.maxTextLength" in adapter_source
    assert "CANVAS_CONTRACT.limits.maxDefinition" in adapter_source
    assert "MAX_DIAGRAM_LENGTH" in adapter_source
    assert "new URLSearchParams(window.location.search).get('lang')" in adapter_source
    assert "initialLanguage={initialLanguage}" in adapter_source
    assert "Loading canvas" in adapter_source
    assert "正在加载画布" in adapter_source
    assert (app_source / "nemo-layout.ts").is_file()


def test_validate_nemo_adapter_build_requires_host_bridge_symbols(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text(
        "nativeCanvas documentChanged exportPngRequested selectionChanged "
        "aiOperationsRequested aiOperationsApplied thumbnailRequested thumbnailRendered "
        "add_mind_child insertNodes nemoConvertDiagram elk-worker protocolVersion",
        encoding="utf-8",
    )

    sync_drawnix._validate_nemo_adapter_build(dist)


def test_sync_adapted_dist_rejects_an_upstream_build_without_host_bridge(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        '<html><head><script src="https://cloud.umami.is/script.js"></script></head></html>',
        encoding="utf-8",
    )
    (dist / "assets" / "app.js").write_text("window.app = true", encoding="utf-8")

    with pytest.raises(ValueError, match="Nemo adapter symbols"):
        sync_drawnix.sync_adapted_drawnix_dist(dist, tmp_path / "bundle")


def test_sync_adapted_dist_marks_bundle_as_host_integrated(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        '<html><head><script src="https://cloud.umami.is/script.js"></script></head></html>',
        encoding="utf-8",
    )
    (dist / "assets" / "app.js").write_text(
        "nativeCanvas documentChanged exportPngRequested selectionChanged "
        "aiOperationsRequested aiOperationsApplied thumbnailRequested thumbnailRendered "
        "add_mind_child insertNodes nemoConvertDiagram elk-worker protocolVersion",
        encoding="utf-8",
    )

    metadata = sync_drawnix.sync_adapted_drawnix_dist(dist, tmp_path / "bundle")

    assert metadata["nemo_adapter"] is True
