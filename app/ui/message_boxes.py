"""Monochrome, theme-aware message boxes used throughout the desktop UI."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QMessageBox, QWidget
from qfluentwidgets import Theme

from app.i18n import t
from app.ui.style import (
    contrasting_text,
    get_current_theme,
    set_dark_titlebar,
    set_window_corner_preference,
    theme_text_color,
)


class ThemedMessageBox(QMessageBox):
    """Message box that follows the current theme and Windows title-bar mode."""

    def __init__(self, parent: QWidget | None) -> None:
        super().__init__(parent)
        theme = get_current_theme()
        accent = theme["accent"]
        danger = theme["error"]
        focus = theme_text_color("accent", theme)
        self.setObjectName("nemoMessageBox")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setStyleSheet(f"""
            #nemoMessageBox {{ background: {theme["surface_solid"]}; }}
            #nemoMessageBox QLabel {{ color: {theme["text"]}; background: transparent; }}
            #nemoMessageBox QPushButton {{
                min-width: 76px;
                padding: 6px 14px;
                color: {theme["text"]};
                background: {theme["surface_solid"]};
                border: 2px solid {theme["border_solid"]};
                border-radius: 8px;
            }}
            #nemoMessageBox QPushButton:hover {{
                background: {theme["surface_raised"]};
            }}
            #nemoMessageBox QPushButton[primaryAction="true"] {{
                color: {contrasting_text(accent)};
                background: {accent};
                border-color: {accent};
                font-weight: 600;
            }}
            #nemoMessageBox QPushButton[destructiveAction="true"] {{
                color: {contrasting_text(danger)};
                background: {danger};
                border-color: {danger};
            }}
            #nemoMessageBox QPushButton:pressed {{
                color: {theme_text_color("text", theme, background=theme["accent_light"])};
                background: {theme["accent_light"]};
            }}
            #nemoMessageBox QPushButton:focus {{ border-color: {focus}; }}
            #nemoMessageBox QPushButton[primaryAction="true"]:focus:!pressed {{
                border-color: {contrasting_text(accent)};
            }}
            #nemoMessageBox QPushButton[destructiveAction="true"]:focus:!pressed {{
                border-color: {contrasting_text(danger)};
            }}
        """)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        set_dark_titlebar(self, get_current_theme()["mode"] == Theme.DARK)
        set_window_corner_preference(self, rounded=True)


def _message_icon(icon: QMessageBox.Icon) -> QPixmap:
    theme = get_current_theme()
    pixmap = QPixmap(34, 34)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(theme["surface_raised"]))
    painter.drawRoundedRect(1, 1, 32, 32, 10, 10)

    symbol = {
        QMessageBox.Icon.Information: "i",
        QMessageBox.Icon.Warning: "!",
        QMessageBox.Icon.Critical: "×",
    }.get(icon, "i")
    font = QFont()
    font.setPixelSize(18)
    font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(font)
    painter.setPen(QPen(QColor(theme["text"]), 1))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, symbol)
    painter.end()
    return pixmap


def _mark_primary_button(button, *, destructive: bool = False) -> None:
    button.setProperty("primaryAction", True)
    button.setProperty("destructiveAction", destructive)
    button.style().unpolish(button)
    button.style().polish(button)


def show_message(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    icon: QMessageBox.Icon = QMessageBox.Icon.Information,
) -> QMessageBox.StandardButton:
    """Show an informational, warning, or critical message with a neutral icon."""
    box = ThemedMessageBox(parent)
    box.setWindowTitle(title)
    box.setText(message)
    box.setIconPixmap(_message_icon(icon))
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    button = box.button(QMessageBox.StandardButton.Ok)
    button.setText(t("common.ok"))
    _mark_primary_button(button)
    try:
        return QMessageBox.StandardButton(box.exec())
    finally:
        box.deleteLater()


def ask_confirmation(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    confirm_text: str,
    destructive: bool = False,
) -> bool:
    """Show a confirmation with action labels and a safe default."""
    box = ThemedMessageBox(parent)
    box.setWindowTitle(title)
    box.setText(message)
    box.setIcon(QMessageBox.Icon.NoIcon)
    if destructive:
        box.setIconPixmap(_message_icon(QMessageBox.Icon.Warning))
    box.setStandardButtons(
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
    )
    confirm_button = box.button(QMessageBox.StandardButton.Yes)
    confirm_button.setText(confirm_text)
    _mark_primary_button(confirm_button, destructive=destructive)
    box.button(QMessageBox.StandardButton.No).setText(t("common.cancel"))
    box.setDefaultButton(QMessageBox.StandardButton.No)
    box.setEscapeButton(QMessageBox.StandardButton.No)
    try:
        return box.exec() == QMessageBox.StandardButton.Yes
    finally:
        box.deleteLater()
