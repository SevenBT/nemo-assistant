from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QTextDocument

from app.content.wiki_links import parse_wiki_links, resolve_link
from app.ui.components.find_replace_dialog import FindReplaceDialog
from app.ui.components.markdown_editor import MarkdownEditor
from app.ui.components.markdown_highlighter import MarkdownHighlighter


def test_wiki_link_parser_preserves_target_heading_alias_and_range():
    text = "Open [[ideas/plan#Next step|the plan]] now."

    links = parse_wiki_links(text)
    assert len(links) == 1
    link = links[0]
    assert link.target == "ideas/plan"
    assert link.heading == "Next step"
    assert link.alias == "the plan"
    assert text[link.start:link.end] == "[[ideas/plan#Next step|the plan]]"


def test_wiki_link_resolution_prefers_direct_paths_and_supports_case_insensitive_names(
    tmp_path: Path,
):
    notes = tmp_path / "notes"
    direct = notes / "nested" / "Plan.md"
    direct.parent.mkdir(parents=True)
    direct.write_text("# Plan", encoding="utf-8")

    assert resolve_link("nested/Plan", notes) == direct
    assert resolve_link("plan", notes) == direct


def test_find_replace_dialog_emits_current_options(qtbot):
    dialog = FindReplaceDialog()
    qtbot.addWidget(dialog)
    emitted = []
    dialog.find_next_requested.connect(lambda *values: emitted.append(values))

    dialog._find_input.setText("term")
    dialog._case_cb.setChecked(True)
    dialog._whole_cb.setChecked(True)
    dialog._regex_cb.setChecked(True)
    dialog._emit_find_next()

    assert emitted == [("term", True, True, True)]


def test_markdown_highlighter_formats_heading_and_inline_code(qtbot):
    document = QTextDocument()
    highlighter = MarkdownHighlighter(document)
    document.setPlainText("# Heading\nUse \x60code\x60")
    highlighter.rehighlight()

    heading_formats = document.firstBlock().layout().formats()
    code_formats = document.lastBlock().layout().formats()
    assert any(item.format.fontWeight() >= 700 for item in heading_formats)
    assert any(
        item.format.background().style() != Qt.BrushStyle.NoBrush
        for item in code_formats
    )


def test_markdown_editor_keeps_selection_commands_and_replace_all(qtbot):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.setPlainText("one one")

    cursor = editor.textCursor()
    cursor.select(cursor.SelectionType.WordUnderCursor)
    editor.setTextCursor(cursor)
    editor._wrap_selection("**", "**")
    assert editor.toPlainText() == "**one** one"

    editor._replace_all("one", "two", True, False, False)
    assert editor.toPlainText() == "**two** two"
