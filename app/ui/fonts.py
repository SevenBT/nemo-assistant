"""
应用字体加载。

启动时扫描 assets/fonts/ 下的字体文件并注册到 QFontDatabase，
然后为全局应用字体配置首选字体和字形回退顺序。

字体文件随应用打包（onefile 下由 PyInstaller 解压到 _MEIPASS），
若字体文件缺失则回退到系统已安装的同名字体或微软雅黑，不会报错。

Application font loading: register bundled fonts from assets/fonts/,
then set the global UI font to the preferred family with a fallback chain.
"""

import logging
import sys

from PyQt6.QtCore import QRegularExpression
from PyQt6.QtGui import QFont, QFontDatabase, QSyntaxHighlighter, QTextCharFormat, QTextFormat
from PyQt6.QtWidgets import QApplication

from app.config.config import ASSETS_DIR

logger = logging.getLogger(__name__)

FONTS_DIR = ASSETS_DIR / "fonts"

# Segoe UI covers Latin text. An explicit CJK fallback keeps Windows Qt
# from substituting SimSun for Chinese glyphs in mixed-language text.
PREFERRED_FAMILIES = [
    "Segoe UI",
    "Microsoft YaHei UI",
    "Microsoft YaHei",
    "MiSans",
]

_FONT_SUFFIXES = {".ttf", ".otf", ".ttc"}


class LatinTextHighlighter(QSyntaxHighlighter):
    """Apply a medium Latin weight without changing the document's formatting."""

    _LATIN = QRegularExpression(r"(?:\p{Latin}\p{M}*)+")

    def __init__(self, document):
        super().__init__(document)
        self._latin_format = QTextCharFormat()
        if (
            hasattr(QTextCharFormat, "setFontVariableAxes")
            and QFontDatabase.styles("Segoe UI Variable Text")
        ):
            self._latin_format.setFontFamilies(["Segoe UI Variable Text"])
            self._latin_format.setFontVariableAxes({
                QFont.Tag.fromString("wght"): float(QFont.Weight.Medium),
            })

    def highlightBlock(self, _text: str) -> None:
        if self._latin_format.isEmpty():
            return
        block = self.currentBlock()
        fragments = block.begin()
        while not fragments.atEnd():
            fragment = fragments.fragment()
            original = fragment.charFormat()
            if (
                original.fontWeight() <= QFont.Weight.Medium
                and not original.hasProperty(QTextFormat.Property.FontFamilies)
            ):
                start = fragment.position() - block.position()
                matches = self._LATIN.globalMatch(fragment.text())
                while matches.hasNext():
                    match = matches.next()
                    self._apply_latin_weight(
                        start + match.capturedStart(), start + match.capturedEnd()
                    )
            fragments += 1

    def _apply_latin_weight(self, start: int, end: int) -> None:
        while start < end:
            syntax_format = self.format(start)
            next_start = start + 1
            while next_start < end and self.format(next_start) == syntax_format:
                next_start += 1
            if syntax_format.fontWeight() <= QFont.Weight.Medium:
                syntax_format.merge(self._latin_format)
                self.setFormat(start, next_start - start, syntax_format)
            start = next_start


def _register_bundled_fonts() -> set[str]:
    """注册 assets/fonts/ 下所有字体文件，返回已注册的字体族名集合。"""
    registered: set[str] = set()
    if not FONTS_DIR.is_dir():
        return registered
    for path in FONTS_DIR.iterdir():
        if path.suffix.lower() not in _FONT_SUFFIXES:
            continue
        font_id = QFontDatabase.addApplicationFont(str(path))
        if font_id < 0:
            logger.warning("字体加载失败: %s", path.name)
            continue
        for fam in QFontDatabase.applicationFontFamilies(font_id):
            registered.add(fam)
            logger.info("已注册字体: %s (%s)", fam, path.name)
    return registered


def _available_families(bundled: set[str]) -> list[str]:
    """按优先级返回可用字体，供 Qt 为每个字形选择字体。"""
    available = bundled | set(QFontDatabase.families())
    return [family for family in PREFERRED_FAMILIES if family in available]


def apply_app_font() -> str | None:
    """注册打包字体并设置全局应用字体，返回最终采用的字体族名。"""
    app = QApplication.instance()
    if app is None:
        return None
    preferred = _available_families(_register_bundled_fonts())
    font = QFont(app.font())
    if preferred:
        font.setFamilies(preferred)
    if font.weight() < QFont.Weight.Medium:
        font.setWeight(QFont.Weight.Medium)
    # Make CJK fallback choose a UI sans family when a widget does not have
    # its own explicit font family (for example, delegate-painted list rows).
    font.setStyleHint(QFont.StyleHint.SansSerif)
    # At fractional Windows DPI, vertical hinting can break up fine CJK strokes.
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferOutline)
    hinting = QFont.HintingPreference
    font.setHintingPreference(
        hinting.PreferNoHinting if sys.platform == "win32" else hinting.PreferVerticalHinting
    )
    app.setFont(font)

    # Fluent widgets construct their own QFont from qconfig rather than using
    # the application family. Keep that fallback chain in sync without writing
    # a machine-specific font choice to the user's configuration. New QFonts
    # inherit the application's rendering preferences.
    from qfluentwidgets import qconfig
    families = list(dict.fromkeys(font.families() + qconfig.get(qconfig.fontFamilies)))
    qconfig.set(qconfig.fontFamilies, families, save=False)
    logger.info(
        "全局字体已设为: %s（字重 %d、%s、轮廓抗锯齿）",
        ", ".join(font.families()),
        font.weight(),
        font.hintingPreference().name,
    )
    return preferred[0] if preferred else None
