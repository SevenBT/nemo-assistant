from types import SimpleNamespace

from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QStackedWidget, QWidget

from app.ui.fade_stacked_widget import install_fade_transition


def test_install_fade_transition_does_not_promote_old_view_to_window(qapp):
    host = QWidget()
    container = QWidget(host)
    layout = QHBoxLayout(container)
    old_view = QStackedWidget(container)
    layout.addWidget(old_view)
    container.view = old_view
    container.hBoxLayout = layout
    container.currentChanged = lambda: None
    window = SimpleNamespace(stackedWidget=container)

    try:
        existing_windows = set(QApplication.topLevelWidgets())
        assert install_fade_transition(window)

        promoted = [
            widget
            for widget in QApplication.topLevelWidgets()
            if widget not in existing_windows
        ]
        assert promoted == []
        assert container.view.parentWidget() is container
    finally:
        host.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
