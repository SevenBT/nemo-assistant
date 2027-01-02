"""Regression tests for keyboard behavior in the real main-window composer.

A complete MainWindow is built with isolated temporary config/runtime paths
and OS integrations stubbed out.  Tests focus the real chat editor and drive
it through Qt key events, with the downstream submit slot mocked so no
network request or real message can occur.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent, Qt
from PyQt6.QtGui import QInputMethodEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication


class _StaleVisibleInputMethod:
    """Mimic native Windows Qt claiming an input method is visible."""

    def isVisible(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def stale_visible_input_method(monkeypatch):
    """Reproduce the real-window condition that broke Enter and Shift+Enter.

    In a full MainWindow on native Windows Qt,
    QApplication.inputMethod().isVisible() returned True even when no IME
    composition was in progress.  The pre-fix editor treated that as
    pre-edit and swallowed every Return/Enter key, so these tests pin the
    stale-visible condition and fail deterministically before the fix.
    """
    stale = _StaleVisibleInputMethod()
    monkeypatch.setattr(
        QApplication, "inputMethod", staticmethod(lambda: stale)
    )
    yield stale


class _StubHotkeys:
    def stop(self) -> None:
        pass


class _StubSelectionMonitor:
    def stop(self) -> None:
        pass


@pytest.fixture
def chat_window(monkeypatch, tmp_path, qapp, qtbot):
    import app.config.config as config_module
    import app.config.runtime_paths as runtime_paths
    from app.config.config import cfg
    from app.content.ocr_engine import OcrEngineService
    import app.desktop.agent_factory as agent_factory
    import app.desktop.screenshot_runtime as screenshot_runtime
    import app.desktop.scheduler as scheduler_module
    from app.desktop.scheduler import SchedulerManager
    from app.desktop.notes_runtime import NotesFeatureRuntime
    import app.llm.llm_gateway as llm_gateway_module
    import app.observability.trace_store as trace_store_module
    import app.storage.canvas_store as canvas_store_module
    import app.storage.db_manager as db_manager_module
    import app.storage.note_manager as note_manager_module
    import app.storage.session_manager as session_manager_module
    import app.ui.attachment_intake as attachment_intake_module
    import app.ui.screenshot_controller as screenshot_controller_module
    from app.desktop.runtime import DesktopRuntime
    from app.ui.main_window import MainWindow

    data_dir = tmp_path / "data"
    config_dir = tmp_path / "config"
    notes_dir = data_dir / "notes"
    sessions_dir = data_dir / "sessions"
    screenshots_dir = data_dir / "screenshots"
    logs_dir = tmp_path / "logs"
    for directory in (
        data_dir,
        config_dir,
        notes_dir,
        notes_dir / "vault",
        notes_dir / "images",
        notes_dir / "trash",
        sessions_dir,
        screenshots_dir,
        logs_dir,
        tmp_path / "workspace",
    ):
        directory.mkdir(parents=True, exist_ok=True)

    common_paths = {
        "CONFIG_DIR": config_dir,
        "DATA_DIR": data_dir,
        "SESSIONS_DIR": sessions_dir,
        "NOTES_DIR": notes_dir,
        "NOTES_VAULT_DIR": notes_dir / "vault",
        "NOTES_IMAGES_DIR": notes_dir / "images",
        "TRASH_DIR": notes_dir / "trash",
        "SCREENSHOTS_DIR": screenshots_dir,
        "LOGS_DIR": logs_dir,
        "CRASH_LOG_PATH": tmp_path / "crash.log",
    }
    for name, value in common_paths.items():
        monkeypatch.setattr(runtime_paths, name, value)
        if hasattr(config_module, name):
            monkeypatch.setattr(config_module, name, value)

    monkeypatch.setattr(session_manager_module, "SESSIONS_DIR", sessions_dir)
    monkeypatch.setattr(agent_factory, "SESSIONS_DIR", sessions_dir)
    monkeypatch.setattr(db_manager_module, "DATA_DIR", data_dir)
    monkeypatch.setattr(note_manager_module, "DATA_DIR", data_dir)
    monkeypatch.setattr(
        note_manager_module, "NOTES_VAULT_DIR", notes_dir / "vault"
    )
    monkeypatch.setattr(
        note_manager_module, "NOTES_IMAGES_DIR", notes_dir / "images"
    )
    monkeypatch.setattr(canvas_store_module, "DATA_DIR", data_dir)
    monkeypatch.setattr(trace_store_module, "DATA_DIR", data_dir)
    monkeypatch.setattr(
        trace_store_module, "_DEFAULT_DB_PATH", data_dir / "traces.db"
    )
    monkeypatch.setattr(scheduler_module, "DATA_DIR", data_dir)
    monkeypatch.setattr(
        scheduler_module, "JOBS_FILE", data_dir / "jobs.json"
    )
    monkeypatch.setattr(llm_gateway_module, "DATA_DIR", data_dir)
    monkeypatch.setattr(attachment_intake_module, "SCREENSHOTS_DIR", screenshots_dir)
    monkeypatch.setattr(
        screenshot_controller_module, "SCREENSHOTS_DIR", screenshots_dir
    )
    # Use an isolated OCR service so cleanup cannot close the process-wide one.
    monkeypatch.setattr(
        screenshot_runtime,
        "get_shared_ocr_engine_service",
        lambda: OcrEngineService(),
    )

    overrides = {
        "theme": "pure_white",
        "language": "zh",
        "edgeSnap": False,
        "selectionFloatEnabled": False,
        "noteVaultPath": "",
        "toolWorkspace": str(tmp_path / "workspace"),
        "toolStates": {},
        "toolDefaultsSeeded": True,
        "activeReadingSessionId": "",
    }
    previous = {}
    for name, value in overrides.items():
        item = getattr(cfg, name)
        previous[name] = cfg.get(item)
        cfg.set(item, value, save=False)

    def fake_setup_hotkeys(window):
        window._hotkey_mgr = _StubHotkeys()
        window._selection_monitor = _StubSelectionMonitor()

    # The offscreen Qt plugin has no native Win32 window handle for taskbar
    # animations; this is unrelated to the keyboard event path under test.
    monkeypatch.setattr(
        MainWindow, "_restore_taskbar_animation", lambda window: None
    )
    monkeypatch.setattr(
        MainWindow, "_setup_tray", lambda window: setattr(window, "_tray", None)
    )
    monkeypatch.setattr(MainWindow, "_setup_hotkeys", fake_setup_hotkeys)
    monkeypatch.setattr(NotesFeatureRuntime, "restore_pinned", lambda self: None)
    monkeypatch.setattr(
        NotesFeatureRuntime, "start_reminders", lambda self: None
    )
    monkeypatch.setattr(SchedulerManager, "start", lambda self: None)
    monkeypatch.setattr(SchedulerManager, "stop", lambda self: None)

    sent: list[str] = []
    edited: list[str] = []
    monkeypatch.setattr(
        MainWindow, "_on_submit", lambda self, text: sent.append(text)
    )
    monkeypatch.setattr(
        MainWindow, "_on_edit_submit", lambda self, text: edited.append(text)
    )

    runtime = DesktopRuntime.create()
    window = MainWindow(runtime)
    try:
        window.show()
        qtbot.wait(80)
        window.activateWindow()
        window._input.focus()
        qtbot.wait(30)
        qapp.processEvents()
        yield SimpleNamespace(
            window=window,
            input=window._input,
            edit=window._input._edit,
            sent=sent,
            edited=edited,
        )
    finally:
        try:
            window.hide()
            window.cleanup()
        finally:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(window)
                resize_filter = getattr(window, "_resize_filter", None)
                if resize_filter is not None:
                    app.removeEventFilter(resize_filter)
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            qapp.processEvents()
            for name, value in previous.items():
                cfg.set(getattr(cfg, name), value, save=False)


def test_enter_sends_once_and_shift_enter_inserts_one_visible_newline(
    chat_window, qapp, qtbot
):
    window = chat_window.window
    composer = chat_window.input
    edit = chat_window.edit
    sent = chat_window.sent

    assert QApplication.focusWidget() is edit
    assert edit.hasFocus()

    QTest.keyClicks(edit, "hello")
    qapp.processEvents()
    assert edit.toPlainText() == "hello"
    one_line_height = composer._panel.height()

    QTest.keyClick(edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    qtbot.wait(20)
    qapp.processEvents()

    assert sent == []
    assert edit.toPlainText() == "hello\n"
    assert edit.hasFocus()
    assert QApplication.focusWidget() is edit
    assert composer._panel.height() > one_line_height
    assert edit.verticalScrollBar().maximum() == 0

    QTest.keyClicks(edit, "world")
    qapp.processEvents()
    assert edit.toPlainText() == "hello\nworld"
    QTest.keyClick(edit, Qt.Key.Key_Return)
    qtbot.wait(30)
    qapp.processEvents()

    assert sent == ["hello\nworld"]
    assert edit.toPlainText() == ""
    assert QApplication.focusWidget() is edit
    assert window.isVisible()

    # Consecutive multiline operations keep working in the same real window.
    QTest.keyClicks(edit, "line1")
    QTest.keyClick(edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClicks(edit, "line2")
    QTest.keyClick(edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClicks(edit, "line3")
    qapp.processEvents()
    assert edit.toPlainText() == "line1\nline2\nline3"

    QTest.keyClick(edit, Qt.Key.Key_Return)
    qtbot.wait(30)
    qapp.processEvents()
    assert sent == ["hello\nworld", "line1\nline2\nline3"]
    assert edit.toPlainText() == ""
    assert QApplication.focusWidget() is edit

    # Empty input does not submit and does not create a newline.
    QTest.keyClick(edit, Qt.Key.Key_Return)
    qtbot.wait(20)
    qapp.processEvents()
    assert sent == ["hello\nworld", "line1\nline2\nline3"]
    assert edit.toPlainText() == ""
    assert QApplication.focusWidget() is edit

    QTest.keyClicks(edit, "again")
    QTest.keyClick(edit, Qt.Key.Key_Return)
    qtbot.wait(30)
    qapp.processEvents()
    assert sent == ["hello\nworld", "line1\nline2\nline3", "again"]


def test_numpad_enter_sends_and_shift_numpad_enter_adds_newline(
    chat_window, qapp, qtbot
):
    edit = chat_window.edit
    sent = chat_window.sent

    QTest.keyClicks(edit, "first")
    QTest.keyClick(edit, Qt.Key.Key_Enter, Qt.KeyboardModifier.ShiftModifier)
    qtbot.wait(20)
    qapp.processEvents()
    assert sent == []
    assert edit.toPlainText() == "first\n"
    assert edit.hasFocus()

    QTest.keyClicks(edit, "second")
    QTest.keyClick(edit, Qt.Key.Key_Enter)
    qtbot.wait(30)
    qapp.processEvents()
    assert sent == ["first\nsecond"]
    assert edit.toPlainText() == ""
    assert QApplication.focusWidget() is edit


def test_ime_preedit_does_not_send_and_keys_recover_after_commit_or_cancel(
    chat_window, qapp, qtbot
):
    edit = chat_window.edit
    sent = chat_window.sent
    assert QApplication.focusWidget() is edit

    QApplication.sendEvent(edit, QInputMethodEvent("ni", []))
    qapp.processEvents()
    assert edit._preedit_active is True

    # Candidate windows consume Enter while pre-editing; synthetic Return,
    # Shift+Return must not send or add a newline while pre-edit is active.
    QTest.keyClick(edit, Qt.Key.Key_Return)
    QTest.keyClick(edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    qapp.processEvents()
    assert sent == []
    assert edit.toPlainText() == ""
    assert edit._preedit_active is True

    commit = QInputMethodEvent()
    commit.setCommitString("你")
    QApplication.sendEvent(edit, commit)
    qapp.processEvents()
    assert edit._preedit_active is False
    assert edit.toPlainText() == "你"

    QTest.keyClick(edit, Qt.Key.Key_Return)
    qtbot.wait(20)
    qapp.processEvents()
    assert sent == ["你"]
    assert edit.toPlainText() == ""
    assert QApplication.focusWidget() is edit

    # Cancelling pre-edit clears the guard; subsequent keys work normally.
    QApplication.sendEvent(edit, QInputMethodEvent("hao", []))
    qapp.processEvents()
    assert edit._preedit_active is True
    QApplication.sendEvent(edit, QInputMethodEvent())
    qapp.processEvents()
    assert edit._preedit_active is False
    assert edit.toPlainText() == ""

    QTest.keyClicks(edit, "ok")
    QTest.keyClick(edit, Qt.Key.Key_Return)
    qtbot.wait(20)
    qapp.processEvents()
    assert sent == ["你", "ok"]
    assert edit.toPlainText() == ""
    assert chat_window.edited == []


def test_preedit_guard_resets_when_focus_leaves_and_returns(
    chat_window, qapp, qtbot
):
    composer = chat_window.input
    edit = chat_window.edit
    sent = chat_window.sent
    assert QApplication.focusWidget() is edit

    QApplication.sendEvent(edit, QInputMethodEvent("zhong", []))
    qapp.processEvents()
    assert edit._preedit_active is True

    edit.clearFocus()
    qtbot.wait(20)
    qapp.processEvents()
    assert edit._preedit_active is False
    assert not edit.hasFocus()

    composer.focus()
    qtbot.wait(30)
    qapp.processEvents()
    assert edit.hasFocus()
    assert QApplication.focusWidget() is edit
    edit.clear()
    qapp.processEvents()

    QTest.keyClicks(edit, "recovered")
    QTest.keyClick(edit, Qt.Key.Key_Return)
    qtbot.wait(20)
    qapp.processEvents()
    assert sent == ["recovered"]
    assert edit.toPlainText() == ""
    assert QApplication.focusWidget() is edit
