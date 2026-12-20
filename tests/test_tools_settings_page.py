from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QLabel
from qfluentwidgets import SwitchButton

from app.i18n import t
from app.tools.registry import HIGH_RISK_TOOLS
from app.ui.settings_pages import tools_page


@dataclass
class _Tool:
    name: str
    description: str = "Tool description"
    enabled: bool = True
    unavailable_reason: str | None = None


class _Registry:
    def __init__(self, *items: _Tool) -> None:
        self.items = list(items)
        self.by_name = {item.name: item for item in items}

    def get_all(self) -> list[_Tool]:
        return self.items

    def get(self, name: str) -> _Tool | None:
        return self.by_name.get(name)


@pytest.fixture
def fake_config(monkeypatch):
    config = SimpleNamespace(
        toolStates=object(),
        searchProvider=object(),
        saveDir=object(),
        values={
            "toolStates": {},
            "searchProvider": "ddg",
            "saveDir": "",
        },
        writes=[],
    )

    def get(item):
        return config.values["toolStates" if item is config.toolStates else
                             "searchProvider" if item is config.searchProvider else "saveDir"]

    def set_value(item, value):
        key = "toolStates" if item is config.toolStates else \
              "searchProvider" if item is config.searchProvider else "saveDir"
        config.values[key] = value
        config.writes.append((key, value))

    config.get = get
    config.set = set_value
    monkeypatch.setattr(tools_page, "cfg", config)
    return config


def test_tool_switches_persist_state_and_preserve_unavailable_reason(qtbot, fake_config):
    fake_config.values["toolStates"] = {"exec": False, "multi_model_consult": True}
    exec_tool = _Tool("exec")
    consult_tool = _Tool("multi_model_consult", unavailable_reason="API key missing")
    registry = _Registry(exec_tool, consult_tool)

    page = tools_page.ToolsPage(registry)
    qtbot.addWidget(page)

    switches = page._tool_switches
    assert switches["exec"].isChecked() is False
    assert switches["multi_model_consult"].isChecked() is True
    assert not switches["multi_model_consult"].isEnabled()
    assert switches["multi_model_consult"].toolTip() == "API key missing"

    switches["exec"].toggleChecked()

    assert exec_tool.enabled is True
    assert fake_config.values["toolStates"]["exec"] is True
    assert fake_config.writes[-1] == ("toolStates", {"exec": True, "multi_model_consult": True})
    assert switches["exec"].indicator.lightCheckedColor.name() == "#000000"
    assert switches["exec"].indicator.darkCheckedColor.name() == "#000000"


def test_high_risk_tools_show_warning_in_settings(qtbot, fake_config):
    name = next(iter(HIGH_RISK_TOOLS))
    page = tools_page.ToolsPage(_Registry(_Tool(name)))
    qtbot.addWidget(page)

    warnings = [label.text() for label in page.findChildren(QLabel)]
    assert t("settings.tools.highRisk") in warnings
    assert isinstance(page._tool_switches[name], SwitchButton)
