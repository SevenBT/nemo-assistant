"""工具设置页 — 工具开关、搜索引擎、API Key、保存目录。"""

from pathlib import Path

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QComboBox,
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import IndicatorPosition, SwitchButton

from app.config.config import (
    cfg,
    get_search_api_key,
    set_search_api_key,
)
from app.i18n import t
from app.tools.registry import HIGH_RISK_TOOLS

# (data, i18n key)；label/说明文字在运行时按当前语言取，避免在 init_language 之前定型
_SEARCH_PROVIDERS = [
    ("ddg", "settings.tools.providerDdg"),
    ("bing", "settings.tools.providerBing"),
    ("tavily", "settings.tools.providerTavily"),
    ("brave", "settings.tools.providerBrave"),
    ("bocha", "settings.tools.providerBocha"),
    ("keenable", "settings.tools.providerKeenable"),
    ("firecrawl", "settings.tools.providerFirecrawl"),
    ("searchapi", "settings.tools.providerSearchApi"),
]

_KEY_HINT_KEYS = {
    "ddg": "settings.tools.keyHintDdg",
    "bing": "settings.tools.keyHintBing",
    "tavily": "settings.tools.keyHintTavily",
    "brave": "settings.tools.keyHintBrave",
    "bocha": "settings.tools.keyHintBocha",
    "keenable": "settings.tools.keyHintKeenable",
    "firecrawl": "settings.tools.keyHintFirecrawl",
    "searchapi": "settings.tools.keyHintSearchApi",
}


class ToolsPage(QScrollArea):
    def __init__(self, registry=None, parent=None):
        super().__init__(parent)
        self._registry = registry
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        self._search_key_loaded = False
        self._search_key_dirty = False
        self._search_key_loaded_text = ""
        self._search_key_timer = QTimer(self)
        self._search_key_timer.setSingleShot(True)
        self._search_key_timer.setInterval(1)
        self._search_key_timer.timeout.connect(self._load_search_key)
        self._build()

    def showEvent(self, event):
        super().showEvent(event)
        if (
            not self._search_key_loaded
            and not self._search_key_dirty
            and not self._search_key_timer.isActive()
        ):
            self._search_key_timer.start()

    def hideEvent(self, event):
        self._search_key_timer.stop()
        super().hideEvent(event)

    def _build(self):
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(16, 16, 16, 16)

        self._build_tool_switches(layout)

        # Search provider
        form = QFormLayout()
        self._search_provider = QComboBox()
        for data, label_key in _SEARCH_PROVIDERS:
            self._search_provider.addItem(t(label_key), data)
        current = cfg.get(cfg.searchProvider)
        idx = next((i for i, (d, _) in enumerate(_SEARCH_PROVIDERS) if d == current), 0)
        self._search_provider.setCurrentIndex(idx)
        self._search_provider.currentIndexChanged.connect(self._on_provider_changed)
        form.addRow(t("settings.tools.searchEngine"), self._search_provider)

        # Search API key
        self._search_key = QLineEdit()
        self._search_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._search_key.editingFinished.connect(self._save_search_key)
        self._search_key.textEdited.connect(self._mark_search_key_dirty)
        self._on_provider_changed(idx)
        form.addRow(t("settings.tools.searchApiKey"), self._search_key)

        # Save directory
        save_row = QWidget()
        save_layout = QHBoxLayout(save_row)
        save_layout.setContentsMargins(0, 0, 0, 0)
        self._save_dir = QLineEdit()
        self._save_dir.setPlaceholderText(str(Path.home() / "Downloads"))
        self._save_dir.setText(cfg.get(cfg.saveDir))
        self._save_dir.editingFinished.connect(self._save_dir_changed)
        browse_btn = QPushButton(t("settings.tools.browse"))
        # 不写死宽度：文案随语言变化（"浏览…" / "Browse…"），加上主题 QSS 的
        # 内边距后固定宽度会裁掉文字。让按钮按 sizeHint 自适应内容。
        browse_btn.clicked.connect(self._browse_save_dir)
        save_layout.addWidget(self._save_dir)
        save_layout.addWidget(browse_btn)
        form.addRow(t("settings.tools.saveDir"), save_row)

        self._exec_mode = QComboBox()
        self._exec_mode.addItem(t("settings.tools.execModeRestricted"), "restricted")
        self._exec_mode.addItem(t("settings.tools.execModeLocal"), "local")
        self._exec_mode_config = getattr(cfg, "execMode", None)
        current_mode = cfg.get(self._exec_mode_config) if self._exec_mode_config is not None else "restricted"
        current_index = max(0, self._exec_mode.findData(current_mode))
        self._exec_mode.setCurrentIndex(current_index)
        self._exec_mode.currentIndexChanged.connect(self._save_exec_mode)
        form.addRow(t("settings.tools.execMode"), self._exec_mode)
        mode_hint = QLabel(t("settings.tools.execModeHint"))
        mode_hint.setWordWrap(True)
        form.addRow("", mode_hint)
        self._exec_confirmation_config = getattr(cfg, "execRequireConfirmation", None)
        self._exec_confirmation = QCheckBox(t("settings.tools.execRequireConfirmation"))
        self._exec_confirmation.setChecked(
            bool(cfg.get(self._exec_confirmation_config))
            if self._exec_confirmation_config is not None else True
        )
        self._exec_confirmation.stateChanged.connect(self._save_exec_confirmation)
        form.addRow("", self._exec_confirmation)

        layout.addLayout(form)

        layout.addStretch()
        self.setWidget(container)

    def _build_tool_switches(self, layout: QVBoxLayout) -> None:
        """Build switches for the registered built-in tools.

        Tool state is intentionally persisted as soon as the user changes a
        switch.  This matches the startup path, which applies ``cfg.toolStates``
        before the first chat request.
        """
        if self._registry is None:
            return

        title = QLabel(t("settings.tools.capabilities"))
        title.setObjectName("settingsToolsHeading")
        layout.addWidget(title)
        hint = QLabel(t("settings.tools.capabilitiesHint"))
        hint.setWordWrap(True)
        layout.addWidget(hint)

        states = dict(cfg.get(cfg.toolStates))
        self._tool_switches: dict[str, SwitchButton] = {}
        for tool in sorted(self._registry.get_all(), key=lambda item: item.name):
            row = QWidget()
            row_layout = QVBoxLayout(row)
            row_layout.setContentsMargins(0, 6, 0, 6)
            row_layout.setSpacing(2)

            title_row = QWidget(row)
            title_layout = QHBoxLayout(title_row)
            title_layout.setContentsMargins(0, 0, 0, 0)
            title_layout.addWidget(QLabel(tool.name, title_row))
            title_layout.addStretch()

            switch = SwitchButton(parent=title_row, indicatorPos=IndicatorPosition.RIGHT)
            switch.setOffText("")
            switch.setOnText("")
            switch.setCheckedIndicatorColor("#000000", "#000000")
            switch.setChecked(bool(states.get(tool.name, tool.enabled)))
            reason = tool.unavailable_reason
            if reason:
                switch.setEnabled(False)
                switch.setToolTip(reason)
            else:
                switch.checkedChanged.connect(
                    lambda checked, name=tool.name: self._on_tool_toggled(name, checked)
                )
            self._tool_switches[tool.name] = switch
            title_layout.addWidget(switch)
            row_layout.addWidget(title_row)

            description = QLabel(tool.description, row)
            description.setWordWrap(True)
            row_layout.addWidget(description)

            if tool.name in HIGH_RISK_TOOLS:
                risk = QLabel(t("settings.tools.highRisk"), row)
                risk.setWordWrap(True)
                row_layout.addWidget(risk)

            if reason:
                unavailable = QLabel(reason, row)
                unavailable.setWordWrap(True)
                row_layout.addWidget(unavailable)

            layout.addWidget(row)

        layout.addSpacing(12)

    def _on_tool_toggled(self, name: str, enabled: bool) -> None:
        tool = self._registry.get(name) if self._registry is not None else None
        if tool is not None:
            tool.enabled = enabled
        states = dict(cfg.get(cfg.toolStates))
        states[name] = enabled
        cfg.set(cfg.toolStates, states)

    def _on_provider_changed(self, index: int):
        provider = self._search_provider.itemData(index)
        is_free = provider == "ddg"
        self._search_key.setEnabled(not is_free)
        self._search_key.setPlaceholderText(t(_KEY_HINT_KEYS.get(provider, "settings.tools.keyHintDefault")))
        cfg.set(cfg.searchProvider, provider)

    def _mark_search_key_dirty(self, _text: str = "") -> None:
        self._search_key_dirty = True

    def _load_search_key(self):
        self._search_key_timer.stop()
        if self._search_key_loaded:
            return
        if self._search_key_dirty or self._search_key.text():
            # Never overwrite in-progress user input with a delayed keyring read.
            return
        self._search_key_loaded = True
        value = get_search_api_key()
        if not self._search_key_dirty and not self._search_key.text():
            self._search_key.setText(value)
        self._search_key_loaded_text = value

    def _save_search_key(self):
        """Persist an explicit edit without turning an unloaded blank field into a delete."""
        text = self._search_key.text().strip()
        if self._search_key_loaded:
            if text == self._search_key_loaded_text:
                self._search_key_dirty = False
                return
            set_search_api_key(text)
            self._search_key_loaded_text = text
            self._search_key_dirty = False
        elif self._search_key_dirty and text:
            # The user entered a replacement before the lazy read finished.
            set_search_api_key(text)
            self._search_key_loaded = True
            self._search_key_loaded_text = text
            self._search_key_dirty = False
        elif self._search_key_dirty:
            # Cleared while still unloaded: the stored key was never shown, so keep it
            # and let the deferred read restore the displayed value.
            self._search_key_dirty = False
            if self.isVisible() and not self._search_key_timer.isActive():
                self._search_key_timer.start()

    def save(self):
        self._save_search_key()

    def _save_dir_changed(self):
        cfg.set(cfg.saveDir, self._save_dir.text().strip())

    def _save_exec_mode(self, index: int):
        if self._exec_mode_config is not None:
            cfg.set(self._exec_mode_config, self._exec_mode.itemData(index))

    def _save_exec_confirmation(self, state: int):
        if self._exec_confirmation_config is not None:
            cfg.set(self._exec_confirmation_config, bool(state))

    def _browse_save_dir(self):
        current = self._save_dir.text().strip() or str(Path.home() / "Downloads")
        path = QFileDialog.getExistingDirectory(self, t("settings.tools.chooseSaveDir"), current)
        if path:
            self._save_dir.setText(path)
            cfg.set(cfg.saveDir, path)
