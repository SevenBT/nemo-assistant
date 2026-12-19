import json

import pytest
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtWidgets import QMainWindow

from app.config.config import cfg
from app.ui.canvas_library import CanvasLibrary
from app.ui.canvas_window import CanvasWindow

pytestmark = pytest.mark.usefixtures("isolate_canvas_editor_geometry")


@pytest.mark.parametrize("state", [Qt.WindowState.WindowNoState, Qt.WindowState.WindowMaximized])
def test_canvas_editor_restores_geometry_and_window_state(
    qapp, qtbot, tmp_path, isolate_canvas_editor_geometry, state
):
    missing_dist = tmp_path / "missing"
    window = CanvasWindow(dist_dir=missing_dist)
    qtbot.addWidget(window)
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    screen = qapp.primaryScreen().availableGeometry()
    bounds = QRect(screen.topLeft(), window.minimumSize())
    bounds.moveCenter(screen.center())
    window.showNormal()
    window.setGeometry(bounds)
    qapp.processEvents()
    normal_geometry = window.geometry()
    window.setWindowState(state)
    qapp.processEvents()
    assert window.close()

    data = json.loads(isolate_canvas_editor_geometry.read_text(encoding="utf-8"))
    for reload_config in (False, True):
        if reload_config:
            cfg.set(cfg.canvasEditorGeometry, "", save=False)
            cfg.canvasEditorGeometry.deserializeFrom(data["Layout"]["CanvasEditorGeometry"])
        reopened = CanvasWindow(dist_dir=missing_dist)
        qtbot.addWidget(reopened)
        reopened.show()
        qapp.processEvents()

        assert reopened.isMaximized() == (state == Qt.WindowState.WindowMaximized)
        reopened.showNormal()
        qapp.processEvents()
        assert reopened.geometry() == normal_geometry


def test_canvas_editor_restores_offscreen_geometry_to_available_screen(qapp, qtbot, tmp_path):
    old_window = QMainWindow()
    qtbot.addWidget(old_window)
    screen_edge = max(screen.geometry().right() for screen in qapp.screens())
    old_window.setGeometry(screen_edge + 1000, 100, 800, 560)
    cfg.set(cfg.canvasEditorGeometry, bytes(old_window.saveGeometry()).hex(), save=False)

    window = CanvasWindow(dist_dir=tmp_path / "missing")
    qtbot.addWidget(window)
    window.show()
    qapp.processEvents()

    assert any(
        screen.availableGeometry().intersects(window.frameGeometry())
        for screen in qapp.screens()
    )


@pytest.mark.parametrize("maximized", [False, True])
def test_canvas_library_reopens_minimized_editor_with_its_previous_geometry(
    qapp, qtbot, tmp_path, maximized,
):
    window = CanvasWindow(dist_dir=tmp_path / "missing")
    qtbot.addWidget(window)
    window.showNormal()
    bounds = QRect(qapp.primaryScreen().availableGeometry().topLeft(), window.minimumSize())
    bounds.moveCenter(qapp.primaryScreen().availableGeometry().center())
    window.setGeometry(bounds)
    if maximized:
        window.showMaximized()
    window.showMinimized()

    CanvasLibrary._show_editor(window)
    assert not window.isMinimized()
    assert window.isMaximized() == maximized
    window.showNormal()
    assert window.geometry() == bounds


@pytest.mark.parametrize("encoded", ["", "invalid hex", "aa"])
def test_canvas_editor_opens_maximized_without_valid_saved_geometry(qtbot, tmp_path, encoded):
    cfg.set(cfg.canvasEditorGeometry, encoded, save=False)
    window = CanvasWindow(dist_dir=tmp_path / "missing")
    qtbot.addWidget(window)

    window.show()
    assert window.isMaximized()
