"""Runtime-owned composition for the screenshot feature."""
from __future__ import annotations

from collections.abc import Callable

from app.content.ocr_engine import OcrEngineService, get_shared_ocr_engine_service


class ScreenshotFeatureRuntime:
    """Own OCR and screenshot workflow lifecycle outside the main window."""

    def __init__(self, ocr_engine_service: OcrEngineService | None = None):
        self.ocr_engine_service = ocr_engine_service or get_shared_ocr_engine_service()
        self.controller = None

    def attach(
        self,
        *,
        parent,
        on_capture_state_changed: Callable[[bool], None],
    ) -> None:
        if self.controller is not None:
            return

        from app.ui.screenshot_controller import ScreenshotController

        self.controller = ScreenshotController(
            parent,
            ocr_engine_service=self.ocr_engine_service,
        )
        self.controller.capture_state_changed.connect(on_capture_state_changed)

    def set_chat_callback(self, callback) -> None:
        if self.controller is not None:
            self.controller.set_chat_callbacks(vision_callback=callback)

    def start(self) -> None:
        if self.controller is not None:
            self.controller.start()

    @property
    def active(self) -> bool:
        return bool(self.controller and self.controller.active)

    def is_pin_window(self, source: int) -> bool:
        return bool(self.controller and self.controller.is_pin_window(source))

    def shutdown(self) -> None:
        if self.controller is not None:
            self.controller.shutdown()
        self.ocr_engine_service.shutdown()
