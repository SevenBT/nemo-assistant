"""The sticky drawer reads and manages desktop notes through the controller."""

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QContextMenuEvent, QTextDocument
from PyQt6.QtWidgets import (
    QAbstractButton, QApplication, QInputDialog, QLabel, QLineEdit, QMenu,
    QVBoxLayout, QWidget,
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
    menu = _open_row_menu(qtbot, drawer, note_id)
    action = next(action for action in menu.actions() if action.text() == t(action_key))
    menu.close()
    action.trigger()


def _open_row_menu(qtbot, drawer, note_id, *, target=None):
    qtbot.waitUntil(lambda: note_id in _rows(drawer))
    row = _rows(drawer)[note_id]
    widget = target if target is not None else row.findChild(
        QAbstractButton, "stickyDrawerOpenButton",
    )
    position = widget.rect().center()
    event = QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse,
        position,
        widget.mapToGlobal(position),
    )
    QApplication.sendEvent(widget, event)
    qtbot.waitUntil(
        lambda: any(
            menu.isVisible()
            for menu in drawer.findChildren(QMenu, "stickyDrawerRowMenu")
        )
    )
    return next(
        menu for menu in drawer.findChildren(QMenu, "stickyDrawerRowMenu")
        if menu.isVisible()
    )


def _content_browser(drawer, note_id):
    row = _rows(drawer).get(note_id)
    return row.findChild(QWidget, "stickyDrawerContent") if row is not None else None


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
    assert row.findChild(QLabel, "stickyDrawerState") is None
    assert row.findChild(QAbstractButton, "stickyDrawerMoreButton") is None
    menu = _open_row_menu(qtbot, drawer, shopping.id, target=row)
    assert any(
        action.text() == t("sticky.drawer.showOnDesktop")
        for action in menu.actions()
    )
    menu.close()

    row = _rows(drawer)[shopping.id]
    qtbot.mouseClick(row.findChild(QAbstractButton, "stickyDrawerOpenButton"), Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: _rows(drawer).get(shopping.id) is not None
                    and _rows(drawer)[shopping.id].property("expanded") is True)
    row = _rows(drawer)[shopping.id]
    browser = _content_browser(drawer, shopping.id)
    assert browser is not None
    assert browser.toPlainText().strip() == "Buy coffee today"
    assert not controller._windows

    qtbot.mouseClick(row.findChild(QAbstractButton, "stickyDrawerOpenButton"), Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: _rows(drawer).get(shopping.id) is not None
                    and _rows(drawer)[shopping.id].property("expanded") is False)
    assert _content_browser(drawer, shopping.id) is None

    row = _rows(drawer)[shopping.id]
    qtbot.mouseClick(row.findChild(QAbstractButton, "stickyDrawerOpenButton"), Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: _rows(drawer).get(shopping.id) is not None
                    and _rows(drawer)[shopping.id].findChild(
                        QAbstractButton, "stickyDrawerShowOnDesktopButton") is not None)
    pin = _rows(drawer)[shopping.id].findChild(QAbstractButton, "stickyDrawerShowOnDesktopButton")
    assert pin is not None
    qtbot.mouseClick(pin, Qt.MouseButton.LeftButton)
    window, = controller._windows
    assert window._note_id == shopping.id
    assert window.isVisible()
    qtbot.waitUntil(
        lambda: _row_label(drawer, shopping.id, "stickyDrawerState")
        == t("sticky.filter.visible")
    )
    _trigger_row_action(qtbot, drawer, shopping.id, "sticky.menu.hide")
    qtbot.waitUntil(
        lambda: not controller.is_note_visible(shopping.id)
    )
    assert not window.isVisible()
    qtbot.waitUntil(
        lambda: _row_label(drawer, shopping.id, "stickyDrawerState") is None
    )
    menu = _open_row_menu(qtbot, drawer, shopping.id)
    assert any(
        action.text() == t("sticky.drawer.showOnDesktop")
        for action in menu.actions()
    )
    menu.close()

    search.clear()
    qtbot.mouseClick(drawer.findChild(QAbstractButton, "stickyDrawerNewButton"), Qt.MouseButton.LeftButton)
    created, = [note for note in notes.get_notes_by_type("sticky") if note.id not in {shopping.id, meeting.id}]
    qtbot.waitUntil(lambda: created.id in _rows(drawer))
    assert created.is_pinned
    assert controller._by_id[created.id].isVisible()
    with qtbot.waitSignal(drawer.close_requested):
        qtbot.mouseClick(drawer.findChild(QAbstractButton, "stickyDrawerCloseButton"), Qt.MouseButton.LeftButton)


def test_drawer_refresh_builds_rows_in_cancellable_batches(desktop_drawer, notes, qtbot):
    drawer, _controller = desktop_drawer
    drawer.hide()
    for index in range(30):
        notes.create(f"Note {index}", f"Body {index}", "sticky")
    drawer._data_dirty = True

    drawer.show()

    assert not _rows(drawer)

    qtbot.waitUntil(lambda: len(_rows(drawer)) == 30)


def test_drawer_expands_one_note_at_a_time_without_opening_desktop_windows(
    desktop_drawer, notes, qtbot
):
    drawer, controller = desktop_drawer
    first = notes.create("First", "<p>Line one</p><p>Line two</p>", "sticky")
    second = notes.create("Second", "Plain note", "sticky")
    drawer.refresh()
    qtbot.waitUntil(lambda: set(_rows(drawer)) == {first.id, second.id})

    qtbot.mouseClick(
        _rows(drawer)[first.id].findChild(QAbstractButton, "stickyDrawerOpenButton"),
        Qt.MouseButton.LeftButton,
    )
    qtbot.waitUntil(lambda: _rows(drawer).get(first.id) is not None
                    and _rows(drawer)[first.id].property("expanded") is True)
    assert "Line one" in _content_browser(drawer, first.id).toPlainText()
    assert "Line two" in _content_browser(drawer, first.id).toPlainText()
    assert not controller._windows

    second_button = _rows(drawer)[second.id].findChild(QAbstractButton, "stickyDrawerOpenButton")
    qtbot.mouseClick(second_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: _rows(drawer).get(second.id) is not None
                    and _rows(drawer)[second.id].property("expanded") is True)
    row_first = _rows(drawer)[first.id]
    assert row_first is not None and row_first.property("expanded") is False
    assert _content_browser(drawer, first.id) is None
    assert _content_browser(drawer, second.id).toPlainText().strip() == "Plain note"
    assert not controller._windows

    search = drawer.findChild(QLineEdit, "stickyDrawerSearch")
    search.setText("First")
    qtbot.waitUntil(lambda: set(_rows(drawer)) == {first.id})
    assert _rows(drawer)[first.id].property("expanded") is False
    search.clear()
    qtbot.waitUntil(lambda: set(_rows(drawer)) == {first.id, second.id})
    assert all(row.property("expanded") is False for row in _rows(drawer).values())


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
        lambda: not controller.is_note_visible(note_id)
    )
