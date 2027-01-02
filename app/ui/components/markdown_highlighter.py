"""Syntax highlighting for the native Markdown editor."""

from __future__ import annotations

import re

from PyQt6.QtGui import QColor, QFont, QTextCharFormat, QTextDocument

from app.ui.fonts import LatinTextHighlighter


class MarkdownHighlighter(LatinTextHighlighter):
    """Apply lightweight Markdown formats while preserving the document text."""

    _NORMAL_BLOCK = 0
    _FENCED_BLOCK = 1

    def __init__(self, document: QTextDocument, palette: dict | None = None) -> None:
        super().__init__(document)
        self._palette = palette or {}
        self._default_text_color: str | None = None
        self._default_format = QTextCharFormat()
        self._rules: list[tuple[re.Pattern[str], QTextCharFormat]] = []
        self._setext_rules: list[tuple[re.Pattern[str], QTextCharFormat]] = []
        self._fenced_format = QTextCharFormat()
        self._rebuild_rules()

    def set_palette(self, palette: dict) -> None:
        self._palette = palette
        self._rebuild_rules()
        self.rehighlight()

    def set_default_text_color(self, color: str) -> None:
        if color == self._default_text_color:
            return
        self._default_text_color = color
        self._default_format = QTextCharFormat()
        self._default_format.setForeground(QColor(color))
        self._rebuild_rules()
        self.rehighlight()

    def _format(
        self,
        *,
        color: str | None = None,
        background: str | None = None,
        bold: bool = False,
        italic: bool = False,
        size: float | None = None,
        underline: bool = False,
    ) -> QTextCharFormat:
        result = QTextCharFormat()
        foreground = color or self._default_text_color
        if foreground:
            result.setForeground(QColor(foreground))
        if background:
            result.setBackground(QColor(background))
        if bold:
            result.setFontWeight(QFont.Weight.Bold)
        if italic:
            result.setFontItalic(True)
        if size is not None:
            result.setFontPointSize(size)
        if underline:
            result.setFontUnderline(True)
        return result

    @staticmethod
    def _foreground(palette: dict, key: str, fallback: str) -> str:
        value = palette.get(key, fallback)
        return value if isinstance(value, str) else value[0]

    @staticmethod
    def _pair(
        palette: dict,
        key: str,
        foreground: str,
        background: str,
    ) -> tuple[str, str]:
        value = palette.get(key, (foreground, background))
        if isinstance(value, str):
            return value, background
        return value[0], value[1]

    def _add_rule(self, expression: str, **format_options) -> None:
        self._rules.append((re.compile(expression), self._format(**format_options)))

    def _rebuild_rules(self) -> None:
        self._rules = []
        palette = self._palette
        heading = self._foreground(palette, "heading", "#1a1a2e")
        bold_italic = self._foreground(palette, "bold_italic", "#111111")
        italic = self._foreground(palette, "italic", "#444444")
        link = self._foreground(palette, "link", "#185FA5")
        list_color = self._foreground(palette, "list", "#BA7517")
        escape = self._foreground(palette, "escape", "#c0392b")

        self._add_rule(r"^# .+", color=heading, bold=True, size=18)
        self._add_rule(r"^## .+", color=heading, bold=True, size=16)
        self._add_rule(r"^### .+", color=heading, bold=True, size=14)
        self._add_rule(r"^#{4} .+", color=heading, bold=True, size=13)
        self._add_rule(r"^#{5} .+", color=heading, bold=True)
        self._add_rule(r"^#{6} .+", color=heading, bold=True)
        self._setext_rules = [
            (re.compile(r"^={2,}\s*$"), self._format(color=heading, bold=True)),
            (re.compile(r"^-{2,}\s*$"), self._format(color=heading, bold=True)),
        ]

        self._add_rule(r"\*{3}[^*\n]+\*{3}", color=bold_italic, bold=True, italic=True)
        self._add_rule(r"_{3}[^_\n]+_{3}", color=bold_italic, bold=True, italic=True)
        self._add_rule(r"\*\*_[^_\n]+_\*\*", color=bold_italic, bold=True, italic=True)
        self._add_rule(r"__\*[^*\n]+\*__", color=bold_italic, bold=True, italic=True)
        self._add_rule(r"\*\*[^*\n]+\*\*")
        self._add_rule(r"__[^_\n]+__")
        self._add_rule(r"\*[^*\n]+\*", color=italic, italic=True)
        self._add_rule(r"_[^_\n]+_", color=italic, italic=True)

        image_color, image_background = self._pair(
            palette, "image", "#c77700", "#FFF8E1"
        )
        self._add_rule(
            r"!\[[^\]]*\]\([^\)]*\)",
            color=image_color,
            background=image_background,
        )
        self._add_rule(r"\[([^\]]+)\]\([^\)]+\)", color=link, underline=True)
        self._add_rule(r"<(?:https?|ftp|mailto):[^>]+>", color=link, underline=True)
        self._add_rule(
            r"<[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}>",
            color=link,
            underline=True,
        )

        wiki_color, wiki_background = self._pair(
            palette, "wiki", "#534AB7", "#EEEDFE"
        )
        self._add_rule(r"\[\[[^\]]+\]\]", color=wiki_color, background=wiki_background)

        code_color, code_background = self._pair(
            palette, "code", "#1D9E75", "#F0FFF8"
        )
        self._add_rule(r"\x60\x60[^\x60\n]+\x60\x60", color=code_color, background=code_background)
        self._add_rule(r"\x60[^\x60\n]+\x60", color=code_color, background=code_background)

        quote_color, quote_background = self._pair(
            palette, "quote", "#888", "#FAFAFA"
        )
        self._add_rule(
            r"^>>+.*",
            color=quote_color,
            background=quote_background,
            italic=True,
        )
        self._add_rule(
            r"^>.*",
            color=quote_color,
            background=quote_background,
            italic=True,
        )
        self._add_rule(r"^(\s*)[-*+] ", color=list_color, bold=True)
        self._add_rule(r"^(\s*)\d+[.)]\s", color=list_color, bold=True)

        code_block_color, code_block_background = self._pair(
            palette, "code_block", "#888", "#F5F5F5"
        )
        self._fenced_format = self._format(
            color=code_block_color,
            background=code_block_background,
        )

        self._add_rule(r"^\s*(\*{3,}|-{3,}|_{3,})\s*$", color="#bbb")
        self._add_rule(r"</?[A-Za-z][A-Za-z0-9]*(?:\s[^>]*)?>", color="#9b59b6")
        self._add_rule(r"\\[\\\x60*_{}\[\]<>()+\-.!|#]", color=escape, bold=True)
        self._add_rule(r"  +$", background="#D6EAF8", underline=True)
        self._add_rule(r"^---\s*$", color="#aaa")

    def highlightBlock(self, text: str) -> None:
        if self._default_text_color and text:
            self.setFormat(0, len(text), self._default_format)

        if text.strip().startswith("\x60\x60\x60"):
            entering = self.previousBlockState() != self._FENCED_BLOCK
            self.setFormat(0, len(text), self._fenced_format)
            self.setCurrentBlockState(
                self._FENCED_BLOCK if entering else self._NORMAL_BLOCK
            )
            return

        if self.previousBlockState() == self._FENCED_BLOCK:
            self.setFormat(0, len(text), self._fenced_format)
            self.setCurrentBlockState(self._FENCED_BLOCK)
            return

        self.setCurrentBlockState(self._NORMAL_BLOCK)
        for expression, text_format in self._setext_rules:
            if expression.match(text):
                self.setFormat(0, len(text), text_format)
                return

        for expression, text_format in self._rules:
            for match in expression.finditer(text):
                self.setFormat(match.start(), match.end() - match.start(), text_format)

        super().highlightBlock(text)
