"""Notes sidebar layout regressions."""


def test_notes_tabs_and_new_action_have_separate_rows_at_minimum_width(notebook, qtbot):
    _notes, panel, _controller = notebook

    panel.resize(panel.minimumWidth(), 420)
    panel.show()
    qtbot.waitUntil(lambda: panel._list_panel.width() >= panel._MIN_LIST_WIDTH)

    assert panel._new_btn.geometry().bottom() < panel._pivot.geometry().top()
    assert panel._pivot.geometry().right() <= panel._list_panel.width() - 8

