"""Application font rendering and Fluent-widget inheritance regressions."""

import sys

import pytest
from PyQt6.QtGui import QFont, QFontDatabase, QTextBlockFormat, QTextLayout
from PyQt6.QtWidgets import QLabel, QListWidgetItem, QStyleOptionViewItem
from qfluentwidgets import BodyLabel, LineEdit, qconfig

from app.config.config import cfg
from app.models.message import Message, MessageRole
from app.ui import fonts, style
from app.ui.chat_widget import ChatWidget, _MessageText
from app.ui.components.markdown_editor import MarkdownEditor
from app.ui.components.markdown_preview import MarkdownPreview, _SIMPLE_CSS
from app.ui.components.sticky_editor import StickyEditor
from app.ui.input_widget import InputWidget, _FONT_BUMP
from app.ui.session_panel import SessionPanel


_EXPECTED_HINTING = (
    QFont.HintingPreference.PreferNoHinting
    if sys.platform == "win32"
    else QFont.HintingPreference.PreferVerticalHinting
)


@pytest.fixture
def font_environment(qapp):
    previous_font = QFont(qapp.font())
    previous_families = list(qconfig.get(qconfig.fontFamilies))
    previous_qss = qapp.styleSheet()
    previous_theme = style._current_theme_name
    yield qapp
    qapp.setFont(previous_font)
    qconfig.set(qconfig.fontFamilies, previous_families, save=False)
    style.apply_theme(previous_theme)
    qapp.setStyleSheet(previous_qss)


def test_rendering_preferences_reach_fluent_and_rich_text(font_environment, monkeypatch, qtbot):
    app = font_environment
    family = app.font().family()
    monkeypatch.setattr(fonts, "_register_bundled_fonts", lambda: set())
    monkeypatch.setattr(fonts, "_available_families", lambda bundled: [family])
    assert fonts.apply_app_font() == family
    assert qconfig.get(qconfig.fontFamilies)[0] == family

    widgets = (QLabel("中文 English"), BodyLabel("中文 English"), LineEdit(), _MessageText(False), _MessageText(True))
    for widget in widgets:
        qtbot.addWidget(widget)

    for theme, size in (("warm_night", 17), ("almond", 15)):
        app.setStyleSheet(style.apply_theme(theme))
        for widget in widgets:
            if isinstance(widget, _MessageText):
                widget.set_font_size(size)
            widget.ensurePolished()
            font = widget.font()
            assert font.families()[0] == family
            assert font.hintingPreference() == _EXPECTED_HINTING
            assert font.styleStrategy() & QFont.StyleStrategy.PreferAntialias
            assert font.styleStrategy() & QFont.StyleStrategy.PreferOutline
            if isinstance(widget, _MessageText):
                widget.set_text("正文 **加粗** English\n第二行\n\n- 列表正文")
                assert widget.document().defaultFont().hintingPreference() == _EXPECTED_HINTING
                assert widget.document().defaultFont().weight() == QFont.Weight.Normal
                assert font.pixelSize() == size
                assert "font-weight:700" in widget.toHtml()
                block = widget.document().firstBlock()
                assert block.blockFormat().lineHeightType() == QTextBlockFormat.LineHeightTypes.ProportionalHeight.value
                assert block.blockFormat().lineHeight() == pytest.approx(155)
                assert block.next().blockFormat().lineHeight() == pytest.approx(155)
            else:
                assert font.weight() >= QFont.Weight.Medium
            if isinstance(widget, BodyLabel):
                assert font.pixelSize() == 14


def test_chat_coalesces_content_size_changes(font_environment, qtbot, monkeypatch):
    app = font_environment
    app.setStyleSheet(style.apply_theme("almond"))
    qss = app.styleSheet()
    setting = cfg.contentFontSize
    original_size = cfg.get(setting)
    chat = ChatWidget()
    qtbot.addWidget(chat)
    existing = chat.add_message(
        Message(role=MessageRole.ASSISTANT, content="正文 **加粗** `Qt`"),
        defer_updates=True,
    )._content
    initial_html = existing.toHtml()
    sizes = []
    set_font_size = existing.set_font_size

    def track_size(size):
        sizes.append(size)
        set_font_size(size)

    monkeypatch.setattr(existing, "set_font_size", track_size)
    try:
        values = [size for size in (13, 17, 21, 24) if size != original_size]
        for size in values:
            cfg.set(setting, size, save=False)
        assert sizes == []

        new = chat.add_message(
            Message(role=MessageRole.USER, content="新消息"), defer_updates=True
        )._content
        assert new.font().pixelSize() == values[-1]
        qtbot.waitUntil(lambda: sizes == [values[-1]])
        assert existing.document().defaultFont().pixelSize() == values[-1]
        assert existing.toHtml().split("<body", 1)[1].split(">", 1)[1] == (
            initial_html.split("<body", 1)[1].split(">", 1)[1]
        )
        assert app.styleSheet() == qss
    finally:
        cfg.set(setting, original_size, save=False)


def test_chat_adds_weight_only_to_regular_latin_text(qtbot):
    if not QFontDatabase.styles("Segoe UI Variable Text"):
        pytest.skip("Segoe UI Variable Text is unavailable")
    message = _MessageText(False)
    qtbot.addWidget(message)
    message.set_text("😀缩放 Qt `AgentLoop` **Bold 加粗** [Nemo](https://example.com)")

    def highlights():
        block = message.document().firstBlock()
        # Qt's offsets count UTF-16 code units, including the emoji.
        text = block.text().encode("utf-16-le")
        ranges = block.layout().formats()
        for item in ranges:
            assert item.format.fontFamilies() == ["Segoe UI Variable Text"]
            assert item.format.fontVariableAxes()[QFont.Tag.fromString("wght")] == 500
        return [
            text[item.start * 2 : (item.start + item.length) * 2].decode("utf-16-le")
            for item in ranges
        ]

    assert highlights() == ["Qt", "Nemo"]
    assert "Consolas" in message.toHtml()
    assert 'href="https://example.com"' in message.toHtml()
    assert "font-weight:700" in message.toHtml()

    message.set_font_size(18)
    assert highlights() == ["Qt", "Nemo"]

    message.set_text("缩放与渲染")
    assert highlights() == []


def test_editor_font_size_changes_only_apply_the_final_value(font_environment, notebook, qtbot, monkeypatch):
    app = font_environment
    app.setStyleSheet(style.apply_theme("almond"))
    qss = app.styleSheet()
    _, panel, _ = notebook
    composer = InputWidget()
    qtbot.addWidget(composer)
    composer.set_text("Draft")
    panel._md_editor.setPlainText("Note")
    panel._sticky_edit.load_content("<p><b>Sticky note</b></p>")

    setting = cfg.editorFontSize
    original_size = cfg.get(setting)
    editor_sizes = [
        (composer._edit, QFont.pixelSize),
        (panel._md_editor, QFont.pointSize),
        (panel._sticky_edit, QFont.pointSize),
    ]
    initial_sizes = [original_size + _FONT_BUMP, original_size, original_size]
    updates = []
    for (editor, get_size), expected_size in zip(editor_sizes, initial_sizes):
        assert get_size(editor.font()) == expected_size
        original_set_font = editor.setFont

        def track_font(font, editor=editor, get_size=get_size, set_font=original_set_font):
            updates.append((editor, get_size(font)))
            set_font(font)

        monkeypatch.setattr(editor, "setFont", track_font)

    try:
        sizes = [size for size in (16, 20, 24) if size != original_size]
        for size in sizes:
            cfg.set(setting, size, save=False)
        assert updates == []

        final = sizes[-1]
        expected_final = [final + _FONT_BUMP, final, final]
        qtbot.waitUntil(lambda: len(updates) >= len(editor_sizes))
        assert len(updates) == len(editor_sizes)
        for (editor, get_size), expected_size in zip(editor_sizes, expected_final):
            assert (editor, expected_size) in updates
            assert get_size(editor.document().defaultFont()) == expected_size
        assert composer._edit.toPlainText() == "Draft"
        assert panel._md_editor.toPlainText() == "Note"
        assert "font-weight:700" in panel._sticky_edit.toHtml()
        assert app.styleSheet() == qss
    finally:
        cfg.set(setting, original_size, save=False)


def test_missing_preferred_family_still_smooths_system_font(font_environment, monkeypatch):
    app = font_environment
    original = QFont(app.font())
    original.setPixelSize(19)
    original.setWeight(QFont.Weight.DemiBold)
    original.setStyleStrategy(QFont.StyleStrategy.NoAntialias)
    app.setFont(original)
    monkeypatch.setattr(fonts, "_register_bundled_fonts", lambda: set())
    monkeypatch.setattr(fonts, "_available_families", lambda bundled: [])
    assert fonts.apply_app_font() is None
    assert app.font().families() == original.families()
    assert app.font().pixelSize() == 19
    assert app.font().weight() == QFont.Weight.DemiBold
    assert app.font().hintingPreference() == _EXPECTED_HINTING
    assert not app.font().styleStrategy() & QFont.StyleStrategy.NoAntialias


def test_fluent_fallbacks_are_preserved_without_saving(font_environment, monkeypatch):
    family = font_environment.font().family()
    monkeypatch.setattr(fonts, "_register_bundled_fonts", lambda: set())
    monkeypatch.setattr(fonts, "_available_families", lambda bundled: [family])
    qconfig.set(qconfig.fontFamilies, ["Segoe UI", "Microsoft YaHei", "PingFang SC"], save=False)
    saved = []
    monkeypatch.setattr(qconfig, "save", lambda: saved.append(True))
    fonts.apply_app_font()
    expected = list(dict.fromkeys([family, "Segoe UI", "Microsoft YaHei", "PingFang SC"]))
    assert qconfig.get(qconfig.fontFamilies) == expected
    fonts.apply_app_font()
    assert qconfig.get(qconfig.fontFamilies) == expected
    assert saved == []


def test_normal_fallback_font_uses_medium_weight(font_environment, monkeypatch):
    app = font_environment
    original = QFont(app.font())
    original.setWeight(QFont.Weight.Normal)
    app.setFont(original)
    monkeypatch.setattr(fonts, "_register_bundled_fonts", lambda: set())
    monkeypatch.setattr(fonts, "_available_families", lambda bundled: [])

    assert fonts.apply_app_font() is None
    assert app.font().weight() == QFont.Weight.Medium
    assert app.font().styleHint() == QFont.StyleHint.SansSerif


def test_session_titles_use_application_font_chain(font_environment, qtbot):
    app = font_environment
    fonts.apply_app_font()
    panel = SessionPanel()
    qtbot.addWidget(panel)

    # Simulate a Fluent/QSS font override on the list. The delegate must keep
    # the configured UI fallback families while preserving its navigation size.
    overridden = QFont("Times New Roman")
    overridden.setPixelSize(18)
    panel._list.setFont(overridden)
    item = QListWidgetItem("解释截图")
    panel._list.addItem(item)
    option = QStyleOptionViewItem()
    panel._list.itemDelegate().initStyleOption(
        option, panel._list.indexFromItem(item)
    )

    assert option.font.families() == app.font().families()
    assert option.font.pixelSize() == 18
    assert panel._pivot.font().families() == app.font().families()
    assert panel.findChild(QLabel, "panelTitle").font().families() == app.font().families()


def test_available_families_keep_explicit_fallback_order(monkeypatch):
    monkeypatch.setattr(QFontDatabase, "families", lambda: ["Microsoft YaHei UI", "Segoe UI"])
    assert fonts._available_families({"MiSans"}) == ["Segoe UI", "Microsoft YaHei UI", "MiSans"]


def test_chat_uses_actual_chinese_glyph_fallback(font_environment, qtbot):
    if not {"Segoe UI", "Microsoft YaHei UI"}.issubset(QFontDatabase.families()):
        pytest.skip("Windows system fonts are unavailable")

    fonts.apply_app_font()
    font_environment.setStyleSheet(style.apply_theme("almond"))
    widget = _MessageText(False)
    qtbot.addWidget(widget)
    widget.ensurePolished()
    assert widget.document().defaultFont().families()[:2] == ["Segoe UI", "Microsoft YaHei UI"]

    layout = QTextLayout("Nemo 渲染缩放", widget.document().defaultFont())
    layout.beginLayout()
    layout.createLine().setLineWidth(500)
    layout.endLayout()
    glyph_families = {run.rawFont().familyName() for run in layout.glyphRuns()}
    assert glyph_families == {"Segoe UI", "Microsoft YaHei UI"}


def test_note_surfaces_inherit_application_font(font_environment, qtbot):
    fonts.apply_app_font()
    preview = MarkdownPreview()
    markdown = MarkdownEditor()
    sticky = StickyEditor()
    for widget in (preview, markdown, sticky):
        qtbot.addWidget(widget)

    preview.set_content("中文 English")
    markdown.setPlainText("中文 English")
    sticky.load_content('中文 English <span style="font-family: serif">Custom</span>')
    assert "Segoe UI" not in _SIMPLE_CSS
    for editor in (preview._tb, markdown, sticky):
        document = editor.document()
        assert document.defaultFont().families() == font_environment.font().families()
        assert document.defaultFont().hintingPreference() == _EXPECTED_HINTING
        if QFontDatabase.styles("Segoe UI Variable Text"):
            ranges = document.begin().layout().formats()
            latin = [item for item in ranges if item.format.fontFamilies() == ["Segoe UI Variable Text"]]
            assert [(item.start, item.length) for item in latin] == [(3, 7)]
    assert 'font-family:\'serif\'' in sticky.toHtml()
