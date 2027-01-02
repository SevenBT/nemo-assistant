"""API 连接设置页 — 共用轻量 HTTP 入口

用户自定义模型条目（id/name/provider/api_base），按 provider 保存 API Key，
切换默认模型即切换供应商。
"""

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.ui.litellm_model_edit_dialog import LiteLLMModelEditDialog
from app.ui.litellm_template_dialog import LiteLLMTemplateDialog
from app.config.config import (
    cfg,
    get_litellm_provider_api_key,
    set_litellm_provider_api_key,
)
from app.i18n import t
from app.ui.message_boxes import ask_confirmation, show_message


class ApiPage(QScrollArea):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        self._ll_provider_loaded: dict[str, bool] = {}
        self._ll_provider_dirty: dict[str, bool] = {}
        self._ll_provider_loaded_text: dict[str, str] = {}
        self._pending_key_providers: list[str] = []
        self._key_timer = QTimer(self)
        self._key_timer.setSingleShot(True)
        self._key_timer.setInterval(1)
        self._key_timer.timeout.connect(self._load_next_provider_key)
        self._build()

    def showEvent(self, event):
        super().showEvent(event)
        if self._pending_key_providers and not self._key_timer.isActive():
            self._key_timer.start()

    def hideEvent(self, event):
        self._key_timer.stop()
        super().hideEvent(event)

    def _build(self):
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(16, 16, 16, 16)

        # ── 模型管理 ──
        ll_form = QFormLayout()

        self._ll_default_model = QComboBox()
        self._ll_default_model.currentIndexChanged.connect(self._on_ll_default_changed)
        ll_form.addRow(t("settings.api.defaultModel"), self._ll_default_model)

        ll_model_actions = QWidget()
        ll_model_actions_layout = QHBoxLayout(ll_model_actions)
        ll_model_actions_layout.setContentsMargins(0, 0, 0, 0)
        self._ll_add_template_btn = QPushButton(t("settings.api.addFromTemplate"))
        self._ll_add_template_btn.clicked.connect(self._add_ll_model_from_template)
        self._ll_add_custom_btn = QPushButton(t("settings.api.addCustom"))
        self._ll_add_custom_btn.clicked.connect(self._add_custom_ll_model)
        self._ll_edit_btn = QPushButton(t("settings.api.editCurrent"))
        self._ll_edit_btn.clicked.connect(self._edit_current_ll_model)
        self._ll_delete_btn = QPushButton(t("settings.api.deleteCurrent"))
        self._ll_delete_btn.clicked.connect(self._delete_current_ll_model)
        for btn in (
            self._ll_add_template_btn,
            self._ll_add_custom_btn,
            self._ll_edit_btn,
            self._ll_delete_btn,
        ):
            ll_model_actions_layout.addWidget(btn)
        ll_form.addRow(t("settings.api.modelManagement"), ll_model_actions)

        layout.addLayout(ll_form)

        # ── Provider API Keys ──
        self._ll_key_group = QGroupBox(t("settings.api.apiKeyConfig"))
        self._ll_key_layout = QFormLayout(self._ll_key_group)
        self._ll_key_layout.setContentsMargins(8, 8, 8, 8)
        self._ll_provider_keys: dict[str, QLineEdit] = {}
        layout.addWidget(self._ll_key_group)
        self._refresh_ll_models()

        # ── 通用参数 ──
        param_group = QGroupBox(t("settings.api.generalParams"))
        param_form = QFormLayout(param_group)
        param_form.setContentsMargins(8, 8, 8, 8)

        # 识图（多模态）能力：截图/图片附件是否把像素发给模型
        self._vision = QComboBox()
        self._VISION_OPTIONS = [
            ("auto", t("settings.api.visionAuto")),
            ("on", t("settings.api.visionOn")),
            ("off", t("settings.api.visionOff")),
        ]
        for value, label in self._VISION_OPTIONS:
            self._vision.addItem(label, value)
        current_vision = cfg.get(cfg.visionSupport)
        vision_idx = self._vision.findData(current_vision)
        self._vision.setCurrentIndex(vision_idx if vision_idx >= 0 else 0)
        self._vision.currentIndexChanged.connect(
            lambda i: cfg.set(cfg.visionSupport, self._vision.itemData(i))
        )
        self._vision.setToolTip(t("settings.api.visionTooltip"))
        param_form.addRow(t("settings.api.visionLabel"), self._vision)

        self._max_tokens = QSpinBox()
        self._max_tokens.setRange(256, 65536)
        self._max_tokens.setSingleStep(256)
        self._max_tokens.setValue(cfg.get(cfg.maxTokens))
        self._max_tokens.valueChanged.connect(
            lambda v: cfg.set(cfg.maxTokens, v)
        )
        param_form.addRow(t("settings.api.maxTokens"), self._max_tokens)

        self._temperature = QDoubleSpinBox()
        self._temperature.setRange(0.0, 2.0)
        self._temperature.setSingleStep(0.1)
        self._temperature.setDecimals(1)
        self._temperature.setValue(cfg.get(cfg.temperature))
        self._temperature.valueChanged.connect(
            lambda v: cfg.set(cfg.temperature, round(v, 1))
        )
        param_form.addRow("Temperature:", self._temperature)

        self._top_p = QDoubleSpinBox()
        self._top_p.setRange(0.0, 1.0)
        self._top_p.setSingleStep(0.05)
        self._top_p.setDecimals(2)
        self._top_p.setValue(cfg.get(cfg.topP))
        self._top_p.valueChanged.connect(
            lambda v: cfg.set(cfg.topP, round(v, 2))
        )
        self._top_p.setToolTip(t("settings.api.topPTooltip"))
        param_form.addRow("Top P:", self._top_p)

        layout.addWidget(param_group)

        # ── 系统提示词 ──
        prompt_group = QGroupBox(t("settings.api.systemPrompt"))
        prompt_layout = QVBoxLayout(prompt_group)
        prompt_layout.setContentsMargins(8, 8, 8, 8)
        prompt_hint = QLabel(t("settings.api.systemPromptHint"))
        prompt_hint.setWordWrap(True)
        prompt_layout.addWidget(prompt_hint)
        self._system_prompt = QPlainTextEdit()
        self._system_prompt.setFixedHeight(120)
        self._system_prompt.setPlaceholderText(t("settings.api.systemPromptPlaceholder"))
        self._system_prompt.setPlainText(cfg.get(cfg.systemPrompt) or "")
        self._system_prompt.focusOutEvent = self._wrap_prompt_focus_out(
            self._system_prompt.focusOutEvent
        )
        prompt_layout.addWidget(self._system_prompt)
        layout.addWidget(prompt_group)

        layout.addStretch()
        self.setWidget(container)

    def _wrap_prompt_focus_out(self, original):
        """系统提示词编辑框失焦时写回 cfg，避免每次按键都落盘。"""

        def handler(event):
            cfg.set(cfg.systemPrompt, self._system_prompt.toPlainText().strip())
            original(event)

        return handler

    def save(self):
        """供设置窗口在确定/关闭时统一调用，兜底未失焦的系统提示词与密钥编辑框。"""
        cfg.set(cfg.systemPrompt, self._system_prompt.toPlainText().strip())
        for provider in list(self._ll_provider_keys):
            self._commit_provider_key(provider)

    # ── Event handlers ──

    def _refresh_ll_models(self, selected_model_id: str | None = None):
        models = list(cfg.get(cfg.litellmModels) or [])
        configured_model_ids = {m.get("id") for m in models if m.get("id")}
        current_model_id = (
            selected_model_id
            or self._ll_default_model.currentData()
            or cfg.get(cfg.litellmDefaultModel)
        )

        self._ll_default_model.blockSignals(True)
        self._ll_default_model.clear()
        for model in models:
            model_id = model.get("id", "")
            if not model_id:
                continue
            name = model.get("name") or model_id
            provider = model.get("provider", "")
            label = f"{name} ({provider})" if provider else name
            self._ll_default_model.addItem(label, model_id)

        if current_model_id and self._ll_default_model.findData(current_model_id) < 0:
            self._ll_default_model.addItem(current_model_id, current_model_id)

        idx = self._ll_default_model.findData(current_model_id)
        if idx >= 0:
            self._ll_default_model.setCurrentIndex(idx)
        self._ll_default_model.blockSignals(False)

        if self._ll_default_model.currentData():
            cfg.set(cfg.litellmDefaultModel, self._ll_default_model.currentData())

        can_modify_current = self._ll_default_model.currentData() in configured_model_ids
        self._ll_edit_btn.setEnabled(can_modify_current)
        self._ll_delete_btn.setEnabled(can_modify_current)
        self._refresh_ll_provider_keys(models)

    def _refresh_ll_provider_keys(self, models: list[dict]):
        cached_values = {
            provider: widget.text()
            for provider, widget in self._ll_provider_keys.items()
        }
        previous_loaded = dict(self._ll_provider_loaded)
        previous_dirty = dict(self._ll_provider_dirty)
        previous_loaded_text = dict(self._ll_provider_loaded_text)
        previous_providers = set(self._ll_provider_keys)
        self._key_timer.stop()
        self._pending_key_providers = []
        while self._ll_key_layout.count():
            item = self._ll_key_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

        self._ll_provider_keys = {}
        self._ll_provider_loaded = {}
        self._ll_provider_dirty = {}
        self._ll_provider_loaded_text = {}
        providers = sorted({
            m.get("provider", "").strip()
            for m in models
            if m.get("provider", "").strip()
        })
        for provider in providers:
            key_input = QLineEdit()
            key_input.setEchoMode(QLineEdit.EchoMode.Password)
            key_input.setText(cached_values.get(provider, ""))
            key_input.setPlaceholderText(t("settings.api.providerKeyPlaceholder", provider=provider.capitalize()))
            key_input.textEdited.connect(
                lambda _text, p=provider: self._ll_provider_dirty.__setitem__(p, True)
            )
            key_input.editingFinished.connect(
                lambda p=provider: self._commit_provider_key(p)
            )
            self._ll_provider_keys[provider] = key_input
            self._ll_key_layout.addRow(f"{provider.capitalize()}:", key_input)
            was_loaded = provider in previous_providers and previous_loaded.get(provider, False)
            was_dirty = provider in previous_providers and previous_dirty.get(provider, False)
            if not was_loaded and not was_dirty and cached_values.get(provider):
                # Preserve an uncommitted typed value across a model refresh.
                was_dirty = True
            self._ll_provider_loaded[provider] = was_loaded
            self._ll_provider_dirty[provider] = was_dirty
            self._ll_provider_loaded_text[provider] = (
                previous_loaded_text.get(provider, "") if was_loaded else ""
            )
            if not was_loaded and not was_dirty:
                self._pending_key_providers.append(provider)
        self._ll_key_group.setVisible(bool(providers))
        if self._pending_key_providers and self.isVisible():
            self._key_timer.start()

    def _commit_provider_key(self, provider: str) -> None:
        """Persist an explicit edit without turning an unloaded blank field into a delete."""
        widget = self._ll_provider_keys.get(provider)
        if widget is None:
            return
        text = widget.text().strip()
        loaded = self._ll_provider_loaded.get(provider, False)
        dirty = self._ll_provider_dirty.get(provider, False)
        if loaded:
            if text == self._ll_provider_loaded_text.get(provider, ""):
                self._ll_provider_dirty[provider] = False
                return
            set_litellm_provider_api_key(provider, text)
            self._ll_provider_loaded_text[provider] = text
            self._ll_provider_dirty[provider] = False
        elif dirty and text:
            # The user entered a replacement before the lazy read finished.
            set_litellm_provider_api_key(provider, text)
            self._ll_provider_loaded[provider] = True
            self._ll_provider_loaded_text[provider] = text
            self._ll_provider_dirty[provider] = False
            self._pending_key_providers = [
                p for p in self._pending_key_providers if p != provider
            ]
        elif dirty:
            # Cleared while still unloaded: the stored key was never shown, so keep it
            # and let the deferred read restore the displayed value.
            self._ll_provider_dirty[provider] = False
            if provider not in self._pending_key_providers:
                self._pending_key_providers.append(provider)
            if self.isVisible() and not self._key_timer.isActive():
                self._key_timer.start()

    def _load_next_provider_key(self):
        if not self._pending_key_providers:
            return
        provider = self._pending_key_providers.pop(0)
        widget = self._ll_provider_keys.get(provider)
        if widget is not None and not self._ll_provider_loaded.get(provider, False):
            if self._ll_provider_dirty.get(provider, False) or widget.text():
                # Never overwrite in-progress user input with a delayed keyring read.
                pass
            else:
                value = get_litellm_provider_api_key(provider)
                if not self._ll_provider_dirty.get(provider, False) and not widget.text():
                    widget.setText(value)
                self._ll_provider_loaded[provider] = True
                self._ll_provider_loaded_text[provider] = value
        if self._pending_key_providers and self.isVisible():
            self._key_timer.start()

    def _add_ll_model_from_template(self):
        if LiteLLMTemplateDialog(self).exec():
            self._refresh_ll_models()

    def _add_custom_ll_model(self):
        if LiteLLMModelEditDialog(parent=self).exec():
            self._refresh_ll_models()

    def _edit_current_ll_model(self):
        model_id = self._ll_default_model.currentData()
        if not model_id:
            show_message(
                self,
                t("settings.api.noModelSelectedTitle"),
                t("settings.api.noModelSelectedBody"),
                icon=QMessageBox.Icon.Warning,
            )
            return
        if LiteLLMModelEditDialog(model_id, self).exec():
            self._refresh_ll_models(cfg.get(cfg.litellmDefaultModel))

    def _delete_current_ll_model(self):
        model_id = self._ll_default_model.currentData()
        if not model_id:
            show_message(
                self,
                t("settings.api.noModelSelectedTitle"),
                t("settings.api.noModelSelectedBody"),
                icon=QMessageBox.Icon.Warning,
            )
            return
        confirmed = ask_confirmation(
            self,
            t("settings.api.deleteModelTitle"),
            t("settings.api.deleteModelConfirm", model=model_id),
            confirm_text=t("common.delete"),
            destructive=True,
        )
        if not confirmed:
            return

        models = [
            m for m in list(cfg.get(cfg.litellmModels) or [])
            if m.get("id") != model_id
        ]
        cfg.set(cfg.litellmModels, models)
        next_default = models[0].get("id", "") if models else ""
        if cfg.get(cfg.litellmDefaultModel) == model_id:
            cfg.set(cfg.litellmDefaultModel, next_default)
        self._refresh_ll_models(next_default)

    def _on_ll_default_changed(self, index: int):
        model_id = self._ll_default_model.itemData(index)
        if model_id:
            cfg.set(cfg.litellmDefaultModel, model_id)
        configured_model_ids = {
            m.get("id") for m in list(cfg.get(cfg.litellmModels) or []) if m.get("id")
        }
        can_modify_current = model_id in configured_model_ids
        self._ll_edit_btn.setEnabled(can_modify_current)
        self._ll_delete_btn.setEnabled(can_modify_current)
