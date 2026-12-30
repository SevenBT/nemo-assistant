from unittest.mock import Mock

from PyQt6.QtWidgets import QWidget

from app.desktop.screenshot_runtime import ScreenshotFeatureRuntime


def test_screenshot_feature_runtime_owns_controller_lifecycle(qapp):
    parent = QWidget()
    feature = ScreenshotFeatureRuntime(Mock())
    capture_states = []
    callback = Mock()

    feature.attach(
        parent=parent,
        on_capture_state_changed=capture_states.append,
    )
    feature.set_chat_callback(callback)

    assert feature.controller is not None
    assert feature.controller._vision_callback is callback
    assert feature.active is False
    assert feature.is_pin_window(123) is False
    feature.shutdown()
    parent.close()
