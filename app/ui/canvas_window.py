"""Standalone Drawnix host window for the Canvas phase-1 slice."""

from __future__ import annotations

from datetime import datetime
from copy import deepcopy
import json
import logging
import os
import re
import sys
from functools import partial
from html import escape
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
from threading import Thread
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from PyQt6.QtCore import (
    QByteArray, QDateTime, QEvent, QLocale, QObject, QPoint, QRect, QSignalBlocker,
    QSize, Qt, QTimer, QUrl, pyqtSignal, pyqtSlot,
)
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QIcon, QKeySequence, QShortcut
from PyQt6.QtWebChannel import QWebChannel
from PyQt6.QtWebEngineCore import (
    QWebEngineDownloadRequest,
    QWebEngineUrlRequestInfo,
    QWebEngineUrlRequestInterceptor,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QInputDialog,
    QSizePolicy,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PyQt6.QtWebEngineWidgets import QWebEngineView
from qfluentwidgets import (
    FluentIcon, PrimaryPushButton, PushButton, SearchLineEdit, StrongBodyLabel, SubtitleLabel, ToolButton,
)

from app.canvas.ai_worker import CanvasAIWorker
from app.config.config import cfg
from app.config.runtime_paths import BUNDLE_DIR
from app.i18n import current_language, t
from app.storage.canvas_store import (
    CanvasDocument,
    CanvasDocumentStore,
    has_legacy_mind_topics,
    normalize_mind_topics,
)
from app.ui.canvas_ai_panel import CanvasEditorSurface
from app.ui.canvas_title_bar import CanvasTitleBar, enable_windows_frame, handle_windows_frame_event
from app.ui.style import get_current_theme, menu_stylesheet, theme_text_color

DRAWNIX_DIST_ENV = "NEMO_DRAWNIX_DIST"
DRAWNIX_FILE_TYPE = "drawnix"
DRAWNIX_FILE_VERSION = 1
MAX_DRAWNIX_FILE_BYTES = 32 * 1024 * 1024
MAX_CANVAS_ELEMENTS = 10_000
MAX_CANVAS_ELEMENT_DEPTH = 64
_EMPTY_SNAPSHOT = {"elements": [], "viewport": None, "theme": None}
_MAX_VISIBLE_AI_MESSAGE_CHARS = 240
logger = logging.getLogger(__name__)


def _compact_ai_message(content: str) -> str:
    """Keep model summaries short enough for the visible conversation."""

    text = " ".join(content.split())
    if not text:
        return text
    sentence_count = 0
    end = len(text)
    for index, character in enumerate(text):
        if character in "。！？!?":
            sentence_count += 1
        elif character == "." and (index + 1 == len(text) or text[index + 1].isspace()):
            sentence_count += 1
        if sentence_count == 2:
            end = index + 1
            break
    text = text[:end].strip()
    if len(text) > _MAX_VISIBLE_AI_MESSAGE_CHARS:
        text = text[: _MAX_VISIBLE_AI_MESSAGE_CHARS - 3].rstrip() + "..."
    return text


class _BoundedHandler(SimpleHTTPRequestHandler):
    """Serve only files below the configured Drawnix build directory."""

    def __init__(self, *args, directory: str, **kwargs):
        self._root = Path(directory).resolve()
        super().__init__(*args, directory=str(self._root), **kwargs)

    def translate_path(self, path: str) -> str:
        relative = unquote(urlsplit(path).path).lstrip("/")
        candidate = (self._root / relative).resolve()
        try:
            candidate.relative_to(self._root)
        except ValueError:
            return str(self._root / "__nemo_missing_resource__")
        return str(candidate)


def resolve_drawnix_dist(explicit: Path | str | None = None) -> Path | None:
    """Return a valid local Drawnix build directory, if one is configured."""

    if explicit is not None:
        resolved = Path(explicit).expanduser().resolve()
        return resolved if resolved.is_dir() and (resolved / "index.html").is_file() else None

    candidates = []
    configured = os.environ.get(DRAWNIX_DIST_ENV)
    if configured:
        candidates.append(Path(configured))
    candidates.append(BUNDLE_DIR / "drawnix")

    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if resolved.is_dir() and (resolved / "index.html").is_file():
            return resolved
    return None


def _is_allowed_canvas_request(url: QUrl, origin: QUrl) -> bool:
    if (
        url.scheme() == "qrc"
        and not url.host()
        and url.path() == "/qtwebchannel/qwebchannel.js"
        and not url.query()
        and not url.fragment()
    ):
        return True
    return (
        url.scheme() == origin.scheme()
        and url.host() == origin.host()
        and url.port(-1) == origin.port(-1)
        and not url.userInfo()
    )


class _CanvasRequestInterceptor(QWebEngineUrlRequestInterceptor):
    def __init__(self, origin: QUrl, parent=None):
        super().__init__(parent)
        self._origin = QUrl(origin)

    def interceptRequest(self, info: QWebEngineUrlRequestInfo) -> None:
        info.block(not _is_allowed_canvas_request(info.requestUrl(), self._origin))


def _validate_snapshot(snapshot: object) -> dict:
    if not isinstance(snapshot, dict) or set(snapshot) != {"elements", "viewport", "theme"}:
        raise ValueError(t("canvas.error.snapshotInvalid"))
    if not isinstance(snapshot["elements"], list):
        raise ValueError(t("canvas.error.elementsInvalid"))
    _validate_element_tree(snapshot["elements"])
    if snapshot["viewport"] is not None and not isinstance(snapshot["viewport"], dict):
        raise ValueError(t("canvas.error.viewportInvalid"))
    if snapshot["theme"] is not None and not isinstance(snapshot["theme"], dict):
        raise ValueError(t("canvas.error.themeInvalid"))
    if has_legacy_mind_topics(snapshot["elements"]):
        elements = deepcopy(snapshot["elements"])
        normalize_mind_topics(elements)
        return {**snapshot, "elements": elements}
    return snapshot


def _validate_element_tree(elements: list) -> None:
    pending = [(element, 1) for element in reversed(elements)]
    element_count = 0
    while pending:
        element, depth = pending.pop()
        if not isinstance(element, dict):
            raise ValueError(t("canvas.error.elementsInvalid"))
        element_count += 1
        if element_count > MAX_CANVAS_ELEMENTS or depth > MAX_CANVAS_ELEMENT_DEPTH:
            raise ValueError(t("canvas.error.elementsTooComplex"))
        children = element.get("children", [])
        if not isinstance(children, list):
            raise ValueError(t("canvas.error.elementsInvalid"))
        pending.extend((child, depth + 1) for child in reversed(children))


def _read_drawnix_file(path: Path) -> dict:
    if path.suffix.lower() != ".drawnix":
        raise ValueError(t("canvas.error.extension"))
    try:
        if path.stat().st_size > MAX_DRAWNIX_FILE_BYTES:
            raise ValueError(t("canvas.error.fileTooLarge"))
        content = path.read_bytes()
        if len(content) > MAX_DRAWNIX_FILE_BYTES:
            raise ValueError(t("canvas.error.fileTooLarge"))
        data = json.loads(content.decode("utf-8"))
    except (MemoryError, RecursionError) as exc:
        raise ValueError(t("canvas.error.fileTooLarge")) from exc
    if not isinstance(data, dict) or data.get("type") != DRAWNIX_FILE_TYPE:
        raise ValueError(t("canvas.error.fileInvalid"))
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version != DRAWNIX_FILE_VERSION:
        raise ValueError(t("canvas.error.fileVersion", version=version))
    if not isinstance(data.get("elements"), list) or any(
        not isinstance(element, dict) for element in data["elements"]
    ):
        raise ValueError(t("canvas.error.fileElements"))
    if "viewport" not in data:
        raise ValueError(t("canvas.error.fileViewportMissing"))
    viewport = data["viewport"]
    if viewport is not None and not isinstance(viewport, dict):
        raise ValueError(t("canvas.error.fileViewport"))
    theme = data.get("theme")
    if theme is not None and not isinstance(theme, dict):
        raise ValueError(t("canvas.error.fileTheme"))
    return _validate_snapshot(
        {"elements": data["elements"], "viewport": viewport, "theme": theme}
    )


def _drawnix_file_payload(snapshot: dict) -> str:
    snapshot = _validate_snapshot(snapshot)
    data = {
        "type": DRAWNIX_FILE_TYPE,
        "version": DRAWNIX_FILE_VERSION,
        "source": "nemo",
        **snapshot,
    }
    try:
        return json.dumps(data, ensure_ascii=False, indent=2)
    except (MemoryError, RecursionError) as exc:
        raise ValueError(t("canvas.error.exportTooLarge")) from exc


def _write_text_atomically(path: Path, content: str) -> None:
    fd, temporary_path = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    except Exception:
        Path(temporary_path).unlink(missing_ok=True)
        raise


def _summarize_canvas_element(element: dict) -> dict:
    summary = {
        key: element[key]
        for key in (
            "id",
            "type",
            "shape",
            "geometry",
            "points",
            "x",
            "y",
            "width",
            "height",
            "fill",
            "strokeColor",
            "strokeWidth",
            "stroke",
            "opacity",
            "groupId",
        )
        if key in element
    }
    data = element.get("data")
    topic = data.get("topic") if isinstance(data, dict) else None
    text_value = topic if topic is not None else element.get("text", element.get("texts"))
    text = _element_text(text_value)
    if text:
        summary["text"] = text
    for key in ("source", "target"):
        endpoint = element.get(key)
        if isinstance(endpoint, dict):
            summary[key] = {
                name: endpoint[name]
                for name in ("boundId", "connection", "marker")
                if name in endpoint
            }
    children = element.get("children")
    if isinstance(children, list):
        summary["children"] = [
            _summarize_canvas_element(child)
            for child in children
            if isinstance(child, dict)
        ]
    return summary


def _element_text(value: object) -> str:
    if isinstance(value, str):
        return value
    parts: list[str] = []
    if isinstance(value, dict):
        text = value.get("text")
        if isinstance(text, str):
            parts.append(text)
        elif isinstance(text, (dict, list)):
            parts.append(_element_text(text))
        children = value.get("children")
        if isinstance(children, list):
            parts.extend(_element_text(child) for child in children)
        texts = value.get("texts")
        if isinstance(texts, list):
            parts.extend(_element_text(child) for child in texts)
    elif isinstance(value, list):
        parts.extend(_element_text(child) for child in value)
    return "".join(parts)


def _selected_canvas_elements(elements: list[dict], selected_ids: set[str]) -> list[dict]:
    result = []
    for element in elements:
        if element.get("id") in selected_ids:
            result.append(element)
        elif isinstance(element.get("children"), list):
            result.extend(_selected_canvas_elements(element["children"], selected_ids))
    return result


class _CanvasDocumentBridge(QObject):
    documentImported = pyqtSignal(str)
    editorWindowResized = pyqtSignal()
    documentSaved = pyqtSignal()
    exportPngRequested = pyqtSignal()
    errorRaised = pyqtSignal(str)
    selectionUpdated = pyqtSignal(list)
    aiOperationsRequested = pyqtSignal(str)
    aiApplicationCompleted = pyqtSignal(dict)

    def __init__(self, document, store: CanvasDocumentStore, parent=None):
        super().__init__(parent)
        self._document = document
        self._store = store
        self._pending_snapshot: dict | None = None
        self.element_revision = 0
        self.renderer_element_revision: int | None = None
        self._conversation_dirty = False
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self.flush)

    @pyqtSlot(result=str)
    def loadDocument(self) -> str:
        snapshot = _EMPTY_SNAPSHOT
        if self._document is not None:
            snapshot = {
                "elements": self._document.elements,
                "viewport": self._document.viewport,
                "theme": self._document.theme,
            }
        return json.dumps(snapshot, ensure_ascii=False)

    @pyqtSlot(str)
    def documentChanged(self, payload: str) -> None:
        try:
            data = json.loads(payload)
            renderer_revision = data.pop("elementRevision", None) if isinstance(data, dict) else None
            if renderer_revision is not None and (type(renderer_revision) is not int or renderer_revision < 0):
                raise ValueError("Invalid renderer element revision")
            snapshot = _validate_snapshot(data)
            elements_changed = snapshot["elements"] != self.currentSnapshot()["elements"]
        except (TypeError, ValueError, RecursionError) as exc:
            logger.warning("Rejected invalid Drawnix snapshot: %s", exc)
            self.errorRaised.emit(t("canvas.error.invalidSnapshot", error=exc))
            return
        self.renderer_element_revision = renderer_revision
        if elements_changed:
            self.element_revision += 1
        if self._document is None:
            return
        self._pending_snapshot = snapshot
        self._save_timer.start()

    @pyqtSlot(str)
    def selectionChanged(self, payload: str) -> None:
        try:
            elements = json.loads(payload)
            if not isinstance(elements, list) or len(elements) > 100:
                raise ValueError("Selected canvas elements are invalid")
            for element in elements:
                if not isinstance(element, dict) or not isinstance(element.get("id"), str):
                    raise ValueError("Selected canvas elements are invalid")
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            logger.warning("Rejected invalid Drawnix selection: %s", exc)
            return
        self.selectionUpdated.emit(elements)

    @pyqtSlot(str)
    def aiOperationsApplied(self, payload: str) -> None:
        try:
            result = json.loads(payload)
            if (
                not isinstance(result, dict)
                or set(result) - {"ok", "message", "requestId", "expectedElementRevision"}
                or not isinstance(result.get("ok"), bool)
                or not isinstance(result.get("message"), str)
                or ("requestId" in result and not isinstance(result["requestId"], str))
                or (
                    "expectedElementRevision" in result
                    and (type(result["expectedElementRevision"]) is not int or result["expectedElementRevision"] < 0)
                )
            ):
                raise ValueError("Invalid AI operation result")
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            logger.warning("Rejected invalid Drawnix AI result: %s", exc)
            return
        self.aiApplicationCompleted.emit(result)

    def appendConversation(self, role: str, content: str) -> bool:
        if self._document is None or role not in {"user", "assistant"}:
            return False
        message = {"role": role, "content": content}
        self._document.conversation.append(message)
        self._conversation_dirty = True
        return self.flush()

    def replaceDocument(self, snapshot: dict) -> None:
        snapshot = _validate_snapshot(snapshot)
        self.invalidate_renderer()
        if self._document is not None:
            self._pending_snapshot = snapshot
            self.flush()
        self.documentImported.emit(json.dumps(snapshot, ensure_ascii=False))

    def invalidate_renderer(self) -> None:
        self.element_revision += 1
        self.renderer_element_revision = None

    @pyqtSlot()
    def flush(self) -> bool:
        self._save_timer.stop()
        if self._pending_snapshot is None and not self._conversation_dirty:
            return True
        if self._document is None:
            return False
        snapshot = self._pending_snapshot
        if snapshot is not None:
            self._document.elements = snapshot["elements"]
            self._document.viewport = snapshot["viewport"]
            self._document.theme = snapshot["theme"]
        try:
            self._store.save(self._document)
        except (OSError, TypeError, ValueError) as exc:
            if snapshot is not None:
                self._pending_snapshot = snapshot
            logger.exception("Could not save canvas document")
            self.errorRaised.emit(t("canvas.error.saveFailed", error=exc))
            return False
        else:
            self._pending_snapshot = None
            self._conversation_dirty = False
            self.documentSaved.emit()
            return True

    def currentSnapshot(self) -> dict:
        if self._pending_snapshot is not None:
            return self._pending_snapshot
        if self._document is None:
            return dict(_EMPTY_SNAPSHOT)
        return {
            "elements": self._document.elements,
            "viewport": self._document.viewport,
            "theme": self._document.theme,
        }


class _LocalPage(QWebEnginePage):
    def __init__(self, profile: QWebEngineProfile, origin: QUrl, parent=None):
        super().__init__(profile, parent)
        self._origin = origin

    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        return (
            url.scheme() == self._origin.scheme()
            and url.host() == self._origin.host()
            and url.port() == self._origin.port()
        )


class CanvasWindow(QMainWindow):
    """A resizable local Drawnix host with explicit WebEngine cleanup."""

    def __init__(
        self,
        document: CanvasDocument | None = None,
        store: CanvasDocumentStore | None = None,
        dist_dir: Path | str | None = None,
        llm_gateway=None,
        parent=None,
    ):
        flags = Qt.WindowType.Window
        if sys.platform == "win32":
            flags |= Qt.WindowType.FramelessWindowHint
        super().__init__(parent, flags)
        if sys.platform == "win32" and QApplication.platformName() == "windows":
            enable_windows_frame(int(self.winId()))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.resize(1200, 800)
        self.setMinimumSize(800, 560)
        self._initial_show = True
        self._restore_geometry()
        self._server: ThreadingHTTPServer | None = None
        self._server_thread: Thread | None = None
        self._profile: QWebEngineProfile | None = None
        self._request_interceptor: _CanvasRequestInterceptor | None = None
        self._channel: QWebChannel | None = None
        self._bridge: _CanvasDocumentBridge | None = None
        self._page: QWebEnginePage | None = None
        self._view: QWebEngineView | None = None
        self._document = document
        self._store = store or CanvasDocumentStore()
        self._llm_gateway = llm_gateway
        self._selected_elements: list[dict] = []
        self._ai_worker: CanvasAIWorker | None = None
        self._ai_request_revision: int | None = None
        self._ai_request_cancelled = False
        self._pending_ai_application: tuple[str, str, int | None] | None = None
        self.setWindowTitle(document.title if document else t("canvas.title"))
        self._title_bar = CanvasTitleBar(self, native_frame=sys.platform == "win32")
        self.setMenuWidget(self._title_bar)
        self._import_action = self._title_bar.add_file_action(
            t("canvas.action.import"), self._import_drawnix
        )
        self._title_bar.add_file_action(t("canvas.action.export"), self._export_drawnix)
        self._title_bar.add_file_action(t("canvas.action.exportPng"), self._request_png_export)

        if document is not None:
            try:
                snapshot = _validate_snapshot({
                    "elements": document.elements,
                    "viewport": document.viewport,
                    "theme": document.theme,
                })
                if snapshot["elements"] is not document.elements:
                    document.elements = snapshot["elements"]
                    self._store.save(document)
            except ValueError as exc:
                self._show_message(str(exc))
                return

        resolved_dist = resolve_drawnix_dist(dist_dir)
        if resolved_dist is None:
            self._show_missing_resource_message()
            return
        self._start_web_host(resolved_dist)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        bridge = getattr(self, "_bridge", None)
        if bridge is not None:
            bridge.editorWindowResized.emit()

    def nativeEvent(self, event_type, message):
        if sys.platform == "win32" and event_type == b"windows_generic_MSG":
            return handle_windows_frame_event(self, getattr(self, "_title_bar", None), message)
        return super().nativeEvent(event_type, message)

    def setVisible(self, visible: bool) -> None:
        if visible and self._initial_show:
            self._initial_show = False
            if QApplication.platformName() == "windows" and self.isMaximized():
                # Establish the normal bounds on the native frame before maximizing.
                self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMaximized)
                super().setVisible(True)
                self.showMaximized()
                return
        super().setVisible(visible)

    def _restore_geometry(self) -> None:
        encoded = cfg.get(cfg.canvasEditorGeometry)
        try:
            geometry = QByteArray(bytes.fromhex(encoded)) if isinstance(encoded, str) else QByteArray()
        except ValueError:
            geometry = QByteArray()
        if not self.restoreGeometry(geometry):
            self.setWindowState(Qt.WindowState.WindowMaximized)

    def _persist_geometry(self) -> None:
        encoded = bytes(self.saveGeometry()).hex()
        try:
            cfg.set(cfg.canvasEditorGeometry, encoded)
        except OSError:
            logger.exception("Could not save canvas editor geometry")

    def _show_missing_resource_message(self) -> None:
        self._show_message(t("canvas.resource.missing", env=DRAWNIX_DIST_ENV))

    def _show_message(self, text: str) -> None:
        message = QLabel(text)
        message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        message.setWordWrap(True)
        self.setCentralWidget(message)

    def _start_web_host(self, dist_dir: Path) -> None:
        handler = partial(_BoundedHandler, directory=str(dist_dir))
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._server_thread = Thread(target=self._server.serve_forever, daemon=True)
        self._server_thread.start()
        origin = f"http://127.0.0.1:{self._server.server_port}"

        self._profile = QWebEngineProfile(self)
        self._profile.downloadRequested.connect(self._handle_download)
        origin_url = QUrl(origin)
        self._request_interceptor = _CanvasRequestInterceptor(origin_url, self._profile)
        self._profile.setUrlRequestInterceptor(self._request_interceptor)
        self._page = _LocalPage(self._profile, origin_url, self)
        self._bridge = _CanvasDocumentBridge(self._document, self._store, self)
        self._bridge.errorRaised.connect(self._show_bridge_error)
        self._channel = QWebChannel(self._page)
        self._channel.registerObject("nativeCanvas", self._bridge)
        self._page.setWebChannel(self._channel)
        self._view = QWebEngineView(self)
        self._view.setPage(self._page)
        self._view.loadStarted.connect(self._canvas_loading)
        self._view.renderProcessTerminated.connect(self._canvas_loading)
        editor = CanvasEditorSurface(self._view, self)
        self._ai_panel = editor.panel
        self.setCentralWidget(editor)
        QShortcut(QKeySequence("Ctrl+Shift+Space"), self, activated=editor.focus_composer)
        self._ai_panel.promptSubmitted.connect(self._submit_canvas_prompt)
        self._ai_panel.cancelRequested.connect(self._cancel_ai_request)
        self._bridge.selectionUpdated.connect(self._selection_updated)
        self._bridge.aiApplicationCompleted.connect(self._ai_application_completed)
        for action in self._title_bar.file_actions:
            action.setEnabled(True)
        self._view.load(QUrl(f"{origin}/index.html?lang={current_language()}"))
        if self._document is not None:
            for message in self._document.conversation:
                role = message.get("role")
                content = message.get("content")
                if role in {"user", "assistant"} and isinstance(content, str):
                    if role == "assistant":
                        content = _compact_ai_message(content)
                    self._ai_panel.append_message(role, content)

    def _import_drawnix(self) -> None:
        if self._applying_ai_operations:
            return
        filename, _ = QFileDialog.getOpenFileName(
            self,
            t("canvas.dialog.importTitle"),
            "",
            t("canvas.filter.drawnix"),
        )
        if not filename:
            return
        try:
            snapshot = _read_drawnix_file(Path(filename))
            if self._bridge is not None:
                self._reset_ai_selection()
                self._invalidate_pending_request()
                self._bridge.replaceDocument(snapshot)
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError, MemoryError, RecursionError) as exc:
            QMessageBox.warning(self, t("canvas.error.importTitle"), str(exc))

    def _export_drawnix(self) -> None:
        if self._bridge is None:
            return
        self._bridge.flush()
        snapshot = self._bridge.currentSnapshot()
        filename, _ = QFileDialog.getSaveFileName(
            self,
            t("canvas.dialog.exportTitle"),
            f"{t('canvas.title')}.drawnix",
            t("canvas.filter.drawnix"),
        )
        if not filename:
            return
        path = Path(filename)
        if path.suffix.lower() != ".drawnix":
            path = path.with_suffix(".drawnix")
        try:
            _write_text_atomically(path, _drawnix_file_payload(snapshot))
        except (OSError, TypeError, ValueError, MemoryError, RecursionError) as exc:
            QMessageBox.warning(self, t("canvas.error.exportTitle"), str(exc))

    def _request_png_export(self) -> None:
        if self._bridge is not None:
            self._bridge.exportPngRequested.emit()

    def _append_ai_message(self, role: str, content: str) -> bool:
        if role == "assistant":
            content = _compact_ai_message(content)
        self._ai_panel.append_message(role, content)
        if self._bridge is None or self._document is None:
            return True
        return self._bridge.appendConversation(role, content)

    @property
    def _applying_ai_operations(self) -> bool:
        return self._pending_ai_application is not None

    def _reset_ai_selection(self) -> None:
        self._selected_elements = []

    def _canvas_loading(self) -> None:
        if self._bridge is not None:
            self._bridge.invalidate_renderer()
        self._reset_ai_selection()
        self._invalidate_pending_request()
        if self._pending_ai_application is not None:
            self._pending_ai_application = None
            self._import_action.setEnabled(True)
            self._ai_panel.set_running(False)
            self._report_ai_failure(t("canvas.ai.canvasChanged"))

    def _invalidate_pending_request(self) -> None:
        if self._ai_worker is not None and self._ai_request_revision is not None:
            self._ai_request_cancelled = True
            self._ai_worker.cancel()
            self._ai_request_revision = None
            self._report_ai_failure(t("canvas.ai.canvasChanged"))

    def _selection_updated(self, elements: list) -> None:
        self._selected_elements = elements

    def _submit_canvas_prompt(self, prompt: str) -> None:
        if self._ai_worker is not None or self._applying_ai_operations:
            return
        self._ai_panel.set_status("")
        previous_conversation = (
            list(self._document.conversation) if self._document is not None else []
        )
        if self._llm_gateway is None:
            self._report_ai_failure(t("canvas.ai.gatewayUnavailable"))
            return
        try:
            elements = self._bridge.currentSnapshot()["elements"] if self._bridge is not None else []
            selected_ids = {element["id"] for element in self._selected_elements}
            if selected_ids:
                elements = _selected_canvas_elements(elements, selected_ids)
            context = {
                "selected": bool(selected_ids),
                "elements": [_summarize_canvas_element(element) for element in elements],
            }
            worker = CanvasAIWorker(
                self._llm_gateway,
                previous_conversation,
                prompt,
                context,
                parent=self,
            )
        except (TypeError, ValueError, RecursionError) as exc:
            self._handle_ai_failure(str(exc))
            return
        if not self._append_ai_message("user", prompt):
            worker.deleteLater()
            return
        self._ai_panel.clear_prompt()
        self._ai_request_revision = self._bridge.element_revision if self._bridge is not None else None
        self._ai_request_cancelled = False
        self._ai_worker = worker
        self._ai_panel.set_running(True)
        worker.completed.connect(self._handle_ai_response)
        worker.failed.connect(self._handle_ai_failure)
        worker.finished.connect(lambda current=worker: self._ai_worker_finished(current))
        worker.start()

    def _handle_ai_response(self, response: dict) -> None:
        if self._ai_request_cancelled:
            return
        if self._bridge is None or self._ai_request_revision != self._bridge.element_revision:
            self._report_ai_failure(t("canvas.ai.canvasChanged"))
            return
        message = _compact_ai_message(response["message"])
        if response["kind"] == "clarification":
            self._append_ai_message("assistant", message)
            self._ai_panel.set_status(message)
            return
        operations = response["operations"]
        if not operations:
            self._append_ai_message("assistant", message)
            return
        request_id = uuid4().hex
        expected_revision = self._bridge.renderer_element_revision
        self._pending_ai_application = (request_id, message, expected_revision)
        self._import_action.setEnabled(False)
        self._ai_panel.set_applying()
        payload = {"requestId": request_id, "operations": operations}
        if expected_revision is not None:
            payload["expectedElementRevision"] = expected_revision
        self._bridge.aiOperationsRequested.emit(json.dumps(payload, ensure_ascii=False))

    def _handle_ai_failure(self, error: str) -> None:
        if not self._ai_request_cancelled:
            logger.warning("Canvas AI request failed: %s", error)
            message = error if error.startswith("Canvas AI prompt ") else t("canvas.ai.requestFailed")
            self._report_ai_failure(_compact_ai_message(message))

    def _report_ai_failure(self, message: str) -> None:
        self._append_ai_message("assistant", message)
        self._ai_panel.set_status(message)

    def _ai_worker_finished(self, worker: CanvasAIWorker) -> None:
        if self._ai_worker is worker:
            self._ai_worker = None
            self._ai_request_revision = None
            self._ai_request_cancelled = False
        worker.deleteLater()
        if not self._applying_ai_operations:
            self._ai_panel.set_running(False)

    def _cancel_ai_request(self) -> None:
        if self._ai_worker is not None and not self._applying_ai_operations:
            self._ai_request_cancelled = True
            self._ai_worker.cancel()

    def _ai_application_completed(self, result: dict) -> None:
        if self._pending_ai_application is None:
            return
        request_id, message, expected_revision = self._pending_ai_application
        if result.get("requestId") != request_id:
            return
        if expected_revision is not None and result.get("expectedElementRevision") != expected_revision:
            return
        self._pending_ai_application = None
        self._import_action.setEnabled(True)
        self._ai_panel.set_running(False)
        if result["ok"]:
            self._append_ai_message("assistant", message)
        else:
            logger.warning("Canvas AI changes could not be applied: %s", result["message"])
            self._report_ai_failure(t("canvas.ai.applyFailed"))

    def _handle_download(self, download: QWebEngineDownloadRequest) -> None:
        suggested_name = Path(download.suggestedFileName()).name
        extension = Path(suggested_name).suffix.lower()
        if extension not in {".png", ".drawnix"}:
            download.cancel()
            return
        description = t("canvas.filter.png") if extension == ".png" else t("canvas.filter.drawnix")
        filename, _ = QFileDialog.getSaveFileName(
            self,
            t("canvas.dialog.pngTitle") if extension == ".png" else t("canvas.dialog.exportTitle"),
            suggested_name,
            description,
        )
        if not filename:
            download.cancel()
            return
        path = Path(filename)
        if path.suffix.lower() != extension:
            path = path.with_suffix(extension)
        download.setDownloadDirectory(str(path.parent))
        download.setDownloadFileName(path.name)
        download.accept()

    def _show_bridge_error(self, message: str) -> None:
        QMessageBox.warning(self, t("canvas.title"), message)

    def closeEvent(self, event) -> None:
        if self._applying_ai_operations:
            event.ignore()
            return
        if self._ai_worker is not None:
            self._cancel_ai_request()
            if self._ai_worker.isRunning() and not self._ai_worker.wait(3000):
                event.ignore()
                return
        if self._bridge is not None and not self._bridge.flush():
            event.ignore()
            return
        if self.isVisible():
            self._persist_geometry()
        self._shutdown_web_host()
        event.accept()

    def _shutdown_web_host(self) -> None:
        if self._bridge is not None:
            self._bridge.flush()
        view, page, profile = self._view, self._page, self._profile
        interceptor = self._request_interceptor
        self._view = None
        self._page = None
        self._profile = None
        self._request_interceptor = None
        self._channel = None
        self._bridge = None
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
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._server_thread is not None:
            self._server_thread.join(timeout=2)
        self._server_thread = None


_CANVAS_TITLE_ROLE = Qt.ItemDataRole.UserRole + 1
_CANVAS_DATE_ROLE = Qt.ItemDataRole.UserRole + 2


class _CanvasListDelegate(QStyledItemDelegate):
    """Paint the title and modification date as independently elided lines."""

    def __init__(self, parent: QListWidget):
        super().__init__(parent)
        self.update_theme(get_current_theme())

    def update_theme(self, theme: dict) -> None:
        self._surface = QColor(theme["surface_raised"])
        self._border = QColor(theme["border_solid"])
        self._accent = QColor(theme["accent"])
        self._hover = QColor(theme["text"])
        self._hover.setAlpha(15)
        self._colors = {}
        for selected, background in ((False, "bg_solid"), (True, "surface_raised")):
            color = QColor(theme_text_color("text", theme, background=theme[background]))
            secondary = QColor(theme_text_color("text_secondary", theme, background=theme[background]))
            self._colors[selected] = color, secondary, FluentIcon.DOCUMENT.icon(color=color)

    def sizeHint(self, option, index):
        return QSize(0, option.fontMetrics.height() * 2 + 17)

    def paint(self, painter, option, index):
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        row = option.rect.adjusted(0, 2, -1, -2)
        painter.save()
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        if selected:
            painter.setBrush(self._surface)
            painter.setPen(self._border)
            painter.drawRoundedRect(row, 6, 6)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._accent)
            painter.drawRoundedRect(QRect(row.x() + 1, row.y() + 8, 3, row.height() - 16), 1, 1)
        elif hovered:
            painter.setBrush(self._hover)
            painter.drawRoundedRect(row, 6, 6)
        else:
            painter.setPen(self._border)
            painter.drawLine(row.bottomLeft() + QPoint(7, 0), row.bottomRight() - QPoint(7, 0))

        left = row.left() + 10
        color, secondary, icon = self._colors[selected]
        if row.width() >= 170:
            icon.paint(painter, QRect(left, row.center().y() - 8, 16, 16))
            left += 25

        width = max(0, row.right() - left - 8)
        title_font = QFont(option.font)
        if selected:
            title_font.setWeight(QFont.Weight.DemiBold)
        date_font = QFont(option.font)
        if date_font.pointSizeF() > 0:
            date_font.setPointSizeF(max(8, date_font.pointSizeF() - 1))
        else:
            date_font.setPixelSize(max(10, date_font.pixelSize() - 2))

        title_metrics = QFontMetrics(title_font)
        date_metrics = QFontMetrics(date_font)
        title_top = row.center().y() - (title_metrics.height() + date_metrics.height() + 2) // 2
        painter.setPen(color)
        painter.setFont(title_font)
        painter.drawText(
            QRect(left, title_top, width, title_metrics.height()),
            Qt.AlignmentFlag.AlignVCenter,
            title_metrics.elidedText(index.data(_CANVAS_TITLE_ROLE), Qt.TextElideMode.ElideRight, width),
        )
        painter.setPen(secondary)
        painter.setFont(date_font)
        painter.drawText(
            QRect(left, title_top + title_metrics.height() + 2, width, date_metrics.height()),
            Qt.AlignmentFlag.AlignVCenter,
            date_metrics.elidedText(index.data(_CANVAS_DATE_ROLE), Qt.TextElideMode.ElideRight, width),
        )
        painter.restore()


class CanvasLibrary(QWidget):
    """Browse saved canvases and open them in independent editor windows."""

    def __init__(
        self,
        store: CanvasDocumentStore | None = None,
        dist_dir: Path | str | None = None,
        llm_gateway=None,
        parent=None,
    ):
        super().__init__(parent)
        from app.ui.canvas_preview import CanvasPreview

        self._store = store or CanvasDocumentStore()
        self._dist_dir = dist_dir
        self._llm_gateway = llm_gateway
        self._editors: dict[str, CanvasWindow] = {}
        self._records: dict[str, CanvasDocument] = {}
        self._preview_document: CanvasDocument | None = None
        self._updated_date = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self._splitter.setChildrenCollapsible(False)
        layout.addWidget(self._splitter)

        sidebar = QWidget(self._splitter)
        sidebar.setMinimumWidth(120)
        sidebar.setMaximumWidth(280)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(10, 11, 10, 10)
        sidebar_layout.setSpacing(9)
        sidebar_header = QHBoxLayout()
        sidebar_header.setSpacing(5)
        self._sidebar_title = StrongBodyLabel(t("canvas.library.title"), sidebar)
        self._sidebar_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._sidebar_title.setTextFormat(Qt.TextFormat.PlainText)
        self._sidebar_title.setToolTip(t("canvas.library.title"))
        self._new_button = PushButton("+", sidebar)
        self._new_button.setFixedWidth(32)
        self._new_button.setAccessibleName(t("canvas.library.new"))
        self._new_button.setToolTip(t("canvas.library.new"))
        self._new_button.clicked.connect(self._create_document)
        sidebar_header.addWidget(self._sidebar_title, 1)
        sidebar_header.addWidget(self._new_button)
        sidebar_layout.addLayout(sidebar_header)

        self._search = SearchLineEdit(sidebar)
        self._search.setTextMargins(0, 0, 29, 0)
        self._search.setPlaceholderText(t("canvas.library.search"))
        self._search.setAccessibleName(t("canvas.library.search"))
        self._search.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._search.textChanged.connect(self._filter_documents)
        self._search.textChanged.connect(self._adjust_search_margin)
        sidebar_layout.addWidget(self._search)
        self._documents = QListWidget(sidebar)
        self._documents.setObjectName("canvasDocumentList")
        self._documents.setAccessibleName(t("canvas.library.title"))
        self._documents.setFrameShape(QFrame.Shape.NoFrame)
        self._documents.setMouseTracking(True)
        self._documents.setUniformItemSizes(True)
        self._documents.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._documents.setItemDelegate(_CanvasListDelegate(self._documents))
        self._documents.currentItemChanged.connect(self._update_details)
        self._documents.itemDoubleClicked.connect(lambda _item: self._open_selected())
        self._documents.installEventFilter(self)
        sidebar_layout.addWidget(self._documents, 1)
        self._list_empty = QLabel(sidebar)
        self._list_empty.setTextFormat(Qt.TextFormat.PlainText)
        self._list_empty.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self._list_empty.setWordWrap(True)
        sidebar_layout.addWidget(self._list_empty, 1)
        self._splitter.addWidget(sidebar)
        self._sidebar = sidebar

        self._details = QWidget(self._splitter)
        self._details.setMinimumWidth(166)
        detail_layout = QVBoxLayout(self._details)
        detail_layout.setContentsMargins(12, 11, 12, 12)
        detail_layout.setSpacing(8)
        self._header = QWidget(self._details)
        self._header_layout = QHBoxLayout(self._header)
        self._header_layout.setContentsMargins(0, 0, 0, 0)
        self._header_layout.setSpacing(6)
        metadata = QVBoxLayout()
        metadata.setSpacing(1)
        self._detail_title = SubtitleLabel(self._header)
        self._updated = QLabel(self._header)
        for label in (self._detail_title, self._updated):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            metadata.addWidget(label)
        self._header_layout.addLayout(metadata, 1)

        self._open_button = PrimaryPushButton(FluentIcon.EDIT, t("canvas.library.open"), self._header)
        self._open_button.clicked.connect(self._open_selected)
        self._more_button = ToolButton(FluentIcon.MORE, self._header)
        self._more_button.setAccessibleName(t("canvas.library.more"))
        self._more_button.setToolTip(t("canvas.library.more"))
        self._more_menu = QMenu(self._more_button)
        self._more_menu.addAction(t("canvas.library.rename"), self._rename_selected)
        self._more_menu.addAction(t("canvas.library.delete"), self._delete_selected)
        self._more_button.clicked.connect(self._show_more_menu)
        self._header_layout.addWidget(self._open_button)
        self._header_layout.addWidget(self._more_button)
        detail_layout.addWidget(self._header)

        self._preview_frame = QFrame(self._details)
        self._preview_frame.setObjectName("canvasPreviewFrame")
        preview_layout = QVBoxLayout(self._preview_frame)
        preview_layout.setContentsMargins(2, 2, 2, 2)
        self._preview = CanvasPreview(self._preview_frame, dist_dir=dist_dir)
        preview_layout.addWidget(self._preview)
        detail_layout.addWidget(self._preview_frame, 1)
        self._footer = QWidget(self._details)
        self._footer_layout = QHBoxLayout(self._footer)
        self._footer_layout.setContentsMargins(0, 0, 0, 0)
        self._footer_layout.addStretch()
        self._footer.hide()
        detail_layout.addWidget(self._footer)
        self._splitter.addWidget(self._details)
        self._splitter.setSizes([150, 350])
        self._details.installEventFilter(self)
        self._sidebar.installEventFilter(self)
        self._detail_title.installEventFilter(self)
        self._updated.installEventFilter(self)
        QApplication.instance().paletteChanged.connect(self._apply_library_theme)
        self._apply_library_theme()
        self._refresh()

    def _apply_library_theme(self) -> None:
        theme = get_current_theme()
        text = theme_text_color("text", theme, background=theme["bg_solid"])
        secondary = theme_text_color("text_secondary", theme, background=theme["bg_solid"])
        self._sidebar_title.setStyleSheet(f"color: {text}; background: transparent;")
        self._detail_title.setStyleSheet(f"color: {text}; background: transparent;")
        self._updated.setStyleSheet(f"color: {secondary}; background: transparent;")
        self._list_empty.setStyleSheet(f"color: {secondary}; background: transparent;")
        self._documents.setStyleSheet(
            "QListWidget#canvasDocumentList { background: transparent; border: 0; }"
        )
        self._preview_frame.setStyleSheet(
            f"QFrame#canvasPreviewFrame {{ background: {theme['surface_solid']};"
            f" border: 1px solid {theme['border_solid']}; border-radius: 7px; }}"
        )
        self._more_menu.setStyleSheet(menu_stylesheet(theme))
        self._documents.itemDelegate().update_theme(theme)
        self._documents.viewport().update()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            if watched is self._details:
                self._position_open_button(event.size().width())
            elif watched is self._sidebar:
                self._set_new_button_width(event.size().width())
            elif watched is self._detail_title or watched is self._updated:
                self._elide_label(watched, event.size().width())
        elif watched is self._documents and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._open_selected()
                return True
        return super().eventFilter(watched, event)

    def _set_new_button_width(self, width: int) -> None:
        if width >= 170:
            self._new_button.setIcon(FluentIcon.ADD)
            self._new_button.setText(t("canvas.library.new"))
            self._new_button.setMinimumWidth(0)
            self._new_button.setMaximumWidth(16777215)
        else:
            self._new_button.setIcon(QIcon())
            self._new_button.setText("+")
            self._new_button.setFixedWidth(32)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._set_new_button_width(self._sidebar.width())
        self._position_open_button(self._details.width())
        self._update_metadata_text()
        self._preview.set_document(self._preview_document)

    def _position_open_button(self, width: int) -> None:
        # The details pane can also change width when the splitter is dragged.
        compact = width < 345
        target = self._footer if compact else self._header
        if self._open_button.parentWidget() is not target:
            if compact:
                self._header_layout.removeWidget(self._open_button)
                self._footer_layout.addWidget(self._open_button)
            else:
                self._footer_layout.removeWidget(self._open_button)
                self._header_layout.insertWidget(1, self._open_button)
        has_document = self._preview_document is not None
        self._open_button.setVisible(has_document)
        self._footer.setVisible(compact and has_document)

    @staticmethod
    def _format_date(value: str) -> str:
        try:
            timestamp = datetime.fromisoformat(value).astimezone()
        except (ValueError, OSError, OverflowError):
            return value
        locale = QLocale("zh_CN" if current_language() == "zh" else "en_US")
        return locale.toString(
            QDateTime(timestamp), t("canvas.library.dateFormat")
        )

    def _adjust_search_margin(self, text: str) -> None:
        self._search.setTextMargins(0, 0, 59 if text else 29, 0)

    def _refresh(self, selected_id: str | None = None) -> None:
        self._records = {document.document_id: document for document in self._store.list_documents()}
        self._filter_documents(self._search.text(), selected_id)

    def _filter_documents(self, query: str, selected_id: str | None = None) -> None:
        if selected_id is None:
            selected_id = self._selected_id()
        query = query.strip().casefold()
        selected_row = 0
        with QSignalBlocker(self._documents):
            self._documents.clear()
            for document in self._records.values():
                if query and query not in document.title.casefold():
                    continue
                item = QListWidgetItem(f"{document.title}    {document.updated_at}")
                item.setData(Qt.ItemDataRole.UserRole, document.document_id)
                item.setData(_CANVAS_TITLE_ROLE, document.title)
                date = self._format_date(document.updated_at)
                item.setData(_CANVAS_DATE_ROLE, date)
                item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{document.title}, {date}")
                item.setToolTip(escape(document.title))
                self._documents.addItem(item)
                if document.document_id == selected_id:
                    selected_row = self._documents.count() - 1
            self._documents.setCurrentRow(selected_row)
        has_results = self._documents.count() > 0
        self._documents.setVisible(has_results)
        self._list_empty.setVisible(not has_results)
        self._list_empty.setText(
            t("canvas.library.noMatches" if self._records else "canvas.library.noDocuments")
        )
        self._update_details()

    def _update_details(self) -> None:
        self._preview_document = self._records.get(self._selected_id())
        has_document = self._preview_document is not None
        self._header.setVisible(has_document)
        self._open_button.setEnabled(has_document)
        self._more_button.setEnabled(has_document)
        self._position_open_button(self._details.width())
        self._update_metadata_text()
        if self.isVisible():
            self._preview.set_document(self._preview_document)

    def _update_metadata_text(self) -> None:
        document = self._preview_document
        self._updated_date = self._format_date(document.updated_at) if document else ""
        texts = (
            document.title if document else "",
            t("canvas.library.updated", date=self._updated_date) if document else "",
        )
        for label, text in zip((self._detail_title, self._updated), texts):
            label.setAccessibleName(text)
            label.setToolTip(escape(text))
            self._elide_label(label, label.width())

    def _elide_label(self, label: QLabel, width: int) -> None:
        metrics = label.fontMetrics()
        text = label.accessibleName()
        if label is self._updated and metrics.horizontalAdvance(text) > width:
            text = self._updated_date
        label.setText(metrics.elidedText(text, Qt.TextElideMode.ElideRight, width))

    def _show_more_menu(self) -> None:
        position = self._more_button.mapToGlobal(QPoint(self._more_button.width(), self._more_button.height()))
        position.setX(position.x() - self._more_menu.sizeHint().width())
        self._more_menu.popup(position)

    def _selected_id(self) -> str | None:
        item = self._documents.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _create_document(self) -> None:
        document = self._store.create(t("canvas.untitled"))
        with QSignalBlocker(self._search):
            self._search.clear()
        self._adjust_search_margin("")
        self._refresh(document.document_id)
        self._open_document(document)

    def _open_selected(self) -> None:
        document_id = self._selected_id()
        editor = self._editors.get(document_id)
        if editor is not None:
            self._show_editor(editor)
            return
        document = self._store.load(document_id) if document_id else None
        if document is not None:
            self._open_document(document)

    def _open_document(self, document: CanvasDocument) -> None:
        editor = self._editors.get(document.document_id)
        if editor is None:
            editor = CanvasWindow(
                document=document,
                store=self._store,
                dist_dir=self._dist_dir,
                llm_gateway=self._llm_gateway,
            )
            self._editors[document.document_id] = editor
            if editor._bridge is not None:
                editor._bridge.documentSaved.connect(
                    lambda: self._refresh(self._selected_id())
                )
            def forget_editor():
                if self._editors.get(document.document_id) is editor:
                    self._editors.pop(document.document_id)

            editor.destroyed.connect(forget_editor)
        self._show_editor(editor)

    @staticmethod
    def _show_editor(editor: CanvasWindow) -> None:
        if editor.isMinimized() and editor.isMaximized() and QApplication.platformName() == "windows":
            # Re-establish the normal bounds before unminimizing the native frame.
            normal_geometry = editor.normalGeometry()
            editor.hide()
            editor.setWindowState(Qt.WindowState.WindowNoState)
            editor.setGeometry(normal_geometry)
            editor.show()
            editor.showMaximized()
        elif editor.isMinimized():
            editor.setWindowState(editor.windowState() & ~Qt.WindowState.WindowMinimized)
        editor.show()
        editor.raise_()
        editor.activateWindow()

    def _rename_selected(self) -> None:
        document_id = self._selected_id()
        document = self._store.get(document_id) if document_id else None
        if document is None:
            return
        title, accepted = QInputDialog.getText(
            self,
            t("canvas.dialog.renameTitle"),
            t("canvas.dialog.renameLabel"),
            text=document.title,
        )
        if accepted:
            editor = self._editors.get(document_id)
            if editor is not None and editor._bridge is not None and not editor._bridge.flush():
                return
            try:
                renamed = self._store.rename(document_id, title)
            except (TypeError, ValueError) as exc:
                QMessageBox.warning(self, t("canvas.error.renameTitle"), t("canvas.error.renameInvalid"))
                return
            if editor is not None:
                if editor._document is not None:
                    editor._document.title = renamed.title
                editor.setWindowTitle(renamed.title)
            self._refresh(document_id)

    def _delete_selected(self) -> None:
        document_id = self._selected_id()
        document = self._store.get(document_id) if document_id else None
        if document is None:
            return
        answer = QMessageBox.question(
            self,
            t("canvas.dialog.deleteTitle"),
            t("canvas.dialog.deleteConfirmation", title=document.title),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        editor = self._editors.get(document_id)
        if editor is not None and not editor.close():
            return
        self._editors.pop(document_id, None)
        self._store.delete(document_id)
        self._refresh()

    def shutdown_preview(self) -> None:
        self._preview.shutdown()

    def close_editors(self) -> bool:
        for document_id, editor in tuple(self._editors.items()):
            if not editor.close():
                return False
            self._editors.pop(document_id, None)
        return True

