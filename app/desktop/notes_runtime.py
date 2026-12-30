"""Runtime-owned composition for the notes feature."""
from __future__ import annotations

from collections.abc import Callable


class NotesFeatureRuntime:
    """Own note controllers while leaving widget placement to the main window."""

    def __init__(self, notes, scheduler):
        self.notes = notes
        self.scheduler = scheduler
        self.sticky_controller = None
        self.reminders = None
        self.workspace = None
        self.drawer = None

    def attach(
        self,
        *,
        parent,
        on_note_updated: Callable[[int, str, str], None],
        on_reminders_due: Callable[[list[int]], None],
    ) -> None:
        if self.sticky_controller is not None:
            return

        from app.desktop.sticky_reminders import StickyReminderService
        from app.ui.sticky_note_controller import StickyNoteController

        self.sticky_controller = StickyNoteController(
            note_mgr=self.notes,
            parent=parent,
        )
        self.sticky_controller.note_updated.connect(on_note_updated)
        self.reminders = StickyReminderService(self.notes, self.scheduler, parent)
        self.sticky_controller.reminders = self.reminders
        self.reminders.changed.connect(self.sticky_controller._settings_changed)
        self.reminders.due.connect(on_reminders_due)

    def ensure_workspace(
        self,
        *,
        notes_page,
        llm_gateway,
        on_note_updated: Callable[[int, str, str], None],
        on_assistant_visibility: Callable[[bool], None],
        on_sidebar_visibility: Callable[[bool], None],
    ):
        if self.workspace is None:
            from app.ui.notes_workspace import NotesWorkspace

            self.workspace = NotesWorkspace(notes_page, self.notes, llm_gateway)
            self.workspace.note_updated.connect(on_note_updated)
            self.workspace.assistantVisibilityChanged.connect(on_assistant_visibility)
            self.workspace.sidebarVisibilityChanged.connect(on_sidebar_visibility)
            notes_page.layout().addWidget(self.workspace)
        return self.workspace

    def create_drawer(self, *, parent, on_close: Callable[[], None]):
        if self.drawer is None:
            from app.ui.sticky_note_drawer import StickyNoteDrawer

            self.drawer = StickyNoteDrawer(
                self.notes, self.sticky_controller, parent,
            )
            self.drawer.close_requested.connect(on_close)
        return self.drawer

    def restore_pinned(self) -> None:
        if self.sticky_controller is not None:
            self.sticky_controller.restore_pinned()

    def refresh_workspace(self) -> None:
        if self.workspace is not None and self.workspace.isVisible():
            self.workspace.refresh()

    def reconcile(self) -> None:
        if self.sticky_controller is not None:
            self.sticky_controller.reconcile()

    def start_reminders(self) -> None:
        if self.reminders is not None:
            self.reminders.start()

    def shutdown(self) -> bool:
        if self.workspace is not None and not self.workspace.shutdown():
            return False
        if self.reminders is not None:
            self.reminders.stop()
        if self.sticky_controller is not None:
            self.sticky_controller.shutdown()
        if self.drawer is not None:
            self.drawer.hide()
            self.drawer.deleteLater()
            self.drawer = None
        return True
