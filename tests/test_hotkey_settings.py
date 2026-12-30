"""Hotkey edits must be applied when leaving settings without changing pages."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QRect
from PyQt6.QtGui import QCloseEvent, QImage, QPainter
from PyQt6.QtWidgets import QStyle, QStyleOptionViewItem

from app.config.config import DEFAULT_HOTKEYS
from app.ui.style import DEFAULT_THEME, THEMES, _build_custom_qss
import app.ui.settings_window as settings_window
import app.ui.settings_pages.hotkeys_page as hotkeys_page


class _Config:
    hotkeyScreenshot = "screenshot"
    hotkeyNewNote = "new_note"
    hotkeyToggleWindow = "toggle_window"
    hotkeyQuickAsk = "quick_ask"
    hotkeySelection = "selection"
    hotkeyBindings = "bindings"
    selectionActions = "selection_actions"
    settingsWidth = "width"
    settingsHeight = "height"
    settingsPage = "page"

    def __init__(self):
        self.values = {
            **DEFAULT_HOTKEYS,
            "screenshot": "ctrl+alt+s",
            "width": 640,
            "height": 480,
            "page": 4,
            "bindings": {},
            "selection_actions": None,
        }
        self.saved = None

    def get(self, item):
        return self.values[item]

    def set(self, item, value):
        self.values[item] = value

    def save(self):
        self.saved = self.values.copy()


@pytest.fixture
def settings(qapp, monkeypatch):
    config = _Config()
    monkeypatch.setattr(settings_window, "cfg", config)
    monkeypatch.setattr(hotkeys_page, "cfg", config)
    manager = SimpleNamespace(stop=Mock(), failed_actions=[])
    registrations = []
    manager.reload = lambda: registrations.append(config.get(config.hotkeyScreenshot))

    window = settings_window.SettingsWindow(hotkey_mgr=manager)
    yield window, config, registrations
    window.deleteLater()
    qapp.processEvents()


@pytest.mark.parametrize("exit_action", ["accept", "close"])
@pytest.mark.parametrize("reset", [False, True], ids=["record", "restore-default"])
def test_hotkeys_saved_without_switching_pages(settings, exit_action, reset):
    window, config, registrations = settings
    assert window._stack.count() == 1
    widget = window._stack.currentWidget()._widget
    row = widget._rows[0]
    if reset:
        widget._reset_defaults()
        expected = DEFAULT_HOTKEYS["screenshot"]
    else:
        expected = "ctrl+shift+f9"
        # Simulate completion of the recorder without installing system hooks.
        row._capturing = True
        row._on_captured(expected)

    assert row.current_combo == expected
    assert config.get(config.hotkeyScreenshot) == "ctrl+alt+s"
    if exit_action == "accept":
        window.accept()
    else:
        window.closeEvent(QCloseEvent())

    assert config.get(config.hotkeyScreenshot) == expected
    assert config.saved[config.hotkeyScreenshot] == expected
    assert registrations[-1] == expected
    assert window._stack.count() == 1


def test_switching_pages_still_applies_hotkeys(settings):
    window, config, registrations = settings
    hotkey_page = window._stack.currentWidget()
    hotkey_page._widget._rows[0].reset_combo("ctrl+shift+f9")

    window._nav.setCurrentRow(0)

    assert config.get(config.hotkeyScreenshot) == "ctrl+shift+f9"
    assert registrations[-1] == "ctrl+shift+f9"

    window._nav.setCurrentRow(4)

    assert window._stack.count() == 2
    assert window._stack.currentWidget() is hotkey_page


def test_settings_navigation_uses_shadow_delegate_without_item_border(settings):
    window, _config, _registrations = settings

    assert isinstance(window._nav.itemDelegate(), settings_window._SettingsNavigationDelegate)
    qss = _build_custom_qss(THEMES[DEFAULT_THEME])
    selected_item = qss.split("#settingsNavigation::item:selected", 1)[1].split("}", 1)[0]
    assert "border: none;" in selected_item
    assert "outline: none;" in selected_item


def test_settings_navigation_shadow_stays_inside_item_rect(settings):
    window, _config, _registrations = settings
    image = QImage(200, 80, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    option = QStyleOptionViewItem()
    option.rect = QRect(20, 20, 140, 36)
    option.state = QStyle.StateFlag.State_Active | QStyle.StateFlag.State_Selected
    option.widget = window._nav
    window._nav.itemDelegate().paint(
        painter, option, window._nav.model().index(0, 0)
    )
    painter.end()

    assert image.pixelColor(80, 19).alpha() == 0
