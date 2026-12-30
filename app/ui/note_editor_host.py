"""Local Qt WebEngine host for the Markdown note editor."""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from threading import Lock, Thread
from urllib.parse import quote, unquote, urlsplit

from PyQt6.QtCore import QMetaObject, QObject, Qt, QTimer, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QCloseEvent, QColor, QDesktopServices, QImage, QPainter, QPalette, QPixmap
from PyQt6.QtQuickWidgets import QQuickWidget
from PyQt6.QtWebChannel import QWebChannel
from PyQt6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineSettings,
    QWebEngineUrlRequestInfo,
    QWebEngineUrlRequestInterceptor,
)
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QStackedLayout, QVBoxLayout, QWidget
from qfluentwidgets import Theme

from app.config.runtime_paths import BUNDLE_DIR
from app.i18n import current_language, t
from app.storage.markdown_vault import MarkdownVault
from app.ui.style import contrasting_text, get_current_theme, theme_text_color

logger = logging.getLogger(__name__)

_NOTE_EDITOR_RESOURCE_DIR = BUNDLE_DIR / "resources" / "note_editor"
_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"})
_CHANNEL_SCRIPT_PATH = "/qtwebchannel/qwebchannel.js"
_MISSING_RESOURCE = "__nemo_missing_note_editor_resource__"
MAX_IMAGE_ATTACHMENT_BYTES = 20 * 1024 * 1024
MAX_RENDER_RECOVERY_ATTEMPTS = 1


def _frame_is_usable(frame: QImage, background: QColor) -> bool:
    """Reject missing or obviously black native WebEngine frames."""
    if frame.isNull() or frame.width() < 2 or frame.height() < 2:
        return False
    sample_points = (
        (frame.width() // 2, frame.height() // 2),
        (frame.width() // 4, frame.height() // 4),
        (frame.width() * 3 // 4, frame.height() // 4),
        (frame.width() // 4, frame.height() * 3 // 4),
        (frame.width() * 3 // 4, frame.height() * 3 // 4),
    )
    colors = [frame.pixelColor(x, y) for x, y in sample_points]
    return not (
        background.lightness() > 8
        and all(color.red() < 8 and color.green() < 8 and color.blue() < 8 for color in colors)
    )


def _same_origin(url: QUrl, origin: QUrl) -> bool:
    return (
        url.isValid()
        and url.scheme() == origin.scheme()
        and url.host() == origin.host()
        and url.port(-1) == origin.port(-1)
        and not url.userInfo()
    )


def _is_allowed_note_request(url: QUrl, origin: QUrl) -> bool:
    if (
        url.scheme() == "qrc"
        and not url.host()
        and url.path() == _CHANNEL_SCRIPT_PATH
        and not url.query()
        and not url.fragment()
    ):
        return True
    return _same_origin(url, origin)


class _NoteRequestInterceptor(QWebEngineUrlRequestInterceptor):
    def __init__(self, origin: QUrl, parent: QObject | None = None):
        super().__init__(parent)
        self._origin = QUrl(origin)

    def interceptRequest(self, info: QWebEngineUrlRequestInfo) -> None:
        info.block(not _is_allowed_note_request(info.requestUrl(), self._origin))


def _resolve_below(root: Path, relative: str) -> Path | None:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        return None
    if any(ord(character) < 32 for character in relative):
        return None
    posix_path = PurePosixPath(relative)
    if (
        posix_path.is_absolute()
        or posix_path.as_posix() != relative
        or any(part in {"", ".", ".."} for part in posix_path.parts)
    ):
        return None
    try:
        root_path = root.resolve(strict=True)
        candidate = root_path.joinpath(*posix_path.parts).resolve(strict=True)
        candidate.relative_to(root_path)
    except (OSError, RuntimeError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def _resolve_vault_asset(vault_root: Path | None, relative: str) -> Path | None:
    if vault_root is None:
        return None
    suffix = PurePosixPath(relative).suffix.lower() if isinstance(relative, str) else ""
    if suffix not in _IMAGE_EXTENSIONS:
        return None
    return _resolve_below(vault_root, relative)


def _resolve_resource(resource_root: Path, relative: str) -> Path | None:
    if relative == "":
        relative = "index.html"
    return _resolve_below(resource_root, relative)


def _validated_external_url(value: str) -> QUrl | None:
    if not isinstance(value, str) or not value or any(ord(character) < 32 for character in value):
        return None
    url = QUrl(value)
    if (
        not url.isValid()
        or url.scheme().lower() not in {"http", "https"}
        or not url.host()
        or url.userInfo()
    ):
        return None
    return url


def _decode_pasted_image(base64_data: str) -> bytes:
    if not isinstance(base64_data, str) or not base64_data:
        raise ValueError("Image data must be a non-empty base64 string")
    max_encoded_length = ((MAX_IMAGE_ATTACHMENT_BYTES + 2) // 3) * 4
    if len(base64_data) > max_encoded_length:
        raise ValueError("Image attachment exceeds the 20 MiB limit")
    try:
        data = base64.b64decode(base64_data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Image data is not valid base64") from exc
    if not data:
        raise ValueError("Image data must not be empty")
    if len(data) > MAX_IMAGE_ATTACHMENT_BYTES:
        raise ValueError("Image attachment exceeds the 20 MiB limit")
    if base64.b64encode(data).decode("ascii") != base64_data:
        raise ValueError("Image data must use canonical base64 encoding")
    return data


def _safe_attachment_name(filename: str) -> tuple[str, str]:
    if (
        not isinstance(filename, str)
        or not filename
        or len(filename) > 255
        or "/" in filename
        or "\\" in filename
        or any(ord(character) < 32 for character in filename)
    ):
        raise ValueError("Image filename must be a plain filename")
    suffix = Path(filename).suffix.lower()
    if suffix not in _IMAGE_EXTENSIONS:
        raise ValueError("Image filename must use a supported image extension")
    stem = filename[:-len(suffix)]
    safe_stem = "".join(
        character if character.isalnum() or character in "._-" else "-"
        for character in stem
    ).strip(".-_")
    return (safe_stem[:64] or "image"), suffix


def _resolve_markdown_path(vault_root: Path | None, markdown_path: Path | str | None) -> Path | None:
    if markdown_path is None:
        return None
    if vault_root is None:
        raise ValueError("A vault root is required for the Markdown file")
    if not isinstance(markdown_path, (str, Path)) or not str(markdown_path):
        raise ValueError("Markdown file path is invalid")
    try:
        root = vault_root.resolve(strict=True)
        candidate = Path(markdown_path).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        resolved = candidate.resolve(strict=False)
        resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError("Markdown file must stay inside the vault") from exc
    if resolved == root or resolved.suffix.lower() != ".md" or not resolved.parent.is_dir():
        raise ValueError("Markdown file must have a .md path in an existing vault folder")
    return resolved


def _resolve_vault_root(value: Path | str | None) -> Path | None:
    if value is None:
        return None
    try:
        root = Path(value).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("Vault root must be an existing directory") from exc
    if not root.is_dir():
        raise ValueError("Vault root must be an existing directory")
    return root


class _VaultRoot:
    """Thread-safe vault path shared by the UI and the local HTTP server."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._path: Path | None = None

    def set(self, path: Path | None) -> None:
        with self._lock:
            self._path = path

    def get(self) -> Path | None:
        with self._lock:
            return self._path


class _NoteResourceHandler(SimpleHTTPRequestHandler):
    """Serve packaged editor files and image assets contained in the active vault."""

    def __init__(self, *args, resource_root: Path, vault_root: _VaultRoot, **kwargs):
        self._resource_root = resource_root.resolve()
        self._vault_root = vault_root
        super().__init__(*args, directory=str(self._resource_root), **kwargs)

    def log_message(self, format: str, *args) -> None:
        logger.debug("Note editor HTTP: " + format, *args)

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def list_directory(self, path: str):
        self.send_error(404)
        return None

    def translate_path(self, path: str) -> str:
        decoded = unquote(urlsplit(path).path)
        if "\x00" in decoded:
            return str(self._resource_root / _MISSING_RESOURCE)

        if decoded == "/vault" or decoded.startswith("/vault/"):
            if not decoded.startswith("/vault/"):
                return str(self._resource_root / _MISSING_RESOURCE)
            relative = decoded[len("/vault/"):]
            asset = _resolve_vault_asset(self._vault_root.get(), relative)
            return str(asset) if asset is not None else str(self._resource_root / _MISSING_RESOURCE)

        if not decoded.startswith("/"):
            return str(self._resource_root / _MISSING_RESOURCE)
        relative = decoded.lstrip("/")
        resource = _resolve_resource(self._resource_root, relative)
        return str(resource) if resource is not None else str(self._resource_root / _MISSING_RESOURCE)


class _NotePage(QWebEnginePage):
    def __init__(self, profile: QWebEngineProfile, origin: QUrl, parent=None):
        super().__init__(profile, parent)
        self._origin = QUrl(origin)

    def acceptNavigationRequest(self, url: QUrl, navigation_type, is_main_frame: bool) -> bool:
        if not is_main_frame or not _same_origin(url, self._origin):
            return False
        return url.path() in {"/", "/index.html"}


class _NoteBridge(QObject):
    editor_initialized = pyqtSignal()
    editor_document_rendered = pyqtSignal(int)
    documentLoaded = pyqtSignal(str, str, int, str, int)
    assetBaseChanged = pyqtSignal(str)
    paletteChanged = pyqtSignal("QVariantMap")
    saveFailed = pyqtSignal(str)
    documentSaved = pyqtSignal(int)
    applyContent = pyqtSignal(str, int)
    imageSaved = pyqtSignal(str)
    imageSaveFailed = pyqtSignal(str)
    contentReceived = pyqtSignal(str, int, int)
    wikiLinkReceived = pyqtSignal(str)
    externalUrlReceived = pyqtSignal(str)

    def __init__(self, image_saver=None, parent: QObject | None = None):
        super().__init__(parent)
        self._content = ""
        self._title = ""
        self._revision = 0
        self._document_generation = 0
        self._asset_base = ""
        self._editor_ready = False
        self._palette: dict[str, str] = {}
        self._image_saver = image_saver

    def set_palette(self, palette: dict[str, str]) -> None:
        self._palette = palette
        if self._editor_ready:
            self.paletteChanged.emit(palette)

    def set_document(
        self,
        content: str,
        title: str,
        revision: int,
        asset_base: str = "",
        document_generation: int = 0,
    ) -> None:
        self._content = content
        self._title = title
        self._revision = revision
        self._asset_base = asset_base
        self._document_generation = document_generation
        if self._editor_ready:
            self.documentLoaded.emit(
                self._content, self._title, self._revision, self._asset_base, self._document_generation,
            )

    def reset_editor(self) -> None:
        self._editor_ready = False

    @pyqtSlot()
    def editorReady(self) -> None:
        self._editor_ready = True
        self.paletteChanged.emit(self._palette)
        self.documentLoaded.emit(
            self._content, self._title, self._revision, self._asset_base, self._document_generation,
        )

    @pyqtSlot()
    def editorInitialized(self) -> None:
        if self._editor_ready:
            self.editor_initialized.emit()

    @pyqtSlot(int)
    def editorDocumentRendered(self, document_generation: int) -> None:
        if isinstance(document_generation, bool) or not isinstance(document_generation, int):
            return
        if document_generation == self._document_generation:
            self.editor_document_rendered.emit(document_generation)

    @pyqtSlot(str)
    @pyqtSlot(str, int)
    @pyqtSlot(str, int, int)
    def contentChanged(
        self,
        content: str,
        revision: int | None = None,
        document_generation: int | None = None,
    ) -> None:
        if document_generation is not None and document_generation != self._document_generation:
            return
        if revision is None:
            revision = self._revision
        if revision < self._revision:
            return
        self._content = content
        self._revision = revision
        self.contentReceived.emit(content, revision, self._document_generation)

    def set_asset_base(self, asset_base: str) -> None:
        if asset_base == self._asset_base:
            return
        self._asset_base = asset_base
        if self._editor_ready:
            self.assetBaseChanged.emit(asset_base)

    @pyqtSlot(str)
    def openWikiLink(self, target: str) -> None:
        target = target.strip()
        if target and not any(ord(character) < 32 for character in target):
            self.wikiLinkReceived.emit(target)

    @pyqtSlot(str)
    def openExternalUrl(self, value: str) -> None:
        url = _validated_external_url(value)
        if url is not None:
            self.externalUrlReceived.emit(url.toString())

    def apply_content(self, content: str, new_revision: int) -> None:
        if new_revision != self._revision + 1:
            return
        self._content = content
        self._revision = new_revision
        self.applyContent.emit(content, new_revision)

    def mark_saved(self, revision: int) -> None:
        self.documentSaved.emit(revision)

    @pyqtSlot(str, str)
    @pyqtSlot(str, str, int)
    def savePastedImage(
        self,
        base64_data: str,
        filename: str,
        document_generation: int | None = None,
    ) -> None:
        if document_generation is not None and document_generation != self._document_generation:
            self.imageSaveFailed.emit("The note changed before the image was saved.")
            return
        if self._image_saver is None:
            message = "Image saving is unavailable without an active Markdown file"
            self.imageSaveFailed.emit(message)
            self.saveFailed.emit(message)
            return
        try:
            reference = self._image_saver(base64_data, filename)
        except (OSError, TypeError, ValueError) as exc:
            message = str(exc) or "Could not save the pasted image"
            self.imageSaveFailed.emit(message)
            self.saveFailed.emit(message)
        else:
            self.imageSaved.emit(reference)


def _stop_server(server: ThreadingHTTPServer, thread: Thread) -> None:
    if thread.is_alive():
        server.shutdown()
    server.server_close()
    thread.join(timeout=2)


class _EditorCover(QWidget):
    retry_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._snapshot = QPixmap()
        self._message = QLabel(self)
        self._message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._message.setWordWrap(True)
        self._message.hide()
        self._retry = QPushButton(self)
        self._retry.clicked.connect(self.retry_requested.emit)
        self._retry.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        layout.addStretch()
        layout.addWidget(self._message)
        layout.addWidget(self._retry, 0, Qt.AlignmentFlag.AlignCenter)
        layout.addStretch()

    def set_snapshot(self, snapshot: QPixmap) -> None:
        self._snapshot = snapshot if not snapshot.isNull() else QPixmap()
        self.update()

    def show_error(self, message: str, retry_text: str) -> None:
        self._message.setText(message)
        self._retry.setText(retry_text)
        self._message.show()
        self._retry.show()
        self.raise_()

    def clear_error(self) -> None:
        self._message.hide()
        self._retry.hide()

    def paintEvent(self, event) -> None:
        # autoFillBackground would let Qt skip drawing the view underneath.
        painter = QPainter(self)
        painter.fillRect(event.rect(), self.palette().window())
        if not self._snapshot.isNull():
            painter.drawPixmap(self.rect(), self._snapshot)


class NoteEditorHost(QWidget):
    """QWebEngine-based Markdown editor host with a loopback-only resource boundary."""

    contentChanged = pyqtSignal(str, int, int)
    documentSaved = pyqtSignal(int)
    wikiLinkRequested = pyqtSignal(str)
    externalLinkRequested = pyqtSignal(str)
    imageSaved = pyqtSignal(str)
    imageSaveFailed = pyqtSignal(str)
    saveFailed = pyqtSignal(str)
    startup_finished = pyqtSignal(bool)
    document_rendered = pyqtSignal(int)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        resource_dir: Path | str | None = None,
        vault_root: Path | str | None = None,
        markdown_path: Path | str | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("noteEditorHost")
        self._resource_root = Path(resource_dir or _NOTE_EDITOR_RESOURCE_DIR).expanduser().resolve()
        self._content = ""
        self._title = ""
        self._revision = 0
        self._document_generation = 0
        self._vault_root = _VaultRoot()
        initial_vault_root = _resolve_vault_root(vault_root)
        self._vault_root.set(initial_vault_root)
        self._markdown_path = _resolve_markdown_path(initial_vault_root, markdown_path)
        self._server: ThreadingHTTPServer | None = None
        self._server_thread: Thread | None = None
        self._profile: QWebEngineProfile | None = None
        self._interceptor: _NoteRequestInterceptor | None = None
        self._channel: QWebChannel | None = None
        self._bridge: _NoteBridge | None = None
        self._page: _NotePage | None = None
        self._view: QWebEngineView | None = None
        self._editor_url: QUrl | None = None
        self._load_started = False
        self._load_failed = False
        self._startup_finished = False
        self._retry_on_show = False
        self._render_recovery_attempts = 0
        self._pre_render_window: QWidget | None = None
        self._pre_render_timer = QTimer(self)
        self._pre_render_timer.setInterval(33)
        self._pre_render_timer.timeout.connect(self._render_preview_frame)
        self._pre_render_attempts = 0
        self._pre_render_frames = 0
        self._pre_rendered = False
        self._presented_once = False
        self._resume_presentation_pending = False
        self._presentation_request = 0
        self._presentation_generation: int | None = None
        self._presentation_settling = False
        self._frame_connection: QMetaObject.Connection | None = None
        self._presentation_timer = QTimer(self)
        self._presentation_timer.setSingleShot(True)
        self._presentation_timer.timeout.connect(
            lambda: self._finish_presentation(self._presentation_request)
        )
        self.setAutoFillBackground(True)

        layout = QStackedLayout(self)
        layout.setStackingMode(QStackedLayout.StackingMode.StackAll)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        index_path = self._resource_root / "index.html"
        if not index_path.is_file():
            message = QLabel("Note editor resources are missing.", self)
            message.setAlignment(Qt.AlignmentFlag.AlignCenter)
            message.setWordWrap(True)
            layout.addWidget(message)
            return

        self._start_server()
        self._profile = QWebEngineProfile(self)
        origin = QUrl(f"http://127.0.0.1:{self._server.server_port}")
        self._editor_url = QUrl(origin)
        self._editor_url.setPath("/index.html")
        self._editor_url.setQuery(f"lang={current_language()}")
        self._interceptor = _NoteRequestInterceptor(origin, self._profile)
        self._profile.setUrlRequestInterceptor(self._interceptor)
        self._page = _NotePage(self._profile, origin, self)
        self._configure_page(self._page)

        self._bridge = _NoteBridge(self._save_pasted_image, self)
        self._bridge.contentReceived.connect(self._on_content_changed)
        self._bridge.documentSaved.connect(self._on_document_saved)
        self._bridge.wikiLinkReceived.connect(self.wikiLinkRequested)
        self._bridge.externalUrlReceived.connect(self._open_external_url)
        self._bridge.imageSaved.connect(self.imageSaved)
        self._bridge.imageSaveFailed.connect(self.imageSaveFailed)
        self._bridge.saveFailed.connect(self.saveFailed)
        self._bridge.editor_initialized.connect(self._on_editor_initialized)
        self._bridge.editor_document_rendered.connect(self._on_document_rendered)
        self._channel = QWebChannel(self._page)
        self._channel.registerObject("noteBridge", self._bridge)
        self._page.setWebChannel(self._channel)

        self._view = QWebEngineView(self)
        # Qt WebEngine owns a native Chrome_WidgetWin_0 surface on Windows.
        # Keep that surface off-screen while the workspace is preloading in the
        # background. It becomes a normal child surface only when this host is
        # actually shown inside the main window.
        self._view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self._view.setPage(self._page)
        self._view.loadFinished.connect(self._on_load_finished)
        self._page.renderProcessTerminated.connect(self._on_load_failed)
        layout.addWidget(self._view)

        # Keep the view visible so WebEngine can produce a frame beneath the cover.
        self._cover = _EditorCover(self)
        self._cover.retry_requested.connect(self._retry_after_failure)
        layout.addWidget(self._cover)
        layout.setCurrentWidget(self._cover)
        self._apply_palette()
        QApplication.instance().paletteChanged.connect(self._apply_palette)

        server = self._server
        server_thread = self._server_thread
        self.destroyed.connect(lambda *_: _stop_server(server, server_thread))

    def showEvent(self, event) -> None:
        if self._view is not None:
            self._view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, False)
        super().showEvent(event)
        self.finish_pre_render()
        self._native_paint_surface()
        if self._resume_presentation_pending:
            self._cover.show()
            self._cover.raise_()
        if self._retry_on_show:
            self._retry_on_show = False
            self._load_started = False
            self._bridge.reset_editor()
        self.start_loading()

    def hideEvent(self, event) -> None:
        if self._presented_once and self._view is not None and self._cover.isHidden():
            snapshot = self._view.grab()
            if not snapshot.isNull():
                self._cover.set_snapshot(snapshot)
                self._resume_presentation_pending = True
        self._cancel_presentation()
        if self._view is not None:
            self._view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        super().hideEvent(event)

    def pre_render(self) -> None:
        """Warm the existing WebEngine child without creating a native window."""
        self.start_loading()

    def finish_pre_render(self) -> None:
        """Compatibility hook for callers of the previous warm-up path."""
        return

    def start_loading(self) -> None:
        """Start the editor page even when the workspace is hidden."""
        if self._load_started:
            return
        self._load_started = True
        if self._view is None or self._editor_url is None:
            self._finish_startup(False)
            return
        self._load_failed = False
        self._cover.clear_error()
        self._cover.show()
        self._view.load(self._editor_url)

    def _on_editor_initialized(self) -> None:
        if self._pre_render_window is None:
            self._finish_startup(True)

    def _render_preview_frame(self) -> None:
        self._pre_render_attempts += 1
        surface = self._native_paint_surface()
        if surface is not None and not surface.grabFramebuffer().isNull():
            self._pre_render_frames += 1
        if self._pre_render_frames >= 2 or self._pre_render_attempts >= 3:
            self._pre_rendered = self._pre_render_frames >= 2
            self.finish_pre_render()
            self._finish_startup(True)

    def _on_document_rendered(self, document_generation: int) -> None:
        if self._pre_render_window is not None:
            if not self._pre_render_timer.isActive():
                self._pre_render_timer.start()
            return
        if not self.isVisible() or self._load_failed or document_generation != self._document_generation:
            return
        if self._cover.isHidden():
            self.document_rendered.emit(document_generation)
            return
        if self._presentation_generation == document_generation:
            return

        self._cancel_presentation()
        self._presentation_generation = document_generation
        request = self._presentation_request
        surface = self._native_paint_surface()
        quick_window = surface.quickWindow() if surface is not None else None
        if quick_window is None:
            self._view.update()
            self._presentation_timer.start(0)
            return

        # A browser rAF acknowledgement can arrive before its texture reaches Qt.
        self._frame_connection = quick_window.afterFrameEnd.connect(
            lambda: self._finish_presentation(request), Qt.ConnectionType.QueuedConnection,
        )
        # Keep the editor usable if the graphics backend stops reporting frames.
        self._presentation_timer.start(250)
        quick_window.update()

    def _native_paint_surface(self) -> QQuickWidget | None:
        if self._view is None:
            return None
        surface = self._view.findChild(QQuickWidget)
        if surface is not None:
            surface.setClearColor(self._page.backgroundColor())
        return surface

    def _cancel_presentation(self) -> None:
        self._presentation_request += 1
        self._presentation_generation = None
        self._presentation_settling = False
        self._presentation_timer.stop()
        if self._frame_connection is not None:
            QObject.disconnect(self._frame_connection)
            self._frame_connection = None

    def _finish_presentation(self, request: int) -> None:
        if request != self._presentation_request or self._presentation_generation is None:
            return
        if (
            QApplication.platformName() == "windows" and not self._presented_once
            and not self._pre_rendered and not self._presentation_settling
        ):
            # A cold Windows surface can still present an empty texture after frame end.
            self._presentation_settling = True
            self._presentation_request += 1
            if self._frame_connection is not None:
                QObject.disconnect(self._frame_connection)
                self._frame_connection = None
            self._presentation_timer.start(220)
            return
        surface = self._native_paint_surface()
        if surface is None or not _frame_is_usable(
            surface.grabFramebuffer(), self._page.backgroundColor()
        ):
            if self._retry_render():
                return
            self._show_render_error()
            return
        document_generation = self._presentation_generation
        self._cancel_presentation()
        if not self.isVisible() or document_generation != self._document_generation:
            return
        self._presented_once = True
        self._render_recovery_attempts = 0
        self._resume_presentation_pending = False
        self._cover.hide()
        self._cover.set_snapshot(QPixmap())
        self.document_rendered.emit(document_generation)

    def _on_load_finished(self, ok: bool) -> None:
        if not ok:
            self._on_load_failed()

    def _on_load_failed(self, *_args) -> None:
        if self._view is None or not self._load_started:
            return
        self._cancel_presentation()
        self.finish_pre_render()
        self._load_failed = True
        self._cover.show()
        if _args and self.isVisible() and self._retry_render():
            return
        self._retry_on_show = not self.isVisible()
        self._show_render_error()

    def _retry_render(self) -> bool:
        if self._render_recovery_attempts >= MAX_RENDER_RECOVERY_ATTEMPTS:
            return False
        if self._view is None or self._editor_url is None:
            return False
        self._render_recovery_attempts += 1
        self._load_failed = False
        self._cover.clear_error()
        self._cover.show()
        self._cancel_presentation()
        self._view.load(self._editor_url)
        return True

    def _retry_after_failure(self) -> None:
        if self._view is None or self._editor_url is None:
            return
        self._render_recovery_attempts = 0
        self._load_started = True
        self._load_failed = False
        self._retry_on_show = False
        self._bridge.reset_editor()
        self._cover.clear_error()
        self._cover.show()
        self._cancel_presentation()
        self._view.load(self._editor_url)

    def _show_render_error(self) -> None:
        self._cover.show_error(t("notes.editor.renderFailed"), t("notes.editor.retry"))
        if not self._startup_finished:
            self._finish_startup(False)

    def _finish_startup(self, ok: bool) -> None:
        if not self._startup_finished:
            self._startup_finished = True
            self.startup_finished.emit(ok)

    def _apply_palette(self) -> None:
        """Match the Qt theme without reloading the editor or its document."""
        if self._page is None or self._bridge is None:
            return
        theme = get_current_theme()
        surface = QColor(theme["surface_solid"])
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, surface)
        self.setPalette(palette)
        self._page.setBackgroundColor(surface)
        self._native_paint_surface()
        self._bridge.set_palette({
            "scheme": "dark" if theme["mode"] == Theme.DARK else "light",
            "surface": theme["surface_solid"],
            "raised": theme["surface_raised"],
            "border": theme["border_solid"],
            "text": theme_text_color("text", theme),
            "secondary": theme_text_color("text_secondary", theme),
            "accent": theme["accent"],
            "accent-ink": theme_text_color("accent", theme),
            "accent-contrast": contrasting_text(theme["accent"]),
            "code-ink": theme_text_color("accent", theme, background=theme["surface_raised"]),
            "selection": theme["accent_light"],
            "active": theme["accent_subtle"],
            "scrollbar": theme["scrollbar_hover"],
        })

    def _start_server(self) -> None:
        handler = partial(
            _NoteResourceHandler,
            resource_root=self._resource_root,
            vault_root=self._vault_root,
        )
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._server.daemon_threads = True
        self._server_thread = Thread(target=self._server.serve_forever, daemon=True)
        self._server_thread.start()

    @staticmethod
    def _configure_page(page: _NotePage) -> None:
        settings = page.settings()
        attributes = QWebEngineSettings.WebAttribute
        settings.setAttribute(attributes.JavascriptEnabled, True)
        for attribute in (
            attributes.JavascriptCanOpenWindows,
            attributes.JavascriptCanAccessClipboard,
            attributes.LocalContentCanAccessFileUrls,
            attributes.LocalContentCanAccessRemoteUrls,
            attributes.PluginsEnabled,
            attributes.FullScreenSupportEnabled,
            attributes.AllowRunningInsecureContent,
        ):
            settings.setAttribute(attribute, False)

    def set_document(
        self,
        content: str,
        title: str,
        revision: int,
        asset_base: Path | str | None = None,
        markdown_path: Path | str | None = None,
        *,
        vault_root: Path | str | None = None,
    ) -> None:
        if not isinstance(content, str) or not isinstance(title, str):
            raise TypeError("Note content and title must be strings")
        if isinstance(revision, bool) or not isinstance(revision, int):
            raise TypeError("Note revision must be an integer")
        if asset_base is not None and vault_root is not None:
            raise ValueError("Specify either vault_root or asset_base")
        root_value = vault_root if vault_root is not None else asset_base
        resolved_root = self._vault_root.get() if root_value is None else _resolve_vault_root(root_value)
        resolved_markdown_path = _resolve_markdown_path(resolved_root, markdown_path)

        self._content = content
        self._title = title
        self._revision = revision
        self._document_generation += 1
        self._cancel_presentation()
        self._vault_root.set(resolved_root)
        self._markdown_path = resolved_markdown_path
        asset_base_url = ""
        if resolved_root is not None and resolved_markdown_path is not None and self._server is not None:
            directory = resolved_markdown_path.parent.relative_to(resolved_root).as_posix()
            encoded_directory = "" if directory == "." else quote(directory, safe="/") + "/"
            asset_base_url = f"http://127.0.0.1:{self._server.server_port}/vault/{encoded_directory}"
        if self._bridge is not None:
            if not self._load_failed:
                self._cover.show()
            self._bridge.set_document(
                content, title, revision, asset_base_url, self._document_generation,
            )

    def set_markdown_path(self, vault_root: Path | str, markdown_path: Path | str) -> None:
        resolved_root = _resolve_vault_root(vault_root)
        resolved_markdown_path = _resolve_markdown_path(resolved_root, markdown_path)
        if resolved_root is None or resolved_markdown_path is None:
            raise ValueError("A vault root and Markdown file path are required")
        self._vault_root.set(resolved_root)
        self._markdown_path = resolved_markdown_path
        asset_base_url = ""
        if self._server is not None:
            directory = resolved_markdown_path.parent.relative_to(resolved_root).as_posix()
            encoded_directory = "" if directory == "." else quote(directory, safe="/") + "/"
            asset_base_url = f"http://127.0.0.1:{self._server.server_port}/vault/{encoded_directory}"
        if self._bridge is not None:
            self._bridge.set_asset_base(asset_base_url)

    @property
    def document_generation(self) -> int:
        return self._document_generation

    def apply_content(self, content: str, new_revision: int) -> None:
        if not isinstance(content, str):
            raise TypeError("Note content must be a string")
        if isinstance(new_revision, bool) or not isinstance(new_revision, int):
            raise TypeError("Note revision must be an integer")
        if new_revision != self._revision + 1:
            return
        self._content = content
        self._revision = new_revision
        if self._bridge is not None:
            self._bridge.apply_content(content, new_revision)

    def mark_saved(self, revision: int) -> None:
        if isinstance(revision, bool) or not isinstance(revision, int):
            raise TypeError("Note revision must be an integer")
        if self._bridge is not None:
            self._bridge.mark_saved(revision)
        else:
            self.documentSaved.emit(revision)

    def request_snapshot(self, callback) -> None:
        if not callable(callback):
            raise TypeError("Snapshot callback must be callable")
        if self._page is None:
            callback(None)
            return

        def received(snapshot) -> None:
            if isinstance(snapshot, str):
                self._on_content_changed(snapshot, self._revision, self._document_generation)
                snapshot = {
                    "content": snapshot,
                    "revision": self._revision,
                    "generation": self._document_generation,
                }
            elif isinstance(snapshot, dict) and isinstance(snapshot.get("content"), str):
                revision = snapshot.get("revision", self._revision)
                generation = snapshot.get("generation", self._document_generation)
                if generation != self._document_generation:
                    callback(None)
                    return
                if isinstance(revision, int) and not isinstance(revision, bool):
                    self._on_content_changed(snapshot["content"], revision, generation)
                snapshot = {**snapshot, "generation": generation}
            else:
                callback(None)
                return
            callback(snapshot)

        self._page.runJavaScript(
            "window.nemoNotes && typeof window.nemoNotes.requestSnapshot === 'function' "
            "? window.nemoNotes.requestSnapshot() : null",
            received,
        )

    def focusEditor(self) -> None:
        if self._page is None:
            return
        self._page.runJavaScript("""(() => {
            const editor = window.noteEditor;
            if (editor && typeof editor.focusEditor === 'function') {
                editor.focusEditor();
                return;
            }
            document.querySelector('.cm-content, [contenteditable="true"], textarea')?.focus();
        })()""")

    def scroll_to_heading(self, title: str, occurrence: int = 0) -> None:
        if self._page is None:
            return
        self._page.runJavaScript(
            "window.nemoNotes && typeof window.nemoNotes.scrollToHeading === 'function' "
            f"&& window.nemoNotes.scrollToHeading({json.dumps(title)}, {int(occurrence)})"
        )

    def _on_content_changed(
        self,
        content: str,
        revision: int,
        document_generation: int | None = None,
    ) -> None:
        if document_generation is None:
            document_generation = self._document_generation
        if document_generation != self._document_generation:
            return
        if revision < self._revision:
            return
        self._content = content
        self._revision = revision
        self.contentChanged.emit(content, revision, document_generation)

    def _on_document_saved(self, revision: int) -> None:
        self.documentSaved.emit(revision)

    def _save_pasted_image(self, base64_data: str, filename: str) -> str:
        image_data = _decode_pasted_image(base64_data)
        image_stem, image_extension = _safe_attachment_name(filename)
        vault_root = self._vault_root.get()
        markdown_path = self._markdown_path
        markdown_path = _resolve_markdown_path(vault_root, markdown_path)
        if vault_root is None or markdown_path is None:
            raise ValueError("Open a Markdown file in a vault before pasting an image")
        reference = MarkdownVault(vault_root).add_attachment(
            markdown_path,
            image_data,
            filename=f"image{image_extension}",
        )
        return f"![{image_stem}](<{reference}>)"

    def _open_external_url(self, value: str) -> None:
        url = _validated_external_url(value)
        if url is None:
            return
        QDesktopServices.openUrl(url)
        self.externalLinkRequested.emit(url.toString())

    def closeEvent(self, event: QCloseEvent) -> None:
        self._shutdown()
        super().closeEvent(event)

    def _shutdown(self) -> None:
        self._cancel_presentation()
        self.finish_pre_render()
        view, page, profile = self._view, self._page, self._profile
        interceptor = self._interceptor
        server, server_thread = self._server, self._server_thread
        self._view = None
        self._page = None
        self._profile = None
        self._interceptor = None
        self._channel = None
        self._bridge = None
        self._server = None
        self._server_thread = None
        self._retry_on_show = False

        if view is not None:
            view.stop()
            view.deleteLater()
        if profile is not None:
            profile.setUrlRequestInterceptor(None)
        if interceptor is not None:
            interceptor.deleteLater()
        if page is not None:
            page.deleteLater()
        if profile is not None:
            profile.deleteLater()
        if server is not None and server_thread is not None:
            _stop_server(server, server_thread)
