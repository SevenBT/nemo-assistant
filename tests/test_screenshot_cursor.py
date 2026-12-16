"""Cursor transitions between capture content, resize handles, and panels."""

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QKeyEvent, QMouseEvent
from PyQt6.QtWidgets import QApplication, QToolButton

from app.content.ocr_engine import OcrEngineService
from app.ui.screenshot_annotations import ScreenshotAnnotation, ScreenshotTool
from app.ui.screenshot_overlay import ScreenshotOverlay


@pytest.fixture
def overlay(qtbot, monkeypatch):
    monkeypatch.setattr(ScreenshotOverlay, "_capture_frozen", lambda self: None)
    widget = ScreenshotOverlay(ocr_engine_service=OcrEngineService())
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    widget.setGeometry(0, 0, 1000, 700)
    widget._start = widget.mapToGlobal(QPoint(100, 100))
    widget._end = widget.mapToGlobal(QPoint(650, 400))
    widget._state = "SELECTED"
    qtbot.addWidget(widget)
    widget.show()
    widget._show_toolbar()
    widget._position_toolbar()
    yield widget
    widget.close()


def test_first_drag_from_idle_creates_screenshot_region(qtbot, monkeypatch):
    monkeypatch.setattr(ScreenshotOverlay, "_capture_frozen", lambda self: None)
    widget = ScreenshotOverlay(ocr_engine_service=OcrEngineService())
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    widget.setGeometry(0, 0, 1000, 700)
    qtbot.addWidget(widget)
    widget.show()

    qtbot.mousePress(widget, Qt.MouseButton.LeftButton, pos=QPoint(120, 100))
    assert widget._state == "DRAGGING"
    qtbot.mouseMove(widget, QPoint(420, 320), delay=10)
    qtbot.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=QPoint(420, 320))

    assert widget._state == "SELECTED"
    assert widget._has_selection()
    widget.close()


def _move(widget, pos):
    event = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(pos),
        QPointF(widget.mapToGlobal(pos)),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QCoreApplication.sendEvent(widget, event)


@pytest.mark.parametrize("tool", [None, ScreenshotTool.PEN, ScreenshotTool.TEXT])
def test_cursor_switches_between_selection_and_outside(overlay, tool):
    if tool is not None:
        overlay._on_tool_clicked(tool)
    _move(overlay, QPoint(300, 250))
    assert overlay.cursor().shape() == Qt.CursorShape.CrossCursor
    _move(overlay, QPoint(50, 50))
    assert overlay.cursor().shape() == Qt.CursorShape.ArrowCursor
    _move(overlay, QPoint(300, 250))
    assert overlay.cursor().shape() == Qt.CursorShape.CrossCursor


def test_panel_entry_clears_resize_cursor_and_buttons_use_arrow(overlay):
    overlay._on_tool_clicked(ScreenshotTool.PEN)
    overlay._position_toolbar()
    for panel in (overlay._toolbar, overlay._property_bar):
        _move(overlay, QPoint(100, 250))
        assert QApplication.overrideCursor().shape() == Qt.CursorShape.SizeHorCursor
        QCoreApplication.sendEvent(panel, QEvent(QEvent.Type.Enter))
        assert overlay._resize_cursor_shape is None
        assert overlay.cursor().shape() == Qt.CursorShape.ArrowCursor
        assert panel.cursor().shape() == Qt.CursorShape.ArrowCursor
    assert overlay._tool_buttons[ScreenshotTool.PEN].cursor().shape() == Qt.CursorShape.ArrowCursor
    assert next(iter(overlay._color_buttons.values())).cursor().shape() == Qt.CursorShape.ArrowCursor
    _move(overlay, QPoint(300, 250))
    assert overlay.cursor().shape() == Qt.CursorShape.CrossCursor


def test_shape_button_opens_properties_and_remembers_selection(overlay, qtbot):
    shape = overlay._toolbar.findChild(QToolButton, "snipShapeButton")
    rectangle = overlay._shape_buttons[ScreenshotTool.RECTANGLE]
    ellipse = overlay._shape_buttons[ScreenshotTool.ELLIPSE]
    assert shape is not None
    assert shape.menu() is None
    assert shape.arrowType() == Qt.ArrowType.NoArrow
    assert overlay._property_bar.isAncestorOf(rectangle)
    assert overlay._property_bar.isAncestorOf(ellipse)
    toolbar_buttons = overlay._toolbar.findChildren(QToolButton)
    assert sum(button.isCheckable() for button in toolbar_buttons) == 6
    assert not overlay._property_bar.isVisible()

    qtbot.mouseClick(shape, Qt.MouseButton.LeftButton)
    assert overlay._active_tool is ScreenshotTool.RECTANGLE
    assert shape.isChecked()
    assert overlay._property_bar.isVisible()
    assert rectangle.isVisible() and rectangle.isChecked()
    assert ellipse.isVisible() and not ellipse.isChecked()

    qtbot.mouseClick(ellipse, Qt.MouseButton.LeftButton)
    assert overlay._active_tool is ScreenshotTool.ELLIPSE
    assert shape.isChecked()
    assert ellipse.isChecked() and not rectangle.isChecked()
    qtbot.mouseClick(ellipse, Qt.MouseButton.LeftButton)
    assert overlay._active_tool is ScreenshotTool.ELLIPSE
    assert ellipse.isChecked()

    qtbot.mouseClick(shape, Qt.MouseButton.LeftButton)
    assert overlay._active_tool is None
    assert not overlay._property_bar.isVisible()
    qtbot.mouseClick(shape, Qt.MouseButton.LeftButton)
    assert overlay._active_tool is ScreenshotTool.ELLIPSE

    qtbot.mouseClick(overlay._tool_buttons[ScreenshotTool.PEN], Qt.MouseButton.LeftButton)
    assert overlay._active_tool is ScreenshotTool.PEN
    assert overlay._property_bar.isVisible()
    assert not shape.isChecked()
    assert not rectangle.isVisible() and not ellipse.isVisible()


def test_shape_shortcuts_select_matching_subtools(overlay, qtbot):
    shape = overlay._toolbar.findChild(QToolButton, "snipShapeButton")
    qtbot.keyClick(overlay, Qt.Key.Key_O)
    assert overlay._active_tool is ScreenshotTool.ELLIPSE
    assert shape.isChecked()
    assert overlay._shape_buttons[ScreenshotTool.ELLIPSE].isChecked()

    qtbot.keyClick(overlay, Qt.Key.Key_R)
    assert overlay._active_tool is ScreenshotTool.RECTANGLE
    assert shape.isChecked()
    assert overlay._shape_buttons[ScreenshotTool.RECTANGLE].isChecked()
    assert not overlay._shape_buttons[ScreenshotTool.ELLIPSE].isChecked()


@pytest.mark.parametrize(
    "modifiers",
    [
        Qt.KeyboardModifier.ControlModifier,
        Qt.KeyboardModifier.AltModifier,
        Qt.KeyboardModifier.ShiftModifier,
        Qt.KeyboardModifier.MetaModifier,
    ],
)
def test_shape_shortcuts_ignore_modified_letters(overlay, modifiers):
    event = QKeyEvent(
        QEvent.Type.KeyPress,
        Qt.Key.Key_R,
        modifiers,
    )

    overlay.keyPressEvent(event)

    assert overlay._active_tool is None


def test_screenshot_history_shortcut_requires_exact_modifiers(overlay):
    annotation = ScreenshotAnnotation(tool=ScreenshotTool.PEN, points=[])
    overlay._annotations.append(annotation)
    event = QKeyEvent(
        QEvent.Type.KeyPress,
        Qt.Key.Key_Z,
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
    )

    overlay.keyPressEvent(event)

    assert overlay._annotations == [annotation]
    assert overlay._redo_annotations == []


def test_exact_screenshot_history_shortcuts_still_work(overlay):
    annotation = ScreenshotAnnotation(tool=ScreenshotTool.PEN, points=[])
    overlay._annotations.append(annotation)

    overlay.keyPressEvent(QKeyEvent(
        QEvent.Type.KeyPress,
        Qt.Key.Key_Z,
        Qt.KeyboardModifier.ControlModifier,
    ))
    assert overlay._annotations == []
    assert overlay._redo_annotations == [annotation]

    overlay.keyPressEvent(QKeyEvent(
        QEvent.Type.KeyPress,
        Qt.Key.Key_Z,
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
    ))
    assert overlay._annotations == [annotation]
    assert overlay._redo_annotations == []


def test_repeated_escape_does_not_cancel_capture_after_tool_deactivation(overlay):
    overlay._on_tool_clicked(ScreenshotTool.PEN)
    repeat_event = QKeyEvent(
        QEvent.Type.KeyPress,
        Qt.Key.Key_Escape,
        Qt.KeyboardModifier.NoModifier,
        "",
        True,
        1,
    )

    overlay.keyPressEvent(repeat_event)

    assert overlay._active_tool is ScreenshotTool.PEN
    assert overlay._state == "SELECTED"


def test_moving_outside_clears_resize_override(overlay):
    _move(overlay, QPoint(100, 250))
    assert QApplication.overrideCursor().shape() == Qt.CursorShape.SizeHorCursor
    _move(overlay, QPoint(50, 50))
    assert overlay._resize_cursor_shape is None
    assert overlay.cursor().shape() == Qt.CursorShape.ArrowCursor
