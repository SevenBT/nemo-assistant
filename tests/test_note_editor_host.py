import base64
import json
from http.client import HTTPConnection

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt, QUrl
from PyQt6.QtGui import QImage, QInputMethodEvent, QMouseEvent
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


def test_note_editor_keeps_last_frame_visible_until_restore_frame_is_ready(qtbot):
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(640, 480)
    host.set_document("# Draft\n\nVisible note text", "Draft", 7)
    host.show()
    qtbot.waitUntil(lambda: host._presented_once and host._cover.isHidden(), timeout=15_000)
    generation = host.document_generation

    host.hide()

    assert host._resume_presentation_pending
    assert not host._cover._snapshot.isNull()
    with qtbot.waitSignal(host.document_rendered, timeout=5_000) as rendered:
        host.show()
        assert host._cover.isVisible()
    assert rendered.args == [generation]
    assert host._cover.isHidden()
    assert host._cover._snapshot.isNull()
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


@pytest.mark.parametrize(
    ("tags_source", "tags_edited"),
    [
        ("tags: [markdown, syntax-test, 中文]", 'tags: [ syntax-test, 中文, "new-tag" ]'),
        (
            "tags: # tag list\n  - markdown\n  - syntax-test # keep tag\n  - 中文",
            'tags: # tag list\n  - syntax-test # keep tag\n  - 中文\n  - "new-tag"',
        ),
    ],
)
def test_live_preview_renders_and_edits_frontmatter(qtbot, tags_source, tags_edited):
    source = (
        "---\n"
        "title: Markdown 完整语法测试 # keep\n"
        "description: |- # keep description\n"
        "  支持 CommonMark、GFM\n"
        "  以及常见扩展语法\n"
        f"{tags_source}\n"
        "---\n\n"
        "# 正文\n\n"
        "---\n"
    )
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(700, 500)
    host.set_document(source, "Note", 0)
    host.show()
    host.activateWindow()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    qtbot.waitUntil(
        lambda: host._cover.isHidden()
        and evaluate("Boolean(document.querySelector('.md-rendered-frontmatter'))"),
        timeout=15_000,
    )
    assert evaluate("""[...document.querySelectorAll('.md-property')].map(row => [
        row.querySelector('dt').lastChild.textContent,
        row.querySelector('textarea')?.value ?? [...row.querySelectorAll('.md-property-chip > span')]
            .map(chip => chip.textContent).join(','),
    ])""") == [
        ["title", "Markdown 完整语法测试"],
        ["description", "支持 CommonMark、GFM\n以及常见扩展语法"],
        ["tags", "markdown,syntax-test,中文"],
    ]
    assert evaluate("""[...document.querySelectorAll('.md-property-chip > span')]
        .map(chip => chip.textContent)""") == ["markdown", "syntax-test", "中文"]
    assert evaluate("[...document.querySelectorAll('h1,h2')].map(h => h.textContent)") == ["正文"]
    assert evaluate("document.querySelectorAll('hr').length") == 1
    assert evaluate("window.nemoNotes.requestSnapshot().content") == source

    position = evaluate("""(() => {
        const rect = document.querySelector('.md-property textarea').getBoundingClientRect();
        return [Math.round(rect.left + 6), Math.round(rect.top + rect.height / 2)];
    })()""")
    editor = host._view.focusProxy()
    qtbot.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(*position))
    qtbot.waitUntil(lambda: evaluate("document.activeElement === document.querySelector('.md-property textarea')"))
    qtbot.keyClick(editor, Qt.Key.Key_End)
    qtbot.keyClicks(editor, " updated")
    edited = source.replace(
        "title: Markdown 完整语法测试 # keep", 'title: "Markdown 完整语法测试 updated" # keep',
    )
    qtbot.waitUntil(
        lambda: evaluate("window.nemoNotes.requestSnapshot().content") == edited,
    )
    assert evaluate("document.activeElement === document.querySelector('.md-property textarea')")
    assert evaluate("Boolean(document.querySelector('.md-rendered-frontmatter'))")

    height = evaluate("document.querySelector('.md-rendered-frontmatter').getBoundingClientRect().height")
    evaluate("""(() => {
        const input = document.querySelector('textarea[aria-label=description]');
        input.focus();
        input.setSelectionRange(input.value.length, input.value.length);
    })()""")
    assert evaluate("document.querySelector('.md-rendered-frontmatter').getBoundingClientRect().height") == height
    commit = QInputMethodEvent()
    commit.setCommitString("。")
    QCoreApplication.sendEvent(editor, commit)
    edited = edited.replace(
        "description: |- # keep description\n  支持 CommonMark、GFM\n  以及常见扩展语法\n",
        'description: "支持 CommonMark、GFM\\n以及常见扩展语法。" # keep description\n',
    )
    qtbot.waitUntil(lambda: evaluate("window.nemoNotes.requestSnapshot().content") == edited)

    evaluate("document.querySelector('.md-property-remove').click()")
    qtbot.keyClicks(editor, "new-tag")
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: evaluate("""[...document.querySelectorAll('.md-property-chip > span')]
        .map(chip => chip.textContent)""") == ["syntax-test", "中文", "new-tag"])
    edited = edited.replace(tags_source, tags_edited)
    assert evaluate("window.nemoNotes.requestSnapshot().content") == edited

    evaluate("document.querySelector('.md-property-add').click()")
    qtbot.keyClicks(editor, "summary")
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: evaluate("document.activeElement.getAttribute('aria-label')") == "summary")
    qtbot.keyClicks(editor, "draft")
    expected = edited.replace("\n---\n\n#", '\nsummary: "draft"\n---\n\n#')
    qtbot.waitUntil(lambda: evaluate("window.nemoNotes.requestSnapshot().content") == expected)

    evaluate("document.querySelector('.md-property-source').click()")
    qtbot.waitUntil(lambda: evaluate("!document.querySelector('.md-rendered-frontmatter')"))
    qtbot.keyClick(editor, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: evaluate("Boolean(document.querySelector('.md-rendered-frontmatter'))"))
    assert evaluate("window.nemoNotes.requestSnapshot().content") == expected
    host.close()


@pytest.mark.parametrize("zoom", [1.0, 1.25])
def test_live_preview_edits_structured_markdown_in_place(qtbot, tmp_path, zoom):
    source = (
        "---\nsettings:\n  limit: 3\ntargets: [test, ship]\n---\n\n"
        "Media $x^2$ and ![Diagram](dot.png) and [^tip].\n\n"
        "$$\n\\frac{a^2}{b}\n$$\n\n"
        "$$\\sqrt{9}$$\n\n"
        "> [!NOTE]\n> Callout body\n\n"
        "<div>HTML content</div>\n\n"
        "    code snippet\n      code indented further\n\n"
        "[^tip]: Footnote body\n    Continuation\n\n"
        "[^another]: Another footnote\n\n"
        "[site]: https://example.com\n\n"
        "# Below\n"
    )
    image = QImage(96, 60, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.blue)
    assert image.save(str(tmp_path / "dot.png"))
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(900, 1200)
    markdown_path = tmp_path / "note.md"
    markdown_path.write_text(source, encoding="utf-8")
    host.set_document(source, "Note", 0, vault_root=tmp_path, markdown_path=markdown_path)
    host._view.setZoomFactor(zoom)
    host.show()
    host.activateWindow()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    def layout():
        return evaluate("""[...document.querySelectorAll(
            '.md-source-surface, .md-rendered-block, .md-properties, .md-heading-line h1'
        )].flatMap(element => {
            const { top, bottom, left, right } = element.getBoundingClientRect();
            return [top, bottom, left, right];
        })""")

    qtbot.waitUntil(lambda: host._cover.isHidden() and evaluate(
        "Boolean(document.querySelector('.md-rendered-math mfrac') && document.querySelector('img')?.naturalWidth)"
    ))
    cases = [
        (".md-property:first-child dd", "limit: 3\n", "limit: 6\n"),
        (".md-property:nth-child(2) dd", "[test, ship]", "[verify, ship]"),
        (".md-inline-source:has(.md-math-inline)", "$x^2$", "$x^3$"),
        (".md-image-source:has(img[src*='/vault/dot.png'])", "![Diagram](dot.png)", "![Point](dot.png)"),
        (".md-math-block", "\\frac{a^2}{b}", "\\frac{b^2}{c}"),
        (".md-math-block:has(msqrt)", "\\sqrt{9}", "\\sqrt{16}"),
        (".md-alert-title", "[!NOTE]", "[!TIP]"),
        (".md-alert-body", "> Callout body", "> Changed"),
        (".md-rendered-html", "<div>HTML content</div>", "<div>Edited HTML</div>"),
        (".md-rendered-indented-code code", "code snippet\n  code indented further", "new code\n  code indented further"),
        (".md-rendered-footnote .md-footnote-definition-line", "[^tip]: Footnote body\n    Continuation",
         "[^tip]: New footnote\n    Continuation"),
        (".md-inline-source:has(.md-footnote-ref) > .md-source-trigger", "[^tip]", "[^another]"),
        (".md-reference-definition-line", "[site]: https://example.com", "[site]: https://example.org"),
    ]
    for selector, original, edited in cases:
        qtbot.waitUntil(lambda: evaluate("document.querySelector('img')?.getBoundingClientRect().width") == 96)
        before = pytest.approx(layout(), rel=0, abs=0.0001)
        activate = f"document.querySelector({json.dumps(selector)}).click()"
        evaluate(activate)
        assert evaluate(f"""(() => {{
            const target = document.querySelector({json.dumps(selector)});
            return target.closest('.md-source-surface') === document.activeElement.parentElement
                && !document.querySelector('dialog[open]')
                && document.activeElement.value === {json.dumps(original)};
        }})()"""), selector
        assert layout() == before, selector
        evaluate("""document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))""")
        assert layout() == before, selector
        assert evaluate("!document.querySelector('.md-source-field')"), selector

        evaluate(activate)
        evaluate(f"""(() => {{
            const field = document.activeElement;
            field.value = {json.dumps(edited)};
            field.dispatchEvent(new KeyboardEvent('keydown', {{key: 'Enter', ctrlKey: true}}));
        }})()""")
        if selector.startswith(".md-rendered-indented-code"):
            source = source.replace("code snippet", "new code", 1)
        else:
            source = source.replace(original, edited, 1)
        assert evaluate("window.nemoNotes.requestSnapshot().content") == source, selector
        assert evaluate("!document.querySelector('.md-source-field')"), selector

    before = pytest.approx(layout(), rel=0, abs=0.0001)
    evaluate("""document.querySelector('.md-inline-source:has(math)').click();
        document.activeElement.value = '$x^{3}$';""")
    position = evaluate("""(() => {
        const rect = document.querySelector('.md-math-block').getBoundingClientRect();
        return [rect.left + rect.width / 2, rect.top + rect.height / 2];
    })()""")
    qtbot.mouseClick(
        host._view.focusProxy(), Qt.MouseButton.LeftButton,
        pos=QPoint(*(round(value * zoom) for value in position)),
    )
    qtbot.waitUntil(lambda: evaluate("document.querySelector('.md-math-block .md-source-field')?.value") == "\\frac{b^2}{c}")
    qtbot.waitUntil(lambda: layout() == before, timeout=5000)
    source = source.replace("$x^3$", "$x^{3}$", 1)
    assert evaluate("window.nemoNotes.requestSnapshot().content") == source

    position = evaluate("""(() => {
        const line = [...document.querySelectorAll('.md-rendered-line')].find(row => row.textContent.startsWith('Media'));
        const rect = line.getBoundingClientRect();
        return [rect.left + 4, rect.top + 10];
    })()""")
    qtbot.mouseClick(host._view.focusProxy(), Qt.MouseButton.LeftButton, pos=QPoint(*(round(value * zoom) for value in position)))
    qtbot.waitUntil(lambda: evaluate("document.querySelectorAll('.md-edit-inline-preview').length") == 3)
    evaluate("document.querySelector('.md-edit-inline-preview .md-inline-source:has(math)').click()")
    assert evaluate("document.activeElement.value") == "$x^{3}$"
    assert evaluate("window.nemoNotes.requestSnapshot().content") == source
    host.close()


@pytest.mark.parametrize("zoom", [1.0, 1.25])
def test_live_preview_edits_table_cells_without_vertical_movement(qtbot, zoom):
    source = "Intro\n\nName | Value\n--- | ---\n| **AA** | First line<br>Second line |\n| Short |\n\n# Below\n"
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(700, 550)
    host.set_document(source, "Note", 0)
    host._view.setZoomFactor(zoom)
    host.show()
    host.activateWindow()
    editor = host._view.focusProxy()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    def click(selector):
        position = evaluate(f"""(() => {{
            const rect = document.querySelector({selector!r}).getBoundingClientRect();
            return [Math.round((rect.left + 10) * {zoom}), Math.round((rect.top + rect.height / 2) * {zoom})];
        }})()""")
        qtbot.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(*position))

    def layout():
        return evaluate("""[...document.querySelectorAll(
            '.md-rendered-table :is(table, th, td), .md-heading-line h1'
        )].flatMap(element => {
            const { top, bottom } = element.getBoundingClientRect();
            return [top, bottom];
        })""")

    cell = ".md-rendered-table tbody tr:first-child td:first-child"
    header = ".md-rendered-table th:last-child"
    empty = ".md-rendered-table tbody tr:last-child td:last-child"
    field = ".md-table-cell-input"
    qtbot.waitUntil(lambda: host._cover.isHidden() and evaluate(f"Boolean(document.querySelector({cell!r}))"))
    assert evaluate("""(() => {
        const value = document.querySelector('.md-rendered-table tbody tr td:nth-child(2) .md-table-cell-value');
        return value.offsetHeight > parseFloat(getComputedStyle(value).lineHeight);
    })()""")
    preview = pytest.approx(layout(), rel=0, abs=0.0001)
    click(cell)
    qtbot.waitUntil(lambda: evaluate(f"document.querySelector('{cell} {field}')?.value") == "**AA**")
    assert not evaluate("Boolean(document.querySelector('.md-source-editor[open]'))")
    assert layout() == preview

    qtbot.keyClick(editor, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    qtbot.keyClicks(editor, "Discard this draft")
    qtbot.waitUntil(lambda: evaluate(f"document.querySelector('{field}')?.value") == "Discard this draft")
    assert layout() == preview
    qtbot.keyClick(editor, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: not evaluate(f"Boolean(document.querySelector('{field}'))"))
    assert layout() == preview
    assert evaluate("window.nemoNotes.requestSnapshot().content") == source

    click(cell)
    qtbot.waitUntil(lambda: evaluate(f"Boolean(document.querySelector('{field}'))"))
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: not evaluate(f"Boolean(document.querySelector('{field}'))"))
    assert layout() == preview
    click(cell)
    qtbot.waitUntil(lambda: evaluate(f"Boolean(document.querySelector('{field}'))"))
    evaluate(f"document.querySelector('{field}').value = '**BB**'")
    click(header)
    qtbot.waitUntil(lambda: evaluate(f"document.querySelector('{header} {field}')?.value") == "Value")
    assert evaluate(f"document.querySelector('{cell} strong')?.textContent") == "BB"
    assert layout() == preview

    evaluate(f"document.querySelector('{field}').value = 'Total|units'")
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: not evaluate(f"Boolean(document.querySelector('{field}'))"))
    source = source.replace("**AA**", "**BB**").replace("Name | Value", "Name | Total\\|units")
    assert evaluate("window.nemoNotes.requestSnapshot().content") == source

    click(empty)
    qtbot.waitUntil(lambda: evaluate(f"document.querySelector('{empty} {field}')?.value") == "")
    evaluate(f"document.querySelector('{field}').value = 'filled'")
    source = source.replace("| Short |", "| Short | filled |")
    assert evaluate("window.nemoNotes.requestSnapshot().content") == source
    assert evaluate(f"document.querySelector('{empty}')?.textContent") == "filled"

    click(empty)
    qtbot.waitUntil(lambda: evaluate(f"document.querySelector('{empty} {field}')?.value") == "filled")
    evaluate(f"document.querySelector('{field}').value = 'saved on blur'")
    click(".md-heading-line h1")
    qtbot.waitUntil(lambda: evaluate(f"document.querySelector('{empty}')?.textContent") == "saved on blur")
    assert evaluate("window.nemoNotes.requestSnapshot().content") == source.replace("filled", "saved on blur")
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
    assert evaluate("getComputedStyle(document.querySelector('.cm-activeLine')).backgroundColor") == "rgba(0, 0, 0, 0)"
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


def test_live_preview_preserves_heading_and_quote_styles_while_editing(qtbot):
    heading = "Heading **bold _italic_** ~~done~~ `code` [link](https://example.com) [[Note|Alias]] ==mark=="
    source = f"Intro\n\n# {heading}\n\n> **用法**\n>\n> 第一段\n> 第二段\n"
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(950, 640)
    host.set_document(source, "Note", 0)
    host.show()
    host.activateWindow()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    def click(selector):
        position = evaluate(f"""(() => {{
            const rect = document.querySelector({selector!r}).getBoundingClientRect();
            return [Math.round(rect.left + 5), Math.round(rect.top + rect.height / 2)];
        }})()""")
        qtbot.mouseClick(host._view.focusProxy(), Qt.MouseButton.LeftButton, pos=QPoint(*position))

    qtbot.waitUntil(lambda: host._cover.isHidden() and evaluate("Boolean(document.querySelector('h1'))"))
    preview_size = evaluate("getComputedStyle(document.querySelector('h1')).fontSize")
    assert evaluate(f"window.nemoNotes.scrollToHeading({heading!r})")
    qtbot.waitUntil(lambda: evaluate("Boolean(document.querySelector('.md-edit-heading-1'))"))
    assert evaluate("getComputedStyle(document.querySelector('.md-edit-heading-1')).fontSize") == preview_size
    assert evaluate("document.querySelector('.md-edit-heading .md-edit-marker').textContent") == "#"
    assert evaluate("""[...document.querySelectorAll(`.md-edit-heading :is(
        .md-edit-strong, .md-edit-emphasis, .md-edit-strike, .md-edit-inline-code, .md-edit-link, .md-markdown-highlight
    )`)].map(node => node.textContent)""") == ["bold italic", "italic", "done", "code", "link", "Alias", "mark"]

    click(".md-edit-heading .md-edit-emphasis")
    qtbot.waitUntil(lambda: evaluate("""[...document.querySelectorAll('.md-edit-heading .md-edit-marker')]
        .map(node => node.textContent).join('')""") == "#**__**")
    assert evaluate("getComputedStyle(document.querySelector('.md-edit-emphasis')).fontStyle") == "italic"
    assert evaluate("window.nemoNotes.requestSnapshot().content") == source

    click(".md-rendered-quote strong")
    qtbot.waitUntil(lambda: evaluate("document.querySelectorAll('.md-edit-quote').length") == 3)
    assert evaluate("""[...document.querySelectorAll('.md-edit-quote')].map(row => [
        getComputedStyle(row).borderInlineStartWidth, row.querySelector('.md-edit-marker')?.textContent.trim() ?? '',
    ])""") == [["2px", ">"], ["2px", ""], ["2px", ""]]
    assert evaluate("document.querySelector('.md-edit-quote .md-edit-strong').textContent") == "用法"

    click(".md-edit-quote:not(:has(+ .md-edit-quote))")
    editor = host._view.focusProxy()
    qtbot.keyClick(editor, Qt.Key.Key_End)
    commit = QInputMethodEvent()
    commit.setCommitString("追加")
    QCoreApplication.sendEvent(editor, commit)
    qtbot.waitUntil(lambda: evaluate("window.nemoNotes.requestSnapshot().content") == source.replace(
        "> 第二段\n", "> 第二段追加\n",
    ))
    qtbot.keyClick(editor, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    qtbot.waitUntil(lambda: evaluate("window.nemoNotes.requestSnapshot().content") == source)
    host.close()


def test_live_preview_quote_editing_keeps_soft_wrap_and_paragraph_height(qtbot):
    second_line = '如果某一项没有按预期显示，可在文末的“支持情况记录”中标注。'
    source = (
        "Intro\n\n"
        "> **使用说明**\n>\n"
        '> 用待测试软件打开本文件，逐节对照“渲染效果”和“源码示例”。\n'
        f"> {second_line}\n>\n"
        "> 不同软件默认支持的语法范围不同。CommonMark、GitHub Flavored Markdown（GFM）和第三方扩展之间存在差异。\n\n"
        "> 硬换行前  \n> 硬换行后\n"
    )
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(900, 540)
    host.set_document(source, "Note", 0)
    host.show()
    host.activateWindow()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    qtbot.waitUntil(lambda: host._cover.isHidden() and evaluate("document.querySelectorAll('blockquote').length") == 2)
    preview = evaluate("""(() => {
        const quote = document.querySelector('blockquote');
        const text = quote.querySelectorAll('p')[1].firstChild;
        const start = text.data.indexOf('如果');
        const range = document.createRange();
        range.setStart(text, start);
        range.setEnd(text, start + 1);
        const position = range.getBoundingClientRect();
        return { height: quote.getBoundingClientRect().height, x: Math.round(position.left + 3),
            y: Math.round(position.top + position.height / 2) };
    })()""")
    editor = host._view.focusProxy()
    qtbot.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(preview["x"], preview["y"]))
    qtbot.waitUntil(lambda: evaluate("Boolean(document.querySelector('.md-edit-quote-gap'))"))
    edited = evaluate("""(() => {
        const rows = [...document.querySelectorAll('.md-edit-quote')];
        return { height: rows.at(-1).getBoundingClientRect().bottom - rows[0].getBoundingClientRect().top,
            body: rows[2].textContent, count: rows.length };
    })()""")
    assert edited["count"] == 5
    assert edited["body"].endswith(f"。 {second_line}")
    assert edited["height"] == pytest.approx(preview["height"], abs=2)
    host.focusEditor()
    qtbot.waitUntil(lambda: evaluate("document.activeElement?.classList.contains('cm-content')") is True)
    editor.setFocus()
    expected = source.replace(f"> {second_line}", f"> X{second_line}")

    def commit_x():
        if evaluate("window.nemoNotes.requestSnapshot().content") == expected:
            return True
        editor.setFocus()
        commit = QInputMethodEvent()
        commit.setCommitString("X")
        QCoreApplication.sendEvent(editor, commit)
        return evaluate("window.nemoNotes.requestSnapshot().content") == expected

    qtbot.waitUntil(commit_x)

    gap = evaluate("""(() => {
        const rect = document.querySelector('.md-edit-quote-gap').getBoundingClientRect();
        return { x: Math.round(rect.left + 40), y: Math.round(rect.top + rect.height / 2), height: rect.height };
    })()""")
    qtbot.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(gap["x"], gap["y"]))
    qtbot.waitUntil(lambda: evaluate("document.querySelector('.md-edit-quote-gap .md-edit-marker')?.textContent") == ">")
    assert evaluate("document.querySelector('.md-edit-quote-gap').getBoundingClientRect().height") == gap["height"]
    assert evaluate("window.nemoNotes.requestSnapshot().content") == expected

    hard_break = evaluate("""(() => {
        const rect = document.querySelector('blockquote p').getBoundingClientRect();
        return [Math.round(rect.left + 5), Math.round(rect.top + 10)];
    })()""")
    qtbot.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(*hard_break))
    qtbot.waitUntil(lambda: evaluate("document.querySelectorAll('.md-edit-quote').length") == 2)
    host.close()


def test_live_preview_keeps_quote_and_tight_list_spacing(qtbot):
    quote = "注意：本仓库当前预览组件禁用了缩进代码块。如果此行显示为普通段落或保留缩进文本，属于该软件的配置差异。"
    source = (
        f"Intro\n\n> {quote}\n\n"
        "### 6.1 无序列表\n\n"
        "- 第一项\n- 第二项\n  - 子项 A\n    - 孙项 A1\n    - 孙项 A2\n  - 子项 B\n- 第三项\n"
    )
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(650, 600)
    host.set_document(source, "Note", 0)
    host.show()
    host.activateWindow()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    qtbot.waitUntil(lambda: host._cover.isHidden() and evaluate("Boolean(document.querySelector('.md-rendered-list'))"))
    list_layout = evaluate("""(() => {
        const items = [...document.querySelectorAll('.md-rendered-list li')];
        const tops = items.map(item => {
            const range = document.createRange();
            range.selectNode(item.firstChild);
            return range.getClientRects()[0].top;
        });
        return { count: items.length, maxGap: Math.max(...tops.slice(1).map((top, i) => top - tops[i])),
            lineHeight: parseFloat(getComputedStyle(items[0]).lineHeight) };
    })()""")
    assert list_layout["count"] == 7
    assert list_layout["maxGap"] <= list_layout["lineHeight"] * 1.2

    preview = evaluate("""(() => {
        const quote = document.querySelector('.md-rendered-quote blockquote');
        const paragraph = quote.querySelector('p').getBoundingClientRect();
        return { left: paragraph.left, height: paragraph.height, quoteHeight: quote.getBoundingClientRect().height,
            x: Math.round(paragraph.left + 20), y: Math.round(paragraph.top + 10) };
    })()""")
    assert preview["quoteHeight"] == pytest.approx(preview["height"], abs=2)
    qtbot.mouseClick(host._view.focusProxy(), Qt.MouseButton.LeftButton, pos=QPoint(preview["x"], preview["y"]))
    qtbot.waitUntil(lambda: evaluate("Boolean(document.querySelector('.md-edit-quote'))"))
    edited = evaluate("""(() => {
        const line = document.querySelector('.md-edit-quote');
        const range = document.createRange();
        range.selectNode(line.lastChild);
        return { left: range.getBoundingClientRect().left, height: line.getBoundingClientRect().height,
            marker: line.querySelector('.md-edit-marker').textContent.trim() };
    })()""")
    assert edited["marker"] == ">"
    assert edited["left"] == pytest.approx(preview["left"], abs=2)
    assert edited["height"] == pytest.approx(preview["quoteHeight"], abs=2)
    assert evaluate("window.nemoNotes.requestSnapshot().content") == source
    host.close()


def test_live_preview_keeps_nested_lists_and_tasks_formatted_while_editing(qtbot):
    source = (
        "Intro\n\n"
        "3. Parent\n"
        "   - **Child**\n"
        "     - [x] **Done**\n"
        "       Continuation\n"
        "   - Sibling\n"
        "3. Next\n"
    )
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(800, 600)
    host.set_document(source, "Note", 0)
    host.show()
    host.activateWindow()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    qtbot.waitUntil(
        lambda: host._cover.isHidden() and evaluate("Boolean(document.querySelector('.md-rendered-list strong'))"),
    )
    position = evaluate("""(() => {
        const rect = document.querySelector('.md-rendered-list strong').getBoundingClientRect();
        return [Math.round(rect.left + 4), Math.round(rect.top + rect.height / 2)];
    })()""")
    editor = host._view.focusProxy()
    qtbot.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(*position))
    qtbot.waitUntil(lambda: evaluate("document.querySelectorAll('.md-edit-list-start').length") == 5)
    assert evaluate("""[...document.querySelectorAll('.md-edit-list-marker')]
        .map(node => node.textContent.trim())""") == ["3.", "-", "▪", "◦", "4."]
    assert evaluate("""[...document.querySelectorAll('.md-edit-list .md-edit-strong')]
        .map(node => node.textContent)""") == ["Child", "Done"]
    indentation = evaluate("""[...document.querySelectorAll('.md-edit-list')]
        .map(line => parseFloat(getComputedStyle(line).paddingInlineStart))""")
    assert indentation[0] < indentation[1] < indentation[2] == indentation[3]
    assert indentation[1] == indentation[4]
    assert evaluate("document.querySelector('.md-edit-list input.md-task-checkbox').checked")
    evaluate("document.querySelector('.md-edit-list input.md-task-checkbox').click()")
    qtbot.waitUntil(lambda: evaluate("window.nemoNotes.requestSnapshot().content") == source.replace("[x]", "[ ]"))
    qtbot.keyClick(editor, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    qtbot.waitUntil(lambda: evaluate("window.nemoNotes.requestSnapshot().content") == source)
    position = evaluate("""(() => {
        const rect = document.querySelector('.md-edit-task-completed .md-edit-strong').getBoundingClientRect();
        return [Math.round(rect.left + 4), Math.round(rect.top + rect.height / 2)];
    })()""")
    qtbot.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(*position))
    qtbot.waitUntil(lambda: evaluate("""[...document.querySelectorAll('.md-edit-list .md-edit-marker')]
        .some(marker => marker.textContent === '[x]')"""))
    host.close()


def test_live_preview_keeps_fenced_code_styled_and_reveals_the_current_fence(qtbot):
    source = (
        'Intro\n\n```python title="Example"\n'
        'def greet():\n'
        '    return "**literal**"\n'
        '\n```\n\n~~~text\na second fence\n~~~\n'
    )
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(800, 600)
    host.set_document(source, "Note", 0)
    host.show()
    host.activateWindow()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    qtbot.waitUntil(
        lambda: host._cover.isHidden() and evaluate("document.querySelectorAll('.md-rendered-code pre').length") == 2,
    )
    preview_style = evaluate("""(() => {
        const style = getComputedStyle(document.querySelector('.md-rendered-code pre'));
        return [style.backgroundColor, style.fontFamily, style.fontSize];
    })()""")
    position = evaluate("""(() => {
        const rect = document.querySelector('.md-rendered-code .md-code-line').getBoundingClientRect();
        return [Math.round(rect.left + 4), Math.round(rect.top + rect.height / 2)];
    })()""")
    editor = host._view.focusProxy()
    qtbot.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(*position))
    qtbot.waitUntil(lambda: evaluate("document.querySelectorAll('.md-edit-code').length") == 5)
    assert evaluate("""(() => {
        const style = getComputedStyle(document.querySelector('.md-edit-code:not(.md-edit-code-start)'));
        return [style.backgroundColor, style.fontFamily, style.fontSize];
    })()""") == preview_style
    assert evaluate("document.querySelectorAll('.md-edit-code-fence-hidden').length") == 2
    assert evaluate("""[...document.querySelectorAll('.md-edit-code')]
        .some(row => row.textContent === '    return "**literal**"')""")
    qtbot.keyClick(editor, Qt.Key.Key_Up)
    qtbot.waitUntil(
        lambda: evaluate("document.querySelector('.md-edit-code-start .md-edit-marker')?.textContent")
        == '```python title="Example"',
    )
    assert evaluate("document.querySelector('.md-edit-code-end').classList.contains('md-edit-code-fence-hidden')")
    qtbot.keyClick(editor, Qt.Key.Key_Down)
    qtbot.keyClick(editor, Qt.Key.Key_Down)
    qtbot.keyClick(editor, Qt.Key.Key_End)
    qtbot.keyClicks(editor, "  # edited")
    expected = source.replace('return "**literal**"', 'return "**literal**"  # edited')
    qtbot.waitUntil(lambda: evaluate("window.nemoNotes.requestSnapshot().content") == expected)
    qtbot.keyClick(editor, Qt.Key.Key_Down)
    qtbot.keyClick(editor, Qt.Key.Key_Down)
    qtbot.waitUntil(lambda: evaluate("document.querySelector('.md-edit-code-end .md-edit-marker')?.textContent") == "```")
    assert evaluate("document.querySelector('.md-edit-code-start').classList.contains('md-edit-code-fence-hidden')")
    host.close()


def test_live_preview_renders_mermaid_and_edits_its_source_in_place(qtbot):
    flowchart = "~~~Mermaid\nflowchart LR\n    A[Start] --> B[Done]\n~~~"
    source = (
        f"{flowchart}\n\n"
        "~~~mermaid\nsequenceDiagram\n    Alice->>Bob: Hello\n~~~\n\n"
        "~~~mermaid\nflowchart LR\n    A[Missing bracket\n~~~\n\n"
        "# Below\n"
    )
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(850, 800)
    host.set_document(source, "Note", 0)
    host.show()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    qtbot.waitUntil(lambda: evaluate("""[...document.querySelectorAll('.md-rendered-mermaid')].map(block => {
        const image = block.querySelector('.md-mermaid-diagram');
        if (image?.naturalWidth) return 'image';
        if (block.querySelector('.md-source-preview')?.title) return 'fallback';
        return 'pending';
    })""") == ["image", "image", "fallback"], timeout=10_000)
    assert evaluate("document.querySelector('.md-rendered-mermaid pre').textContent.includes('Missing bracket')")

    def layout():
        return evaluate("""[...document.querySelectorAll('.md-rendered-mermaid, .md-heading-line h1')].flatMap(block => {
            const {top, bottom} = block.getBoundingClientRect();
            return [top, bottom];
        })""")

    rendered = pytest.approx(layout(), rel=0, abs=0.0001)
    assert evaluate("document.querySelector('.md-mermaid-diagram').getBoundingClientRect().width") > 40
    evaluate("document.querySelector('.md-mermaid-diagram').click()")
    assert evaluate("!document.querySelector('.md-rendered-mermaid .md-source-field')")
    assert evaluate("Boolean(document.querySelector('.md-rendered-mermaid .md-mermaid-diagram'))")
    evaluate("document.querySelector('.md-mermaid-source-trigger').click()")
    assert evaluate("document.querySelector('.md-rendered-mermaid .md-source-field').value") == flowchart
    assert layout() == rendered
    evaluate("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))")
    assert layout() == rendered

    evaluate("""document.querySelector('.md-mermaid-source-trigger').click();
        document.activeElement.value = document.activeElement.value.replace('Done', 'Edited');
        document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', ctrlKey: true}));""")
    assert evaluate("Boolean(document.querySelector('.md-rendered-mermaid .md-mermaid-diagram'))")
    qtbot.waitUntil(lambda: evaluate("""(() => {
        const image = document.querySelector('.md-mermaid-diagram');
        return Boolean(image?.naturalWidth && decodeURIComponent(image.src).includes('Edited'));
    })()"""))
    assert evaluate("window.nemoNotes.requestSnapshot().content") == source.replace("Done", "Edited")
    host.close()


@pytest.mark.parametrize("zoom", [1.0, 1.25])
def test_live_preview_switches_code_and_rule_without_vertical_movement(qtbot, zoom):
    source = (
        f"Intro\n\n````markdown\n# 一级标题\n## 二级标题\n\n    {'long code line ' * 12}\n"
        "````\n\n---\n\n# Below\n"
    )
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(700, 550)
    host.set_document(source, "Note", 0)
    host._view.setZoomFactor(zoom)
    host.show()
    host.activateWindow()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    def click(selector):
        position = evaluate(f"""(() => {{
            const rect = document.querySelector({selector!r}).getBoundingClientRect();
            return [Math.round((rect.left + 6) * {zoom}),
                Math.round((rect.top + Math.min(rect.height / 2, 10)) * {zoom})];
        }})()""")
        qtbot.mouseClick(host._view.focusProxy(), Qt.MouseButton.LeftButton, pos=QPoint(*position))

    def layout():
        return evaluate("""(() => {
            const rect = selector => document.querySelector(selector).getBoundingClientRect();
            return [
                rect('.md-rendered-code pre, .md-edit-code-start').top,
                rect('.md-rendered-code .md-code-line, .md-edit-code-start + .md-edit-code').top,
                rect('.md-rendered-code pre, .md-edit-code-end').bottom,
                rect('.md-horizontal-rule-line, .md-edit-horizontal-rule').top,
                rect('.md-horizontal-rule-line, .md-edit-horizontal-rule').bottom,
                rect('.md-heading-line h1').top,
            ];
        })()""")

    qtbot.waitUntil(lambda: host._cover.isHidden() and evaluate("Boolean(document.querySelector('.md-rendered-code'))"))
    # DOMRect uses floating-point coordinates at fractional zoom levels.
    preview = pytest.approx(layout(), rel=0, abs=0.0001)
    click(".md-rendered-code .md-code-line")
    qtbot.waitUntil(lambda: evaluate("Boolean(document.querySelector('.md-edit-code-start'))"))
    assert layout() == preview

    editor = host._view.focusProxy()
    qtbot.keyClick(editor, Qt.Key.Key_Up)
    qtbot.waitUntil(lambda: evaluate("Boolean(document.querySelector('.md-edit-code-start .md-edit-marker'))"))
    assert layout() == preview

    click(".md-edit-code-end")
    qtbot.waitUntil(lambda: evaluate("Boolean(document.querySelector('.md-edit-code-end .md-edit-marker'))"))
    assert layout() == preview

    click(".md-horizontal-rule-line")
    qtbot.waitUntil(lambda: evaluate("Boolean(document.querySelector('.md-edit-horizontal-rule'))"))
    assert layout() == preview
    qtbot.keyClick(editor, Qt.Key.Key_Down)
    qtbot.waitUntil(lambda: evaluate("Boolean(document.querySelector('.md-horizontal-rule-line hr'))"))
    assert layout() == preview
    assert evaluate("window.nemoNotes.requestSnapshot().content") == source
    host.close()


@pytest.mark.parametrize("zoom", [1.0, 1.25])
def test_live_preview_switches_setext_headings_without_vertical_movement(qtbot, zoom):
    source = "Intro\n\n一级 Setext 标题\n================\n\n二级 Setext 标题\n----------------\n\n# Below\n"
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(750, 550)
    host.set_document(source, "Note", 0)
    host._view.setZoomFactor(zoom)
    host.show()
    host.activateWindow()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    def click(selector):
        position = evaluate(f"""(() => {{
            const rect = document.querySelector({selector!r}).getBoundingClientRect();
            return [Math.round((rect.left + 8) * {zoom}), Math.round((rect.top + rect.height / 2) * {zoom})];
        }})()""")
        qtbot.mouseClick(host._view.focusProxy(), Qt.MouseButton.LeftButton, pos=QPoint(*position))

    def layout():
        return evaluate("""[...document.querySelectorAll(
            '.md-rendered-setext :is(h1,h2), .md-edit-setext-heading, .md-setext-underline, .md-heading-line h1'
        )].flatMap(element => {
            const { top, bottom } = element.getBoundingClientRect();
            return [top, bottom];
        })""")

    qtbot.waitUntil(lambda: host._cover.isHidden() and evaluate("document.querySelectorAll('.md-rendered-setext').length") == 2)
    preview = pytest.approx(layout(), rel=0, abs=0.0001)
    for level, marker in [(1, "================"), (2, "----------------")]:
        click(f".md-rendered-setext h{level}")
        qtbot.waitUntil(lambda: evaluate("document.querySelector('.cm-line.md-setext-underline')?.textContent") == marker)
        assert layout() == preview
        click(".cm-line.md-setext-underline")
        editor = host._view.focusProxy()
        qtbot.keyClick(editor, Qt.Key.Key_End)
        qtbot.keyClicks(editor, marker[0])
        qtbot.waitUntil(lambda: evaluate("document.querySelector('.cm-line.md-setext-underline')?.textContent")
                        == marker + marker[0])
        qtbot.keyClick(editor, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        qtbot.waitUntil(lambda: evaluate("window.nemoNotes.requestSnapshot().content") == source)
        assert layout() == preview

    click(".md-paragraph-line")
    qtbot.waitUntil(lambda: evaluate("document.querySelectorAll('.md-rendered-setext').length") == 2)
    assert layout() == preview
    assert evaluate("window.nemoNotes.requestSnapshot().content") == source
    host.close()


def test_live_preview_waits_for_release_and_keeps_drag_selection_rendered(qtbot):
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(700, 500)
    host.set_document(
        "# Active editing line\n## Text to select in preview\nA third rendered line\n### Fourth heading\n\n> Quote block first line\n> Quote block second line",
        "Note",
        0,
    )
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
    coordinates = evaluate("""(() => {
        const line = document.querySelector('.md-rendered-line h2');
        const nextLine = [...document.querySelectorAll('.md-rendered-line')]
            .find(item => item.textContent.includes('A third rendered line'));
        const quote = document.querySelector('.md-rendered-quote');
        const range = document.createRange();
        range.selectNodeContents(line);
        const rect = range.getBoundingClientRect();
        const nextRect = nextLine.getBoundingClientRect();
        const quoteRect = quote.getBoundingClientRect();
        return [Math.round(rect.left + 4), Math.round(rect.top + rect.height / 2),
            Math.round(nextRect.left + 90), Math.round(nextRect.top + nextRect.height / 2),
            Math.round(quoteRect.right - 8), Math.round(quoteRect.top + quoteRect.height / 2)];
    })()""")
    editor = host._view.focusProxy()

    qtbot.mousePress(editor, Qt.MouseButton.LeftButton, pos=QPoint(coordinates[0], coordinates[1]))
    assert evaluate("Boolean(document.querySelector('.md-rendered-line h2'))")
    assert evaluate("CSS.highlights.get('note-selection').size") == 0
    for x, y in (coordinates[2:4], coordinates[4:6], coordinates[0:2], coordinates[4:6]):
        point = QPoint(x, y)
        QCoreApplication.sendEvent(editor, QMouseEvent(
            QEvent.Type.MouseMove, QPointF(point), QPointF(editor.mapToGlobal(point)),
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        ))
        assert evaluate("Boolean(document.querySelector('.md-rendered-line h2'))")
        assert evaluate("Boolean([...document.querySelectorAll('.md-rendered-line')].find(item => item.textContent.includes('A third rendered line')))")
        assert evaluate("Boolean(document.querySelector('.md-rendered-quote'))")
    qtbot.mouseRelease(editor, Qt.MouseButton.LeftButton, pos=QPoint(coordinates[4], coordinates[5]))
    assert evaluate("Boolean(document.querySelector('.md-rendered-line h2'))")
    qtbot.waitUntil(lambda: evaluate("CSS.highlights.get('note-selection').size > 0"))
    selected = evaluate("[...CSS.highlights.get('note-selection')].map(range => range.toString())")
    assert any("Quote block" in part for part in selected), selected
    assert evaluate(f"""[...CSS.highlights.get('note-selection')].every(range =>
        range.startContainer.nodeType === Node.TEXT_NODE && range.toString().trim() === range.toString()
        && [...range.getClientRects()].every(rect => rect.right < {coordinates[4]})
    )""")
    assert evaluate("getComputedStyle(document.querySelector('.md-rendered-quote')).backgroundColor") == "rgba(0, 0, 0, 0)"

    evaluate("window.getSelection().removeAllRanges()")
    qtbot.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(coordinates[0], coordinates[1]))
    qtbot.waitUntil(
        lambda: not evaluate("Boolean(document.querySelector('.md-rendered-line h2'))"),
        timeout=5_000,
    )
    qtbot.waitUntil(lambda: evaluate("CSS.highlights.get('note-selection').size") == 0)

    text_position = evaluate("""(() => {
        const line = document.querySelector('.md-edit-heading-2');
        const walker = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
        while (walker.nextNode()) {
            const node = walker.currentNode;
            const start = node.data.indexOf('select');
            if (start < 0) continue;
            const range = document.createRange();
            range.setStart(node, start);
            range.setEnd(node, start + 'select'.length);
            const rect = range.getBoundingClientRect();
            return [Math.round(rect.left + rect.width / 2), Math.round(rect.top + rect.height / 2)];
        }
    })()""")
    # QTest mouseDClick sends a second single click to the offscreen WebEngine.
    evaluate(f"""(() => {{
        const [clientX, clientY] = {json.dumps(text_position)};
        const target = document.elementFromPoint(clientX, clientY);
        target.dispatchEvent(new MouseEvent('mousedown', {{clientX, clientY, detail: 2, bubbles: true, buttons: 1}}));
        target.dispatchEvent(new MouseEvent('mouseup', {{clientX, clientY, detail: 2, bubbles: true}}));
    }})()""")
    qtbot.waitUntil(lambda: evaluate("[...CSS.highlights.get('note-selection')].map(range => range.toString())") == ["select"])
    assert evaluate("""[...document.querySelectorAll('.cm-selectionBackground')].every(element =>
        getComputedStyle(element).backgroundColor === 'rgba(0, 0, 0, 0)'
    )""")
    host.close()


def test_clicking_rendered_text_does_not_scroll_the_note_viewport(qtbot):
    paragraphs = [f"Rendered paragraph {index}" for index in range(40)]
    paragraphs.insert(9, "Name | Value\n--- | ---\n| alpha | beta |")
    source = "\n\n".join(paragraphs) + "\n"
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(700, 500)
    host.set_document(source, "Note", 0)
    host.show()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    qtbot.waitUntil(lambda: host._cover.isHidden() and evaluate("window.nemoNotes.requestSnapshot().content") == source)
    qtbot.waitUntil(lambda: evaluate("document.querySelectorAll('.md-rendered-line').length") > 0)
    qtbot.waitUntil(lambda: evaluate("document.querySelector('.md-editable-cell') !== null"))
    for selector in [
        ".md-rendered-line",
        ".md-editable-cell",
    ]:
        coordinates = evaluate(f"""(() => {{
            const root = document.querySelector('#editor-root');
            const current = {json.dumps(selector)} === '.md-rendered-line'
                ? [...document.querySelectorAll('.md-rendered-line')]
                    .find(item => item.textContent.includes('Rendered paragraph 8'))
                : document.querySelector({json.dumps(selector)});
            let rect = current.getBoundingClientRect();
            root.scrollTop = Math.max(0, root.scrollTop + rect.top - 100);
            rect = current.getBoundingClientRect();
            return [Math.round(rect.left + 12), Math.round(rect.top + rect.height / 2), root.scrollTop];
        }})()""")
        assert coordinates[2] > 0
        qtbot.mouseClick(host._view.focusProxy(), Qt.MouseButton.LeftButton, pos=QPoint(*coordinates[:2]))
        qtbot.waitUntil(lambda: evaluate(f"document.querySelector('#editor-root').scrollTop === {coordinates[2]}"))
    host.close()


def test_clicking_text_after_entering_code_edit_mode_does_not_scroll(qtbot):
    fence = chr(96) * 3
    source = (
        "Intro\n\n"
        + "\n\n".join(f"Earlier paragraph {index}" for index in range(8))
        + f"\n\n{fence}text\ncode line one\ncode line two\n{fence}\n\n"
        + "\n\n".join(f"Later paragraph {index}" for index in range(12))
        + "\n\n# Target heading\n"
    )
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(700, 500)
    host.set_document(source, "Note", 0)
    host.show()
    host.activateWindow()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    qtbot.waitUntil(lambda: host._cover.isHidden() and evaluate("Boolean(document.querySelector('.md-rendered-code'))"))

    def place_and_get_position(selector, text):
        return evaluate(f"""(() => {{
            const root = document.querySelector('#editor-root');
            const element = [...document.querySelectorAll({json.dumps(selector)})]
                .find(candidate => candidate.textContent.includes({json.dumps(text)}));
            if (!element) return null;
            const rect = element.getBoundingClientRect();
            root.scrollTop += rect.top - 90;
            const placed = element.getBoundingClientRect();
            return [Math.round(placed.left + 12), Math.round(placed.top + Math.min(placed.height / 2, 12)), root.scrollTop];
        }})()""")

    code_position = place_and_get_position(".md-rendered-code .md-code-line", "code line one")
    editor = host._view.focusProxy()
    qtbot.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(*code_position[:2]))
    qtbot.waitUntil(lambda: evaluate("Boolean(document.querySelector('.md-edit-code-start'))"))

    target_position = place_and_get_position(".md-rendered-line", "Later paragraph 0")
    assert target_position is not None
    assert target_position[2] > 0
    scroll_before_click = evaluate("document.querySelector('#editor-root').scrollTop")
    qtbot.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(*target_position[:2]))
    qtbot.waitUntil(lambda: not evaluate("[...document.querySelectorAll('.md-rendered-line')].some(line => line.textContent.includes('Later paragraph 0'))"))
    qtbot.wait(100)
    assert evaluate("document.querySelector('#editor-root').scrollTop") == scroll_before_click
    host.close()


def test_quote_with_list_and_fenced_code_keeps_its_height_when_edited(qtbot):
    fence = chr(96) * 3
    source = (
        "Intro\n\n"
        "> - 引用中的列表项 A\n"
        "> - 引用中的列表项 B\n"
        ">\n"
        f"> {fence}text\n"
        '> print("引用中的代码块")\n'
        f"> {fence}\n\n"
        "After quote\n"
    )
    host = NoteEditorHost()
    qtbot.addWidget(host)
    host.resize(700, 500)
    host.set_document(source, "Note", 0)
    host.show()
    host.activateWindow()

    def evaluate(script):
        with qtbot.waitCallback(timeout=5_000) as result:
            host._page.runJavaScript(script, result)
        return result.args[0]

    qtbot.waitUntil(lambda: host._cover.isHidden() and evaluate("Boolean(document.querySelector('.md-rendered-markdown-quote pre'))"))
    before = evaluate("""(() => {
        const after = [...document.querySelectorAll('.md-rendered-line')]
            .find(element => element.textContent.includes('After quote'));
        return [after.getBoundingClientRect().top, document.querySelector('#editor-root').scrollTop];
    })()""")
    position = evaluate("""(() => {
        const rect = document.querySelector('.md-rendered-markdown-quote pre').getBoundingClientRect();
        return [Math.round(rect.left + 12), Math.round(rect.top + rect.height / 2)];
    })()""")
    qtbot.mouseClick(host._view.focusProxy(), Qt.MouseButton.LeftButton, pos=QPoint(*position))
    qtbot.waitUntil(lambda: not evaluate("Boolean(document.querySelector('.md-rendered-markdown-quote'))"))
    qtbot.wait(100)
    after = evaluate("""(() => {
        const line = [...document.querySelectorAll('.md-rendered-line')]
            .find(element => element.textContent.includes('After quote'));
        return [line.getBoundingClientRect().top, document.querySelector('#editor-root').scrollTop];
    })()""")
    assert after == pytest.approx(before, rel=0, abs=0.5)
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
