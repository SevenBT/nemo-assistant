from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QCursor, QMouseEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from app.storage.canvas_store import CanvasDocumentStore
from app.ui.canvas_library import CanvasLibrary
from app.ui.notes_workspace import NotesWorkspace
from app.ui.sidebar_metrics import (
    LIST_SIDEBAR_COLLAPSE_WIDTH,
    LIST_SIDEBAR_DEFAULT_WIDTH,
    LIST_SIDEBAR_MAX_WIDTH,
    LIST_SIDEBAR_MIN_WIDTH,
    normalize_sidebar_width,
)


def test_sidebar_width_bounds_use_shared_desktop_thresholds():
    assert LIST_SIDEBAR_MIN_WIDTH == 270
    assert LIST_SIDEBAR_MAX_WIDTH == 600
    assert LIST_SIDEBAR_COLLAPSE_WIDTH < LIST_SIDEBAR_MIN_WIDTH
    assert normalize_sidebar_width(0) == LIST_SIDEBAR_DEFAULT_WIDTH
    assert normalize_sidebar_width(LIST_SIDEBAR_MIN_WIDTH - 20, default=260) == LIST_SIDEBAR_MIN_WIDTH
    assert normalize_sidebar_width(300, default=260) == 300
    assert normalize_sidebar_width(900, default=260) == LIST_SIDEBAR_MAX_WIDTH


def test_canvas_library_default_sidebar_width_matches_shared_lists(qtbot, qapp, tmp_path):
    store = CanvasDocumentStore(tmp_path / "documents")
    store.create("Board")
    library = CanvasLibrary(store=store, dist_dir=tmp_path / "missing")
    qtbot.addWidget(library)
    library.resize(850, 510)
    library.show()
    qapp.processEvents()

    assert library._saved_sidebar_width == LIST_SIDEBAR_DEFAULT_WIDTH
    assert abs(library._splitter.sizes()[0] - LIST_SIDEBAR_DEFAULT_WIDTH) <= 2

    library.resize(1400, 510)
    qapp.processEvents()
    assert abs(library._splitter.sizes()[0] - LIST_SIDEBAR_DEFAULT_WIDTH) <= 2


def _move_sidebar_to_pointer_width(
    splitter, handle, pointer_width: float, *, start_width: float,
    press_x: float, handle_y: int, qapp,
) -> None:
    x = int(round(press_x + pointer_width - start_width))
    global_pos = splitter.mapToGlobal(QPoint(x, handle_y))
    local_pos = handle.mapFromGlobal(global_pos)
    event = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(local_pos),
        QPointF(global_pos),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(handle, event)
    qapp.processEvents()


def _start_sidebar_drag(qapp, splitter, handle) -> tuple[float, int, int]:
    start_width = float(splitter.sizes()[0])
    press = handle.rect().center()
    press_x = float(handle.mapTo(splitter, press).x())
    QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=press)
    qapp.processEvents()
    return start_width, press_x, handle.mapTo(splitter, press).y()


def test_notes_sidebar_stops_at_min_then_hides_after_extra_left_drag(
    qtbot, qapp, notes, monkeypatch,
):
    workspace = NotesWorkspace(None, notes, llm_gateway=None)
    qtbot.addWidget(workspace)
    monkeypatch.setattr(workspace, "_request_workspace_refresh", lambda *a, **k: None)
    workspace.resize(1500, 700)
    workspace.show()
    qapp.processEvents()

    assert workspace._sidebar.minimumWidth() == 0
    assert workspace._sidebar.maximumWidth() == LIST_SIDEBAR_MAX_WIDTH
    assert workspace._sidebar_handle is workspace._splitter.handle(1)
    assert (
        LIST_SIDEBAR_MIN_WIDTH
        <= workspace._saved_splitter_sizes[0]
        <= LIST_SIDEBAR_MAX_WIDTH
    )

    total = workspace._splitter.width()
    workspace._splitter.setSizes([
        700, max(200, total - 700 - 250), 250,
    ])
    qapp.processEvents()
    workspace._sidebar_dragging = True
    workspace._remember_splitter_sizes(700, 0)
    qapp.processEvents()
    workspace._sidebar_dragging = False
    assert workspace._splitter.sizes()[0] <= LIST_SIDEBAR_MAX_WIDTH

    workspace._splitter.setSizes([330, max(200, total - 330 - 240), 240])
    qapp.processEvents()
    handle = workspace._sidebar_handle
    start_width, press_x, handle_y = _start_sidebar_drag(qapp, workspace._splitter, handle)
    assert workspace._sidebar_dragging
    drag = dict(
        splitter=workspace._splitter, handle=handle,
        start_width=start_width, press_x=press_x, handle_y=handle_y, qapp=qapp,
    )
    visibility = []
    workspace.sidebarVisibilityChanged.connect(visibility.append)

    # The list clamps at the minimum width and does not shrink further while
    # the pointer keeps moving left through the collapse slack.
    _move_sidebar_to_pointer_width(pointer_width=240, **drag)
    assert abs(workspace._splitter.sizes()[0] - LIST_SIDEBAR_MIN_WIDTH) <= 2
    assert workspace._sidebar.isVisible()
    assert workspace.is_list_visible()

    _move_sidebar_to_pointer_width(pointer_width=200, **drag)
    assert workspace._sidebar_drag_collapsed
    assert not workspace._sidebar.isHidden()
    assert not workspace.is_list_visible()
    assert workspace._splitter.sizes()[0] == 0
    assert visibility[-1] is False

    # Moving right again before releasing restores the sidebar.
    _move_sidebar_to_pointer_width(pointer_width=240, **drag)
    assert not workspace._sidebar_drag_collapsed
    assert workspace.is_list_visible()
    assert abs(workspace._splitter.sizes()[0] - LIST_SIDEBAR_MIN_WIDTH) <= 2
    assert visibility[-1] is True

    QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=handle.rect().center())
    qtbot.waitUntil(lambda: not workspace._sidebar_dragging)
    assert abs(workspace._splitter.sizes()[0] - LIST_SIDEBAR_MIN_WIDTH) <= 2
    assert handle.cursor().shape() == Qt.CursorShape.ArrowCursor
    QApplication.sendEvent(handle, QEvent(QEvent.Type.Enter))
    assert handle.cursor().shape() == Qt.CursorShape.SplitHCursor

    saved_width = workspace._saved_splitter_sizes[0]
    start_width, press_x, handle_y = _start_sidebar_drag(qapp, workspace._splitter, handle)
    drag.update(start_width=start_width, press_x=press_x, handle_y=handle_y)
    _move_sidebar_to_pointer_width(pointer_width=200, **drag)
    assert workspace._sidebar_drag_collapsed
    assert not workspace._sidebar.isHidden()
    QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=handle.rect().center())
    qtbot.waitUntil(lambda: not workspace._sidebar_dragging)
    assert handle.cursor().shape() == Qt.CursorShape.ArrowCursor
    assert workspace._sidebar.isHidden()
    assert not workspace.is_list_visible()
    assert workspace._saved_splitter_sizes[0] == saved_width
    assert visibility[-1] is False

    workspace.toggle_list()
    assert workspace._sidebar.isVisible()
    assert workspace.is_list_visible()
    assert abs(workspace._splitter.sizes()[0] - saved_width) <= 2
    assert visibility[-1] is True

    workspace.shutdown()
    workspace.close()


def test_canvas_library_sidebar_stops_at_min_then_hides_after_extra_left_drag(
    qtbot, qapp, tmp_path,
):
    store = CanvasDocumentStore(tmp_path / "documents")
    store.create("Board")
    library = CanvasLibrary(store=store, dist_dir=tmp_path / "missing")
    qtbot.addWidget(library)
    library.resize(1000, 600)
    library.show()
    qapp.processEvents()

    assert library._sidebar.minimumWidth() == 0
    assert library._sidebar.maximumWidth() == LIST_SIDEBAR_MAX_WIDTH
    assert library._sidebar_handle is library._splitter.handle(1)

    library._splitter.setSizes([700, 300])
    qapp.processEvents()
    library._sidebar_dragging = True
    library._on_splitter_moved(700, 0)
    library._sidebar_dragging = False
    assert library._splitter.sizes()[0] <= LIST_SIDEBAR_MAX_WIDTH

    total = library._splitter.width()
    library._splitter.setSizes([330, total - 330])
    qapp.processEvents()
    handle = library._sidebar_handle
    start_width, press_x, handle_y = _start_sidebar_drag(qapp, library._splitter, handle)
    assert library._sidebar_dragging
    drag = dict(
        splitter=library._splitter, handle=handle,
        start_width=start_width, press_x=press_x, handle_y=handle_y, qapp=qapp,
    )
    visibility = []
    library.sidebarVisibilityChanged.connect(visibility.append)

    _move_sidebar_to_pointer_width(pointer_width=240, **drag)
    assert abs(library._splitter.sizes()[0] - LIST_SIDEBAR_MIN_WIDTH) <= 2
    assert library._sidebar.isVisible()
    assert library.is_sidebar_visible()

    _move_sidebar_to_pointer_width(pointer_width=200, **drag)
    assert library._sidebar_collapsed
    assert not library._sidebar.isHidden()
    assert not library.is_sidebar_visible()
    assert library._splitter.sizes()[0] == 0
    assert visibility[-1] is False

    _move_sidebar_to_pointer_width(pointer_width=240, **drag)
    assert not library._sidebar_collapsed
    assert library.is_sidebar_visible()
    assert abs(library._splitter.sizes()[0] - LIST_SIDEBAR_MIN_WIDTH) <= 2
    assert visibility[-1] is True

    QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=handle.rect().center())
    qtbot.waitUntil(lambda: not library._sidebar_dragging)
    assert abs(library._splitter.sizes()[0] - LIST_SIDEBAR_MIN_WIDTH) <= 2
    assert handle.cursor().shape() == Qt.CursorShape.ArrowCursor
    QApplication.sendEvent(handle, QEvent(QEvent.Type.Enter))
    assert handle.cursor().shape() == Qt.CursorShape.SplitHCursor

    saved_width = library._saved_sidebar_width
    start_width, press_x, handle_y = _start_sidebar_drag(qapp, library._splitter, handle)
    drag.update(start_width=start_width, press_x=press_x, handle_y=handle_y)
    _move_sidebar_to_pointer_width(pointer_width=200, **drag)
    assert library._sidebar_collapsed
    assert not library._sidebar.isHidden()
    QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=handle.rect().center())
    qtbot.waitUntil(lambda: not library._sidebar_dragging)
    assert handle.cursor().shape() == Qt.CursorShape.ArrowCursor
    assert library._sidebar.isHidden()
    assert library._splitter.sizes()[0] == 0
    assert library._saved_sidebar_width == saved_width
    assert visibility[-1] is False

    library.toggle_sidebar()
    qapp.processEvents()
    assert library._sidebar.isVisible()
    assert library.is_sidebar_visible()
    assert abs(library._splitter.sizes()[0] - saved_width) <= 2
    assert visibility[-1] is True

    editor_placeholder = QWidget()
    library._pages.addWidget(editor_placeholder)
    library._show_embedded_editor(editor_placeholder)
    assert visibility[-1] is False
    library.show_library()
    assert visibility[-1] is True


def test_canvas_sidebar_poll_tracks_cursor_when_splitter_stops_reporting(
    qtbot, qapp, tmp_path, monkeypatch,
):
    store = CanvasDocumentStore(tmp_path / "documents")
    store.create("Board")
    library = CanvasLibrary(store=store, dist_dir=tmp_path / "missing")
    qtbot.addWidget(library)
    library.resize(1000, 600)
    library.show()
    qapp.processEvents()
    total = library._splitter.width()
    library._splitter.setSizes([330, total - 330])
    qapp.processEvents()

    library._sidebar_dragging = True
    library._sidebar_drag_start_width = 330.0
    library._sidebar_drag_start_x = 500.0
    monkeypatch.setattr(
        QApplication, "mouseButtons", staticmethod(lambda: Qt.MouseButton.LeftButton),
    )

    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: QPoint(370, 100)))
    library._poll_sidebar_drag()
    assert library._sidebar_collapsed
    assert library._splitter.sizes()[0] == 0
    assert not library._sidebar.isHidden()

    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: QPoint(410, 100)))
    library._poll_sidebar_drag()
    assert not library._sidebar_collapsed
    assert abs(library._splitter.sizes()[0] - LIST_SIDEBAR_MIN_WIDTH) <= 2
    library._sidebar_dragging = False


def test_sidebar_global_mouse_move_keeps_dragging_after_handle_moves(
    qtbot, qapp, tmp_path,
):
    store = CanvasDocumentStore(tmp_path / "documents")
    store.create("Board")
    library = CanvasLibrary(store=store, dist_dir=tmp_path / "missing")
    qtbot.addWidget(library)
    library.resize(1000, 600)
    library.show()
    qapp.processEvents()

    library._splitter.setSizes([330, library._splitter.width() - 330])
    qapp.processEvents()
    library._sidebar_dragging = True
    library._sidebar_drag_start_width = 330.0
    library._sidebar_drag_start_x = 500.0

    global_pos = QPoint(370, 100)
    event = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(library._splitter.mapFromGlobal(global_pos)),
        QPointF(global_pos),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    library.eventFilter(library._splitter, event)
    qapp.processEvents()

    assert library._sidebar_collapsed
    assert library._splitter.sizes()[0] == 0
    library._sidebar_dragging = False


def test_sidebar_poll_does_not_end_drag_on_transient_button_state(
    qtbot, qapp, tmp_path, monkeypatch,
):
    store = CanvasDocumentStore(tmp_path / "documents")
    store.create("Board")
    library = CanvasLibrary(store=store, dist_dir=tmp_path / "missing")
    qtbot.addWidget(library)
    library.resize(1000, 600)
    library.show()
    qapp.processEvents()

    library._splitter.setSizes([330, library._splitter.width() - 330])
    library._sidebar_dragging = True
    library._sidebar_drag_start_width = 330.0
    library._sidebar_drag_start_x = 500.0
    monkeypatch.setattr(
        QApplication, "mouseButtons", staticmethod(lambda: Qt.MouseButton.NoButton),
    )
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: QPoint(370, 100)))

    library._poll_sidebar_drag()

    assert library._sidebar_dragging
    assert library._sidebar_collapsed
    library._sidebar_dragging = False
