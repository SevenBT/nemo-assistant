"""Main window caption, navigation, and global drawer controls."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QFont, QMouseEvent, QPalette
from PyQt6.QtWidgets import QApplication, QLabel, QWidget
from qfluentwidgets import FluentIcon

from app import i18n
from app.i18n import t
from app.ui.resize_filter import ResizeFilter
from app.ui.sidebar_metrics import LIST_SIDEBAR_COLLAPSE_WIDTH, LIST_SIDEBAR_MIN_WIDTH
from app.ui.style import THEMES, _build_custom_qss
from app.ui.title_bar import TitleBar, _SidebarToggleButton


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
        "_toggle_notes_list", "_toggle_canvas_list", "_start_screenshot", "_switch_view",
    ):
        setattr(window, name, Mock())
    bar = TitleBar(window)
    window.setStyleSheet(_build_custom_qss(THEMES["pure_white"]))
    qtbot.addWidget(window)
    window.show()

    def bounds(widget):
        return QRect(widget.mapTo(bar, QPoint()), widget.size())

    assert bar.height() == 48
    for width in (320, 375, 376, 520, 521, 640, 1120, 1680):
        window.resize(width, 420)
        bar.resize(width, bar.height())
        qapp.processEvents()
        view_snapshots = []
        for view in (0, 1, 2):
            bar.set_canvas_ai_available(view == 2)
            bar.set_active_view(view)
            qapp.processEvents()
            module_rect = bounds(bar._module_nav)
            layout = bar._module_nav.layout()
            gap = layout.spacing()
            assert module_rect.width() == (
                sum(button.width() for button in bar._module_buttons.values())
                + gap * (len(bar._module_buttons) - 1)
                + 8
            )
            assert module_rect.height() == 36
            assert bounds(bar._leading).left() == 6
            active_toggle = (
                bar._chat_toggle, bar._notes_toggle, bar._canvas_toggle
            )[view]
            assert active_toggle.isVisible()
            assert bounds(active_toggle).left() == 6
            assert bounds(active_toggle).right() == bounds(bar._leading).right()

            rects = [("leading", bounds(bar._leading)), ("module", module_rect)]
            if bar._tools.isVisible():
                rects.append(("tools", bounds(bar._tools)))
            if bar._utility_tools.isVisible():
                rects.append(("utility", bounds(bar._utility_tools)))
            rects.extend([
                ("min", bounds(bar._min_btn)),
                ("max", bounds(bar._max_btn)),
                ("close", bounds(bar._close_btn)),
            ])
            rects.sort(key=lambda item: item[1].left())
            for (name_a, rect_a), (name_b, rect_b) in zip(rects, rects[1:]):
                assert rect_a.right() < rect_b.left(), (
                    f"{language} width={width} view={view}: {name_a} overlaps {name_b}"
                )
            for name, rect in rects:
                assert rect.left() >= 0 and rect.right() <= width, (
                    f"{language} width={width} view={view}: {name} out of bounds"
                )
            if width >= 1120:
                assert abs(module_rect.center().x() - bar.rect().center().x()) <= 1
            if width >= 640:
                assert bar._utility_tools.isVisible()
                utility_rect = bounds(bar._utility_tools)
                assert utility_rect.left() - module_rect.right() >= 8
                assert bar._utility_tools.width() == 72
                assert bar._utility_tools.height() == 38
            for key, button in bar._module_buttons.items():
                assert button.text() == t(f"nav.{key}")
                assert button.visibleRegion().contains(button.rect())
                if width >= 1120:
                    assert button.font().pixelSize() == 17
                elif width >= 640:
                    assert 14 <= button.font().pixelSize() <= 17
                else:
                    assert 8 <= button.font().pixelSize() <= 17
                assert button.font().weight() == QFont.Weight.Bold
                expected_spacing = 2 if button.font().pixelSize() >= 14 else (
                    1 if button.font().pixelSize() >= 11 else 0
                )
                assert button.font().letterSpacing() == expected_spacing
                assert button.width() >= button.fontMetrics().horizontalAdvance(button.text()) + 2
            view_snapshots.append((
                tuple(button.geometry().getRect() for button in bar._module_buttons.values()),
                module_rect.getRect(),
                bounds(bar._utility_tools).getRect(),
                bar._utility_tools.isVisible(),
            ))
        assert all(snapshot == view_snapshots[0] for snapshot in view_snapshots)

    bar.set_canvas_ai_available(False)
    bar.set_active_view(0)
    qapp.processEvents()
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


def test_top_level_tabs_and_tools_stay_fixed_across_views(qapp, qtbot, monkeypatch):
    monkeypatch.setattr(i18n, "_current_lang", "zh")
    window = QWidget()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    for name in (
        "_minimize", "_toggle_maximize", "_hide_to_tray", "_toggle_session_panel",
        "_start_screenshot", "_switch_view", "_toggle_sticky_manager", "_open_settings",
    ):
        setattr(window, name, Mock())
    bar = TitleBar(window)
    window.setStyleSheet(_build_custom_qss(THEMES["pure_white"]))
    qtbot.addWidget(window)
    window.resize(1200, 420)
    window.show()
    bar.resize(1200, bar.height())
    qapp.processEvents()

    def bounds(widget):
        return QRect(widget.mapTo(bar, QPoint()), widget.size())

    snapshots = []
    for index, available in ((0, None), (1, None), (2, False), (2, True), (1, None), (0, None)):
        if available is not None:
            bar.set_canvas_ai_available(available)
        bar.set_active_view(index)
        qapp.processEvents()
        snapshots.append((
            tuple(bounds(button).getRect() for button in bar._module_buttons.values()),
            bounds(bar._utility_tools).getRect(),
        ))
    assert all(snapshot == snapshots[0] for snapshot in snapshots)

    module_rect = bounds(bar._module_nav)
    utility_rect = bounds(bar._utility_tools)
    assert bar._utility_tools.objectName() == "titleUtilityCapsule"
    assert bar._utility_tools.graphicsEffect() is not None
    assert utility_rect.width() == 72
    assert utility_rect.height() == 38
    assert bar._sticky_button._icon == FluentIcon.QUICK_NOTE
    assert bar._screenshot_btn._icon == FluentIcon.CLIPPING_TOOL
    assert bar._settings_button._icon == FluentIcon.SETTING
    assert bar._settings_button.isVisible()
    assert bar._settings_button.accessibleName() == t("tray.settings")
    assert bar._sticky_button.iconSize().width() == 18
    assert bar._screenshot_btn.iconSize().width() == 18

    bar.set_canvas_ai_available(False)
    bar.set_active_view(1)
    bar.set_notes_assistant_visible(True)
    qapp.processEvents()
    assistant_rect = bounds(bar._notes_assistant_button)
    assert bar._notes_assistant_button.isVisible()
    assert assistant_rect.left() - (utility_rect.x() + utility_rect.width()) == 6

    # The assistant toggle disappears in Chat, while the capsule keeps the
    # exact same right-aligned position and leaves its slot reserved.
    bar.set_active_view(0)
    qapp.processEvents()
    assert not bar._notes_assistant_button.isVisible()
    assert bounds(bar._utility_tools).getRect() == utility_rect.getRect()
    assert module_rect.center().x() == bar.rect().center().x()


def test_settings_button_opens_settings_and_titlebar_right_click_has_no_menu(qapp, qtbot):
    window = QWidget()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    for name in (
        "_minimize", "_toggle_maximize", "_hide_to_tray", "_toggle_session_panel",
        "_start_screenshot", "_switch_view", "_open_settings",
    ):
        setattr(window, name, Mock())
    bar = TitleBar(window)
    qtbot.addWidget(window)
    window.show()
    qapp.processEvents()

    qtbot.mouseClick(bar._settings_button, Qt.MouseButton.LeftButton)
    window._open_settings.assert_called_once()

    assert not hasattr(bar, "_show_context_menu")
    qtbot.mouseClick(bar, Qt.MouseButton.RightButton)
    assert QApplication.activePopupWidget() is None


def test_open_settings_reuses_visible_settings_dialog():
    from types import SimpleNamespace

    from app.ui.main_window import MainWindow

    dialog = Mock()
    dialog.isVisible.return_value = True
    window = SimpleNamespace(_settings_dialog=dialog)

    MainWindow._open_settings(window)

    dialog.raise_.assert_called_once_with()
    dialog.activateWindow.assert_called_once_with()


def test_utility_capsule_checked_state_uses_theme_tint(qapp, qtbot, monkeypatch):
    monkeypatch.setattr(
        "app.ui.title_bar.get_current_theme", lambda: THEMES["pure_white"]
    )
    window = QWidget()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    for name in (
        "_minimize", "_toggle_maximize", "_hide_to_tray", "_toggle_session_panel",
        "_toggle_notes_list", "_toggle_canvas_list", "_start_screenshot", "_switch_view",
        "_toggle_sticky_manager",
    ):
        setattr(window, name, Mock())
    bar = TitleBar(window)
    window.setStyleSheet(_build_custom_qss(THEMES["pure_white"]))
    qtbot.addWidget(window)
    window.resize(800, 420)
    window.show()
    bar.resize(800, bar.height())
    bar.set_active_view(0)
    bar.set_sticky_manager_open(True)
    qapp.processEvents()

    assert bar._sticky_button.isCheckable()
    assert bar._sticky_button.isChecked()
    image = bar._utility_tools.grab().toImage()
    sticky = bar._sticky_button.geometry()
    screenshot = bar._screenshot_btn.geometry()
    selected = image.pixelColor(
        sticky.x() + sticky.width() // 2, sticky.y() + 4
    )
    idle = image.pixelColor(
        screenshot.x() + screenshot.width() // 2, screenshot.y() + 4
    )
    assert selected.red() == selected.green() == selected.blue()
    assert 220 <= selected.red() <= 240
    assert idle.red() >= 250

    bar.set_sticky_manager_open(False)
    qapp.processEvents()
    cleared = bar._utility_tools.grab().toImage().pixelColor(
        sticky.x() + sticky.width() // 2, sticky.y() + 4
    )
    assert cleared.red() >= 250


def test_view_list_toggles_use_sidebar_panel_icon(qapp):
    window = QWidget()
    for name in (
        "_minimize", "_toggle_maximize", "_hide_to_tray", "_toggle_session_panel",
        "_start_screenshot", "_switch_view",
    ):
        setattr(window, name, Mock())
    bar = TitleBar(window)
    for button in (bar._chat_toggle, bar._notes_toggle, bar._canvas_toggle):
        assert isinstance(button, _SidebarToggleButton)
        assert button._panel_visible

    bar.set_notes_list_visible(False)
    bar.set_active_view(1)
    assert not bar._notes_toggle._panel_visible
    bar.set_notes_list_visible(True)
    assert bar._notes_toggle._panel_visible


def test_inactive_module_tab_has_no_focus_outline(qapp, qtbot):
    window = QWidget()
    for name in (
        "_minimize", "_toggle_maximize", "_hide_to_tray", "_toggle_session_panel",
        "_toggle_notes_list", "_toggle_canvas_list", "_start_screenshot", "_switch_view",
    ):
        setattr(window, name, Mock())
    bar = TitleBar(window)
    window.setStyleSheet(_build_custom_qss(THEMES["pure_white"]))
    qtbot.addWidget(window)
    window.resize(800, 420)
    window.show()
    bar.set_active_view(2)
    chat = bar._module_buttons["chat"]
    chat.setFocus()
    qapp.processEvents()
    assert chat.hasFocus()
    image = chat.grab().toImage()
    for x, y in (
        (1, image.height() // 2),
        (image.width() // 2, 0),
        (image.width() - 2, image.height() // 2),
    ):
        assert image.pixelColor(x, y).alpha() == 0


def test_session_panel_search_sits_inline_and_filters_sessions(qapp, qtbot):
    from app.models.session import Session
    from app.ui.session_panel import SessionPanel

    panel = SessionPanel()
    qtbot.addWidget(panel)
    panel.resize(320, 420)
    panel.load([
        Session(id="alpha", title="Alpha planning"),
        Session(id="beta", title="Beta retro"),
    ])
    panel.show()
    search = panel._search
    assert search.isVisibleTo(panel)
    assert search.placeholderText() == t("titlebar.searchSessions")
    title = panel.findChild(QLabel, "panelTitle")
    assert title is not None
    assert search.geometry().left() > title.geometry().right()
    assert abs(search.geometry().center().y() - title.geometry().center().y()) <= 2
    search.setText("beta")
    qtbot.waitUntil(lambda: panel._list.count() == 1)
    assert [session.title for session in panel._visible_sessions()] == ["Beta retro"]
    search.clear()
    qtbot.waitUntil(lambda: panel._list.count() == 2)


def test_switching_views_keeps_last_canvas_page(qapp):
    from app.ui.main_window import MainWindow

    pages = [QWidget(), QWidget(), QWidget()]
    library = SimpleNamespace(
        show_library=Mock(),
        current_editor=Mock(return_value="editor"),
    )
    window = SimpleNamespace(
        _pages=pages,
        _canvas_library=library,
        _title_bar=Mock(),
        switchTo=Mock(),
        _on_canvas_editor_changed=Mock(),
    )
    MainWindow._switch_view(window, 0)
    library.show_library.assert_not_called()
    window._on_canvas_editor_changed.assert_not_called()
    MainWindow._switch_view(window, 2)
    library.show_library.assert_not_called()
    window._on_canvas_editor_changed.assert_called_once_with("editor")


def test_main_navigation_preserves_the_page_when_opening_stickies(qtbot, qapp, notes, tmp_path, monkeypatch):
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
        resizeEvent = MainWindow.resizeEvent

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
    session_search = window._session_panel._search
    assert window._session_panel.layout().contentsMargins().top() == 0
    assert session_search.isVisibleTo(window._session_panel)
    assert session_search.placeholderText() == t("titlebar.searchSessions")
    assert bar._chat_toggle._panel_visible
    qtbot.mouseClick(bar._chat_toggle, Qt.MouseButton.LeftButton)
    assert window._session_panel.isHidden()
    assert not bar._chat_toggle._panel_visible
    qtbot.mouseClick(bar._chat_toggle, Qt.MouseButton.LeftButton)
    assert window._session_panel.isVisible()
    assert bar._chat_toggle._panel_visible
    window.resize(900, 700)
    qapp.processEvents()
    assert window._chat_sidebar_handle is window._chat_splitter.handle(1)
    chat_handle = window._chat_sidebar_handle
    qtbot.mousePress(chat_handle, Qt.MouseButton.LeftButton, pos=chat_handle.rect().center())
    qapp.processEvents()
    assert window._sidebar_dragging

    start_width = float(window._chat_splitter.sizes()[0])
    press = chat_handle.rect().center()
    press_x = float(chat_handle.mapTo(window._chat_splitter, press).x())
    handle_y = chat_handle.mapTo(window._chat_splitter, press).y()

    def move_chat_sidebar(pointer_width):
        x = int(round(press_x + pointer_width - start_width))
        global_pos = window._chat_splitter.mapToGlobal(QPoint(x, handle_y))
        local_pos = chat_handle.mapFromGlobal(global_pos)
        event = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(local_pos),
            QPointF(global_pos),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(chat_handle, event)
        qapp.processEvents()

    move_chat_sidebar(LIST_SIDEBAR_COLLAPSE_WIDTH - 1)
    assert window._chat_splitter.sizes()[0] == 0
    assert window._session_panel.isVisible()
    assert not bar._chat_toggle._panel_visible

    move_chat_sidebar(LIST_SIDEBAR_MIN_WIDTH - 30)
    assert abs(window._chat_splitter.sizes()[0] - LIST_SIDEBAR_MIN_WIDTH) <= 2
    assert window._session_panel.isVisible()
    assert bar._chat_toggle._panel_visible

    qtbot.mouseRelease(chat_handle, Qt.MouseButton.LeftButton, pos=chat_handle.rect().center())
    qtbot.waitUntil(lambda: not window._sidebar_dragging)
    assert chat_handle.cursor().shape() == Qt.CursorShape.ArrowCursor
    QApplication.sendEvent(chat_handle, QEvent(QEvent.Type.Enter))
    assert chat_handle.cursor().shape() == Qt.CursorShape.SplitHCursor
    chat_total = window._chat_splitter.width()
    slack_width = (LIST_SIDEBAR_COLLAPSE_WIDTH + LIST_SIDEBAR_MIN_WIDTH) // 2
    window._sidebar_dragging = True
    window._chat_splitter.setSizes([slack_width, max(1, chat_total - slack_width)])
    qapp.processEvents()
    assert LIST_SIDEBAR_COLLAPSE_WIDTH < window._chat_splitter.sizes()[0] < LIST_SIDEBAR_MIN_WIDTH, (
        window._chat_splitter.sizes(), chat_total
    )
    window._on_splitter_moved(slack_width, 0)
    assert window._session_panel.isVisible()
    assert bar._chat_toggle._panel_visible
    window._finish_session_sidebar_drag()
    qapp.processEvents()
    assert chat_handle.cursor().shape() == Qt.CursorShape.ArrowCursor
    assert abs(window._chat_splitter.sizes()[0] - LIST_SIDEBAR_MIN_WIDTH) <= 2

    below_collapse = LIST_SIDEBAR_COLLAPSE_WIDTH - 10
    window._sidebar_dragging = True
    window._chat_splitter.setSizes([below_collapse, max(1, chat_total - below_collapse)])
    qapp.processEvents()
    assert 0 < window._chat_splitter.sizes()[0] <= LIST_SIDEBAR_COLLAPSE_WIDTH
    window._on_splitter_moved(below_collapse, 0)
    assert window._session_panel.isVisible()
    assert window._chat_splitter.sizes()[0] == 0
    assert not bar._chat_toggle._panel_visible

    above_collapse = LIST_SIDEBAR_MIN_WIDTH - 10
    current_total = sum(window._chat_splitter.sizes())
    window._chat_splitter.setSizes([
        above_collapse, max(1, current_total - above_collapse),
    ])
    qapp.processEvents()
    window._on_splitter_moved(above_collapse, 0)
    assert window._session_panel.isVisible()
    assert bar._chat_toggle._panel_visible
    window._finish_session_sidebar_drag()
    qapp.processEvents()
    assert abs(window._chat_splitter.sizes()[0] - LIST_SIDEBAR_MIN_WIDTH) <= 2

    window._sidebar_dragging = True
    window._chat_splitter.setSizes([below_collapse, max(1, chat_total - below_collapse)])
    qapp.processEvents()
    window._on_splitter_moved(below_collapse, 0)
    assert window._session_panel.isVisible()
    window._finish_session_sidebar_drag()
    assert window._session_panel.isHidden()
    assert not bar._chat_toggle._panel_visible
    qtbot.mouseClick(bar._chat_toggle, Qt.MouseButton.LeftButton)
    assert window._session_panel.isVisible()
    assert bar._chat_toggle._panel_visible
    window.resize(440, 700)
    qapp.processEvents()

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
    assert bar._utility_tools.isVisible()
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

    assert not hasattr(workspace, "_note_search")
    assert workspace._quick_open_button.isVisibleTo(workspace)

    qtbot.mouseClick(window._title_bar._notes_toggle, Qt.MouseButton.LeftButton)
    assert workspace._sidebar.isHidden()
    assert not window._title_bar._notes_toggle._panel_visible
    qtbot.mouseClick(window._title_bar._notes_toggle, Qt.MouseButton.LeftButton)
    assert workspace._sidebar.isVisible()
    assert window._title_bar._notes_toggle._panel_visible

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
    assert bar._canvas_toggle.isVisible()
    assert bar._canvas_ai_button.isHidden()
    assert library._search.isVisibleTo(library)
    assert library._search.placeholderText() == t("canvas.library.search")

    qtbot.mouseClick(bar._canvas_toggle, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: library._splitter.sizes()[0] == 0)
    assert library._sidebar.isHidden()
    assert not bar._canvas_toggle._panel_visible
    qtbot.mouseClick(bar._canvas_toggle, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: library._splitter.sizes()[0] > 0)
    assert bar._canvas_toggle._panel_visible

    library._search.setText("Board")
    assert library._documents.count() == 1
    library._search.setText("missing")
    assert library._documents.count() == 0
    library._search.clear()
    assert library._documents.count() == 1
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
    qtbot.waitUntil(
        lambda: any(
            library._documents.item(row).data(Qt.ItemDataRole.UserRole)
            == created_from_chat.document_id
            for row in range(library._documents.count())
        )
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
