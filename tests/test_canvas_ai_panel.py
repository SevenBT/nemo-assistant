import sys

import pytest
from PyQt6.QtCore import QEvent, QPointF, QSize, Qt
from PyQt6.QtGui import QMouseEvent, QTextCursor
from PyQt6.QtWidgets import QLabel, QPushButton, QWidget

from app.i18n import t
from app.ui import text_action_popup
from app.ui.canvas_ai_panel import CanvasAIPanel, CanvasEditorSurface
from app.ui.canvas_window import CanvasWindow
from app.ui.selection_controller import SelectionController
from app.ui.text_actions import get_text_action


def test_splitter_docks_collapses_and_restores_sidebar(
    qapp, qtbot, tmp_path, isolate_canvas_editor_geometry
):
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    window = CanvasWindow(dist_dir=tmp_path)
    qtbot.addWidget(window)
    window.resize(900, 600)
    window.show()
    window.activateWindow()
    qapp.processEvents()
    editor = window.centralWidget()
    panel = window._ai_panel
    view = window._view

    assert panel.isVisible()
    assert 310 <= panel.width() <= 330
    assert panel.geometry().left() > view.geometry().right()
    assert panel.height() == view.height()
    assert panel._composer.geometry().bottom() > panel._history.geometry().bottom()

    editor._splitter.moveSplitter(view.width() - 50, 1)
    wider = panel.width()
    assert wider >= 350
    drawn_width = view.width()
    panel._prompt.setPlainText("Draft")
    editor.set_sidebar_visible(False)
    assert panel.isHidden()
    assert not hasattr(editor, "_rail")
    assert not hasattr(editor, "_reopen")
    qtbot.waitUntil(lambda: view.width() > drawn_width)

    editor.set_sidebar_visible(True)
    qtbot.waitUntil(lambda: panel.width() == wider)
    assert panel._prompt.toPlainText() == "Draft"

    editor.set_sidebar_visible(False)
    view.setFocus()
    qtbot.keyClick(
        view, Qt.Key.Key_Space,
        modifier=Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
    )
    qtbot.waitUntil(panel._prompt.hasFocus)
    assert panel.width() == wider


def test_embedded_editor_collapses_ai_in_narrow_workspace(qapp, qtbot):
    surface = CanvasEditorSurface(QLabel(), responsive=True)
    qtbot.addWidget(surface)
    surface.resize(440, 500)
    surface.show()

    assert surface.panel.isHidden()
    assert not hasattr(surface, "_rail")
    assert not hasattr(surface, "_reopen")

    surface.resize(700, 500)
    assert surface.panel.isVisible()

    surface.set_sidebar_visible(False)
    surface.resize(800, 500)
    assert surface.panel.isHidden()


def test_history_is_visible_and_selectable_in_sidebar(qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    panel.show()

    assert panel._history.isVisible()
    assert panel._history.isReadOnly()
    panel.append_message("user", "Create a mind map")
    panel.append_message("assistant", "What should the canvas contain?")
    assert "You: Create a mind map" in panel._history.toPlainText()
    assert "AI: What should the canvas contain?" in panel._history.toPlainText()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native window stacking")
def test_selecting_history_keeps_editor_above_preview(
    qapp, qtbot, tmp_path, isolate_canvas_editor_geometry, monkeypatch
):
    if qapp.platformName() != "windows":
        pytest.skip("Requires the Windows Qt platform plugin")

    import win32gui

    monkeypatch.setattr(text_action_popup.GlobalClickWatcher, "install", lambda self: None)
    monkeypatch.setattr(
        text_action_popup,
        "get_active_text_actions",
        lambda *, pinned: (get_text_action("note"),) if pinned else (),
    )
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    preview = QWidget()
    editor = CanvasWindow(dist_dir=tmp_path)
    controller = SelectionController(preview, note_mgr=None)
    for widget in (preview, editor):
        qtbot.addWidget(widget)
    # Create the popup's native window while both regular windows are hidden.
    controller._popup.winId()
    preview.resize(900, 600)
    preview.show()
    editor.setGeometry(preview.geometry())
    editor.showNormal()
    editor.raise_()
    editor.activateWindow()
    panel = editor._ai_panel
    panel.append_message("assistant", "Drawnix history for this canvas")
    qapp.processEvents()

    editor_hwnd, preview_hwnd = int(editor.winId()), int(preview.winId())

    def editor_above_preview():
        windows = []
        win32gui.EnumWindows(lambda hwnd, _: windows.append(hwnd), None)
        return windows.index(editor_hwnd) < windows.index(preview_hwnd)

    assert editor_above_preview()
    history = panel._history
    viewport = history.viewport()
    cursor = history.textCursor()
    cursor.setPosition(5)
    start = history.cursorRect(cursor).center()
    cursor.setPosition(12)
    end = history.cursorRect(cursor).center()
    qtbot.mousePress(viewport, Qt.MouseButton.LeftButton, pos=start)
    qapp.sendEvent(viewport, QMouseEvent(
        QEvent.Type.MouseMove, QPointF(end), QPointF(viewport.mapToGlobal(end)),
        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    ))
    qtbot.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=end)
    selected = history.textCursor().selectedText()
    assert selected.strip()

    # Simulate the global selection monitor's callback on mouse release.
    anchor = viewport.mapToGlobal(end)
    scale = viewport.devicePixelRatioF()
    controller.trigger_at(round(anchor.x() * scale), round(anchor.y() * scale), selected)
    qapp.processEvents()
    assert controller._popup.isVisible()
    assert editor_above_preview()
    assert history.textCursor().selectedText() == selected

    with qtbot.waitSignal(controller._popup.destroyed):
        controller.deleteLater()


def test_panel_header_has_new_conversation_button_and_no_collapse_button(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    assert {button.objectName() for button in panel.findChildren(QPushButton)} == {
        "canvasAISend",
        "canvasAINewConversationButton",
        "assistantNewConversationCancel",
        "assistantNewConversationAccept",
    }
    assert [
        button.objectName()
        for button in panel._header.findChildren(QPushButton)
    ] == ["canvasAINewConversationButton"]
    assert panel._new_conversation_button.size() == QSize(30, 30)
    assert panel._new_conversation_button.toolTip() == t("session.new")
    assert panel.findChild(QPushButton, "canvasAICollapse") is None


def test_canvas_new_conversation_confirms_cancels_and_can_be_resized(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    panel.resize(360, 480)
    panel.show()
    panel.append_message("user", "Create a mind map")
    panel.append_message("assistant", "What should it contain?")
    panel._prompt.setPlainText("draft")
    requested = []
    panel.newConversationRequested.connect(lambda: requested.append(True))

    qtbot.mouseClick(panel._new_conversation_button, Qt.MouseButton.LeftButton)
    popup = panel._reset_confirm
    qtbot.waitUntil(panel.is_new_conversation_confirm_visible)
    assert panel.rect().contains(popup.geometry())
    assert not requested
    assert popup._body.text() == t("session.newConversation.canvasBody")

    panel.resize(260, 440)
    qtbot.wait(30)
    assert panel.rect().contains(popup.geometry())
    qtbot.mouseClick(popup._cancel, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not panel.is_new_conversation_confirm_visible())
    assert not requested
    assert "Create a mind map" in panel._history.toPlainText()
    assert panel._prompt.toPlainText() == "draft"

    qtbot.mouseClick(panel._new_conversation_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(panel.is_new_conversation_confirm_visible)
    qtbot.keyClick(popup._accept, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: not panel.is_new_conversation_confirm_visible())
    assert not requested
    assert "Create a mind map" in panel._history.toPlainText()

    qtbot.mouseClick(panel._new_conversation_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(panel.is_new_conversation_confirm_visible)
    qtbot.mouseClick(popup._accept, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: requested == [True])
    assert not panel.is_new_conversation_confirm_visible()


def test_canvas_new_conversation_is_unavailable_while_running(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    panel.resize(360, 480)
    panel.show()
    panel.append_message("assistant", "A reply")
    panel._new_conversation_button.click()
    qtbot.waitUntil(panel.is_new_conversation_confirm_visible)

    panel.set_running(True)

    assert not panel._new_conversation_button.isEnabled()
    assert not panel.is_new_conversation_confirm_visible()
    panel.set_running(False)
    assert panel._new_conversation_button.isEnabled()


def test_canvas_new_conversation_without_history_skips_confirmation_and_clears_draft(
    qapp, qtbot,
):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    panel.resize(360, 480)
    panel.show()
    panel._prompt.setPlainText("draft")
    requested = []
    panel.newConversationRequested.connect(lambda: requested.append(True))

    qtbot.mouseClick(panel._new_conversation_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: requested == [True])

    assert not panel.is_new_conversation_confirm_visible()
    assert panel._prompt.toPlainText() == ""


def test_prompt_submission_trims_input_and_emits_text(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    submitted = []
    panel.promptSubmitted.connect(submitted.append)
    panel._prompt.setPlainText("  move this node left  ")

    qtbot.keyClick(panel._prompt, Qt.Key.Key_Return)

    assert submitted == ["move this node left"]


def test_prompt_enter_sends_while_shift_or_control_enter_adds_newline(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    submitted = []
    panel.promptSubmitted.connect(submitted.append)
    panel._prompt.setPlainText("line one")

    qtbot.keyClick(panel._prompt, Qt.Key.Key_Return, modifier=Qt.KeyboardModifier.ShiftModifier)
    assert submitted == []
    assert "\n" in panel._prompt.toPlainText()

    qtbot.keyClick(panel._prompt, Qt.Key.Key_Return, modifier=Qt.KeyboardModifier.ControlModifier)
    assert submitted == []

    qtbot.keyClick(panel._prompt, Qt.Key.Key_Return)
    assert submitted == ["line one"]


def test_running_button_requests_cancel(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    cancelled = []
    panel.cancelRequested.connect(lambda: cancelled.append(True))

    panel.set_running(True)
    panel._send.click()

    assert cancelled == [True]
    assert not panel._prompt.isEnabled()
    panel.set_running(False)
    assert panel._prompt.isEnabled()


def test_request_status_is_separate_from_visible_conversation(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    panel.show()

    panel.set_status(t("canvas.ai.gatewayUnavailable"))

    assert panel._status.isVisible()
    assert panel._history.isVisible()
    panel.set_running(True)
    assert panel._status.text() == t("canvas.ai.working")
    assert not panel._history.toPlainText()


def test_applying_changes_disables_the_cancel_button_until_completion(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    cancelled = []
    panel.cancelRequested.connect(lambda: cancelled.append(True))

    panel.set_running(True)
    panel.set_applying()
    panel._prompt.setPlainText("next request")
    panel._send.click()

    assert not cancelled
    assert not panel._send.isEnabled()
    assert not panel._prompt.isEnabled()
    assert panel._send.toolTip() == t("canvas.ai.applying")
    panel.set_running(False)
    assert panel._send.isEnabled()
    assert panel._prompt.isEnabled()


def test_streamed_assistant_message_can_be_finalized(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    panel.append_delta("A draft")
    panel.append_delta(" response")
    panel.append_message("assistant", "Final response")

    assert panel._history.toPlainText().strip() == "AI: Final response"


def test_streamed_reply_preserves_earlier_selection_and_scroll(qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    panel.resize(320, 420)
    panel.show()
    for index in range(40):
        panel.append_message("assistant", f"Earlier reply {index}")

    history = panel._history
    scrollbar = history.verticalScrollBar()
    assert scrollbar.maximum() > 0
    assert scrollbar.value() == scrollbar.maximum()
    selection = history.textCursor()
    selection.setPosition(4)
    selection.setPosition(17, QTextCursor.MoveMode.KeepAnchor)
    history.setTextCursor(selection)
    scrollbar.setValue(0)

    panel.append_delta("A draft")
    panel.append_delta(" response")
    panel.append_message("assistant", "A draft response")

    assert history.textCursor().selectedText() == selection.selectedText()
    assert scrollbar.value() == 0
    assert history.toPlainText().count("A draft response") == 1

    selection.clearSelection()
    history.setTextCursor(selection)
    scrollbar.setValue(scrollbar.maximum())
    panel.append_delta("Another reply")
    assert scrollbar.value() == scrollbar.maximum()


def test_rejected_stream_can_be_discarded_before_retry(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    panel.append_delta('{"operations":[{"type":"align"}]}')

    panel.discard_streamed_response()
    panel.append_delta('{"kind":"response","operations":[]}')
    panel.append_message("assistant", "I can only make the requested change using supported canvas operations.")

    history = panel._history.toPlainText()
    assert '"type":"align"' not in history
    assert history.strip() == "AI: I can only make the requested change using supported canvas operations."


def test_rejects_unknown_message_role(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)

    try:
        panel.append_message("system", "hidden")
    except ValueError as error:
        assert "role" in str(error)
    else:
        raise AssertionError("unknown role should be rejected")

