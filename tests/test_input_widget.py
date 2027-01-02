import math
import unittest

import pytest
from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtGui import QColor, QFont, QImage, QInputMethodEvent, QKeyEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget

from app import i18n
from app.config.config import cfg
from app.models.attachment import Attachment
from app.ui import style
from app.ui.input_widget import (
    InputWidget,
    _FONT_BUMP,
    _PANEL_RADIUS,
    _SEND_DIAMETER,
)
from qfluentwidgets import Theme

_app = QApplication.instance() or QApplication([])


def _host_composer(qtbot, width: int = 900, height: int = 600):
    host = QWidget()
    qtbot.addWidget(host)
    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    filler = QWidget(host)
    layout.addWidget(filler, 1)
    widget = InputWidget(host)
    layout.addWidget(widget)
    host.resize(width, height)
    host.show()
    qtbot.wait(20)
    return host, widget


def _contrast(foreground: str, background: str) -> float:
    return style._contrast_ratio(
        style._relative_luminance(QColor(foreground)),
        style._relative_luminance(QColor(background)),
    )


class InputWidgetEditModeTest(unittest.TestCase):
    def setUp(self):
        self.widget = InputWidget()

    def tearDown(self):
        self.widget.deleteLater()

    def test_begin_edit_routes_submit_to_edit_signal(self):
        normal = []
        edited = []
        self.widget.submitted.connect(normal.append)
        self.widget.edit_submitted.connect(edited.append)

        self.widget.begin_edit("original", [])
        self.widget.set_text("changed")
        self.widget._submit()

        self.assertEqual(normal, [])
        self.assertEqual(edited, ["changed"])
        self.assertFalse(self.widget.is_editing)

    def test_explicit_cancel_clears_edit_text_and_emits_request(self):
        requested = []
        self.widget.edit_cancel_requested.connect(lambda: requested.append(True))
        self.widget.begin_edit("original", [])

        self.widget.cancel_edit()

        self.assertEqual(requested, [True])
        self.assertEqual(self.widget._edit.toPlainText(), "")
        self.assertFalse(self.widget.is_editing)

    def test_explicit_cancel_restores_previous_draft_and_attachments(self):
        attachment = Attachment(
            file_path="draft.txt",
            file_name="draft.txt",
            file_type="text",
            file_size=5,
        )
        self.widget.set_text("draft")
        self.widget.add_pending_attachments([attachment])
        self.widget.begin_edit("original", [])

        self.widget.cancel_edit()

        self.assertEqual(self.widget._edit.toPlainText(), "draft")
        self.assertEqual(
            self.widget.take_pending_attachments(), [attachment]
        )
        self.assertFalse(self.widget.is_editing)

    def test_clearing_edit_draft_exits_edit_mode(self):
        requested = []
        self.widget.edit_cancel_requested.connect(lambda: requested.append(True))
        self.widget.begin_edit("original", [])

        self.widget._edit.clear()

        self.assertEqual(requested, [True])
        self.assertFalse(self.widget.is_editing)

    def test_finishing_edit_without_clear_keeps_pending_attachments(self):
        attachment = Attachment(
            file_path="screenshot.png",
            file_name="screenshot.png",
            file_type="image",
            file_size=1024,
        )
        self.widget.add_pending_attachments([attachment])
        self.widget.begin_edit("original", [])
        self.widget.add_pending_attachments([attachment])

        self.widget.end_edit(clear=False)

        self.assertEqual(self.widget.take_pending_attachments(), [attachment])

    def test_cancelling_state_blocks_submit_and_second_cancel(self):
        submitted = []
        cancelled = []
        self.widget.submitted.connect(submitted.append)
        self.widget.cancel_requested.connect(lambda: cancelled.append(True))
        self.widget.set_text("draft")
        self.widget.set_running(True)
        self.widget.set_cancelling(True)

        self.widget._submit()
        self.widget._on_button_clicked()

        self.assertEqual(submitted, [])
        self.assertEqual(cancelled, [])
        self.assertFalse(self.widget._btn.isEnabled())


def test_placeholder_localization_drops_shortcut_hint(qapp, monkeypatch, qtbot):
    monkeypatch.setattr(i18n, "_current_lang", "zh")
    zh = InputWidget()
    qtbot.addWidget(zh)
    assert zh._edit.placeholderText() == "输入消息…"
    assert "Enter" not in zh._edit.placeholderText()
    assert "Shift" not in zh._edit.placeholderText()

    monkeypatch.setattr(i18n, "_current_lang", "en")
    en = InputWidget()
    qtbot.addWidget(en)
    assert en._edit.placeholderText() == "Type a message…"
    assert "Enter" not in en._edit.placeholderText()
    assert "Shift" not in en._edit.placeholderText()


def test_composer_layout_keeps_content_width_and_reference_proportions(qapp, qtbot):
    host, widget = _host_composer(qtbot, 900, 600)
    panel = widget._panel
    edit = widget._edit
    attach = widget._attach_btn
    send = widget._btn

    assert panel.width() == 760
    assert panel.x() == (900 - 760) // 2
    assert 100 <= panel.height() <= 112
    assert 18 <= _PANEL_RADIUS <= 22
    assert 36 <= _SEND_DIAMETER <= 40
    assert panel.graphicsEffect() is None
    assert edit.graphicsEffect() is None

    panel_rect = panel.rect()
    edit_rect = edit.geometry()
    assert panel_rect.left() + 16 <= edit_rect.left() <= panel_rect.left() + 22
    assert edit_rect.top() >= 14
    assert attach.geometry().left() >= panel_rect.left()
    assert attach.geometry().bottom() < panel_rect.bottom()
    assert send.geometry().right() <= panel_rect.right()
    assert send.geometry().bottom() < panel_rect.bottom()
    assert attach.width() >= 36 and attach.height() >= 36
    assert send.width() >= 36 and send.height() >= 36

    # Empty state has no visible scrollbar.
    assert edit.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert edit.verticalScrollBar().maximum() == 0

    # Narrow window keeps both controls inside the rounded panel.
    host.resize(480, 500)
    qtbot.wait(20)
    assert widget.width() == 480
    panel_rect = panel.rect()
    assert panel.width() == 448
    assert panel.x() == 16
    assert attach.geometry().left() >= 0
    assert send.geometry().right() <= panel_rect.right()
    assert attach.isVisible() and send.isVisible()


def test_multiline_grows_smoothly_and_caps_before_inner_scroll(qapp, qtbot):
    host, widget = _host_composer(qtbot)
    edit = widget._edit
    panel = widget._panel
    base_height = panel.height()
    line_height = edit.fontMetrics().lineSpacing()

    widget.set_text("第一行")
    qtbot.wait(20)
    one_line = panel.height()
    assert one_line == base_height

    widget.set_text("第一行\n第二行\n第三行")
    qtbot.wait(20)
    three_lines = panel.height()
    assert three_lines > base_height
    assert three_lines - base_height <= math.ceil(line_height * 3) + 4
    assert edit.verticalScrollBar().maximum() == 0
    assert edit.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff

    widget.set_text("\n".join(f"第 {index} 行内容" for index in range(16)))
    qtbot.wait(20)
    max_height = panel.height()
    assert max_height > three_lines
    assert widget._btn.geometry().bottom() < panel.rect().bottom()
    assert widget._attach_btn.geometry().bottom() < panel.rect().bottom()
    assert edit.verticalScrollBar().maximum() > 0
    assert edit.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded

    edit.clear()
    qtbot.wait(20)
    assert panel.height() == base_height
    assert edit.verticalScrollBar().maximum() == 0
    assert edit.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff


def test_editor_font_follows_setting_with_reference_bump(qapp, qtbot):
    original = cfg.get(cfg.editorFontSize)
    widget = InputWidget()
    qtbot.addWidget(widget)
    try:
        assert widget._edit.font().pixelSize() == original + _FONT_BUMP
        assert widget._edit.document().defaultFont().pixelSize() == original + _FONT_BUMP
        cfg.set(cfg.editorFontSize, original + 1, save=False)
        qtbot.waitUntil(
            lambda: widget._edit.font().pixelSize() == original + 1 + _FONT_BUMP,
            timeout=1500,
        )
        assert widget._edit.toPlainText() == ""
    finally:
        cfg.set(cfg.editorFontSize, original, save=False)


def test_focus_only_changes_hairline_border_without_shadow(qapp, qtbot):
    host, widget = _host_composer(qtbot)
    panel = widget._panel
    host.activateWindow()
    widget.focus()
    qapp.processEvents()
    assert panel._focused is True
    assert panel.graphicsEffect() is None

    colors = style.composer_colors(style.get_theme(style.DEFAULT_THEME))
    assert colors["surface"] == "#FFFFFF"
    assert colors["border"] != colors["border_focus"]
    assert 1.0 <= _contrast(colors["border"], colors["surface"]) < 1.6
    assert 1.0 <= _contrast(colors["border_focus"], colors["surface"]) < 2.2
    assert _contrast(colors["send_ink"], colors["send_bg"]) >= 4.5

    widget._edit.clearFocus()
    qapp.processEvents()
    assert panel._focused is False


@pytest.mark.parametrize("theme", style.THEMES.values(), ids=style.THEMES.keys())
def test_composer_palette_adapts_to_every_theme(theme):
    colors = style.composer_colors(theme)
    if theme["mode"] == Theme.DARK:
        assert colors["surface"] != "#FFFFFF"
    else:
        assert colors["surface"] == "#FFFFFF"
    assert _contrast(colors["text"], colors["surface"]) >= 4.5
    assert _contrast(colors["send_ink"], colors["send_bg"]) >= 4.5
    assert _contrast(colors["attach_ink"], colors["surface"]) >= 4.5
    assert _contrast(colors["placeholder"], colors["surface"]) >= 3.0
    assert colors["border"] != colors["border_focus"]


def test_composer_qss_has_no_separator_or_old_boxed_editor(qapp):
    qss = style._build_custom_qss(style.THEMES[style.DEFAULT_THEME])
    assert "#inputWidget QTextEdit" not in qss
    assert "border-top: 1px solid" not in qss.split("#inputWidget {", 1)[1].split("}", 1)[0]


def test_theme_refresh_recolors_existing_text_without_editing_signal(qapp, qtbot):
    previous_theme = cfg.get(cfg.theme)
    widget = InputWidget()
    qtbot.addWidget(widget)
    try:
        cfg.set(cfg.theme, "pure_white", save=False)
        widget.refresh_theme()
        widget.set_text("保留主题文字")
        assert "#1a1a1a" in widget._edit.toHtml().lower()
        changes = []
        widget._edit.textChanged.connect(lambda: changes.append(True))
        cfg.set(cfg.theme, "warm_night", save=False)
        widget.refresh_theme()
        assert "#1a1a1a" not in widget._edit.toHtml().lower()
        assert "#e8e0d6" in widget._edit.toHtml().lower()
        assert widget._edit.toPlainText() == "保留主题文字"
        assert changes == []
        assert widget._panel._colors["surface"] != "#FFFFFF"
    finally:
        cfg.set(cfg.theme, previous_theme, save=False)


def test_running_cancelling_disabled_state_and_accessibility(qapp, qtbot):
    widget = InputWidget()
    qtbot.addWidget(widget)
    attach = widget._attach_btn
    send = widget._btn
    assert attach.toolTip() == i18n.t("input.addFiles")
    assert attach.accessibleName() == i18n.t("input.addFiles")
    assert send.toolTip() == i18n.t("input.send")
    assert send.accessibleName() == i18n.t("input.send")
    assert send._mode == "send"

    widget.set_running(True)
    assert send.toolTip() == i18n.t("input.cancel")
    assert send.accessibleName() == i18n.t("input.cancel")
    assert send._mode == "stop"
    assert send.isEnabled()

    widget.set_cancelling(True)
    assert not send.isEnabled()
    assert send.toolTip() == i18n.t("input.cancelling")
    assert send.accessibleName() == i18n.t("input.cancelling")

    widget.set_running(False)
    assert send.isEnabled()
    assert send._mode == "send"
    assert send.toolTip() == i18n.t("input.send")

    widget.set_enabled(False)
    assert not widget._edit.isEnabled()
    assert not attach.isEnabled()
    assert not send.isEnabled()
    widget.set_enabled(True)
    assert widget._edit.isEnabled() and attach.isEnabled() and send.isEnabled()
    assert widget._panel.graphicsEffect() is None


def test_ime_preedit_enter_does_not_submit_and_shift_enter_adds_line(qapp, qtbot):
    widget = InputWidget()
    qtbot.addWidget(widget)
    widget.show()
    submitted = []
    widget.submitted.connect(submitted.append)
    edit = widget._edit
    edit.setFocus()
    qapp.processEvents()

    preedit = QInputMethodEvent("ni", [])
    QApplication.sendEvent(edit, preedit)
    assert edit._preedit_active is True
    enter = QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier
    )
    edit.keyPressEvent(enter)
    assert submitted == []
    assert edit.toPlainText() == ""

    commit = QInputMethodEvent()
    commit.setCommitString("你")
    QApplication.sendEvent(edit, commit)
    assert edit._preedit_active is False
    assert edit.toPlainText() == "你"

    shift_enter = QKeyEvent(
        QEvent.Type.KeyPress,
        Qt.Key.Key_Return,
        Qt.KeyboardModifier.ShiftModifier,
    )
    edit.keyPressEvent(shift_enter)
    assert submitted == []
    assert edit.toPlainText().endswith("\n")

    plain_enter = QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier
    )
    edit.keyPressEvent(plain_enter)
    assert submitted == ["你"]
    assert edit.toPlainText() == ""


def test_pending_attachments_stay_above_panel_and_remove_restores_margin(
    qapp, qtbot, tmp_path
):
    host, widget = _host_composer(qtbot)
    image_path = tmp_path / "sample.png"
    image = QImage(40, 30, QImage.Format.Format_ARGB32)
    image.fill(QColor("#6688aa"))
    assert image.save(str(image_path))
    first = Attachment(
        file_path=str(image_path),
        file_name="sample.png",
        file_type="image",
        file_size=image_path.stat().st_size,
    )
    second = Attachment(
        file_path=str(tmp_path / "notes.txt"),
        file_name="notes.txt",
        file_type="text",
        file_size=12,
    )
    widget.add_pending_attachments([first, second])
    qtbot.wait(20)
    bar = widget._pending_bar
    panel = widget._panel
    assert not bar.isHidden()
    bar_bottom = bar.mapTo(widget, QPoint(0, bar.height())).y()
    assert panel.y() >= bar_bottom
    assert panel.geometry().bottom() < widget.height()
    assert widget._btn.geometry().right() <= panel.rect().right()
    absorbed_bottom = widget._root.contentsMargins().bottom()
    assert absorbed_bottom < 30

    bar._on_remove(first)
    qtbot.wait(10)
    assert bar.has_items()
    bar._on_remove(second)
    qtbot.wait(20)
    assert bar.isHidden()
    assert widget._root.contentsMargins().bottom() == 30


if __name__ == "__main__":
    unittest.main()
