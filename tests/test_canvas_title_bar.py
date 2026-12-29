import sys
from html import escape

import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtWidgets import QToolButton

from app.i18n import t
from app.ui.canvas_window import CanvasWindow


pytestmark = pytest.mark.usefixtures("isolate_canvas_editor_geometry")


def test_editor_inline_file_buttons_invoke_host_actions(qtbot, tmp_path, monkeypatch):
    calls = []
    for method in ("_import_drawnix", "_export_drawnix", "_export_nemo_drawnix", "_request_png_export"):
        monkeypatch.setattr(
            CanvasWindow, method, lambda self, _checked=False, method=method: calls.append(method)
        )

    (tmp_path / "index.html").write_text("<html></html>", encoding="utf-8")
    window = CanvasWindow(dist_dir=tmp_path)
    qtbot.addWidget(window)
    try:
        window.show()
        bar = window.menuWidget()
        assert [action.text() for action in bar.file_actions] == [
            t("canvas.action.import"), t("canvas.action.export"), t("canvas.action.exportNemo"), t("canvas.action.exportPng"),
        ]
        assert window._layout_action.text() == t("canvas.ai.layoutAction")
        assert window._layout_action not in bar.file_actions
        assert bar.file_actions[0] is window._import_action
        buttons = [
            next(widget for widget in action.associatedObjects() if isinstance(widget, QToolButton))
            for action in bar.file_actions
        ]
        for button in buttons:
            assert button.isVisible() and button.isEnabled()
            assert not bar.is_caption_at(button.mapTo(window, button.rect().center()))
        qtbot.mouseClick(buttons[0], Qt.MouseButton.LeftButton)
        for button in buttons[1:]:
            button.setFocus()
            qtbot.keyClick(button, Qt.Key.Key_Space)
        assert calls == ["_import_drawnix", "_export_drawnix", "_export_nemo_drawnix", "_request_png_export"]
        assert not any(button.toolTip() == t("canvas.ai.layoutAction") for button in bar.findChildren(QToolButton))
    finally:
        window._shutdown_web_host()


@pytest.mark.skipif(sys.platform != "win32", reason="Custom caption is used on Windows")
def test_caption_title_and_keyboard_window_controls(qapp, qtbot, tmp_path, monkeypatch):
    window = CanvasWindow(dist_dir=tmp_path / "missing")
    qtbot.addWidget(window)
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    window.showNormal()
    window.resize(window.minimumWidth(), 600)
    normal_geometry = window.geometry()
    caption = window.menuWidget()

    title = "<b>" + "A long title " * 45 + "</b>"
    window.setWindowTitle(title)
    assert caption.document_title.accessibleName() == title
    assert caption.document_title.toolTip() == f"<span>{escape(title)}</span>"
    title_geometry = caption.document_title.geometry()
    leading_geometry = caption._leading.geometry()
    assert title_geometry.width() == 0 or title_geometry.left() > leading_geometry.right()
    window.resize(1200, 600)
    normal_geometry = window.geometry()
    assert "…" in caption.document_title.text()
    assert abs(caption.document_title.geometry().center().x() - caption.rect().center().x()) <= 1

    assert not any(action.isEnabled() for action in caption.file_actions)
    maximize = caption._maximize_button
    maximize.setFocus()
    qtbot.keyClick(maximize, Qt.Key.Key_Space)
    assert window.isMaximized()
    assert maximize.accessibleName() == t("titlebar.restore")
    qtbot.keyClick(maximize, Qt.Key.Key_Space)
    assert not window.isMaximized()
    qapp.processEvents()
    assert window.geometry() == normal_geometry

    close = caption._close_button
    calls = []
    monkeypatch.setattr(window, "_persist_geometry", lambda: calls.append("save"))
    close.setFocus()
    qtbot.keyClick(close, Qt.Key.Key_Space)
    assert calls == ["save"]
    assert not window.isVisible()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows non-client hit testing")
def test_native_hit_test_keeps_controls_clickable(qapp, qtbot, tmp_path):
    if qapp.platformName() != "windows":
        pytest.skip("Requires the Windows Qt platform plugin")

    import win32api
    import win32con
    import win32gui

    window = CanvasWindow(dist_dir=tmp_path / "missing")
    qtbot.addWidget(window)
    window.showNormal()
    bar = window.menuWidget()
    hwnd = int(window.winId())
    window_style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)

    assert not window_style & win32con.WS_CAPTION
    assert win32gui.ClientToScreen(hwnd, (0, 0)) == win32gui.GetWindowRect(hwnd)[:2]

    def native_position(position: QPoint) -> int:
        scale = window.devicePixelRatioF()
        x, y = win32gui.ClientToScreen(hwnd, (round(position.x() * scale), round(position.y() * scale)))
        return win32api.MAKELONG(x, y)

    def hit_test(position: QPoint) -> int:
        return win32gui.SendMessage(hwnd, win32con.WM_NCHITTEST, 0, native_position(position))

    assert hit_test(bar.document_title.geometry().center()) == win32con.HTCAPTION
    assert hit_test(QPoint(bar.width() // 2, 1)) == win32con.HTTOP
    assert hit_test(bar._close_button.mapTo(window, bar._close_button.rect().center())) == win32con.HTCLIENT
    for action in bar.file_actions:
        button = next(widget for widget in action.associatedObjects() if isinstance(widget, QToolButton))
        assert hit_test(button.mapTo(window, button.rect().center())) == win32con.HTCLIENT

    normal_geometry = window.geometry()
    for maximized in (True, False):
        win32gui.SendMessage(
            hwnd, win32con.WM_NCLBUTTONDBLCLK, win32con.HTCAPTION,
            native_position(bar.document_title.geometry().center()),
        )
        qapp.processEvents()
        assert window.isMaximized() is maximized
        if maximized:
            assert win32gui.ClientToScreen(hwnd, (0, 0)) == win32api.GetMonitorInfo(
                win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
            )["Work"][:2]

    assert window.geometry() == normal_geometry
