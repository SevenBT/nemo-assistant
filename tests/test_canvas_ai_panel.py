from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QPushButton

from app.i18n import t
from app.ui import canvas_ai_panel
from app.ui.canvas_ai_panel import CanvasAIPanel
from app.ui.canvas_window import CanvasWindow


def test_composer_overlays_full_canvas_and_hides_when_idle(
    qapp, qtbot, tmp_path, isolate_canvas_editor_geometry, monkeypatch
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
    renderer = view.focusProxy()
    outside = QPoint(20, editor.height() - 12)
    trigger = QPoint(editor.width() // 2, editor.height() - 12)

    position = editor.mapToGlobal(outside)

    class TestCursor:
        @staticmethod
        def pos():
            return position

    monkeypatch.setattr(canvas_ai_panel, "QCursor", TestCursor)

    def move_to(widget, point):
        nonlocal position
        position = editor.mapToGlobal(point)
        qapp.sendEvent(widget, QMouseEvent(
            QEvent.Type.MouseMove, QPointF(widget.mapFromGlobal(position)), QPointF(position),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        ))

    assert view.geometry() == editor.rect()
    move_to(renderer, outside)
    assert not panel.isVisible()
    assert editor._marker.isVisible()
    move_to(renderer, trigger)
    qtbot.waitUntil(panel.isVisible)
    assert not editor._marker.isVisible()
    assert panel.width() == panel._card.width() == 500
    assert abs(panel.geometry().center().x() - editor.rect().center().x()) <= 1
    assert view.geometry() == editor.rect()
    move_to(panel, panel.geometry().center())
    qtbot.wait(200)
    assert panel.isVisible()
    move_to(renderer, outside)
    qtbot.waitUntil(panel.isHidden)
    assert editor._marker.isVisible()

    position = editor.mapToGlobal(trigger)
    qapp.sendEvent(renderer, QMouseEvent(
        QEvent.Type.MouseButtonPress, QPointF(renderer.mapFromGlobal(position)), QPointF(position),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    ))
    assert panel.isHidden()

    editor._marker.click()
    qtbot.waitUntil(panel.isVisible)
    assert not editor._marker.isVisible()

    renderer.setFocus()
    qtbot.keyClick(
        renderer, Qt.Key.Key_Space,
        modifier=Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
    )
    qtbot.waitUntil(panel._prompt.hasFocus)
    qtbot.keyClicks(panel._prompt, "Draft")
    qtbot.wait(200)
    assert panel.isVisible()
    renderer.setFocus()
    panel.set_history_visible(True)
    qtbot.wait(200)
    assert panel.isVisible()
    assert view.geometry() == editor.rect()

    panel.set_running(True)
    panel.set_history_visible(False)
    qtbot.wait(200)
    assert panel.isVisible()
    panel.set_running(False)
    panel.set_status("Try again")
    qtbot.wait(200)
    assert panel.isVisible()
    panel.set_status("")
    position = editor.mapToGlobal(outside)
    qtbot.waitUntil(panel.isHidden)


def test_history_is_hidden_until_user_opens_it(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    panel.show()

    assert not panel._history.isVisible()
    panel._history_toggle.click()
    assert panel._history.isVisible()

    panel.append_message("user", "Create a mind map")
    panel.append_message("assistant", "What should the canvas contain?")
    assert "You: Create a mind map" in panel._history.toPlainText()
    assert "AI: What should the canvas contain?" in panel._history.toPlainText()

    panel._history_toggle.click()
    assert not panel._history.isVisible()


def test_card_is_centered_and_capped_as_panel_resizes(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    panel.show()
    for width in (460, 800, 1200):
        panel.resize(width, panel.sizeHint().height())
        card = panel._card.geometry()
        assert card.width() == min(width, 500)
        assert abs(card.center().x() - panel.rect().center().x()) <= 1


def test_composer_shows_only_conversation_and_send_buttons(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    assert {button.objectName() for button in panel.findChildren(QPushButton)} == {
        "canvasHistoryToggle", "canvasAISend",
    }


def test_prompt_submission_trims_input_and_emits_text(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    submitted = []
    panel.promptSubmitted.connect(submitted.append)
    panel._prompt.setPlainText("  move this node left  ")

    qtbot.keyClick(panel._prompt, Qt.Key.Key_Return, modifier=Qt.KeyboardModifier.ControlModifier)

    assert submitted == ["move this node left"]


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


def test_new_request_clears_previous_status_without_opening_history(qapp, qtbot):
    panel = CanvasAIPanel()
    qtbot.addWidget(panel)
    panel.show()

    panel.set_status(t("canvas.ai.gatewayUnavailable"))

    assert panel._status.isVisible()
    assert not panel._history.isVisible()
    panel.set_running(True)
    assert not panel._status.isVisible()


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

