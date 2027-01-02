"""Find and replace dialog used by the native Markdown editor."""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import QGroupBox, QHBoxLayout, QLabel, QVBoxLayout
from qfluentwidgets import CheckBox, LineEdit, PushButton

from app.i18n import t
from app.ui.style import ThemedDialog


class FindReplaceDialog(ThemedDialog):
    """Collect find and replace options and report them through Qt signals."""

    find_next_requested = pyqtSignal(str, bool, bool, bool)
    replace_requested = pyqtSignal(str, str, bool, bool, bool)
    replace_all_requested = pyqtSignal(str, str, bool, bool, bool)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("find.title"))
        self.setMinimumWidth(420)
        self.setWindowFlags(
            self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint
        )
        self._build_form()
        self._bind_shortcuts()

    def _build_form(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setSpacing(10)

        find_row = QHBoxLayout()
        find_row.addWidget(QLabel(t("find.findLabel")))
        self._find_input = LineEdit()
        self._find_input.setPlaceholderText(t("find.findPlaceholder"))
        self._find_input.setClearButtonEnabled(True)
        find_row.addWidget(self._find_input)
        root_layout.addLayout(find_row)

        replace_row = QHBoxLayout()
        replace_row.addWidget(QLabel(t("find.replaceLabel")))
        self._replace_input = LineEdit()
        self._replace_input.setPlaceholderText(t("find.replacePlaceholder"))
        self._replace_input.setClearButtonEnabled(True)
        replace_row.addWidget(self._replace_input)
        root_layout.addLayout(replace_row)

        options_box = QGroupBox(t("find.options"))
        options_layout = QHBoxLayout(options_box)
        self._case_cb = CheckBox(t("find.caseSensitive"))
        self._whole_cb = CheckBox(t("find.wholeWord"))
        self._regex_cb = CheckBox(t("find.regex"))
        for checkbox in (self._case_cb, self._whole_cb, self._regex_cb):
            options_layout.addWidget(checkbox)
        root_layout.addWidget(options_box)

        button_row = QHBoxLayout()
        self._find_btn = PushButton(t("find.findNext"))
        self._replace_btn = PushButton(t("find.replace"))
        self._replace_all_btn = PushButton(t("find.replaceAll"))
        self._close_btn = PushButton(t("common.close"))
        self._find_btn.clicked.connect(self._emit_find_next)
        self._replace_btn.clicked.connect(self._emit_replace)
        self._replace_all_btn.clicked.connect(self._emit_replace_all)
        self._close_btn.clicked.connect(self.close)
        for button in (self._find_btn, self._replace_btn, self._replace_all_btn):
            button_row.addWidget(button)
        button_row.addStretch()
        button_row.addWidget(self._close_btn)
        root_layout.addLayout(button_row)

        self._find_input.setFocus()

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("Escape"), self).activated.connect(self.close)
        self._find_input.returnPressed.connect(self._emit_find_next)
        self._replace_input.returnPressed.connect(self._emit_replace)

    def _query_options(self) -> tuple[str, bool, bool, bool]:
        return (
            self._find_input.text(),
            self._case_cb.isChecked(),
            self._whole_cb.isChecked(),
            self._regex_cb.isChecked(),
        )

    def _emit_find_next(self) -> None:
        query, case_sensitive, whole_word, use_regex = self._query_options()
        if query:
            self.find_next_requested.emit(query, case_sensitive, whole_word, use_regex)

    def _emit_replace(self) -> None:
        query, case_sensitive, whole_word, use_regex = self._query_options()
        if query:
            self.replace_requested.emit(
                query,
                self._replace_input.text(),
                case_sensitive,
                whole_word,
                use_regex,
            )

    def _emit_replace_all(self) -> None:
        query, case_sensitive, whole_word, use_regex = self._query_options()
        if query:
            self.replace_all_requested.emit(
                query,
                self._replace_input.text(),
                case_sensitive,
                whole_word,
                use_regex,
            )

    def set_initial_text(self, text: str) -> None:
        """Fill and select the find field when the editor has a selection."""

        if text:
            self._find_input.setText(text)
            self._find_input.selectAll()
