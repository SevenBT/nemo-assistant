from unittest.mock import Mock

from PyQt6.QtWidgets import QWidget

from app.desktop.canvas_runtime import CanvasFeatureRuntime


def test_canvas_feature_runtime_owns_converter_lifecycle(qapp):
    parent = QWidget()
    feature = CanvasFeatureRuntime(Mock())

    feature.attach_converter(parent=parent)

    assert feature.conversion is not None
    assert feature.library is None
    feature.shutdown()
    parent.close()
