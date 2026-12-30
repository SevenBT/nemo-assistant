"""Standalone Drawnix host window for the Canvas phase-1 slice."""

from __future__ import annotations

from copy import deepcopy
import json
import logging
import os
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
from threading import Thread
from time import monotonic
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from PyQt6.QtCore import QByteArray, QEventLoop, QObject, QPoint, Qt, QTimer, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QAction, QKeySequence, QShortcut
from PyQt6.QtWebChannel import QWebChannel
from PyQt6.QtWebEngineCore import (
    QWebEngineDownloadRequest, QWebEnginePage, QWebEngineProfile,
    QWebEngineUrlRequestInfo, QWebEngineUrlRequestInterceptor,
)
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QApplication, QFileDialog, QLabel, QMainWindow, QMenu, QMessageBox, QToolButton
from qfluentwidgets import FluentIcon

from app.agent.agent_context import AgentContext
from app.agent.contracts import ToolFailureKind
from app.canvas.tool_contract import CANVAS_CONTRACT_VERSION
from app.canvas.agent_tools import (
    MAX_PROMPT, CanvasCommand, CanvasToolRuntime, canvas_state, error_result,
    model_request,
)
from app.canvas.canvas_catalog import CATALOG_PATH, CATALOG_RELATIVE_PATH
from app.config.config import cfg
from app.config.runtime_paths import BUNDLE_DIR
from app.desktop.agent_thread import AgentThread
from app.i18n import current_language, t
from app.runtime.cancellation import CancellationToken
from app.storage.canvas_store import (
    CanvasDocument,
    CanvasDocumentStore,
    decode_canvas_thumbnail,
    has_legacy_mind_topics,
    normalize_mind_topics,
)
from app.ui.canvas_ai_panel import CanvasEditorSurface
from app.ui.message_boxes import ask_confirmation, show_message
from app.ui.canvas_title_bar import CanvasTitleBar, enable_windows_frame, handle_windows_frame_event
from app.ui.style import get_current_theme, menu_stylesheet

DRAWNIX_DIST_ENV = "NEMO_DRAWNIX_DIST"
DRAWNIX_FILE_TYPE = "drawnix"
DRAWNIX_FILE_VERSION = 1
NEMO_CANVAS_EXTENSION = ".nemo-canvas"
NEMO_CANVAS_FORMAT_VERSION = 1
MAX_DRAWNIX_FILE_BYTES = 32 * 1024 * 1024
MAX_CANVAS_ELEMENTS = 10_000
MAX_CANVAS_ELEMENT_DEPTH = 64
_EMPTY_SNAPSHOT = {"elements": [], "viewport": None, "theme": None}
logger = logging.getLogger(__name__)


class _BoundedHandler(SimpleHTTPRequestHandler):
    """Serve only files below the configured Drawnix build directory."""

    def __init__(self, *args, directory: str, **kwargs):
        self._root = Path(directory).resolve()
        super().__init__(*args, directory=str(self._root), **kwargs)

    def log_message(self, format: str, *args) -> None:
        # The Windows onefile build has no sys.stderr for the default handler.
        logger.debug("Drawnix HTTP: " + format, *args)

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
    extension = path.suffix.lower()
    if extension not in {".drawnix", NEMO_CANVAS_EXTENSION}:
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
    if extension == NEMO_CANVAS_EXTENSION:
        format_info = data.get("nemo_canvas")
        if (
            not isinstance(format_info, dict)
            or set(format_info) != {"version"}
            or type(format_info.get("version")) is not int
            or format_info["version"] != NEMO_CANVAS_FORMAT_VERSION
        ):
            raise ValueError(t("canvas.error.nemoFileFormat"))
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


def _drawnix_file_payload(snapshot: dict, *, nemo_native: bool = False) -> str:
    snapshot = _validate_snapshot(snapshot)
    data = {
        "type": DRAWNIX_FILE_TYPE,
        "version": DRAWNIX_FILE_VERSION,
        "source": "nemo",
        **snapshot,
    }
    if nemo_native:
        data["nemo_canvas"] = {"version": NEMO_CANVAS_FORMAT_VERSION}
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


class _CanvasDocumentBridge(QObject):
    importRequested = pyqtSignal()
    documentImported = pyqtSignal(str, str)
    importCompleted = pyqtSignal(str)
    editorWindowResized = pyqtSignal()
    documentSaved = pyqtSignal()
    exportPngRequested = pyqtSignal()
    imageExportRequested = pyqtSignal(str, bool)
    templateDocumentCreated = pyqtSignal(str)
    thumbnailRequested = pyqtSignal(str, int)
    thumbnailCompleted = pyqtSignal(str, int, str)
    errorRaised = pyqtSignal(str)
    selectionUpdated = pyqtSignal(list)
    rendererChanged = pyqtSignal()
    toolbarActionRequested = pyqtSignal(str)
    toolbarHistoryChanged = pyqtSignal(bool, bool)
    aiOperationsRequested = pyqtSignal(str)
    cancelAiOperationsRequested = pyqtSignal(str)
    aiEditFinished = pyqtSignal(str)
    aiApplicationCompleted = pyqtSignal(dict)

    def __init__(self, document, store: CanvasDocumentStore, parent=None):
        super().__init__(parent)
        self._document = document
        self._store = store
        self._pending_snapshot: dict | None = None
        self.element_revision = 0
        self._revision_epoch = uuid4().hex
        self.renderer_element_revision: int | None = None
        self._conversation_dirty = False
        self._pending_import_id: str | None = None
        self._import_timer = QTimer(self)
        self._import_timer.setSingleShot(True)
        self._import_timer.setInterval(5000)
        self._import_timer.timeout.connect(
            lambda: self._complete_import(t("canvas.error.importFailed"))
        )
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
        was_ready = self.renderer_element_revision is not None
        if renderer_revision is not None:
            if was_ready and renderer_revision < self.renderer_element_revision:
                return
            self.renderer_element_revision = renderer_revision
        if elements_changed:
            self.element_revision += 1
        if self._document is None:
            return
        self._pending_snapshot = snapshot
        self._save_timer.start()
        if (not was_ready and renderer_revision is not None) or elements_changed:
            self.rendererChanged.emit()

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

    @pyqtSlot(bool, bool)
    def toolbarHistoryAvailable(self, undo: bool, redo: bool) -> None:
        self.toolbarHistoryChanged.emit(undo, redo)

    @pyqtSlot(str, int, str)
    def thumbnailRendered(self, request_id: str, revision: int, png: str) -> None:
        self.thumbnailCompleted.emit(request_id, revision, png)

    @pyqtSlot(str)
    def aiOperationsApplied(self, payload: str) -> None:
        try:
            result = json.loads(payload)
            if (
                not isinstance(result, dict)
                or set(result) - {
                    "protocolVersion", "ok", "message", "requestId", "expectedElementRevision", "elementRevision", "snapshot",
                    "errorCode", "operationCount", "failedOperationIndex", "failedOperationType",
                    "failedOperationId", "manualEditLocked", "insertedIds", "diagnostics",
                }
                or type(result.get("protocolVersion")) is not int
                or result.get("protocolVersion") != CANVAS_CONTRACT_VERSION
                or not isinstance(result.get("ok"), bool)
                or not isinstance(result.get("message"), str)
                or ("manualEditLocked" in result and not isinstance(result["manualEditLocked"], bool))
                or ("requestId" in result and not isinstance(result["requestId"], str))
                or ("operationCount" in result and (
                    type(result["operationCount"]) is not int or result["operationCount"] < 0
                ))
                or ("failedOperationIndex" in result and (
                    type(result["failedOperationIndex"]) is not int or result["failedOperationIndex"] < 0
                ))
                or ("failedOperationType" in result and not isinstance(result["failedOperationType"], str))
                or ("failedOperationId" in result and (
                    not isinstance(result["failedOperationId"], str)
                    or len(result["failedOperationId"]) > 200
                ))
                or any(
                    key in result and (
                        not isinstance(result[key], list)
                        or len(result[key]) > count
                        or any(not isinstance(value, str) or not 0 < len(value) <= length for value in result[key])
                    )
                    for key, count, length in (("insertedIds", 500, 200), ("diagnostics", 20, 240))
                )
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
        return self.extend_conversation([{"role": role, "content": content}])

    def extend_conversation(self, messages: list[dict]) -> bool:
        if self._document is None:
            return False
        self._document.conversation.extend(messages)
        self._conversation_dirty = True
        return self.flush()

    def clear_conversation(self) -> bool:
        if self._document is None:
            return False
        self._document.conversation.clear()
        self._conversation_dirty = True
        return self.flush()

    def mark_last_conversation_turn_cancelled(self) -> bool:
        if self._document is None:
            return False
        for message in reversed(self._document.conversation):
            if message.get("role") == "user":
                message["canvas_cancelled"] = True
                self._conversation_dirty = True
                return self.flush()
        return False

    @property
    def revision(self) -> str:
        return f"{self._revision_epoch}-{self.element_revision}"

    def accept_ai_snapshot(self, result: dict) -> None:
        revision = result.get("elementRevision")
        if type(revision) is not int or revision < 0:
            raise ValueError("Canvas operation did not return a valid revision")
        snapshot = _validate_snapshot(result.get("snapshot"))
        latest = self.renderer_element_revision
        if latest is None or revision < latest:
            raise ValueError("Canvas operation acknowledgement is stale")
        if snapshot["elements"] != self.currentSnapshot()["elements"]:
            self.element_revision += 1
        self.renderer_element_revision = revision
        self._pending_snapshot = snapshot
        self._save_timer.start()

    @pyqtSlot()
    def requestImport(self) -> None:
        self.importRequested.emit()

    @pyqtSlot(str, str, result=bool)
    def createTemplateDocument(self, title: str, serialized_elements: str) -> bool:
        try:
            if len(serialized_elements.encode("utf-8")) > MAX_DRAWNIX_FILE_BYTES:
                raise ValueError(t("canvas.error.fileTooLarge"))
            elements = json.loads(serialized_elements)
            snapshot = _validate_snapshot({"elements": elements, "viewport": None, "theme": None})
            if not snapshot["elements"]:
                raise ValueError(t("canvas.error.elementsInvalid"))
            document = self._store.create(title, elements=snapshot["elements"])
        except (OSError, TypeError, ValueError, MemoryError, RecursionError) as exc:
            logger.warning("Could not create Canvas from template: %s", exc)
            return False
        self.templateDocumentCreated.emit(document.document_id)
        return True

    def replaceDocument(self, snapshot: dict) -> None:
        snapshot = _validate_snapshot(snapshot)
        payload = json.dumps(snapshot, ensure_ascii=False)
        if self.import_pending:
            return
        if self.renderer_element_revision is None:
            if self._document is not None:
                self._pending_snapshot = snapshot
                self.flush()
            self.documentImported.emit(payload, "")
            return
        self._pending_import_id = uuid4().hex
        self._import_timer.start()
        self.documentImported.emit(payload, self._pending_import_id)

    @property
    def import_pending(self) -> bool:
        return self._pending_import_id is not None

    @pyqtSlot(str, bool)
    def documentImportFinished(self, request_id: str, ok: bool) -> None:
        if request_id == self._pending_import_id:
            self._complete_import("" if ok else t("canvas.error.importFailed"))

    def _complete_import(self, error: str) -> None:
        self._pending_import_id = None
        self._import_timer.stop()
        self.importCompleted.emit(error)

    def invalidate_renderer(self) -> None:
        self.element_revision += 1
        self.renderer_element_revision = None
        if self.import_pending:
            self._complete_import(t("canvas.error.importFailed"))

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

    def javaScriptConsoleMessage(self, level, message, line_number, source_id):
        if message.startswith("[nemo-canvas]"):
            logger.warning("Drawnix renderer diagnostic %s", message)
        super().javaScriptConsoleMessage(level, message, line_number, source_id)


class _CanvasWebView(QWebEngineView):
    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        if self.cursor().shape() in (Qt.CursorShape.OpenHandCursor, Qt.CursorShape.ClosedHandCursor):
            # Clear the window's cursor while preserving the editor cursor for re-entry.
            handle = self.window().windowHandle()
            if handle is not None:
                handle.unsetCursor()


class CanvasWindow(QMainWindow):
    """A local Drawnix host that can run in its own window or inside Canvas."""

    _canvas_command_requested = pyqtSignal(object)
    backRequested = pyqtSignal()
    thumbnailSaved = pyqtSignal(str)
    templateDocumentCreated = pyqtSignal(str)
    aiVisibilityChanged = pyqtSignal(bool)

    def __init__(
        self,
        document: CanvasDocument | None = None,
        store: CanvasDocumentStore | None = None,
        dist_dir: Path | str | None = None,
        llm_gateway=None,
        parent=None,
        embedded: bool = False,
    ):
        flags = Qt.WindowType.Widget if embedded else Qt.WindowType.Window
        if not embedded and sys.platform == "win32":
            flags |= Qt.WindowType.FramelessWindowHint
        super().__init__(parent, flags)
        if embedded:
            self.setParent(parent, Qt.WindowType.Widget)
        self._embedded = embedded
        if not embedded and sys.platform == "win32" and QApplication.platformName() == "windows":
            enable_windows_frame(int(self.winId()))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        if embedded:
            self.setMinimumSize(0, 0)
            self._initial_show = False
            if QApplication.platformName() == "offscreen":
                self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        else:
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
        self._thumbnail_request: tuple[str, int, tuple] | None = None
        self._thumbnail_key: tuple | None = None
        self._waiting_for_thumbnail = False
        self._waiting_for_import = False
        self._page: QWebEnginePage | None = None
        self._view: QWebEngineView | None = None
        self._document = document
        self._store = store or CanvasDocumentStore()
        self._catalog_path = CATALOG_PATH
        self._llm_gateway = llm_gateway
        self._selected_elements: list[dict] = []
        self._ai_worker: AgentThread | None = None
        self._ai_request_cancelled = False
        self._manual_canvas_edit_locked = False
        self._locked_canvas_transaction: str | None = None
        self._pending_ai_application: tuple[CanvasCommand, int] | None = None
        self._pending_layout = False
        self._canvas_command_requested.connect(self._dispatch_canvas_command, Qt.ConnectionType.QueuedConnection)
        self._command_timer = QTimer(self)
        self._command_timer.setSingleShot(True)
        self._command_timer.timeout.connect(self._canvas_command_timed_out)
        self.setWindowTitle(document.title if document else t("canvas.title"))
        self._title_bar = CanvasTitleBar(
            self,
            native_frame=sys.platform == "win32" and not embedded,
            embedded=embedded,
        )
        if not embedded:
            self.setMenuWidget(self._title_bar)
        if embedded:
            self._back_action = self._title_bar.add_file_action(
                t("canvas.library.back"), self._request_back_to_library, icon=FluentIcon.RETURN
            )
            self._back_action.setEnabled(True)
        self._import_action = self._title_bar.add_file_action(
            t("canvas.action.open" if embedded else "canvas.action.import"), self._import_drawnix, icon=FluentIcon.FOLDER
        )
        self._export_action = self._title_bar.add_file_action(
            t("canvas.action.saveAs" if embedded else "canvas.action.export"), self._export_drawnix, icon=FluentIcon.SAVE_AS
        )
        self._nemo_export_action = self._title_bar.add_file_action(
            t("canvas.action.exportNemo"), self._export_nemo_drawnix, icon=FluentIcon.SAVE_COPY
        )
        if not embedded:
            self._png_export_action = self._title_bar.add_file_action(
                t("canvas.action.exportPng"), self._request_png_export, icon=FluentIcon.IMAGE_EXPORT
            )
        self._layout_action = QAction(t("canvas.ai.layoutAction"), self)
        self._layout_action.triggered.connect(self._request_layout)
        self._layout_action.setEnabled(False)
        self._editor_actions = ()
        if embedded:
            self._editor_actions = self._title_bar.add_editor_actions(
                self._show_image_export_menu, self._confirm_clear_canvas, self._request_toolbar_action,
            )
            self._image_export_menu = QMenu(self)
            self._image_export_menu.addAction(t("canvas.action.exportPng"), partial(self._request_image_export, "png"))
            self._image_export_menu.addAction(t("canvas.action.exportSvg"), partial(self._request_image_export, "svg"))
            self._image_export_menu.addSeparator()
            self._transparent_export = self._image_export_menu.addAction(t("canvas.action.exportTransparent"))
            self._transparent_export.setCheckable(True)
        self._editor_history: tuple[bool, bool] | None = None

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
        self._catalog_path = resolved_dist / CATALOG_RELATIVE_PATH
        self._start_web_host(resolved_dist)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        bridge = getattr(self, "_bridge", None)
        if bridge is not None:
            bridge.editorWindowResized.emit()

    def nativeEvent(self, event_type, message):
        if not self._embedded and sys.platform == "win32" and event_type == b"windows_generic_MSG":
            return handle_windows_frame_event(self, getattr(self, "_title_bar", None), message)
        return super().nativeEvent(event_type, message)

    def setVisible(self, visible: bool) -> None:
        if visible and self._initial_show and not self._embedded:
            self._initial_show = False
            if QApplication.platformName() == "windows" and self.isMaximized():
                # Establish the normal bounds on the native frame before maximizing.
                self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMaximized)
                super().setVisible(True)
                self.showMaximized()
                return
        super().setVisible(visible)

    def _restore_geometry(self) -> None:
        if self._embedded:
            return
        encoded = cfg.get(cfg.canvasEditorGeometry)
        try:
            geometry = QByteArray(bytes.fromhex(encoded)) if isinstance(encoded, str) else QByteArray()
        except ValueError:
            geometry = QByteArray()
        if not self.restoreGeometry(geometry):
            self.setWindowState(Qt.WindowState.WindowMaximized)

    def _persist_geometry(self) -> None:
        if self._embedded:
            return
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
        self._bridge.importRequested.connect(self._import_drawnix, Qt.ConnectionType.QueuedConnection)
        self._bridge.importCompleted.connect(self._import_completed)
        self._bridge.errorRaised.connect(self._show_bridge_error)
        self._bridge.documentSaved.connect(self._refresh_thumbnail)
        self._bridge.templateDocumentCreated.connect(self.templateDocumentCreated.emit, Qt.ConnectionType.QueuedConnection)
        self._bridge.thumbnailCompleted.connect(self._save_thumbnail)
        self._channel = QWebChannel(self._page)
        self._channel.registerObject("nativeCanvas", self._bridge)
        self._page.setWebChannel(self._channel)
        self._view = _CanvasWebView(self)
        self._view.setPage(self._page)
        self._view.loadStarted.connect(self._canvas_loading)
        self._view.renderProcessTerminated.connect(self._canvas_loading)
        editor = CanvasEditorSurface(
            self._view, self, responsive=self._embedded,
            header=self._title_bar if self._embedded else None,
        )
        self._editor_surface = editor
        self._ai_panel = editor.panel
        editor.sidebarVisibilityChanged.connect(self.aiVisibilityChanged.emit)
        self.setCentralWidget(editor)
        QShortcut(QKeySequence("Ctrl+Shift+Space"), self, activated=editor.focus_composer)
        self._ai_panel.promptSubmitted.connect(self._submit_canvas_prompt)
        self._ai_panel.cancelRequested.connect(self._cancel_ai_request)
        self._ai_panel.newConversationRequested.connect(self._start_new_canvas_conversation)
        self._bridge.selectionUpdated.connect(self._selection_updated)
        self._bridge.aiApplicationCompleted.connect(self._ai_application_completed)
        self._bridge.rendererChanged.connect(self._update_tool_actions)
        if self._embedded:
            self._bridge.toolbarHistoryChanged.connect(self._editor_history_changed)
        for action in self._title_bar.file_actions:
            action.setEnabled(True)
        self._update_tool_actions()
        toolbar = "&nativeToolbar=1" if self._embedded else ""
        self._view.load(QUrl(f"{origin}/index.html?lang={current_language()}{toolbar}"))
        if self._document is not None:
            for message in self._document.conversation:
                role = message.get("role")
                content = message.get("content")
                if (
                    role in {"user", "assistant"} and isinstance(content, str)
                    and not message.get("tool_calls")
                ):
                    self._ai_panel.append_message(
                        role, content, attachments=message.get("attachments")
                    )

    def is_ai_visible(self) -> bool:
        surface = getattr(self, "_editor_surface", None)
        if surface is None:
            return False
        return surface.is_ai_visible()

    def set_ai_visible(self, visible: bool) -> None:
        surface = getattr(self, "_editor_surface", None)
        if surface is not None:
            surface.set_sidebar_visible(visible)

    def toggle_ai_panel(self) -> None:
        surface = getattr(self, "_editor_surface", None)
        if surface is not None:
            target = not surface.is_ai_visible()
            if target:
                surface.focus_composer()
            else:
                surface.set_sidebar_visible(False)

    def _import_drawnix(self) -> None:
        if not self._can_import():
            return
        filename, _ = QFileDialog.getOpenFileName(
            self,
            t("canvas.dialog.importTitle"),
            "",
            t("canvas.filter.canvasFiles"),
        )
        if not filename or not self._can_import():
            return
        try:
            snapshot = _read_drawnix_file(Path(filename))
            if self._bridge is not None:
                self._reset_ai_selection()
                self._invalidate_pending_request()
                self._bridge.replaceDocument(snapshot)
                self._update_tool_actions()
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError, MemoryError, RecursionError) as exc:
            show_message(
                self,
                t("canvas.error.importTitle"),
                str(exc),
                icon=QMessageBox.Icon.Warning,
            )

    def _can_import(self) -> bool:
        return (
            self._renderer_ready and not self._bridge.import_pending
            and not self._applying_ai_operations and not self._manual_canvas_edit_locked
        )

    def _import_completed(self, error: str) -> None:
        self._update_tool_actions()
        if error:
            self._ai_panel.set_status(error)

    def _export_nemo_drawnix(self) -> None:
        self._export_drawnix(compatible=False)

    def _export_drawnix(self, *, compatible: bool = True) -> None:
        if self._bridge is None:
            return
        extension = ".drawnix" if compatible else NEMO_CANVAS_EXTENSION
        default_name = f"{t('canvas.title')}{extension}"
        filename, _ = QFileDialog.getSaveFileName(
            self,
            t("canvas.dialog.exportTitle" if compatible else "canvas.dialog.exportNemoTitle"),
            default_name,
            t("canvas.filter.drawnix" if compatible else "canvas.filter.nemoCanvas"),
        )
        if not filename:
            return
        path = Path(filename)
        if path.suffix.lower() != extension:
            path = path.with_suffix(extension)
        self._bridge.flush()
        snapshot = self._bridge.currentSnapshot()
        if compatible and any(
            isinstance(element, dict) and any(key in element for key in ("nemoSymbol", "nemoRegion", "nemoRegionTitle"))
            for element in snapshot["elements"]
        ):
            if self._page is None:
                show_message(
                    self,
                    t("canvas.error.exportTitle"),
                    t("canvas.error.snapshotInvalid"),
                    icon=QMessageBox.Icon.Warning,
                )
                return

            page = self._page
            revision = self._bridge.revision

            def save_compatible(elements) -> None:
                if self._page is not page:
                    return
                if self._bridge.revision != revision:
                    show_message(
                        self,
                        t("canvas.error.exportTitle"),
                        t("canvas.error.canvasChangedDuringExport"),
                        icon=QMessageBox.Icon.Warning,
                    )
                    return
                self._save_drawnix_export(path, {**snapshot, "elements": elements})

            self._page.runJavaScript("window.nemoCompatibleElements?.()", save_compatible)
            return
        self._save_drawnix_export(path, snapshot, nemo_native=not compatible)

    def _save_drawnix_export(self, path: Path, snapshot: dict, *, nemo_native: bool = False) -> None:
        try:
            payload = _drawnix_file_payload(snapshot, nemo_native=nemo_native)
            if len(payload.encode("utf-8")) > MAX_DRAWNIX_FILE_BYTES:
                raise ValueError(t("canvas.error.exportTooLarge"))
            _write_text_atomically(path, payload)
        except (OSError, TypeError, ValueError, MemoryError, RecursionError) as exc:
            show_message(
                self,
                t("canvas.error.exportTitle"),
                str(exc),
                icon=QMessageBox.Icon.Warning,
            )

    def _request_png_export(self) -> None:
        if self._bridge is not None:
            self._bridge.exportPngRequested.emit()

    def _show_image_export_menu(self) -> None:
        action = self._editor_actions[0]
        button = next(widget for widget in action.associatedObjects() if isinstance(widget, QToolButton))
        menu = self._image_export_menu
        menu.setStyleSheet(menu_stylesheet(get_current_theme()))
        position = button.mapToGlobal(QPoint(0, button.height() + 2))
        screen = QApplication.screenAt(position) or QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            hint = menu.sizeHint()
            x = min(max(position.x(), available.left()), available.right() - hint.width() + 1)
            y = min(max(position.y(), available.top()), available.bottom() - hint.height() + 1)
            position = QPoint(x, y)
        menu.popup(position)

    def _request_image_export(self, image_format: str) -> None:
        if self._editor_actions[0].isEnabled() and self._renderer_ready:
            self._bridge.imageExportRequested.emit(image_format, self._transparent_export.isChecked())

    def _confirm_clear_canvas(self) -> None:
        clear = self._editor_actions[1]
        if clear.isEnabled() and ask_confirmation(
            self, t("canvas.action.clear"), t("canvas.dialog.clearMessage"),
            confirm_text=t("canvas.action.clear"), destructive=True,
        ) and clear.isEnabled():
            self._request_toolbar_action("clear")

    @property
    def _applying_ai_operations(self) -> bool:
        return self._pending_ai_application is not None

    @property
    def _renderer_ready(self) -> bool:
        return self._bridge is not None and self._bridge.renderer_element_revision is not None

    def _update_tool_actions(self) -> None:
        importing = self._bridge is not None and self._bridge.import_pending
        can_edit = not importing and not self._applying_ai_operations and not self._manual_canvas_edit_locked
        self._import_action.setEnabled(can_edit)
        for action in (self._export_action, self._nemo_export_action):
            action.setEnabled(not self._applying_ai_operations)
        if not self._embedded:
            self._png_export_action.setEnabled(not self._applying_ai_operations)
        has_elements = self._renderer_ready and bool(self._bridge.currentSnapshot()["elements"])
        self._layout_action.setEnabled(
            has_elements and not importing and not self._applying_ai_operations and self._ai_worker is None
        )
        if self._editor_actions:
            export, clear, undo, redo = self._editor_actions
            ready = self._renderer_ready and self._editor_history is not None
            self._title_bar.set_editor_actions_visible(ready)
            can_undo, can_redo = self._editor_history or (False, False)
            export.setEnabled(ready and not self._applying_ai_operations)
            clear.setEnabled(ready and can_edit and has_elements)
            undo.setEnabled(ready and can_edit and can_undo)
            redo.setEnabled(ready and can_edit and can_redo)

    def _editor_history_changed(self, can_undo: bool, can_redo: bool) -> None:
        self._editor_history = (can_undo, can_redo)
        self._update_tool_actions()

    def _request_toolbar_action(self, action: str) -> None:
        if self._renderer_ready:
            self._bridge.toolbarActionRequested.emit(action)

    def _reset_ai_selection(self) -> None:
        self._selected_elements = []

    def _canvas_loading(self) -> None:
        self._editor_history = None
        if self._bridge is not None:
            self._bridge.invalidate_renderer()
        self._reset_ai_selection()
        self._invalidate_pending_request()
        self._update_tool_actions()

    def _invalidate_pending_request(self) -> None:
        if self._ai_worker is not None or self._pending_ai_application is not None:
            self._cancel_ai_request()
            if self._pending_ai_application is not None:
                self._settle_canvas_command(error_result(t("canvas.ai.canvasChanged"), code="stale_revision"))
            self._report_ai_failure(t("canvas.ai.canvasChanged"))

    def _selection_updated(self, elements: list) -> None:
        self._selected_elements = elements

    def _current_ai_state(self, **filters) -> dict:
        return canvas_state(
            self._document.document_id, self._bridge.revision,
            self._bridge.currentSnapshot()["elements"], self._selected_elements, **filters,
        )

    def _submit_canvas_prompt(self, prompt: str) -> None:
        if self._bridge is not None and self._bridge.import_pending:
            return
        if self._ai_worker is not None or self._applying_ai_operations:
            return
        if not isinstance(prompt, str):
            return
        attachments = self._ai_panel.take_pending_attachments()
        prompt = prompt.strip()
        if (not prompt and not attachments) or len(prompt) > MAX_PROMPT:
            if attachments:
                self._ai_panel.add_pending_attachments(attachments)
            self._report_ai_failure(t("canvas.ai.promptLength", maximum=MAX_PROMPT))
            return
        if self._llm_gateway is None:
            if attachments:
                self._ai_panel.add_pending_attachments(attachments)
            self._report_ai_failure(t("canvas.ai.gatewayUnavailable"))
            return
        if not self._renderer_ready or self._document is None:
            if attachments:
                self._ai_panel.add_pending_attachments(attachments)
            self._report_ai_failure(t("canvas.ai.notReady"))
            return
        self._start_canvas_agent(prompt, uuid4().hex, attachments=attachments)

    def _start_new_canvas_conversation(self) -> None:
        if (
            self._document is None
            or self._bridge is None
            or self._ai_worker is not None
            or self._applying_ai_operations
            or self._bridge.import_pending
        ):
            return
        self._ai_panel.hide_new_conversation_confirm()
        self._bridge.clear_conversation()
        self._ai_panel.clear_history()
        self._ai_panel.clear_prompt()
        self._ai_panel.take_pending_attachments()
        self._ai_panel.set_status("")
        self._ai_panel.focus_input()

    def _start_canvas_agent(
        self, prompt: str, transaction_id: str, *, layout_only: bool = False, attachments=None
    ) -> None:
        state = self._current_ai_state()
        if layout_only:
            state["mode"] = "whole_canvas_layout_refinement"
        messages, user_message = model_request(
            self._document.conversation, prompt, state, attachments=attachments or []
        )
        if not self._bridge.extend_conversation([user_message]):
            if attachments:
                self._ai_panel.add_pending_attachments(attachments)
            return
        self._ai_panel.append_message("user", prompt, attachments=attachments)
        if not layout_only:
            self._ai_panel.clear_prompt()
        runtime = CanvasToolRuntime(
            self._canvas_command_requested.emit, transaction_id, layout_only=layout_only, catalog_path=self._catalog_path,
        )
        worker = AgentThread(
            context=AgentContext(llm_gateway=self._llm_gateway, registry=runtime, refresh_tool_definitions=True),
            api_messages=messages, session_id=self._document.document_id, parent=self,
        )
        self._ai_worker = worker
        self._ai_request_cancelled = False
        self._ai_panel.set_running(True)
        self._update_tool_actions()
        worker.text_chunk.connect(self._ai_panel.append_delta)
        worker.new_turn.connect(self._canvas_model_turn_started)
        worker.tool_event.connect(self._canvas_tool_status)
        worker.done.connect(partial(self._complete_canvas_agent, len(messages), runtime))
        worker.finished.connect(partial(self._ai_worker_finished, worker))
        worker.start()

    def _canvas_model_turn_started(self, _turn: int) -> None:
        self._ai_panel.discard_streamed_response()
        self._ai_panel.set_status(t(
            "canvas.ai.manualEditsPaused" if self._manual_canvas_edit_locked else "canvas.ai.working"
        ))

    def _canvas_tool_status(self, _call_id: str, phase: str, payload: dict) -> None:
        if phase == "start" and payload.get("name") == "get_canvas_state":
            self._ai_panel.set_status(t("canvas.ai.reading"))

    def _complete_canvas_agent(self, input_count: int, runtime: CanvasToolRuntime, result: dict) -> None:
        if self._bridge is None:
            return
        messages = result.get("messages", [])[input_count:]
        if messages:
            self._bridge.extend_conversation(messages)
        if self._ai_request_cancelled or result.get("status") == "cancelled":
            self._bridge.mark_last_conversation_turn_cancelled()
            self._ai_panel.discard_streamed_response()
            self._ai_panel.set_status(t(
                "canvas.ai.refinementCancelled" if runtime.refining and not runtime.refinement_applied
                else "canvas.ai.cancelledStatus"
            ))
            return
        write_failed = self._last_canvas_write_failed(messages)
        self._ai_panel.set_status("")
        if result.get("ok"):
            answer = result.get("answer") or ""
            if answer.strip():
                self._ai_panel.append_message("assistant", answer)
            else:
                self._ai_panel.discard_streamed_response()
            if runtime.refining and not runtime.refinement_applied and (
                write_failed or not runtime.refinement_requested
            ):
                self._ai_panel.set_status(t("canvas.ai.refinementFailed"))
            elif write_failed:
                self._ai_panel.set_status(t("canvas.ai.applyFailed"))
            return
        logger.warning("Canvas AgentLoop did not complete: %s", result.get("error"))
        if runtime.refining and not runtime.refinement_applied:
            failure_key = "canvas.ai.refinementFailed"
        elif write_failed:
            failure_key = "canvas.ai.applyFailed"
        else:
            failure_key = "canvas.ai.requestFailed"
        self._report_ai_failure(t(failure_key))

    @staticmethod
    def _last_canvas_write_failed(messages: list[dict]) -> bool:
        writes = {
            call["id"]
            for message in messages if message.get("role") == "assistant"
            for call in message.get("tool_calls", [])
            if call.get("function", {}).get("name") in {"create_diagram", "edit_canvas"}
        }
        for message in reversed(messages):
            if message.get("role") == "tool" and message.get("tool_call_id") in writes:
                try:
                    return json.loads(message["content"]).get("status") == "error"
                except (AttributeError, KeyError, TypeError, ValueError):
                    return False
        return False

    def _report_ai_failure(self, message: str) -> None:
        self._ai_panel.discard_streamed_response()
        self._ai_panel.set_status("")
        if self._bridge is not None:
            self._bridge.appendConversation("assistant", message)
        self._ai_panel.append_message("assistant", message)

    def _ai_worker_finished(self, worker: AgentThread) -> None:
        if self._ai_worker is worker:
            self._ai_worker = None
            self._ai_request_cancelled = False
        worker.deleteLater()
        if not self._applying_ai_operations:
            self._unlock_canvas_edit()
            self._ai_panel.set_running(False)
        self._update_tool_actions()

    def _unlock_canvas_edit(self) -> None:
        if self._locked_canvas_transaction is not None:
            if self._bridge is not None:
                self._bridge.aiEditFinished.emit(self._locked_canvas_transaction)
            self._locked_canvas_transaction = None
        self._manual_canvas_edit_locked = False

    def _cancel_ai_request(self) -> None:
        if self._ai_worker is not None:
            self._ai_request_cancelled = True
            self._ai_worker.cancel()
        if self._pending_ai_application is not None:
            command, _ = self._pending_ai_application
            command.cancel_token.cancel()
            self._bridge.cancelAiOperationsRequested.emit(command.request_id)

    @pyqtSlot(object)
    def _dispatch_canvas_command(self, command: CanvasCommand) -> None:
        operations = command.arguments.get("operations", [])
        operation_types = [
            operation.get("type") for operation in operations
            if isinstance(operation, dict) and isinstance(operation.get("type"), str)
        ]
        logger.info(
            "Canvas UI dispatch trace_id=%s tool_call_id=%s tool=%s request_id=%s "
            "transaction_id=%s base_revision=%s operation_count=%d operation_types=%s renderer_revision=%s",
            command.trace_id, command.tool_call_id, command.name, command.request_id,
            command.transaction_id, command.arguments.get("base_revision"), len(operation_types),
            operation_types,
            self._bridge.renderer_element_revision if self._bridge is not None else None,
        )
        if command.cancel_token.is_cancelled() or monotonic() >= command.deadline:
            command.finish(error_result("Canvas request expired or was cancelled.", ToolFailureKind.TIMEOUT))
            return
        if not self._renderer_ready or self._document is None:
            command.finish(error_result("The canvas is loading."))
            return
        if command.name == "get_canvas_state":
            try:
                state = self._current_ai_state(**command.arguments)
            except ValueError as exc:
                command.finish(error_result(str(exc), ToolFailureKind.PARAM_INVALID, code="stale_revision"))
            else:
                command.finish({"status": "success", "data": {"canvas": state}})
            return
        if self._applying_ai_operations:
            command.finish(error_result("Another canvas write is still being applied."))
            return
        bridge = self._bridge
        if command.arguments["base_revision"] != bridge.revision:
            command.finish(self._stale_canvas_result())
            return
        operations = command.arguments.get("operations")
        if command.name == "create_diagram":
            diagram_format = command.arguments["format"]
            if diagram_format == "library":
                operations = [{
                    "type": "create_library_diagram",
                    "diagram": command.arguments["diagram"],
                    "mode": command.arguments.get("mode", "append"),
                }]
            elif diagram_format == "markdown":
                operations = [{"type": "create_mindmap", "markdown": command.arguments["definition"]}]
            else:
                operations = [{"type": "create_flowchart", "mermaid": command.arguments["definition"]}]
        expected_revision = bridge.renderer_element_revision
        self._pending_ai_application = (command, expected_revision)
        self._locked_canvas_transaction = command.transaction_id
        self._ai_panel.set_applying()
        self._update_tool_actions()
        self._command_timer.start(max(1, int((command.deadline - monotonic()) * 1000)))
        bridge.aiOperationsRequested.emit(json.dumps({
            "protocolVersion": CANVAS_CONTRACT_VERSION,
            "requestId": command.request_id,
            "transactionId": command.transaction_id,
            "expectedElementRevision": expected_revision,
            "lockManualEdits": True,
            "operations": operations,
        }, ensure_ascii=False))

    def _stale_canvas_result(self) -> dict:
        return error_result(
            "The canvas changed. Review the latest state before retrying.",
            ToolFailureKind.PARAM_INVALID, code="stale_revision", canvas=self._current_ai_state(),
        )

    def _canvas_command_timed_out(self) -> None:
        if self._pending_ai_application is None:
            return
        command, _ = self._pending_ai_application
        self._bridge.cancelAiOperationsRequested.emit(command.request_id)
        self._settle_canvas_command(error_result("Canvas operation timed out.", ToolFailureKind.TIMEOUT))

    def _ai_application_completed(self, result: dict) -> None:
        if self._pending_ai_application is None:
            return
        command, expected_revision = self._pending_ai_application
        if result.get("requestId") != command.request_id or result.get("expectedElementRevision") != expected_revision:
            return
        if result["ok"]:
            if result.get("manualEditLocked"):
                self._manual_canvas_edit_locked = True
            try:
                self._bridge.accept_ai_snapshot(result)
            except ValueError as exc:
                self._settle_canvas_command(error_result(str(exc)))
                return
            data = {"canvas": self._current_ai_state()}
            if result.get("insertedIds"):
                data["inserted_ids"] = result["insertedIds"]
            if result.get("diagnostics"):
                data["diagnostics"] = result["diagnostics"]
            payload = {"status": "success", "data": data}
            logger.info(
                "Canvas UI applied trace_id=%s tool_call_id=%s tool=%s request_id=%s "
                "transaction_id=%s renderer_revision=%s",
                command.trace_id, command.tool_call_id, command.name, command.request_id,
                command.transaction_id, result.get("elementRevision"),
            )
            self._settle_canvas_command(payload)
        elif result.get("errorCode") == "stale_revision":
            self._settle_canvas_command(self._stale_canvas_result())
        else:
            logger.warning(
                "Canvas UI apply failed trace_id=%s tool_call_id=%s tool=%s request_id=%s "
                "transaction_id=%s expected_revision=%s current_revision=%s operation_count=%s "
                "failed_operation_index=%s failed_operation_type=%s failed_operation_id=%r error_code=%s",
                command.trace_id, command.tool_call_id, command.name, command.request_id,
                command.transaction_id, command.arguments.get("base_revision"), self._bridge.revision,
                result.get("operationCount"), result.get("failedOperationIndex"),
                result.get("failedOperationType"), result.get("failedOperationId"), result.get("errorCode"),
            )
            self._settle_canvas_command(error_result(
                result["message"][:1000], ToolFailureKind.PARAM_INVALID, code=result.get("errorCode", "invalid_operation"),
                operation_count=result.get("operationCount"),
                failed_operation_index=result.get("failedOperationIndex"),
                failed_operation_type=result.get("failedOperationType"),
                failed_operation_id=result.get("failedOperationId"),
            ))

    def _settle_canvas_command(self, result: dict) -> None:
        command, _ = self._pending_ai_application
        self._pending_ai_application = None
        self._command_timer.stop()
        command.finish(result)
        self._ai_panel.set_running(self._ai_worker is not None)
        if self._manual_canvas_edit_locked and self._ai_worker is not None:
            self._ai_panel.set_status(t("canvas.ai.manualEditsPaused"))
        self._update_tool_actions()
        if self._pending_layout:
            self._pending_layout = False
            if result["status"] != "success":
                if not command.cancel_token.is_cancelled():
                    self._report_ai_failure(t("canvas.ai.layoutFailed"))
            elif self._llm_gateway is not None and not command.cancel_token.is_cancelled():
                self._start_canvas_agent(
                    t("canvas.ai.layoutPrompt"), command.transaction_id, layout_only=True,
                )
            else:
                self._ai_panel.set_status(t("canvas.ai.layoutCompleted"))
        if self._ai_worker is None:
            self._unlock_canvas_edit()
            self._update_tool_actions()

    def _request_layout(self) -> None:
        if not self._layout_action.isEnabled():
            return
        self._pending_layout = True
        self._dispatch_canvas_command(CanvasCommand(
            "layout",
            {"base_revision": self._bridge.revision, "operations": [{"type": "layout", "direction": "RIGHT"}]},
            uuid4().hex, CancellationToken(),
        ))

    def _handle_download(self, download: QWebEngineDownloadRequest) -> None:
        suggested_name = Path(download.suggestedFileName()).name
        extension = Path(suggested_name).suffix.lower()
        options = {
            ".png": ("canvas.dialog.pngTitle", "canvas.filter.png"),
            ".svg": ("canvas.dialog.svgTitle", "canvas.filter.svg"),
            ".drawnix": ("canvas.dialog.exportTitle", "canvas.filter.drawnix"),
            NEMO_CANVAS_EXTENSION: ("canvas.dialog.exportNemoTitle", "canvas.filter.nemoCanvas"),
        }
        if extension not in options:
            download.cancel()
            return
        title, description = options[extension]
        filename, _ = QFileDialog.getSaveFileName(self, t(title), suggested_name, t(description))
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
        show_message(
            self, t("canvas.title"), message, icon=QMessageBox.Icon.Warning
        )

    def _refresh_thumbnail(self) -> None:
        if not self._renderer_ready or self._document is None:
            return
        key = (self._bridge.revision, self._document.theme)
        if key == self._thumbnail_key or (self._thumbnail_request and key == self._thumbnail_request[2]):
            return
        if not self._document.elements:
            self._thumbnail_request = None
            self._thumbnail_key = key
            self._store.discard_thumbnail(self._document.document_id)
            self.thumbnailSaved.emit(self._document.document_id)
            return
        request_id = uuid4().hex
        revision = self._bridge.renderer_element_revision
        self._thumbnail_request = (request_id, revision, key)
        self._bridge.thumbnailRequested.emit(request_id, revision)

    def _save_thumbnail(self, request_id: str, revision: int, data: str) -> None:
        pending = self._thumbnail_request
        if pending is None or pending[:2] != (request_id, revision):
            return
        self._thumbnail_request = None
        if (
            self._document is None or self._bridge is None
            or self._bridge.renderer_element_revision != revision
            or pending[2] != (self._bridge.revision, self._bridge.currentSnapshot()["theme"])
        ):
            return
        png = decode_canvas_thumbnail(data)
        if png is not None and self._store.save_thumbnail(self._document.document_id, png):
            self._thumbnail_key = pending[2]
            self.thumbnailSaved.emit(self._document.document_id)

    def _finish_thumbnail_before_close(self) -> None:
        if self._thumbnail_request is None:
            return
        self._waiting_for_thumbnail = True
        loop = QEventLoop(self)
        timer = QTimer(loop)
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        self._bridge.thumbnailCompleted.connect(loop.quit)
        timer.start(1200)
        try:
            loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        finally:
            self._bridge.thumbnailCompleted.disconnect(loop.quit)
            timer.stop()
            loop.deleteLater()
            self._waiting_for_thumbnail = False

    def _request_back_to_library(self) -> None:
        if self._waiting_for_thumbnail or self._waiting_for_import or self._applying_ai_operations:
            return
        if self._bridge is not None and not self._bridge.flush():
            return
        self._finish_thumbnail_before_close()
        self.backRequested.emit()

    def closeEvent(self, event) -> None:
        if self._waiting_for_thumbnail or self._waiting_for_import:
            event.ignore()
            return
        if self._bridge is not None and self._bridge.import_pending:
            self._waiting_for_import = True
            loop = QEventLoop(self)
            self._bridge.importCompleted.connect(loop.quit)
            try:
                loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            finally:
                self._bridge.importCompleted.disconnect(loop.quit)
                loop.deleteLater()
                self._waiting_for_import = False
        if self._applying_ai_operations:
            self._cancel_ai_request()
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
        self._finish_thumbnail_before_close()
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
