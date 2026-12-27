"""Main window caption, navigation, and global drawer controls."""

from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QFont, QPalette
from PyQt6.QtWidgets import QApplication, QWidget

from app import i18n
from app.i18n import t
from app.ui.resize_filter import ResizeFilter
from app.ui.style import THEMES, _build_custom_qss
from app.ui.title_bar import TitleBar


def test_caption_clicks_work_inside_the_resize_border(qapp, qtbot, monkeypatch):
    window = QWidget()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.resize(640, 360)
    window._snap_mgr = None
    window.is_maximized = False
    for name in ('_minimize', '_hide_to_tray', '_toggle_session_panel', '_start_screenshot', '_switch_view'):
        setattr(window, name, Mock())

    def toggle_maximize():
        window.is_maximized = not window.is_maximized
        title_bar.update_max_btn(window.is_maximized)

    window._toggle_maximize = toggle_maximize
    title_bar = TitleBar(window)
    title_bar.resize(window.width(), title_bar.height())
    qtbot.addWidget(window)
    window.show()

    minimize, maximize, close = title_bar._min_btn, title_bar._max_btn, title_bar._close_btn
    assert maximize.x() - minimize.x() == close.x() - maximize.x() == 46
    assert close.geometry().right() == title_bar.width() - 1

    resize_filter = ResizeFilter(window)
    resize_filter.install()
    monkeypatch.setattr(QApplication, 'topLevelAt', lambda pos: window)
    monkeypatch.setattr(QApplication, 'widgetAt', lambda pos: window.childAt(window.mapFromGlobal(pos)))
    try:
        qtbot.mouseClick(minimize, Qt.MouseButton.LeftButton, pos=QPoint(23, 8))
        assert window._minimize.call_count == 1

        qtbot.mouseClick(maximize, Qt.MouseButton.LeftButton, pos=QPoint(23, 8))
        assert maximize.accessibleName() == t('titlebar.restore')
        qtbot.mouseClick(maximize, Qt.MouseButton.LeftButton)
        assert maximize.accessibleName() == t('titlebar.maximize')

        qtbot.mouseClick(close, Qt.MouseButton.LeftButton, pos=QPoint(38, 18))
        assert window._hide_to_tray.call_count == 1
        qtbot.mouseClick(close, Qt.MouseButton.LeftButton, pos=QPoint(44, 18))
        assert window._hide_to_tray.call_count == 1
        assert resize_filter.recently_resized
    finally:
        resize_filter.set_enabled(False)
        qapp.removeEventFilter(resize_filter)


@pytest.mark.parametrize("language", ["zh", "en"])
def test_module_navigation_centers_and_keeps_labels_at_minimum_width(qapp, qtbot, monkeypatch, language):
    monkeypatch.setattr(i18n, "_current_lang", language)
    window = QWidget()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    for name in (
        "_minimize", "_toggle_maximize", "_hide_to_tray", "_toggle_session_panel",
        "_start_screenshot", "_switch_view",
    ):
        setattr(window, name, Mock())
    bar = TitleBar(window)
    window.setStyleSheet(_build_custom_qss(THEMES["pure_white"]))
    qtbot.addWidget(window)
    window.show()

    def bounds(widget):
        return QRect(widget.mapTo(bar, QPoint()), widget.size())

    for width in (320, 375, 376, 520, 521, 640, 1120, 1680):
        window.resize(width, 420)
        bar.resize(width, bar.height())
        qapp.processEvents()
        left_control = bar._search_button if width <= 560 else bar._chat_search
        assert left_control.isVisible()
        assert bar._chat_search.isVisible() == (width > 560)
        module_rect = bounds(bar._module_nav)
        assert module_rect.width() == sum(button.width() for button in bar._module_buttons.values()) + 12
        required_width = 2 * max(bar._leading.width(), bar._tools.width()) + module_rect.width() + 16
        if width >= required_width:
            assert abs(module_rect.center().x() - bar.rect().center().x()) <= 1
        assert bounds(bar._chat_toggle).left() == 6
        assert bounds(bar._screenshot_btn).right() == width - 7
        for key, button in bar._module_buttons.items():
            assert button.text() == t(f"nav.{key}")
            assert button.visibleRegion().contains(button.rect())
            assert button.font().pixelSize() == 16
            assert button.font().weight() == QFont.Weight.Bold
            assert button.font().letterSpacing() == 2
            assert button.width() >= button.fontMetrics().horizontalAdvance(button.text()) + 2

    chat = bar._module_buttons["chat"]
    assert chat.isChecked()
    selected_pixel = chat.grab().toImage().pixelColor(chat.width() // 2, 5)
    assert selected_pixel.name() == "#292929"
    notes = bar._module_buttons["notes"]
    qtbot.mousePress(notes, Qt.MouseButton.LeftButton)
    assert chat.isChecked()
    assert notes.isDown()
    pressed_pixel = notes.grab().toImage().pixelColor(notes.width() // 2, 5)
    assert pressed_pixel.alpha() == 0 or pressed_pixel.lightness() > 200
    qtbot.mouseRelease(notes, Qt.MouseButton.LeftButton)
    assert notes.isChecked()
    assert not chat.isChecked()


def test_main_navigation_preserves_the_page_when_opening_stickies(qtbot, notes, tmp_path, monkeypatch):
    import app.ui.canvas_library as canvas_library
    import app.ui.canvas_window as canvas_window
    from app.ui.main_window import MainWindow
    from app.ui.notes_dialog import NotesPanel
    from app.ui.sticky_note_controller import StickyNoteController
    from qfluentwidgets import FluentWindow

    class TestWindow(MainWindow):
        def __init__(self):
            FluentWindow.__init__(self)
            self.navigationInterface.displayModeChanged.disconnect()
            self._title_bar = TitleBar(self)
            self.setTitleBar(self._title_bar)
            self._notes = notes
            self._llm_gateway = object()
            self._canvas_library = None
            self._snap_mgr = None
            self._build_ui()
            self._sticky_note_controller = StickyNoteController(notes, parent=self)

        showEvent = FluentWindow.showEvent
        closeEvent = FluentWindow.closeEvent
        resizeEvent = FluentWindow.resizeEvent

        def _show_window(self):
            self.show()

    store = canvas_library.CanvasDocumentStore(tmp_path / "canvases")
    document = store.create("Board")
    first = notes.create("First note", "Example body")
    notes.create("Second note", "Another example")
    monkeypatch.setattr(canvas_library, "CanvasDocumentStore", lambda: store)
    editor = Mock()
    monkeypatch.setattr(canvas_window, "CanvasWindow", editor)
    window = TestWindow()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.resize(440, 700)
    qtbot.addWidget(window)
    window.show()

    bar = window._title_bar
    nav = bar._module_buttons
    canvas_button = nav["canvas"]
    sticky_button = window._title_bar._sticky_button
    chat_page = window.stackedWidget.currentWidget()
    assert not window.stackedWidget.isAnimationEnabled()
    assert chat_page.objectName() == "chatInterface"
    assert window._canvas_library is None
    assert canvas_button.visibleRegion().contains(canvas_button.rect())
    assert sticky_button.visibleRegion().contains(sticky_button.rect())

    qtbot.mouseClick(sticky_button, Qt.MouseButton.LeftButton)
    drawer = window._sticky_drawer
    assert drawer.isVisible()
    assert not drawer.isWindow()
    assert drawer.window() is window
    assert window.stackedWidget.currentWidget() is chat_page
    window.resize(520, 760)
    qtbot.waitUntil(lambda: drawer.geometry().right() == drawer.parentWidget().rect().right())
    qtbot.mouseClick(sticky_button, Qt.MouseButton.LeftButton)
    assert drawer.isHidden()
    window.resize(440, 700)

    qtbot.mouseClick(nav["notes"], Qt.MouseButton.LeftButton)
    workspace = window._notes_workspace
    notes_page = window.stackedWidget.currentWidget()
    assert notes_page.objectName() == "notesInterface"
    assert workspace.isVisible()
    assert not workspace.isWindow()
    assert workspace.window() is window
    assert workspace.width() <= 440
    assert workspace._assistant.isHidden()
    assert workspace._reopen_agent_button.isVisible()
    assert bar._notes_assistant_button.isVisible()
    assert bar._notes_assistant_button.toolTip() == t("titlebar.showNotesAssistant")
    qtbot.mouseClick(bar._notes_assistant_button, Qt.MouseButton.LeftButton)
    assert not workspace._assistant.isHidden()
    assert bar._notes_assistant_button.toolTip() == t("titlebar.hideNotesAssistant")
    qtbot.mouseClick(bar._notes_assistant_button, Qt.MouseButton.LeftButton)
    assert workspace._assistant.isHidden()
    # The workspace scans the vault on a worker thread, so wait for the first note to open.
    qtbot.waitUntil(lambda: workspace._current_note_id == first.id)
    for button in (
        workspace._new_note_button, workspace._new_folder_button,
        workspace._open_vault_button, workspace._change_vault_button,
    ):
        assert not button.text()
        assert button.accessibleName() == button.toolTip()
        assert button.parentWidget().parentWidget() is workspace._sidebar

    assert bar._search_button.isVisible()
    workspace.apply_search = Mock(wraps=workspace.apply_search)
    qtbot.mouseClick(bar._search_button, Qt.MouseButton.LeftButton)
    assert bar._search_menu.isVisible()
    qtbot.keyClicks(bar._compact_search, "Second")
    qtbot.keyClick(bar._compact_search, Qt.Key.Key_Return)
    assert bar._search_menu.isHidden()
    workspace.apply_search.assert_called_with("Second")
    qtbot.waitUntil(lambda: workspace._note_list.topLevelItemCount() == 1)
    assert workspace._note_list.topLevelItem(0).text(0) == "Second note"
    assert workspace._current_note_id == first.id
    window.resize(640, 700)
    assert bar._notes_search.isVisible()
    assert bar._notes_search.text() == "Second"
    bar._notes_search.clear()
    qtbot.waitUntil(lambda: workspace._note_list.topLevelItemCount() == 2)
    window.resize(440, 700)

    qtbot.mouseClick(window._title_bar._notes_toggle, Qt.MouseButton.LeftButton)
    assert workspace._sidebar.isHidden()
    qtbot.mouseClick(window._title_bar._notes_toggle, Qt.MouseButton.LeftButton)
    assert workspace._sidebar.isVisible()

    assert not window.findChildren(NotesPanel)
    assert not hasattr(workspace, "_sticky_button")
    window._sticky_note_controller.open_manager()
    assert window._sticky_drawer is drawer
    assert drawer.isVisible()
    assert window.stackedWidget.currentWidget() is notes_page
    assert nav["notes"].isChecked()
    assert workspace._current_note_id == first.id
    window._sticky_note_controller.open_manager()
    assert drawer.isVisible()
    drawer.close_requested.emit()
    assert drawer.isHidden()
    assert canvas_button.visibleRegion().contains(canvas_button.rect())
    qtbot.mouseClick(canvas_button, Qt.MouseButton.LeftButton)

    library = window._canvas_library
    assert nav["canvas"].isChecked()
    assert window.stackedWidget.currentWidget() is library.parentWidget()
    assert library.isVisible()
    assert not library.isWindow()
    assert library.width() <= 440
    assert library._documents.item(0).data(Qt.ItemDataRole.UserRole) == document.document_id
    assert window._title_bar._notes_search.isHidden()
    assert bar._canvas_toggle.isVisible()
    assert bar._canvas_ai_button.isHidden()
    assert bar._search_button.isVisible()
    assert bar._search_button.toolTip() == t("canvas.library.search")

    qtbot.mouseClick(bar._canvas_toggle, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: library._splitter.sizes()[0] == 0)
    qtbot.mouseClick(bar._canvas_toggle, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: library._splitter.sizes()[0] > 0)

    qtbot.mouseClick(bar._search_button, Qt.MouseButton.LeftButton)
    assert bar._search_menu.isVisible()
    qtbot.keyClicks(bar._compact_search, "Board")
    qtbot.keyClick(bar._compact_search, Qt.Key.Key_Return)
    assert bar._search_menu.isHidden()
    assert library._documents.count() == 1
    assert bar._canvas_search.text() == "Board"
    bar.set_canvas_search_text("")
    qtbot.waitUntil(lambda: library._search.text() == "")
    editor.assert_not_called()

    qtbot.mouseClick(sticky_button, Qt.MouseButton.LeftButton)
    assert drawer.isVisible()
    assert window.stackedWidget.currentWidget() is library.parentWidget()
    assert nav["canvas"].isChecked()
    qtbot.mouseClick(sticky_button, Qt.MouseButton.LeftButton)
    assert drawer.isHidden()

    created_from_chat = store.create(
        "Generated from chat",
        elements=[{
            "id": "generated-node",
            "type": "geometry",
            "shape": "rectangle",
            "points": [[0, 0], [100, 60]],
        }],
    )
    qtbot.mouseClick(nav["chat"], Qt.MouseButton.LeftButton)
    assert window.stackedWidget.currentWidget().objectName() == "chatInterface"
    qtbot.mouseClick(nav["canvas"], Qt.MouseButton.LeftButton)
    assert window._canvas_library is library
    assert library.isVisible()
    assert any(
        library._documents.item(row).data(Qt.ItemDataRole.UserRole) == created_from_chat.document_id
        for row in range(library._documents.count())
    )


def test_invalid_active_view_index_is_ignored(qapp, qtbot):
    window = QWidget()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.resize(640, 360)
    window._snap_mgr = None
    window.is_maximized = False
    window._pages = [QWidget(), QWidget()]
    window._switch_view = Mock()
    window._minimize = Mock()
    window._toggle_maximize = Mock()
    window._hide_to_tray = Mock()
    window._toggle_session_panel = Mock()
    window._start_screenshot = Mock()
    title_bar = TitleBar(window)
    qtbot.addWidget(window)

    title_bar.set_active_view(1)
    title_bar.set_active_view(-1)
    title_bar.set_active_view(3)

    assert title_bar._module_buttons["notes"].isChecked()
    window._switch_view.assert_not_called()


@pytest.mark.parametrize("has_config, saved_maximized", [(False, False), (True, False), (True, True)])
def test_main_window_restores_saved_geometry_or_maximizes_first_run(
    qapp, qtbot, tmp_path, monkeypatch, has_config, saved_maximized
):
    import app.config.config as config_module
    import app.ui.main_window as main_window
    from app.config.config import cfg
    from app.ui.main_window import MainWindow

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    if has_config:
        (config_dir / "app_config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_DIR", config_dir)

    def get_value(item):
        if item is cfg.minimizeTo:
            return "tray"
        if item is cfg.windowWidth:
            return 910
        if item is cfg.windowHeight:
            return 780
        if item is cfg.windowMaximized:
            return saved_maximized
        raise AssertionError(f"Unexpected config item {item!r}")

    monkeypatch.setattr(main_window.cfg, "get", get_value)
    window = QWidget()
    window._title_bar = Mock()
    window.setResizeEnabled = Mock()
    qtbot.addWidget(window)

    MainWindow._build_window(window)

    screen = QApplication.primaryScreen().availableGeometry()
    assert window._is_maximized is (not has_config or saved_maximized)
    if window._is_maximized:
        assert window.geometry() == screen
    else:
        assert window.geometry() == QRect(
            screen.x() + (screen.width() - 910) // 2,
            screen.y() + (screen.height() - 780) // 2,
            910,
            780,
        )
    window._title_bar.update_max_btn.assert_called_once_with(window._is_maximized)


def test_main_window_persists_maximized_state(qapp, monkeypatch):
    import app.ui.main_window as main_window
    from app.config.config import cfg
    from app.ui.main_window import MainWindow

    window = QWidget()
    window._chat_splitter = Mock()
    window._chat_splitter.sizes.return_value = [160, 400]
    window._normal_geometry = Mock(return_value=QRect(20, 30, 900, 700))
    window.is_maximized = True
    saved = []
    monkeypatch.setattr(main_window.cfg, "set", lambda item, value: saved.append((item, value)))

    MainWindow._persist_layout(window)

    assert (cfg.windowWidth, 900) in saved
    assert (cfg.windowHeight, 700) in saved
    assert (cfg.windowMaximized, True) in saved


def test_maximize_restores_the_saved_window_geometry(qapp, qtbot):
    from app.ui.main_window import MainWindow

    class TestWindow(QWidget):
        @property
        def is_maximized(self):
            return getattr(self, "_is_maximized", False)

    window = TestWindow()
    window.resize(910, 780)
    window.move(25, 35)
    window._snap_mgr = Mock(is_snapped=False)
    window._title_bar = Mock()
    window._sync_window_corner_preference = Mock()
    qtbot.addWidget(window)
    original_geometry = window.geometry()

    MainWindow._toggle_maximize(window)

    assert window.geometry() == qapp.primaryScreen().availableGeometry()
    assert window._pre_max_geo == original_geometry

    MainWindow._toggle_maximize(window)

    assert window.geometry() == original_geometry
    assert window._sync_window_corner_preference.call_count == 2


def test_chat_canvas_action_switches_to_canvas_before_opening_document(monkeypatch):
    import app.ui.main_window as main_window
    from app.ui.main_window import MainWindow

    window = Mock()
    window._canvas_library.open_document.return_value = True

    MainWindow._open_chat_canvas(window, "canvas-document")

    window._switch_view.assert_called_once_with(main_window._CANVAS_VIEW_INDEX)
    window._canvas_library.open_document.assert_called_once_with("canvas-document")
    window._on_notify.assert_not_called()


def test_hiding_main_window_saves_its_size_and_maximized_state(qtbot, monkeypatch):
    import app.ui.main_window as main_window
    from app.ui.main_window import MainWindow

    window = QWidget()
    window._persist_layout = Mock()
    qtbot.addWidget(window)
    window.show()
    save = Mock()
    monkeypatch.setattr(main_window.cfg, "save", save)

    MainWindow._hide_to_tray(window)

    assert window.isHidden()
    window._persist_layout.assert_called_once_with()
    save.assert_called_once_with()
