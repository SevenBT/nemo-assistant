"""Main window caption controls share the edge with manual resizing."""

from unittest.mock import Mock

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtWidgets import QApplication, QWidget

from app.i18n import t
from app.ui.resize_filter import ResizeFilter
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
