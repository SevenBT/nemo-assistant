"""快捷键设置页 — 包装现有 HotkeySettingsWidget"""

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QVBoxLayout, QScrollArea, QWidget

from app.config.config import cfg
from app.desktop.hotkey_actions import get_hotkey_actions, read_hotkeys, write_hotkeys
from app.ui.hotkey_settings_widget import HotkeySettingsWidget


class _HotkeyConfigAdapter:
    """Adapter to make HotkeySettingsWidget work with new cfg singleton."""

    @property
    def hotkeys(self) -> dict:
        return read_hotkeys(cfg)

    @property
    def actions(self):
        return get_hotkey_actions(cfg)

    def update_hotkeys(self, updates: dict) -> None:
        write_hotkeys(updates, cfg)


class HotkeysPage(QScrollArea):
    def __init__(self, hotkey_mgr=None, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        self._hotkey_mgr = hotkey_mgr
        self.__widget: HotkeySettingsWidget | None = None
        self._build_timer = QTimer(self)
        self._build_timer.setSingleShot(True)
        self._build_timer.setInterval(1)
        self._build_timer.timeout.connect(self._build_widget)

    @property
    def _widget(self) -> HotkeySettingsWidget:
        if self.__widget is None:
            self._build_widget()
        return self.__widget

    @_widget.setter
    def _widget(self, value: HotkeySettingsWidget) -> None:
        self.__widget = value

    def _build_widget(self) -> None:
        if self.__widget is not None:
            return
        self._build_timer.stop()
        adapter = _HotkeyConfigAdapter()
        widget = HotkeySettingsWidget(adapter, self._hotkey_mgr)
        self._widget = widget
        self.setWidget(widget)

    def save(self):
        if self.__widget is None:
            return
        self._widget.save()

    def showEvent(self, event):
        super().showEvent(event)
        if self.__widget is None:
            self._build_timer.start()
        else:
            self._widget.refresh_actions()

    def hideEvent(self, event):
        self._build_timer.stop()
        super().hideEvent(event)
