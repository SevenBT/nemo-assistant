"""The sticky drawer reads and manages desktop notes through the controller."""

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QTextDocument
from PyQt6.QtWidgets import (
    QAbstractButton, QInputDialog, QLabel, QLineEdit, QMenu, QVBoxLayout, QWidget,
)

from app.i18n import t
import app.ui.sticky_note_controller as sticky_note_controller
from app.ui.sticky_note_controller import StickyNoteController
from app.ui.sticky_note_drawer import StickyNoteDrawer


@pytest.fixture
def desktop_drawer(qtbot, notes):
    window = QWidget()
    window.resize(375, 590)
    qtbot.addWidget(window)
    controller = StickyNoteController(notes, parent=window)
    drawer = StickyNoteDrawer(notes, controller, window)
    QVBoxLayout(window).addWidget(drawer)
    window.show()
    try:
        yield drawer, controller
    finally:
        controller.shutdown()
        window.close()


def _rows(drawer):
    return {
        row.property("noteId"): row
        for row in drawer.findChildren(QWidget, "stickyDrawerRow")
        if row.isVisibleTo(drawer)
    }


def _plain_text(content):
    document = QTextDocument()
    document.setHtml(content)
    return document.toPlainText()


def _row_label(drawer, note_id, object_name):
    row = _rows(drawer).get(note_id)
    return row.findChild(QLabel, object_name).text() if row is not None else None


def _trigger_row_action(qtbot, drawer, note_id, action_key):
    qtbot.waitUntil(lambda: note_id in _rows(drawer))
    more = _rows(drawer)[note_id].findChild(QAbstractButton, "stickyDrawerMoreButton")
    qtbot.mouseClick(more, Qt.MouseButton.LeftButton)
    menu, = [menu for menu in more.findChildren(QMenu, "stickyDrawerRowMenu") if menu.isVisible()]
    action = next(action for action in menu.actions() if action.text() == t(action_key))
    menu.close()
    action.trigger()


def test_drawer_search_opens_and_creates_desktop_stickies(desktop_drawer, notes, qtbot):
    drawer, controller = desktop_drawer
    shopping = notes.create("Shopping", "<p>Buy <b>coffee</b> today</p>", "sticky")
    meeting = notes.create("Meeting", "Schedule for Friday", "sticky")
    notes.create("Coffee draft", "A Markdown note about coffee")
    drawer.refresh()

    qtbot.waitUntil(lambda: set(_rows(drawer)) == {shopping.id, meeting.id})
    search = drawer.findChild(QLineEdit, "stickyDrawerSearch")
    search.setText("COFFEE")
    qtbot.waitUntil(lambda: set(_rows(drawer)) == {shopping.id})
    row = _rows(drawer)[shopping.id]
    assert row.findChild(QLabel, "stickyDrawerPreview").text() == "Buy coffee today"
    assert row.findChild(QLabel, "stickyDrawerState").text() == t("sticky.filter.hidden")

    qtbot.mouseClick(row.findChild(QAbstractButton, "stickyDrawerOpenButton"), Qt.MouseButton.LeftButton)
    window, = controller._windows
    assert window._note_id == shopping.id
    assert window.isVisible()
    qtbot.waitUntil(
        lambda: _row_label(drawer, shopping.id, "stickyDrawerState") == t("sticky.filter.visible")
    )
    _trigger_row_action(qtbot, drawer, shopping.id, "sticky.menu.hide")
    assert not window.isVisible()
    qtbot.waitUntil(
        lambda: _row_label(drawer, shopping.id, "stickyDrawerState") == t("sticky.filter.hidden")
    )

    search.clear()
    qtbot.mouseClick(drawer.findChild(QAbstractButton, "stickyDrawerNewButton"), Qt.MouseButton.LeftButton)
    created, = [note for note in notes.get_notes_by_type("sticky") if note.id not in {shopping.id, meeting.id}]
    qtbot.waitUntil(lambda: created.id in _rows(drawer))
    assert created.is_pinned
    assert controller._by_id[created.id].isVisible()
    with qtbot.waitSignal(drawer.close_requested):
        qtbot.mouseClick(drawer.findChild(QAbstractButton, "stickyDrawerCloseButton"), Qt.MouseButton.LeftButton)


def test_drawer_operations_work_without_a_legacy_notes_panel(desktop_drawer, notes, qtbot, monkeypatch):
    drawer, controller = desktop_drawer
    window = controller.create_note()
    note_id = window._note_id
    window._content_edit.setPlainText("Pending text")
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("My template", True))
    reminders = []
    monkeypatch.setattr(controller, "edit_reminder", reminders.append)
    _trigger_row_action(qtbot, drawer, note_id, "sticky.reminder")
    assert reminders == [note_id]

    _trigger_row_action(qtbot, drawer, note_id, "sticky.saveTemplate")
    template, = notes.get_sticky_templates()
    assert template["name"] == "My template"
    assert _plain_text(template["content"]) == "Pending text"
    qtbot.waitUntil(
        lambda: _row_label(drawer, note_id, "stickyDrawerTitle") == t("notes.defaultSticky")
    )

    window._content_edit.setPlainText("Latest text")
    confirmations = iter((False, True))
    monkeypatch.setattr(
        sticky_note_controller,
        "ask_confirmation",
        lambda *_args, **_kwargs: next(confirmations),
    )
    _trigger_row_action(qtbot, drawer, note_id, "sticky.trash")
    assert note_id in _rows(drawer)

    _trigger_row_action(qtbot, drawer, note_id, "sticky.trash")
    qtbot.waitUntil(lambda: note_id not in _rows(drawer))
    assert note_id not in controller._by_id
    assert notes.get(note_id) is None
    notes.restore(note_id)
    controller.reconcile()
    assert _plain_text(notes.get(note_id).content) == "Latest text"
    qtbot.waitUntil(
        lambda: _row_label(drawer, note_id, "stickyDrawerState") == t("sticky.filter.hidden")
    )
