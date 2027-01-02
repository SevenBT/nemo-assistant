from unittest.mock import Mock

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtWidgets import QInputDialog, QWidget

import app.ui.canvas_library as canvas_library
from app.i18n import t
from app.storage.canvas_store import CanvasDocumentStore
from app.ui.canvas_library import CanvasLibrary


def test_canvas_library_filters_titles_and_updates_details(qtbot, tmp_path):
    store = CanvasDocumentStore(tmp_path / "documents")
    roadmap = store.create("<b>产品 Roadmap</b>")
    review = store.create("Design Review")
    library = CanvasLibrary(store=store, dist_dir=tmp_path / "missing")
    qtbot.addWidget(library)
    library.resize(850, 510)
    library.show()

    assert library._documents.count() == 2
    roadmap_row = next(
        row for row in range(library._documents.count())
        if library._documents.item(row).data(Qt.ItemDataRole.UserRole) == roadmap.document_id
    )
    library._documents.setCurrentRow(roadmap_row)
    assert library._selected_id() == roadmap.document_id
    assert library._detail_title.accessibleName() == roadmap.title
    assert library._detail_title.textFormat() is Qt.TextFormat.PlainText
    assert library._updated.accessibleName() == t(
        "canvas.library.updated", date=library._format_date(roadmap.updated_at)
    )
    assert library._editors == {}

    library._search.setText("  deSIGN  ")
    assert library._documents.count() == 1
    assert library._selected_id() == review.document_id
    assert library._detail_title.accessibleName() == review.title
    assert library._open_button.isEnabled()

    library._search.setText("missing title")
    assert library._documents.count() == 0
    assert library._list_empty.text() == t("canvas.library.noMatches")
    assert library._selected_id() is None
    assert not library._open_button.isVisibleTo(library)
    assert not library._open_button.isEnabled()


def test_canvas_library_header_has_icon_new_button_left_and_search_right(qtbot, tmp_path):
    store = CanvasDocumentStore(tmp_path / "documents")
    store.create("Board")
    library = CanvasLibrary(store=store, dist_dir=tmp_path / "missing")
    qtbot.addWidget(library)
    library.resize(850, 510)
    library.show()
    library._splitter.setSizes([250, 600])
    qtbot.waitUntil(lambda: library._search.isVisibleTo(library))

    new_button = library._new_button
    search = library._search
    assert new_button.text() == ""
    assert not new_button.icon().isNull()
    assert new_button.accessibleName() == t("canvas.library.new")
    assert new_button.geometry().right() < search.geometry().left()
    assert abs(new_button.geometry().center().y() - search.geometry().center().y()) <= 2
    assert search.geometry().right() <= library._sidebar.width() - 8


def test_canvas_library_keeps_open_reachable_and_reuses_editor(
    qtbot, tmp_path, isolate_canvas_editor_geometry
):
    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Design Review")
    library = CanvasLibrary(store=store, dist_dir=tmp_path / "missing")
    qtbot.addWidget(library)
    library.resize(850, 510)
    library.show()

    button = library._open_button
    preview = library._preview_frame
    assert button.mapTo(library, QPoint()).y() < preview.mapTo(library, QPoint()).y()

    library.resize(425, 375)
    qtbot.waitUntil(lambda: button.mapTo(library, QPoint()).y() > preview.mapTo(library, QPoint()).y())
    assert button.isVisibleTo(library)
    assert library.rect().contains(button.mapTo(library, button.rect().bottomRight()))

    try:
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        editor = library._editors[document.document_id]
        assert not editor.isWindow()
        assert editor.parentWidget() is library._pages
        assert editor.isVisible()
        assert library._pages.currentWidget() is editor
        editor._back_action.trigger()
        assert library._pages.currentWidget() is library._splitter
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        assert library._editors[document.document_id] is editor
        assert library._pages.currentWidget() is editor
    finally:
        library.close_editors()

    library.resize(850, 510)
    qtbot.waitUntil(lambda: button.mapTo(library, QPoint()).y() < preview.mapTo(library, QPoint()).y())


def test_canvas_editor_shutdown_starts_when_returning_to_library(qtbot, tmp_path):
    library = CanvasLibrary(
        store=CanvasDocumentStore(tmp_path / "documents"),
        dist_dir=tmp_path / "missing",
    )
    qtbot.addWidget(library)
    editor = QWidget()
    editor._bridge = Mock()
    editor._bridge.flush.return_value = True
    editor.close = Mock(return_value=True)
    library._editors["document"] = editor
    library._pages.addWidget(editor)

    library._show_embedded_editor(editor)
    assert library._editor_shutdown_timers == {}

    library.show_library()
    assert "document" in library._editor_shutdown_timers
    library._editor_shutdown_timers["document"].setInterval(1)
    qtbot.waitUntil(lambda: "document" not in library._editors, timeout=1000)

    editor._bridge.flush.assert_called_once_with()
    editor.close.assert_called_once_with()


def test_canvas_library_title_menu_renames_and_deletes_selected_canvas(qtbot, tmp_path, monkeypatch):
    store = CanvasDocumentStore(tmp_path / "documents")
    document = store.create("Design Review")
    library = CanvasLibrary(store=store, dist_dir=tmp_path / "missing")
    qtbot.addWidget(library)
    library.show()
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Release Review", True))
    monkeypatch.setattr(
        canvas_library,
        "ask_confirmation",
        lambda *_args, **_kwargs: True,
    )

    for label, check in (
        ("canvas.library.rename", lambda: store.load(document.document_id).title == "Release Review"),
        ("canvas.library.delete", lambda: store.load(document.document_id) is None),
    ):
        qtbot.mouseClick(library._more_button, Qt.MouseButton.LeftButton)
        assert library._more_menu.isVisible()
        action = next(action for action in library._more_menu.actions() if action.text() == t(label))
        library._more_menu.hide()
        action.trigger()
        assert check()

    assert library._list_empty.text() == t("canvas.library.noDocuments")


def test_canvas_library_reuses_items_across_refresh_filter_and_return(
    qtbot, tmp_path,
):
    from PyQt6.QtCore import Qt as QtEnums

    store = CanvasDocumentStore(tmp_path / "documents")
    first = store.create("First canvas")
    second = store.create("Second canvas")
    third = store.create("Third canvas")
    library = CanvasLibrary(store=store, dist_dir=tmp_path / "missing")
    qtbot.addWidget(library)
    library.resize(850, 510)
    library.show()
    qtbot.waitUntil(library.isVisible)

    def items_by_id():
        return {
            library._documents.item(row).data(QtEnums.ItemDataRole.UserRole):
                library._documents.item(row)
            for row in range(library._documents.count())
        }

    original = items_by_id()
    assert set(original) == {first.document_id, second.document_id, third.document_id}
    library._refresh()
    assert all(items_by_id()[key] is item for key, item in original.items())

    renamed = store.rename(first.document_id, "Renamed canvas")
    library._refresh()
    after_rename = items_by_id()
    assert after_rename[first.document_id] is original[first.document_id]
    assert after_rename[second.document_id] is original[second.document_id]
    assert after_rename[third.document_id] is original[third.document_id]
    assert after_rename[first.document_id].text().startswith("Renamed canvas")
    assert renamed.title == "Renamed canvas"

    library._search.setText("Second")
    assert library._documents.count() == 1
    assert library._selected_id() == second.document_id
    library._search.setText("")
    assert library._documents.count() == 3
    assert all(items_by_id()[key] is item for key, item in original.items())

    library.hide()
    library.show()
    qtbot.wait(30)
    assert all(items_by_id()[key] is item for key, item in original.items())
