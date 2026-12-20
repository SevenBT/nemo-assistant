"""Verify application scope settings through the controls users interact with."""

from copy import deepcopy

import pytest
from PyQt6.QtWidgets import QDialogButtonBox

from app.config.config import cfg
from app.desktop.selection_scope import SELF_APPLICATION, SCOPE_MODES
from app.ui.settings_pages import selection_scope_settings as scope_settings
from app.ui.settings_pages.selection_page import SelectionPage


@pytest.fixture
def settings(qtbot, monkeypatch):
    previous = deepcopy(cfg.get(cfg.selectionScope))
    monkeypatch.setattr(cfg, "save", lambda: None)
    cfg.set(cfg.selectionScope, {"mode": "all", "applications": []}, save=False)
    page = SelectionPage()
    qtbot.addWidget(page)
    yield page.findChild(scope_settings.SelectionScopeSettings)
    cfg.set(cfg.selectionScope, previous, save=False)


def test_scope_can_add_a_custom_executable_and_remove_it(qtbot, settings, monkeypatch):
    assert settings._rules.isHidden()
    settings._mode.setCurrentIndex(SCOPE_MODES.index("only"))
    path = r"C:\Portable Apps\app.exe"
    monkeypatch.setattr(scope_settings.QFileDialog, "getOpenFileName", lambda *_args: (path, ""))
    settings._from_file.click()
    settings._from_file.click()
    assert cfg.get(cfg.selectionScope) == {"mode": "only", "applications": [path]}

    settings._mode.setCurrentIndex(SCOPE_MODES.index("all"))
    assert settings._rules.isHidden()
    reopened = SelectionPage()
    qtbot.addWidget(reopened)
    settings = reopened.findChild(scope_settings.SelectionScopeSettings)
    settings._mode.setCurrentIndex(SCOPE_MODES.index("exclude"))
    assert not settings._rules.isHidden()
    assert settings._list.item(0).text() == "app.exe"
    assert settings._list.item(0).toolTip() == path
    settings._list.setCurrentRow(0)
    settings._remove.click()
    assert cfg.get(cfg.selectionScope) == {"mode": "exclude", "applications": []}


def test_scope_can_add_an_application_from_an_open_window(settings, monkeypatch):
    path = r"D:\Apps\chrome.exe"
    monkeypatch.setattr(scope_settings, "open_applications", lambda: [SELF_APPLICATION, path])

    def choose_window(dialog):
        buttons = dialog.findChild(QDialogButtonBox)
        add_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        assert not add_button.isEnabled()
        assert dialog._list.item(0).text() == "Nemo Assistant"
        assert dialog._list.item(0).toolTip() == ""
        assert dialog._list.item(1).text() == "chrome.exe"
        assert dialog._list.item(1).toolTip() == path
        dialog._list.setCurrentRow(0)
        dialog._list.item(1).setSelected(True)
        add_button.click()
        return dialog.result()

    monkeypatch.setattr(scope_settings.OpenApplicationPicker, "exec", choose_window)
    settings._mode.setCurrentIndex(SCOPE_MODES.index("exclude"))
    settings._from_window.click()
    assert cfg.get(cfg.selectionScope) == {"mode": "exclude", "applications": [SELF_APPLICATION, path]}
