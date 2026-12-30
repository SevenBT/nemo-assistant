"""Runtime-owned composition for the canvas feature."""
from __future__ import annotations

from collections.abc import Callable


class CanvasFeatureRuntime:
    """Own canvas storage, conversion and lazy library lifecycle."""

    def __init__(self, store):
        self.store = store
        self.conversion = None
        self.library = None

    def attach_converter(self, *, parent) -> None:
        if self.conversion is not None:
            return
        from app.ui.canvas_conversion import CanvasConversionHost

        self.conversion = CanvasConversionHost(parent)

    def ensure_library(
        self,
        *,
        page,
        llm_gateway,
        on_editor_changed: Callable,
        on_sidebar_visibility: Callable[[bool], None],
    ):
        if self.library is None:
            from app.ui.canvas_library import CanvasLibrary

            self.library = CanvasLibrary(
                store=self.store,
                llm_gateway=llm_gateway,
                parent=page,
            )
            self.library.currentEditorChanged.connect(on_editor_changed)
            self.library.sidebarVisibilityChanged.connect(on_sidebar_visibility)
            page.layout().addWidget(self.library)
        return self.library

    def close_editors(self) -> bool:
        return self.library is None or self.library.close_editors()

    def shutdown(self) -> None:
        if self.conversion is not None:
            self.conversion.shutdown()
