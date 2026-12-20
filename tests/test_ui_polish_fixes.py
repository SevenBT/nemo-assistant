from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QTreeWidget, QTreeWidgetItem, QWidget

from app.ui.canvas_window import _CanvasWebView
from app.ui.style import THEMES, _build_custom_qss


def test_focusing_selected_note_keeps_its_borderless_row(qapp, qtbot):
    tree = QTreeWidget()
    tree.setObjectName("notesWorkspaceList")
    tree.setHeaderHidden(True)
    tree.setStyleSheet(_build_custom_qss(THEMES["pure_white"]))
    item = QTreeWidgetItem(tree, ["Note"])
    tree.setCurrentItem(item)
    qtbot.addWidget(tree)
    tree.show()
    qapp.setActiveWindow(tree)
    tree.setFocus()
    assert tree.hasFocus()

    viewport = tree.viewport()
    row = tree.visualItemRect(item)
    focused = viewport.grab(row).toImage()
    tree.clearFocus()
    assert viewport.grab(row).toImage() == focused


def test_leaving_canvas_clears_hand_cursor_from_the_window(qapp, qtbot):
    window = QWidget()
    view = _CanvasWebView(window)
    qtbot.addWidget(window)
    window.winId()
    handle = window.windowHandle()
    hand = QCursor(Qt.CursorShape.OpenHandCursor)
    view.setCursor(hand)
    handle.setCursor(hand)

    qapp.sendEvent(view, QEvent(QEvent.Type.Leave))

    assert handle.cursor().shape() == Qt.CursorShape.ArrowCursor
    assert view.cursor().shape() == Qt.CursorShape.OpenHandCursor
