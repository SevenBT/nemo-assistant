"""Application scope controls for global selection actions."""

import ntpath

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout,
    QListWidgetItem, QVBoxLayout, QWidget,
)
from qfluentwidgets import BodyLabel, ComboBox, ListWidget, PushButton, StrongBodyLabel

from app.config.config import cfg
from app.desktop.selection_scope import SELF_APPLICATION, SCOPE_MODES, normalize_scope, open_applications
from app.i18n import t
from app.ui.style import ThemedDialog


def _application_item(application: str) -> QListWidgetItem:
    is_nemo = application == SELF_APPLICATION
    name = t("settings.selection.scope.nemo") if is_nemo else ntpath.basename(application)
    item = QListWidgetItem(name)
    item.setData(Qt.ItemDataRole.UserRole, application)
    if not is_nemo:
        item.setToolTip(application)
    return item


class OpenApplicationPicker(ThemedDialog):
    def __init__(self, applications: list[str], parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle(t("settings.selection.scope.fromWindow"))
        self.resize(550, 340)
        layout = QVBoxLayout(self)
        self._list = ListWidget(self)
        self._list.setAccessibleName(t("settings.selection.scope.fromWindow"))
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for application in applications:
            self._list.addItem(_application_item(application))
        layout.addWidget(self._list)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        add_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        add_button.setText(t("settings.selection.scope.add"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        add_button.setEnabled(False)
        self._list.itemSelectionChanged.connect(
            lambda: add_button.setEnabled(bool(self._list.selectedItems()))
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_applications(self) -> list[str]:
        return [item.data(Qt.ItemDataRole.UserRole) for item in self._list.selectedItems()]


class SelectionScopeSettings(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._scope = normalize_scope(cfg.get(cfg.selectionScope))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        title = t("settings.selection.scope.title")
        header = QHBoxLayout()
        header.addWidget(StrongBodyLabel(title, self), 1)
        self._mode = ComboBox(self)
        self._mode.setAccessibleName(title)
        for mode in SCOPE_MODES:
            self._mode.addItem(t(f"settings.selection.scope.{mode}"), userData=mode)
        self._mode.setCurrentIndex(SCOPE_MODES.index(self._scope["mode"]))
        header.addWidget(self._mode)
        layout.addLayout(header)

        hint = BodyLabel(t("settings.selection.scope.hint"), self)
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self._rules = QWidget(self)
        rules_layout = QVBoxLayout(self._rules)
        rules_layout.setContentsMargins(0, 0, 0, 0)
        rules_layout.setSpacing(8)
        controls = QHBoxLayout()
        self._from_window = PushButton(t("settings.selection.scope.fromWindow"), self._rules)
        self._from_file = PushButton(t("settings.selection.scope.fromFile"), self._rules)
        self._remove = PushButton(t("settings.selection.scope.remove"), self._rules)
        for button, action in (
            (self._from_window, self._add_from_window),
            (self._from_file, self._add_from_file),
            (self._remove, self._remove_selected),
        ):
            button.clicked.connect(action)
            controls.addWidget(button)
        controls.addStretch()
        rules_layout.addLayout(controls)

        self._list = ListWidget(self._rules)
        self._list.setAccessibleName(t("settings.selection.scope.applications"))
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setFixedHeight(104)
        self._list.itemSelectionChanged.connect(self._update_remove)
        rules_layout.addWidget(self._list)
        self._empty = BodyLabel(self._rules)
        self._empty.setWordWrap(True)
        rules_layout.addWidget(self._empty)
        layout.addWidget(self._rules)

        self._mode.currentIndexChanged.connect(self._mode_changed)
        self._refresh_applications()

    def _mode_changed(self):
        self._update_scope(self._scope["applications"])

    def _update_scope(self, applications: list[str]):
        scope = normalize_scope({"mode": self._mode.currentData(), "applications": applications})
        if scope != self._scope:
            cfg.set(cfg.selectionScope, scope)
            self._scope = scope
            self._refresh_applications()

    def _refresh_applications(self):
        mode = self._scope["mode"]
        applications = self._scope["applications"]
        self._rules.setVisible(mode != "all")
        self._list.clear()
        for application in applications:
            self._list.addItem(_application_item(application))
        self._list.updateSelectedRows()
        self._list.setVisible(bool(applications))
        self._empty.setVisible(not applications)
        empty_key = "emptyOnly" if mode == "only" else "emptyExclude"
        self._empty.setText(t(f"settings.selection.scope.{empty_key}"))
        self._update_remove()

    def _update_remove(self):
        self._remove.setEnabled(bool(self._list.selectedItems()))

    def _add_from_window(self):
        dialog = OpenApplicationPicker(open_applications(), self.window())
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self._update_scope([*self._scope["applications"], *dialog.selected_applications()])
        finally:
            dialog.deleteLater()

    def _add_from_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self.window(), t("settings.selection.scope.fromFile"), "",
            t("settings.selection.scope.fileFilter"),
        )
        if path:
            self._update_scope([*self._scope["applications"], path])

    def _remove_selected(self):
        selected = {item.data(Qt.ItemDataRole.UserRole) for item in self._list.selectedItems()}
        self._update_scope([path for path in self._scope["applications"] if path not in selected])
