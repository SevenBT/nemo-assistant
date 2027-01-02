"""Native Markdown editor with syntax highlighting and note helpers."""

from __future__ import annotations

import html
import re
import shutil
import uuid
from pathlib import Path

from PyQt6.QtCore import QEvent, QRegularExpression, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QImage,
    QKeySequence,
    QPalette,
    QTextCursor,
    QTextDocument,
    QTextFormat,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QInputDialog,
    QMenu,
    QPlainTextEdit,
    QTextEdit,
)

from app.content.wiki_links import parse_wiki_links
from app.i18n import t
from app.ui.components.markdown_highlighter import MarkdownHighlighter


_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}
_TRIPLE_BACKTICK = "\x60\x60\x60"


class MarkdownEditor(QPlainTextEdit):
    """A native editor for Markdown notes."""

    wiki_link_activated = pyqtSignal(str)

    def __init__(self, images_dir: Path | None = None, parent=None):
        super().__init__(parent)
        self._images_dir = images_dir
        self._image_reference_prefix = "images"
        self._find_replace_dialog = None
        self.setPlaceholderText(t("md.placeholder"))
        self.setAcceptDrops(True)

        self._highlighter = MarkdownHighlighter(self.document())
        try:
            from app.ui.style import get_text_color

            self._highlighter.set_default_text_color(get_text_color())
        except Exception:
            pass

        self.cursorPositionChanged.connect(self._highlight_current_line)
        self._highlight_current_line()

    def set_images_dir(self, path: Path, relative_prefix: str = "images") -> None:
        self._images_dir = path
        self._image_reference_prefix = relative_prefix.strip("/") or "images"

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.PaletteChange:
            self._update_highlighter_palette()
        super().changeEvent(event)

    def _update_highlighter_palette(self) -> None:
        try:
            from app.ui.style import _current_dark_mode, get_text_color

            dark_mode = _current_dark_mode
            text_color = get_text_color()
        except Exception:
            dark_mode = self.palette().window().color().lightness() < 128
            text_color = "#E8E0D6" if dark_mode else "#1E293B"

        if dark_mode:
            palette = {
                "heading": "#E5E7EB",
                "bold_italic": "#F3F4F6",
                "italic": "#D1D5DB",
                "link": "#60A5FA",
                "list": "#60A5FA",
                "escape": "#EF4444",
                "image": ("#FBBF24", "#3B2E00"),
                "wiki": ("#A78BFA", "#2D2250"),
                "code": ("#34D399", "#1A2E28"),
                "quote": ("#9CA3AF", "#2A2A2A"),
                "code_block": ("#9CA3AF", "#1F2937"),
            }
        else:
            palette = {
                "heading": "#1a1a2e",
                "bold_italic": "#111111",
                "italic": "#444444",
                "link": "#185FA5",
                "list": "#BA7517",
                "escape": "#c0392b",
                "image": ("#c77700", "#FFF8E1"),
                "wiki": ("#534AB7", "#EEEDFE"),
                "code": ("#1D9E75", "#F0FFF8"),
                "quote": ("#888", "#FAFAFA"),
                "code_block": ("#888", "#F5F5F5"),
            }

        self._highlighter.set_default_text_color(text_color)
        self._highlighter.set_palette(palette)

    def _highlight_current_line(self) -> None:
        selection = QTextEdit.ExtraSelection()
        try:
            from app.ui.style import _current_dark_mode

            dark_mode = _current_dark_mode
        except Exception:
            dark_mode = self.palette().color(QPalette.ColorRole.Base).lightness() < 128

        background = QColor(255, 255, 255, 20) if dark_mode else QColor(0, 0, 0, 14)
        selection.format.setBackground(background)
        selection.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
        selection.cursor = self.textCursor()
        selection.cursor.clearSelection()
        self.setExtraSelections([selection])

    def _apply_text_color(self) -> None:
        try:
            from app.ui.style import get_text_color

            text_color = get_text_color()
        except Exception:
            text_color = "#000000"

        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Text, QColor(text_color))
        self.setPalette(palette)
        self._highlighter.set_default_text_color(text_color)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self._apply_text_color()

    def mousePressEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            position = self.cursorForPosition(event.pos()).position()
            for link in parse_wiki_links(self.toPlainText()):
                if link.start <= position <= link.end:
                    self.wiki_link_activated.emit(link.target)
                    return
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        modifiers = event.modifiers()
        control = Qt.KeyboardModifier.ControlModifier
        shift = Qt.KeyboardModifier.ShiftModifier

        if modifiers == control:
            shortcuts = {
                Qt.Key.Key_B: ("**", "**", t("md.text.bold")),
                Qt.Key.Key_I: ("*", "*", t("md.text.italic")),
                Qt.Key.Key_QuoteLeft: ("\x60", "\x60", t("md.text.code")),
            }
            if key in shortcuts:
                prefix, suffix, placeholder = shortcuts[key]
                self._wrap_selection(prefix, suffix, placeholder)
                return
            if key == Qt.Key.Key_K:
                self._insert_link()
                return
            if key in (Qt.Key.Key_F, Qt.Key.Key_H):
                self._open_find_replace()
                return
            if key == Qt.Key.Key_Y:
                self.redo()
                return
            if key == Qt.Key.Key_V:
                image = QApplication.clipboard().image()
                if image and not image.isNull():
                    self._paste_image(image)
                    return

        if modifiers == (control | shift) and key == Qt.Key.Key_V:
            self._paste_plain_text()
            return

        if key == Qt.Key.Key_Tab and modifiers == Qt.KeyboardModifier.NoModifier:
            if self._indent_list(indent=True):
                return
            self.textCursor().insertText("    ")
            return

        if key == Qt.Key.Key_Backtab and self._indent_list(indent=False):
            return

        super().keyPressEvent(event)

    def insertFromMimeData(self, source) -> None:
        if source.hasImage():
            super().insertFromMimeData(source)
            return

        if source.hasText():
            plain_text = source.text()
            if plain_text.strip():
                self.textCursor().insertText(plain_text)
                return

        if source.hasHtml():
            converted = re.sub(r"<br\s*/?>", "\n", source.html(), flags=re.IGNORECASE)
            converted = re.sub(
                r"</(?:p|div|h[1-6]|li|tr|blockquote|pre)>",
                "\n",
                converted,
                flags=re.IGNORECASE,
            )
            converted = re.sub(r"<[^>]+>", "", converted)
            converted = html.unescape(converted)
            converted = re.sub(r"\n{3,}", "\n\n", converted).strip()
            if converted:
                self.textCursor().insertText(converted)
                return

        super().insertFromMimeData(source)

    def dragEnterEvent(self, event) -> None:
        mime_data = event.mimeData()
        if mime_data.hasUrls():
            for url in mime_data.urls():
                if (
                    url.isLocalFile()
                    and Path(url.toLocalFile()).suffix.lower() in _IMAGE_EXTENSIONS
                ):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        mime_data = event.mimeData()
        if mime_data.hasUrls() and self._images_dir:
            for url in mime_data.urls():
                if not url.isLocalFile():
                    continue
                file_path = Path(url.toLocalFile())
                if file_path.suffix.lower() in _IMAGE_EXTENSIONS:
                    self._drop_image_file(file_path)
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def _paste_image(self, image: QImage) -> None:
        if not self._images_dir:
            return
        self._images_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{uuid.uuid4().hex}.png"
        image.save(str(self._images_dir / filename), "PNG")
        reference = f"{self._image_reference_prefix}/{filename}"
        self.textCursor().insertText(f"![{t('md.text.image')}]({reference})")

    def _drop_image_file(self, file_path: Path) -> None:
        if not self._images_dir:
            return
        self._images_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{uuid.uuid4().hex}{file_path.suffix}"
        shutil.copy2(str(file_path), str(self._images_dir / filename))
        reference = f"{self._image_reference_prefix}/{filename}"
        self.textCursor().insertText(f"![{file_path.stem}]({reference})")

    def _open_find_replace(self) -> None:
        from app.ui.components.find_replace_dialog import FindReplaceDialog

        if self._find_replace_dialog is None:
            self._find_replace_dialog = FindReplaceDialog(self)
            self._find_replace_dialog.find_next_requested.connect(self._find_next)
            self._find_replace_dialog.replace_requested.connect(self._replace)
            self._find_replace_dialog.replace_all_requested.connect(self._replace_all)

        cursor = self.textCursor()
        if cursor.hasSelection():
            self._find_replace_dialog.set_initial_text(cursor.selectedText())
        self._find_replace_dialog.show()
        self._find_replace_dialog.raise_()

    @staticmethod
    def _find_flags(case_sensitive: bool, whole_word: bool) -> QTextDocument.FindFlag:
        flags = QTextDocument.FindFlag(0)
        if case_sensitive:
            flags |= QTextDocument.FindFlag.FindCaseSensitively
        if whole_word:
            flags |= QTextDocument.FindFlag.FindWholeWords
        return flags

    @staticmethod
    def _regular_expression(query: str, case_sensitive: bool) -> QRegularExpression:
        options = QRegularExpression.PatternOption.NoPatternOption
        if not case_sensitive:
            options |= QRegularExpression.PatternOption.CaseInsensitiveOption
        return QRegularExpression(query, options)

    def _find_next(
        self,
        query: str,
        case_sensitive: bool,
        whole_word: bool,
        use_regex: bool,
    ):
        flags = self._find_flags(case_sensitive, whole_word)
        pattern = self._regular_expression(query, case_sensitive) if use_regex else query
        if self.find(pattern, flags):
            return True

        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        self.setTextCursor(cursor)
        pattern = self._regular_expression(query, case_sensitive) if use_regex else query
        return self.find(pattern, flags)

    def _replace(
        self,
        query: str,
        replacement: str,
        case_sensitive: bool,
        whole_word: bool,
        use_regex: bool,
    ) -> None:
        cursor = self.textCursor()
        if not cursor.hasSelection():
            self._find_next(query, case_sensitive, whole_word, use_regex)
            return

        selected = cursor.selectedText()
        if use_regex:
            regex_flags = 0 if case_sensitive else re.IGNORECASE
            matches = re.fullmatch(query, selected, flags=regex_flags)
        elif case_sensitive:
            matches = selected == query
        else:
            matches = selected.lower() == query.lower()

        if matches:
            cursor.insertText(replacement)
        self._find_next(query, case_sensitive, whole_word, use_regex)

    def _replace_all(
        self,
        query: str,
        replacement: str,
        case_sensitive: bool,
        whole_word: bool,
        use_regex: bool,
    ) -> None:
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        self.setTextCursor(cursor)

        replacements = 0
        while self._find_next(query, case_sensitive, whole_word, use_regex):
            self.textCursor().insertText(replacement)
            replacements += 1
            if replacements > 10000:
                break

    def contextMenuEvent(self, event) -> None:
        if not self.textCursor().hasSelection():
            self.setTextCursor(self.cursorForPosition(event.pos()))

        menu = QMenu(self)
        menu.setObjectName("markdownContextMenu")
        from app.ui.style import get_current_theme, menu_stylesheet

        menu.setStyleSheet(menu_stylesheet(get_current_theme()))
        menu.addAction(t("md.menu.insertLink")).triggered.connect(self._insert_link)
        menu.addSeparator()

        format_menu = menu.addMenu(t("md.menu.textFormat"))
        inline_actions = (
            ("md.menu.bold", "**", "**", "md.text.bold"),
            ("md.menu.italic", "*", "*", "md.text.italic"),
            ("md.menu.strike", "~~", "~~", "md.text.strike"),
            ("md.menu.highlight", "==", "==", "md.text.highlight"),
            ("md.menu.code", "\x60", "\x60", "md.text.code"),
            ("md.menu.math", "$", "$", "md.text.formula"),
            ("md.menu.comment", "<!-- ", " -->", "md.text.comment"),
        )
        for label_key, prefix, suffix, placeholder_key in inline_actions:
            format_menu.addAction(t(label_key)).triggered.connect(
                lambda prefix=prefix, suffix=suffix, placeholder_key=placeholder_key:
                self._wrap_selection(prefix, suffix, t(placeholder_key))
            )
        format_menu.addSeparator()
        format_menu.addAction(t("md.menu.clearFormat")).triggered.connect(
            self._clear_inline_format
        )

        paragraph_menu = menu.addMenu(t("md.menu.paragraph"))
        paragraph_actions = (
            ("md.menu.bulletList", lambda: self._set_line_prefix("- ")),
            ("md.menu.numberedList", lambda: self._set_line_prefix("1. ")),
            ("md.menu.taskList", lambda: self._set_line_prefix("- [ ] ")),
        )
        for label_key, callback in paragraph_actions:
            paragraph_menu.addAction(t(label_key)).triggered.connect(callback)
        paragraph_menu.addSeparator()
        for level in range(1, 7):
            paragraph_menu.addAction(t(f"md.menu.h{level}")).triggered.connect(
                lambda level=level: self._set_heading(level)
            )
        paragraph_menu.addAction(t("md.menu.body")).triggered.connect(
            self._clear_block_prefix
        )
        paragraph_menu.addAction(t("md.menu.quote")).triggered.connect(
            lambda: self._set_line_prefix("> ")
        )

        insert_menu = menu.addMenu(t("md.menu.insert"))
        insert_menu.addAction(t("md.menu.image")).triggered.connect(self._insert_image)
        insert_menu.addAction(t("md.menu.table")).triggered.connect(self._insert_table)
        insert_menu.addAction(t("md.menu.callout")).triggered.connect(self._insert_callout)
        insert_menu.addAction(t("md.menu.hr")).triggered.connect(self._insert_hr)
        insert_menu.addAction(t("md.menu.codeBlock")).triggered.connect(
            self._insert_code_block
        )
        insert_menu.addAction(t("md.menu.mathBlock")).triggered.connect(
            self._insert_math_block
        )

        menu.addSeparator()
        cut_action = menu.addAction(t("edit.cut"))
        cut_action.setShortcut(QKeySequence.StandardKey.Cut)
        cut_action.triggered.connect(self.cut)
        copy_action = menu.addAction(t("edit.copy"))
        copy_action.setShortcut(QKeySequence.StandardKey.Copy)
        copy_action.triggered.connect(self.copy)
        paste_action = menu.addAction(t("edit.paste"))
        paste_action.setShortcut(QKeySequence.StandardKey.Paste)
        paste_action.triggered.connect(self.paste)

        clipboard = QApplication.clipboard()
        clipboard_image = clipboard.image()
        if clipboard_image and not clipboard_image.isNull():
            menu.addAction(t("md.menu.pasteImage")).triggered.connect(
                lambda: self._paste_image(clipboard_image)
            )

        paste_plain_action = menu.addAction(t("md.menu.pastePlain"))
        paste_plain_action.setShortcut(QKeySequence("Ctrl+Shift+V"))
        paste_plain_action.triggered.connect(self._paste_plain_text)
        menu.addSeparator()
        select_all_action = menu.addAction(t("edit.selectAll"))
        select_all_action.setShortcut(QKeySequence.StandardKey.SelectAll)
        select_all_action.triggered.connect(self.selectAll)
        menu.addSeparator()
        menu.addAction(t("md.menu.findReplace")).triggered.connect(
            self._open_find_replace
        )

        has_selection = self.textCursor().hasSelection()
        cut_action.setEnabled(has_selection)
        copy_action.setEnabled(has_selection)
        has_clipboard_text = bool(clipboard.text())
        paste_action.setEnabled(has_clipboard_text)
        paste_plain_action.setEnabled(has_clipboard_text)
        menu.exec(event.globalPos())

    def _wrap_selection(self, prefix: str, suffix: str, placeholder: str = "") -> None:
        cursor = self.textCursor()
        selected = cursor.selectedText()
        replacement = selected or placeholder
        cursor.insertText(f"{prefix}{replacement}{suffix}")
        if not selected and placeholder:
            end_position = cursor.position()
            cursor.setPosition(end_position - len(suffix) - len(placeholder))
            cursor.setPosition(
                end_position - len(suffix),
                QTextCursor.MoveMode.KeepAnchor,
            )
            self.setTextCursor(cursor)

    def _clear_inline_format(self) -> None:
        cursor = self.textCursor()
        if not cursor.hasSelection():
            return
        content = cursor.selectedText()
        for pattern, replacement in (
            (r"\*\*(.+?)\*\*", r"\1"),
            (r"\*(.+?)\*", r"\1"),
            (r"~~(.+?)~~", r"\1"),
            (r"==(.+?)==", r"\1"),
            (r"\x60(.+?)\x60", r"\1"),
            (r"\$(.+?)\$", r"\1"),
            (r"<!--\s*(.+?)\s*-->", r"\1"),
        ):
            content = re.sub(pattern, replacement, content)
        cursor.insertText(content)

    def _current_line_text(self) -> str:
        cursor = self.textCursor()
        cursor.select(QTextCursor.SelectionType.LineUnderCursor)
        return cursor.selectedText()

    def _set_line_prefix(self, prefix: str) -> None:
        cursor = self.textCursor()
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        cursor.setPosition(start)
        cursor.movePosition(QTextCursor.MoveOperation.StartOfLine)
        block_start = cursor.position()
        cursor.setPosition(end)
        cursor.movePosition(QTextCursor.MoveOperation.EndOfLine)
        block_end = cursor.position()
        cursor.setPosition(block_start)
        cursor.setPosition(block_end, QTextCursor.MoveMode.KeepAnchor)

        lines = cursor.selectedText().split("\u2029")
        cleaned_lines = [
            prefix
            + re.sub(
                r"^(#{1,6}\s+|[-*+]\s+(\[[ x]\]\s+)?|\d+\.\s+|>\s+)",
                "",
                line,
            )
            for line in lines
        ]
        cursor.insertText("\u2029".join(cleaned_lines))

    def _set_heading(self, level: int) -> None:
        self._set_line_prefix("#" * level + " ")

    def _clear_block_prefix(self) -> None:
        cursor = self.textCursor()
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        cursor.setPosition(start)
        cursor.movePosition(QTextCursor.MoveOperation.StartOfLine)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        cursor.movePosition(QTextCursor.MoveOperation.EndOfLine, QTextCursor.MoveMode.KeepAnchor)
        lines = cursor.selectedText().split("\u2029")
        cursor.insertText(
            "\u2029".join(
                re.sub(
                    r"^(#{1,6}\s+|[-*+]\s+(\[[ x]\]\s+)?|\d+\.\s+|>\s+)",
                    "",
                    line,
                )
                for line in lines
            )
        )

    def _indent_list(self, indent: bool) -> bool:
        if not re.match(r"^(\s*)([-*+]|\d+\.)\s", self._current_line_text()):
            return False
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.StartOfLine)
        cursor.movePosition(QTextCursor.MoveOperation.EndOfLine, QTextCursor.MoveMode.KeepAnchor)
        line = cursor.selectedText()
        if indent:
            cursor.insertText("    " + line)
        elif line.startswith("    "):
            cursor.insertText(line[4:])
        elif line.startswith("  "):
            cursor.insertText(line[2:])
        return True

    def _insert_link(self) -> None:
        saved_cursor = self.textCursor()
        selected = saved_cursor.selectedText()
        label, accepted = QInputDialog.getText(
            self,
            t("md.link.title"),
            t("md.link.textLabel"),
            text=selected or "",
        )
        if not accepted:
            return
        url, accepted = QInputDialog.getText(
            self,
            t("md.link.title"),
            t("md.link.urlLabel"),
        )
        if not accepted:
            return
        self.setTextCursor(saved_cursor)
        self.textCursor().insertText(f"[{label}]({url})")

    def _insert_image(self) -> None:
        if not self._images_dir:
            return
        saved_cursor = self.textCursor()
        path, _ = QFileDialog.getOpenFileName(
            self,
            t("md.image.title"),
            "",
            t("md.image.filter"),
        )
        if not path:
            return
        self.setTextCursor(saved_cursor)
        self._images_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{uuid.uuid4().hex}{Path(path).suffix}"
        shutil.copy2(path, self._images_dir / filename)
        reference = f"{self._image_reference_prefix}/{filename}"
        self.textCursor().insertText(f"![{t('md.text.image')}]({reference})")

    def _insert_table(self) -> None:
        self._insert_block(t("md.text.table"))

    def _insert_callout(self) -> None:
        self._insert_block(t("md.text.callout"))

    def _insert_hr(self) -> None:
        self._insert_block("---")

    def _insert_code_block(self) -> None:
        saved_cursor = self.textCursor()
        language, accepted = QInputDialog.getText(
            self,
            t("md.codeBlock.title"),
            t("md.codeBlock.label"),
        )
        if not accepted:
            return
        self.setTextCursor(saved_cursor)
        self._insert_block(f"{_TRIPLE_BACKTICK}{language}\n\n{_TRIPLE_BACKTICK}")
        cursor = self.textCursor()
        cursor.setPosition(cursor.position() - 4)
        self.setTextCursor(cursor)

    def _insert_math_block(self) -> None:
        self._insert_block("$$\n\n$$")
        cursor = self.textCursor()
        cursor.setPosition(cursor.position() - 3)
        self.setTextCursor(cursor)

    def _insert_block(self, text: str) -> None:
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.StartOfLine, QTextCursor.MoveMode.KeepAnchor)
        before_cursor = cursor.selectedText()
        cursor = self.textCursor()
        prefix = "\n\n" if before_cursor.strip() else ""
        cursor.insertText(f"{prefix}{text}\n")

    def _paste_plain_text(self) -> None:
        mime_data = QApplication.clipboard().mimeData()
        if mime_data.hasText():
            self.textCursor().insertText(mime_data.text())
