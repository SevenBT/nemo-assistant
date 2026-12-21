import base64
from http.client import HTTPConnection

import pytest
from PyQt6.QtCore import QPoint, Qt, QUrl
from PyQt6.QtWebEngineCore import QWebEngineProfile

import app.ui.note_editor_host as note_editor_host
from app.ui.note_editor_host import (
    _NoteBridge,
    _NotePage,
    _decode_pasted_image,
    NoteEditorHost,
    _is_allowed_note_request,
    _resolve_resource,
    _safe_attachment_name,
    _resolve_vault_asset,
    _validated_external_url,
)
from app.storage.markdown_vault import MarkdownVault


def test_note_request_allowlist_accepts_only_same_origin_and_channel_script():
    origin = QUrl("http://127.0.0.1:43123")
    allowed = (
        QUrl("http://127.0.0.1:43123/index.html"),
        QUrl("http://127.0.0.1:43123/assets/editor.js?v=2"),
        QUrl("http://127.0.0.1:43123/vault/images/note.png"),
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

    assert all(_is_allowed_note_request(url, origin) for url in allowed)
    assert not any(_is_allowed_note_request(url, origin) for url in blocked)


def test_note_page_allows_only_editor_document_navigation(qapp):
    origin = QUrl("http://127.0.0.1:43123")
    profile = QWebEngineProfile("note-editor-test", qapp)
    page = _NotePage(profile, origin)

    assert page.acceptNavigationRequest(QUrl("http://127.0.0.1:43123/index.html"), None, True)
    assert page.acceptNavigationRequest(QUrl("http://127.0.0.1:43123/"), None, True)
    assert not page.acceptNavigationRequest(QUrl("http://127.0.0.1:43123/vault/image.png"), None, True)
    assert not page.acceptNavigationRequest(QUrl("http://127.0.0.1:43123/index.html"), None, False)
    assert not page.acceptNavigationRequest(QUrl("https://example.com"), None, True)

    page.deleteLater()
    profile.deleteLater()


def test_resource_path_resolution_stays_below_bundle_root(tmp_path):
    resource_root = tmp_path / "bundle"
    resource_root.mkdir()
    index = resource_root / "index.html"
    index.write_text("editor", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")

    assert _resolve_resource(resource_root, "index.html") == index.resolve()
    assert _resolve_resource(resource_root, "") == index.resolve()
    assert _resolve_resource(resource_root, "../secret.txt") is None
    assert _resolve_resource(resource_root, "missing.js") is None


def test_vault_assets_allow_images_and_reject_traversal_or_other_files(tmp_path):
    vault = tmp_path / "vault"
    images = vault / "images"
    images.mkdir(parents=True)
    image = images / "note.PNG"
    image.write_bytes(b"image")
    document = vault / "draft.md"
    document.write_text("private", encoding="utf-8")

    assert _resolve_vault_asset(vault, "images/note.PNG") == image.resolve()
    assert _resolve_vault_asset(vault, "draft.md") is None
    assert _resolve_vault_asset(vault, "../draft.md") is None
    assert _resolve_vault_asset(vault, "images/../../draft.md") is None
    assert _resolve_vault_asset(vault, r"images\note.PNG") is None
    assert _resolve_vault_asset(vault, "/images/note.PNG") is None
    assert _resolve_vault_asset(vault, "images/missing.png") is None


def test_vault_asset_resolution_rejects_symlinks_outside_vault(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    private_image = tmp_path / "private.png"
    private_image.write_bytes(b"private")
    try:
        (vault / "linked.png").symlink_to(private_image)
    except OSError:
        return

    assert _resolve_vault_asset(vault, "linked.png") is None


def test_pasted_image_base64_is_strict_and_limited(monkeypatch):
    monkeypatch.setattr(note_editor_host, "MAX_IMAGE_ATTACHMENT_BYTES", 3)

    assert _decode_pasted_image("YWJj") == b"abc"
    for invalid in ("", "YWJj\n", "YWJj!", "YQ"):
        with pytest.raises(ValueError):
            _decode_pasted_image(invalid)
    with pytest.raises(ValueError, match="20 MiB"):
        _decode_pasted_image(base64.b64encode(b"four").decode("ascii"))


def test_pasted_image_filename_requires_supported_basename():
    assert _safe_attachment_name("company logo.PNG") == ("company-logo", ".png")
    for invalid in ("../image.png", r"..\image.png", "image.txt", "", ".png"):
        with pytest.raises(ValueError):
            _safe_attachment_name(invalid)


def test_external_url_validation_accepts_only_http_and_https():
    assert _validated_external_url("https://example.com/path") == QUrl("https://example.com/path")
    assert _validated_external_url("http://localhost:8000") == QUrl("http://localhost:8000")
    for value in (
        "javascript:alert(1)",
        "file:///C:/private/data.json",
        "mailto:user@example.com",
        "https:///missing-host",
        "https://user:pass@example.com",
        "https://example.com\nX-Injected: yes",
    ):
        assert _validated_external_url(value) is None


def test_bridge_emits_current_document_after_editor_ready():
    bridge = _NoteBridge()
    loaded = []
    changed = []
    bridge.documentLoaded.connect(lambda *values: loaded.append(values))
    bridge.contentReceived.connect(lambda *values: changed.append(values))
    bridge.set_document("# Draft", "Draft", 7)
    assert loaded == []

    bridge.editorReady()
    assert loaded == [("# Draft", "Draft", 7, "", 0)]
    bridge.set_document("# Updated", "Updated", 8)
    assert loaded[-1] == ("# Updated", "Updated", 8, "", 0)
    bridge.contentChanged("# User edit", 8)
    assert changed == [("# User edit", 8, 0)]
    stale_bridge = _NoteBridge()
    stale_bridge.set_document("# New document", "New document", 0, document_generation=1)
    stale_changes = []
    stale_bridge.contentReceived.connect(lambda *values: stale_changes.append(values))
    stale_bridge.contentChanged("# Stale edit", 9, 0)
    assert stale_changes == []
    saved_images = []
    image_failures = []
    stale_bridge._image_saver = lambda data, filename: saved_images.append((data, filename))
    stale_bridge.imageSaveFailed.connect(image_failures.append)
    stale_bridge.savePastedImage("aW1hZ2U=", "stale.png", 0)
    assert saved_images == []
    assert image_failures
    applied = []
    bridge.applyContent.connect(lambda *values: applied.append(values))
    bridge.apply_content("# Agent edit", 9)
    assert applied == [("# Agent edit", 9)]
    saved = []
    bridge.documentSaved.connect(saved.append)
    bridge.mark_saved(9)
    assert saved == [9]


def test_bridge_ignores_unsupported_external_schemes():
    bridge = _NoteBridge()
    requested = []
    bridge.externalUrlReceived.connect(requested.append)

    bridge.openExternalUrl("javascript:alert(1)")
    bridge.openExternalUrl("file:///C:/private/data.json")
    bridge.openExternalUrl("https://example.com/note")

    assert requested == ["https://example.com/note"]


def test_hidden_note_editor_finishes_startup_after_codemirror_is_ready(qtbot):
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(640, 480)
    host.set_document("# Draft", "Draft", 7)
    loads = []
    host._view.loadStarted.connect(lambda: loads.append(True))

    with qtbot.waitSignal(host.startup_finished, timeout=15_000) as startup:
        host.start_loading()
        host.start_loading()
    assert startup.args == [True]
    assert not host.isVisible()

    with qtbot.waitCallback(timeout=5_000) as snapshot:
        host._page.runJavaScript(
            "document.querySelector('.cm-editor') && window.nemoNotes.requestSnapshot()",
            snapshot,
        )
    assert snapshot.args == [{
        "content": "# Draft", "revision": 7, "generation": host.document_generation,
    }]
    heading_result = []
    host._page.runJavaScript("window.nemoNotes.scrollToHeading('Draft', 0)", heading_result.append)
    qtbot.waitUntil(lambda: bool(heading_result), timeout=3_000)
    assert heading_result == [True]

    with qtbot.waitSignal(host.document_rendered, timeout=5_000) as rendered:
        host.show()
        assert host._view.isVisible()
        assert host.childAt(host.rect().center()) is host._cover
        assert host._cover.palette().window().color() == host._page.backgroundColor()
    assert rendered.args == [host.document_generation]
    assert host._cover.isHidden()
    assert loads == [True]
    host.close()


def test_note_editor_reports_missing_resources_once(qtbot, tmp_path):
    host = NoteEditorHost(resource_dir=tmp_path)
    qtbot.addWidget(host)
    results = []
    host.startup_finished.connect(results.append)

    host.start_loading()
    host.start_loading()
    host.show()

    assert results == [False]


def test_note_editor_retries_a_failed_hidden_load_on_show(qtbot, tmp_path):
    index = tmp_path / "index.html"
    index.write_text("<p>Editor</p>", encoding="utf-8")
    host = NoteEditorHost(resource_dir=tmp_path)
    qtbot.addWidget(host)
    results = []
    host.startup_finished.connect(results.append)
    index.unlink()

    with qtbot.waitSignal(host.startup_finished, timeout=15_000):
        host.start_loading()
    assert results == [False]

    index.write_text("<p>Editor</p>", encoding="utf-8")
    with qtbot.waitSignal(host._view.loadFinished, timeout=15_000) as retry:
        host.show()
    assert retry.args == [True]
    assert results == [False]
    host.close()


def test_live_preview_enter_keeps_the_caret_on_the_new_line(qtbot):
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(700, 500)
    host.set_document("# First heading\n## Second heading", "Note", 0)
    host.show()
    host.activateWindow()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    qtbot.waitUntil(
        lambda: evaluate("Boolean(document.querySelector('.md-rendered-line h2'))"),
        timeout=15_000,
    )
    editor = host._view.focusProxy()
    position = evaluate("""(() => {
        const rect = document.querySelector('.cm-line').getBoundingClientRect();
        return [Math.round(rect.left + 4), Math.round(rect.top + rect.height / 2)];
    })()""")
    qtbot.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(*position))
    qtbot.keyClick(editor, Qt.Key.Key_Home, Qt.KeyboardModifier.ControlModifier)
    qtbot.keyClick(editor, Qt.Key.Key_End)
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    qtbot.keyClicks(editor, "new line")

    assert evaluate("window.nemoNotes.requestSnapshot().content") == (
        "# First heading\nnew line\n## Second heading"
    )
    assert evaluate("""Array.from(
        document.querySelectorAll('.md-rendered-line h1, .md-rendered-line h2'),
        node => node.textContent,
    )""") == ["First heading", "Second heading"]

    position = evaluate("""(() => {
        const range = document.createRange();
        range.selectNodeContents(document.querySelector('.md-rendered-line h2'));
        const rect = range.getBoundingClientRect();
        return [Math.ceil(rect.right) + 3, Math.round(rect.top + rect.height / 2)];
    })()""")
    qtbot.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(*position))
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    qtbot.keyClicks(editor, "after heading")

    assert evaluate("window.nemoNotes.requestSnapshot().content") == (
        "# First heading\nnew line\n## Second heading\nafter heading"
    )
    host.close()


def test_note_editor_host_loads_local_channel_and_serves_vault_images(qapp, qtbot, tmp_path):
    resources = tmp_path / "resources"
    resources.mkdir()
    (resources / "index.html").write_text("""<!doctype html>
<body></body>
<script src="qrc:///qtwebchannel/qwebchannel.js"></script>
<script>
new window.QWebChannel(window.qt.webChannelTransport, channel => {
  const bridge = channel.objects.noteBridge;
  window.noteBridge = bridge;
  bridge.documentLoaded.connect((content, title, revision, assetBase) => {
    document.body.dataset.loadedTitle = title;
    document.body.dataset.assetBase = assetBase;
  });
  bridge.applyContent.connect((content, revision) => {
    document.body.dataset.appliedRevision = revision;
  });
  bridge.documentSaved.connect(revision => {
    document.body.dataset.savedRevision = revision;
  });
  bridge.editorReady();
});
</script>
""", encoding="utf-8")
    vault = tmp_path / "vault"
    images = vault / "images"
    images.mkdir(parents=True)
    (images / "note.png").write_bytes(b"image-bytes")
    (vault / "private.txt").write_text("private", encoding="utf-8")
    markdown_path = vault / "note.md"
    markdown_path.write_text("---\ntitle: Note\nnemo_id: 17\n---\n\n# Note", encoding="utf-8")

    host = NoteEditorHost(resource_dir=resources)
    qtbot.addWidget(host)
    server = host._server
    server_thread = host._server_thread
    assert server is not None
    assert server_thread is not None
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    connection.request("GET", "/index.html")
    index_response = connection.getresponse()
    assert index_response.status == 200
    assert b"noteBridge" in index_response.read()
    connection.close()

    page_loads = []
    host._view.loadFinished.connect(
        lambda ok: page_loads.append((host._view.url().path(), bool(ok)))
    )
    host.show()
    qtbot.waitUntil(
        lambda: any(path == "/index.html" for path, _ok in page_loads),
        timeout=15_000,
    )
    assert host._view.url().path() == "/index.html", host._view.url().toString()
    assert page_loads[-1] == ("/index.html", True)

    diagnostics = []
    host._page.runJavaScript("""JSON.stringify({
        ready: document.readyState,
        channelLibrary: typeof window.QWebChannel,
        qtObject: typeof qt,
        transport: Boolean(window.qt && qt.webChannelTransport),
        resources: performance.getEntriesByType('resource').map(entry => entry.name),
        scripts: Array.from(document.scripts).map(script => script.src),
    })""", diagnostics.append)
    qtbot.waitUntil(lambda: bool(diagnostics), timeout=3_000)
    assert '"channelLibrary":"function"' in diagnostics[0], diagnostics[0]
    assert '"transport":true' in diagnostics[0], diagnostics[0]

    with qtbot.waitSignal(host._bridge.documentLoaded, timeout=5_000) as loaded_document:
        host.set_document("# Note", "Note title", 5, markdown_path=markdown_path, vault_root=vault)
        qtbot.waitUntil(lambda: host._bridge._editor_ready, timeout=3_000)
    assert loaded_document.args == [
        "# Note", "Note title", 5, f"http://127.0.0.1:{server.server_port}/vault/", host.document_generation,
    ]

    saved_references = []
    failed_saves = []
    changed_content = []
    applied_content = []
    saved_revisions = []
    host.imageSaved.connect(saved_references.append)
    host.imageSaveFailed.connect(failed_saves.append)
    host.contentChanged.connect(lambda *values: changed_content.append(values))
    host.documentSaved.connect(saved_revisions.append)
    host._bridge.applyContent.connect(lambda *values: applied_content.append(values))
    host._page.runJavaScript("window.noteBridge.contentChanged('# From JS', 5)")
    qtbot.waitUntil(lambda: bool(changed_content), timeout=3_000)
    assert changed_content == [("# From JS", 5, host.document_generation)]

    host._bridge.savePastedImage(base64.b64encode(b"image-bytes").decode("ascii"), "pasted image.png")
    assert len(saved_references) == 1
    reference = saved_references[0]
    relative_path = reference.partition("(")[2].partition(")")[0].strip("<>")
    saved_path = (markdown_path.parent / relative_path).resolve()
    assert saved_path.read_bytes() == b"image-bytes"
    assert relative_path.startswith(".nemo-assets/17/")
    assert MarkdownVault(vault).resolve_attachment(markdown_path, relative_path) == saved_path

    host._bridge.savePastedImage("%%%", "pasted.png")
    assert len(failed_saves) == 1
    assert "base64" in failed_saves[0]

    host.apply_content("# Agent edit", 6)
    assert applied_content == [("# Agent edit", 6)]
    host.mark_saved(6)
    assert saved_revisions == [6]

    bridge_state = []
    host._page.runJavaScript(
        "JSON.stringify([document.body.dataset.appliedRevision, document.body.dataset.savedRevision])",
        bridge_state.append,
    )
    qtbot.waitUntil(lambda: bool(bridge_state) and "6" in bridge_state[0], timeout=3_000)
    assert bridge_state == ['["6","6"]']

    snapshots = []
    host._page.runJavaScript(
        "window.nemoNotes = {requestSnapshot: () => ({content: '# Snapshot', revision: 6})}",
    )
    host.request_snapshot(snapshots.append)
    qtbot.waitUntil(lambda: bool(snapshots), timeout=3_000)
    assert snapshots == [{"content": "# Snapshot", "revision": 6, "generation": host.document_generation}]
    assert changed_content == [
        ("# From JS", 5, host.document_generation),
        ("# Snapshot", 6, host.document_generation),
    ]

    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    connection.request("GET", "/vault/images/note.png")
    image_response = connection.getresponse()
    assert image_response.status == 200
    assert image_response.read() == b"image-bytes"

    connection.close()
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    connection.request("GET", "/vault/private.txt")
    private_response = connection.getresponse()
    assert private_response.status == 404
    connection.close()

    host.close()
    qtbot.waitUntil(lambda: not server_thread.is_alive(), timeout=2500)
    assert server.socket.fileno() == -1


def test_note_editor_follows_the_application_palette_in_place(qtbot):
    from PyQt6.QtGui import QColor

    from app.config.config import cfg
    from app.ui.style import apply_theme, get_theme

    previous_theme = cfg.get(cfg.theme)

    def apply(name):
        cfg.set(cfg.theme, name, save=False)
        apply_theme(name)

    def evaluate(script):
        result = []
        host._page.runJavaScript(script, result.append)
        qtbot.waitUntil(lambda: bool(result), timeout=3_000)
        return result[0]

    try:
        apply("almond")
        host = NoteEditorHost()
        qtbot.addWidget(host)
        host.set_document("# Keep this draft", "Theme test", 4)
        host.show()
        qtbot.waitUntil(lambda: host._bridge._editor_ready, timeout=15_000)

        def editor_background():
            return evaluate("""(() => {
                const editor = document.querySelector('.cm-editor');
                return editor ? getComputedStyle(editor).backgroundColor : null;
            })()""")

        for name in ("almond", "misty", "obsidian"):
            if name != "almond":
                apply(name)
            red, green, blue, _alpha = QColor(get_theme(name)["surface_solid"]).getRgb()
            qtbot.waitUntil(
                lambda: editor_background() == f"rgb({red}, {green}, {blue})",
                timeout=3_000,
            )
            assert host._page.backgroundColor() == QColor(get_theme(name)["surface_solid"])
            if name == "almond":
                evaluate("window.testEditor = document.querySelector('.cm-editor'); true")

        assert evaluate("window.testEditor === document.querySelector('.cm-editor')")
        assert evaluate("getComputedStyle(document.querySelector('.cm-gutters')).display") == "none"
        assert evaluate("window.nemoNotes.requestSnapshot()") == {
            "content": "# Keep this draft", "revision": 4, "generation": host.document_generation,
        }
        host.close()
    finally:
        apply(previous_theme)
