from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QMessageBox, QWidget

from app.i18n import t
from app.ui import message_boxes, style


def test_confirmation_has_no_question_icon_and_action_labels(qapp, qtbot, monkeypatch):
    captured = {}
    theme = style.THEMES["pure_white"]
    monkeypatch.setattr(message_boxes, "get_current_theme", lambda: theme)
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.setStyleSheet(style._build_custom_qss(theme))
    parent.show()

    def reject_confirmation(box):
        captured["box"] = box
        box.show()
        qapp.processEvents()
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(message_boxes.ThemedMessageBox, "exec", reject_confirmation)

    result = message_boxes.ask_confirmation(
        parent,
        "Delete item?",
        "This action cannot be undone.",
        confirm_text="Delete permanently",
        destructive=True,
    )

    box = captured["box"]
    assert result is False
    assert box.icon() == QMessageBox.Icon.NoIcon
    assert not box.iconPixmap().isNull()
    confirm = box.button(QMessageBox.StandardButton.Yes)
    cancel = box.button(QMessageBox.StandardButton.No)
    assert box.textFormat() == Qt.TextFormat.PlainText
    assert confirm.text() == "Delete permanently"
    assert confirm.palette().color(QPalette.ColorRole.Button) == QColor(theme["error"])
    assert cancel.text() == t("common.cancel")
    assert cancel.palette().color(QPalette.ColorRole.Button) == QColor(theme["surface_solid"])
    assert box.defaultButton() == cancel
    assert box.escapeButton() == cancel


def test_message_box_uses_custom_icon_and_themed_ok_button(qapp, monkeypatch):
    captured = {}

    def accept_message(box):
        captured["box"] = box
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(message_boxes.ThemedMessageBox, "exec", accept_message)

    result = message_boxes.show_message(
        None,
        "A warning",
        "Please check this setting.",
        icon=QMessageBox.Icon.Warning,
    )

    assert result == QMessageBox.StandardButton.Ok
    assert not captured["box"].iconPixmap().isNull()
    assert captured["box"].button(QMessageBox.StandardButton.Ok).text() == t("common.ok")


def test_message_icon_uses_theme_neutral_colors(qapp, monkeypatch):
    monkeypatch.setattr(
        message_boxes,
        "get_current_theme",
        lambda: style.THEMES["pure_white"],
    )

    pixmap = message_boxes._message_icon(QMessageBox.Icon.Warning)
    color = QColor(pixmap.toImage().pixelColor(3, 3))

    assert color.red() == color.green() == color.blue()
