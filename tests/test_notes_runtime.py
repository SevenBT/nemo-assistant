from unittest.mock import Mock

from PyQt6.QtWidgets import QWidget

from app.desktop.notes_runtime import NotesFeatureRuntime


def test_notes_feature_runtime_owns_sticky_lifecycle(qapp, notes):
    parent = QWidget()
    feature = NotesFeatureRuntime(notes, Mock())
    updated = Mock()
    due = Mock()

    feature.attach(parent=parent, on_note_updated=updated, on_reminders_due=due)

    assert feature.sticky_controller is not None
    assert feature.reminders is not None
    assert feature.sticky_controller.reminders is feature.reminders
    assert feature.shutdown() is True
    parent.close()
