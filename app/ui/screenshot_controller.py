"""Screenshot workflow controller for the main window."""

import logging
import time
from io import BytesIO

from PyQt6.QtCore import QObject, QPoint, QTimer, QBuffer, QIODevice, pyqtSignal
from PyQt6.QtGui import QPixmap, QImage
from PyQt6.QtWidgets import QApplication, QFileDialog, QWidget

from app.config.config import SCREENSHOTS_DIR
from app.content.ocr_engine import OcrEngineService
from app.i18n import t
from app.models.attachment import Attachment
from app.ui.pin_window import PinWindow
from app.ui.screenshot_overlay import ScreenshotOverlay
from app.ui.vision_actions import get_vision_action

logger = logging.getLogger(__name__)


class ScreenshotController(QObject):
    """Owns screenshot overlay state and post-capture actions.

    Two independent post-capture paths:
    - OCR ("识字") and pin/copy/save are handled in-place.
    - Vision ("识图", action ``vision:<key>``) saves the shot as a PNG,
      wraps it as an image Attachment, and hands it to the chat via
      ``vision_callback(attachments, vision_action)``. The chat opens a
      fresh session per shot so questions never pollute an existing
      conversation. It does NOT run OCR — vision sends pixels, OCR
      extracts text.
    """

    capture_state_changed = pyqtSignal(bool)

    def __init__(
        self,
        window: QWidget,
        *,
        vision_callback=None,
        ocr_engine_service: OcrEngineService,
    ):
        super().__init__(window)
        self._window = window
        self._vision_callback = vision_callback
        self._ocr_engine_service = ocr_engine_service
        self._overlay: ScreenshotOverlay | None = None
        self._starting = False
        self._start_generation = 0
        self._hide_started_at = 0.0
        self._pin_windows: list[PinWindow] = []
        self._pin_window_ids: set[int] = set()
        self._shot_counter = 0

    def set_chat_callbacks(self, *, vision_callback):
        """Wire the chat hook after the session controller exists."""
        self._vision_callback = vision_callback

    @property
    def active(self):
        return self._starting or self._overlay is not None

    # Wait for the main window to actually leave the screen before grabbing the
    # desktop. Hiding is normally applied synchronously, so the zero-delay
    # timer fires as soon as Qt has delivered the hide; the poll only spins
    # while the window still reports itself visible. If it is still on screen
    # when the bounded wait expires, abort instead of grabbing — a frozen
    # snapshot containing our own window would poison the captured pixels.
    _HIDE_POLL_MS = 4
    _HIDE_MAX_WAIT_MS = 120

    def start(self):
        if self._overlay is not None or self._starting:
            return
        self._starting = True
        self._start_generation += 1
        generation = self._start_generation
        # Entering the screenshot workflow may need local OCR, so warm the
        # shared engine asynchronously while the user frames the selection.
        # This does not recognize any pixels before a confirmed action.
        self._ocr_engine_service.warm_async()
        self.capture_state_changed.emit(True)
        self._window.hide()
        self._hide_started_at = time.monotonic()
        QTimer.singleShot(0, lambda: self._show_overlay_after_hide(generation))

    def _window_still_showing(self) -> bool:
        if self._window.isVisible():
            return True
        handle = self._window.windowHandle()
        return handle is not None and handle.isVisible()

    def _show_overlay_after_hide(self, generation: int):
        if generation != self._start_generation or not self._starting:
            return
        if self._window_still_showing():
            elapsed_ms = (time.monotonic() - self._hide_started_at) * 1000.0
            if elapsed_ms < self._HIDE_MAX_WAIT_MS:
                QTimer.singleShot(
                    self._HIDE_POLL_MS,
                    lambda: self._show_overlay_after_hide(generation),
                )
                return
            logger.warning(
                "Screenshot window was still visible after %.0f ms; aborting capture",
                elapsed_ms,
            )
            self._abort_start()
            return
        self._show_overlay()

    def _abort_start(self) -> None:
        """Restore the main window after a capture could not safely start."""
        self._starting = False
        self._start_generation += 1
        self.capture_state_changed.emit(False)
        self._window.show()
        self._window.raise_()
        self._window.activateWindow()

    def _show_overlay(self):
        overlay = None
        try:
            overlay = ScreenshotOverlay(ocr_engine_service=self._ocr_engine_service)
            overlay.show_capture()
        except Exception:
            if overlay is not None:
                overlay.close()
            logger.exception("Failed to open screenshot overlay")
            self._abort_start()
            return
        self._overlay = overlay
        self._starting = False
        overlay.captured.connect(self._on_done)
        overlay.closed.connect(lambda: self._on_overlay_closed(overlay))
        overlay.activate_capture()
        QTimer.singleShot(0, lambda current=overlay: self._activate_overlay(current))

    def _activate_overlay(self, overlay: ScreenshotOverlay):
        """Retry activation after Qt has delivered the initial show event."""
        if overlay is self._overlay:
            overlay.activate_capture()

    def _on_overlay_closed(self, overlay):
        if self._overlay is overlay:
            self._on_done(QPixmap(), "cancel", "", QPoint())

    def _on_done(self, pixmap: QPixmap, action: str, ocr_text: str, pos: QPoint):
        self._overlay = None
        self._starting = False
        self.capture_state_changed.emit(False)
        self._window.show()
        self._window.raise_()
        self._window.activateWindow()

        if action == "cancel":
            return
        if action == "ocr":
            if ocr_text:
                QApplication.clipboard().setText(ocr_text)
            return
        if action.startswith("vision:"):
            if not pixmap.isNull():
                self._send_to_ai(pixmap, action)
            return
        if pixmap.isNull():
            return

        if action == "pin":
            self._pin_screenshot(pixmap, pos)
        elif action == "copy":
            QApplication.clipboard().setPixmap(pixmap)
        elif action == "save":
            self._save_screenshot(pixmap)

    # ── Vision (识图) ──────────────────────────────────────────────────

    def _send_to_ai(self, pixmap: QPixmap, action: str):
        """Persist the shot and hand it to chat, which opens a fresh session."""
        if self._vision_callback is None:
            logger.warning("识图：未配置 vision_callback，无法发送截图给 AI")
            return

        key = action.split(":", 1)[1] if ":" in action else "ask"
        vision_action = get_vision_action(key)
        if vision_action is None:
            logger.warning("识图：未知动作 %s", action)
            return

        attachment = self._save_as_attachment(pixmap)
        if attachment is None:
            return

        self._vision_callback([attachment], vision_action)

    @staticmethod
    def _strip_metadata(image: QImage) -> bytes:
        """Remove all metadata from QImage and return clean PNG bytes.

        Returns raw PNG bytes without any metadata (DPI, ICC profile, etc.).
        Falls back to original QImage.save() if PIL is unavailable.
        """
        try:
            from PIL import Image
            from io import BytesIO

            # Convert QImage to PIL Image (pure pixel data)
            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            image.save(buffer, "PNG")
            buffer.close()

            pil_image = Image.open(BytesIO(buffer.data()))

            # Save without metadata
            output = BytesIO()
            pil_image.save(
                output,
                format="PNG",
                optimize=False,  # Don't add optimization metadata
                dpi=None,  # Explicitly remove DPI
            )
            return output.getvalue()

        except ImportError:
            logger.warning("元数据清除：PIL 未安装，使用原始保存（可能含元数据）")
            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            image.save(buffer, "PNG")
            buffer.close()
            return buffer.data().data()
        except Exception as e:
            logger.warning("元数据清除：处理失败 %s，使用原始保存", e)
            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            image.save(buffer, "PNG")
            buffer.close()
            return buffer.data().data()

    def _save_as_attachment(self, pixmap: QPixmap) -> Attachment | None:
        """Save pixmap as PNG under SCREENSHOTS_DIR and wrap as image Attachment.

        Strips all metadata (DPI, ICC profile, etc.) to ensure AI receives pure pixel data.
        """
        self._shot_counter += 1
        # Monotonic counter (not time) keeps naming stable without Date.now.
        path = SCREENSHOTS_DIR / f"shot_{id(pixmap):x}_{self._shot_counter}.png"

        # Convert to QImage and strip metadata, get clean PNG bytes
        image = pixmap.toImage()
        clean_png_bytes = self._strip_metadata(image)

        # Write clean PNG bytes to file
        try:
            with open(path, "wb") as f:
                f.write(clean_png_bytes)
        except OSError as e:
            logger.error("识图：截图保存失败 %s: %s", path, e)
            return None

        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        return Attachment(
            file_path=str(path),
            file_name=path.name,
            file_type="image",
            file_size=size,
        )

    # ── Pin / Save ─────────────────────────────────────────────────────

    def is_pin_window(self, hwnd: int) -> bool:
        """Check a top-level HWND without touching Qt widgets from input hooks."""
        return hwnd in self._pin_window_ids

    def _pin_screenshot(self, pixmap: QPixmap, pos: QPoint):
        win = PinWindow(
            pixmap,
            pos=pos,
            ocr_engine_service=self._ocr_engine_service,
        )
        hwnd = int(win.winId())
        self._pin_window_ids.add(hwnd)
        win.destroyed.connect(lambda: self._pin_window_ids.discard(hwnd))
        self._pin_windows.append(win)
        win.closed.connect(
            lambda w=win: self._pin_windows.remove(w)
            if w in self._pin_windows
            else None
        )
        win.show()
        win.activateWindow()

    def _save_screenshot(self, pixmap: QPixmap):
        path, _ = QFileDialog.getSaveFileName(
            self._window,
            t("screenshot.saveDialogTitle"),
            "screenshot.png",
            "PNG (*.png)",
        )
        if path:
            pixmap.save(path, "PNG")

    def shutdown(self) -> None:
        """Close capture and pinned windows before the desktop runtime exits."""
        overlay = self._overlay
        self._overlay = None
        self._starting = False
        if overlay is not None:
            overlay.blockSignals(True)
            overlay.close()
            overlay.deleteLater()
        for window in self._pin_windows[:]:
            window.close()
        self._pin_windows.clear()
        self._pin_window_ids.clear()
