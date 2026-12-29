"""Check the rendered text when Windows and Nemo use different themes."""

from collections import Counter

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QToolButton, QVBoxLayout, QWidget

from app.config.config import cfg
from app.storage.canvas_store import CanvasDocumentStore
from app.ui import style
from app.ui.canvas_ai_panel import CanvasAIPanel
from app.ui.canvas_library import CanvasLibrary
from app.ui.canvas_window import CanvasWindow


def _assert_rendered_text(widget, theme, *, dark, accent=False):
    pixmap = widget.grab()
    image = QImage(pixmap.size(), QImage.Format.Format_RGB32)
    image.fill(QColor(theme["bg_solid"]))
    with QPainter(image) as painter:
        painter.drawImage(0, 0, pixmap.toImage())

    # Ignore borders and examine the text and background inside the control.
    pixels = Counter(
        image.pixelColor(x, y).lightness()
        for x in range(image.width() // 8, image.width() * 7 // 8)
        for y in range(image.height() // 4, image.height() * 3 // 4)
    )
    background = pixels.most_common(1)[0][0]
    if accent:
        expected_background = QColor(theme["accent"]).lightness()
        assert abs(background - expected_background) < 10
        dark = QColor(style.contrasting_text(theme["accent"])).lightness() > 175
        if dark:
            assert sum(count for value, count in pixels.items() if value > 220) > 10
        else:
            assert sum(count for value, count in pixels.items() if value < 55) > 10
    elif dark:
        assert background < 100
        assert sum(count for value, count in pixels.items() if value > 175) > 10
    else:
        assert background > 175
        assert sum(count for value, count in pixels.items() if value < 100) > 10


def _assert_rendered_icon(widget, theme, *, dark):
    pixmap = widget.grab()
    image = QImage(pixmap.size(), QImage.Format.Format_RGB32)
    image.fill(QColor(theme["surface_solid"]))
    with QPainter(image) as painter:
        painter.drawImage(0, 0, pixmap.toImage())
    pixels = [
        image.pixelColor(x, y).lightness()
        for x in range(image.width() // 5, image.width() * 4 // 5)
        for y in range(image.height() // 5, image.height() * 4 // 5)
    ]
    assert any(value < 130 if not dark else value > 165 for value in pixels)
def test_canvas_controls_follow_app_theme_with_dark_system_scheme(
    qapp, qtbot, tmp_path, isolate_canvas_editor_geometry,
):
    previous_theme = style._current_theme_name
    previous_setting = cfg.get(cfg.theme)
    previous_stylesheet = qapp.styleSheet()
    hints = qapp.styleHints()
    set_color_scheme = getattr(hints, "setColorScheme", None)
    previous_scheme = hints.colorScheme() if set_color_scheme is not None else None

    try:
        if set_color_scheme is not None:
            set_color_scheme(Qt.ColorScheme.Dark)
        cfg.set(cfg.theme, "almond", save=False)
        qapp.setStyleSheet(style.apply_theme("almond"))
        store = CanvasDocumentStore(tmp_path)
        store.create("Design Review")
        main = QWidget()
        library = CanvasLibrary(store=store, dist_dir=tmp_path, parent=main)
        QVBoxLayout(main).addWidget(library)
        editor = CanvasWindow(store=store, dist_dir=tmp_path)
        panel = CanvasAIPanel()
        for widget in (main, editor, panel):
            qtbot.addWidget(widget)
        file_buttons = []
        for action in editor._title_bar.file_actions:
            action.setEnabled(True)
            file_buttons.extend(
                widget for widget in action.associatedObjects() if isinstance(widget, QToolButton)
            )
        buttons = [
            library._new_button,
            *file_buttons,
        ]
        panel.set_status("Waiting for Canvas AI")
        panel._prompt.setPlainText("Create a mind map")
        panel.append_message("assistant", "What should the canvas contain?")
        main.resize(770, 400)
        main.show()
        editor.show()
        library._splitter.setSizes([210, 560])
        panel.resize(330, 420)
        panel.show()

        for name, dark in (("almond", False), ("obsidian", True)):
            cfg.set(cfg.theme, name, save=False)
            main.setStyleSheet(style.apply_theme(name))
            for widget in (main, library, editor, panel):
                widget.layout().activate()
                for button in buttons:
                    if button.property("canvasFileAction") or button is library._new_button:
                        _assert_rendered_icon(button, style.get_theme(name), dark=dark)
                    else:
                        _assert_rendered_text(button, style.get_theme(name), dark=dark)
            for editor_widget in (panel._prompt, panel._history):
                editor_widget.ensurePolished()
                palette = editor_widget.palette()
                assert palette.text().color() == QColor(style.get_theme(name)["text"])
                assert palette.base().color() == QColor(style.get_theme(name)["surface_solid"])
            _assert_rendered_text(library._open_button, style.get_theme(name), dark=dark, accent=True)
            _assert_rendered_text(panel._status, style.get_theme(name), dark=dark)
    finally:
        if set_color_scheme is not None:
            set_color_scheme(previous_scheme)
        cfg.set(cfg.theme, previous_setting, save=False)
        style.apply_theme(previous_theme)
        qapp.setStyleSheet(previous_stylesheet)
