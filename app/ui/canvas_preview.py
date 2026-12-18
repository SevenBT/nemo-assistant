"""Read-only Drawnix previews for the canvas library."""

from __future__ import annotations

from functools import partial
from http.server import ThreadingHTTPServer
import json
import logging
from pathlib import Path
from threading import Thread

from PyQt6.QtCore import QObject, Qt, QTimer, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QPalette
from PyQt6.QtWebChannel import QWebChannel
from PyQt6.QtWebEngineCore import QWebEngineProfile, QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QLabel, QStackedLayout, QWidget

from app.i18n import current_language, t
from app.storage.canvas_store import CanvasDocument
from app.ui.canvas_window import (
    _BoundedHandler,
    _CanvasRequestInterceptor,
    _LocalPage,
    _validate_snapshot,
    resolve_drawnix_dist,
)

logger = logging.getLogger(__name__)


class _PreviewBridge(QObject):
    connected = pyqtSignal()
    completed = pyqtSignal(int, bool)
    snapshotChanged = pyqtSignal(int, str)

    @pyqtSlot()
    def ready(self) -> None:
        self.connected.emit()

    @pyqtSlot(int, bool)
    def rendered(self, revision: int, ok: bool) -> None:
        self.completed.emit(revision, ok)


class _PreviewPage(_LocalPage):
    def __init__(self, profile: QWebEngineProfile, entry: QUrl, parent: QObject):
        super().__init__(profile, entry, parent)
        self._entry = entry

    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        return is_main_frame and url == self._entry


def _stop_server(server: ThreadingHTTPServer, thread: Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=1)


class CanvasPreview(QWidget):
    def __init__(self, parent: QWidget | None = None, *, dist_dir: Path | str | None = None):
        super().__init__(parent)
        self._dist_dir = dist_dir
        self._revision = 0
        self._document_id: str | None = None
        self._payload = ""
        self._rendered = False
        self._connected = False
        self._view: QWebEngineView | None = None
        self._channel: QWebChannel | None = None
        self._bridge: _PreviewBridge | None = None
        self._stop_host = None

        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)
        self._stack.setStackingMode(QStackedLayout.StackingMode.StackAll)
        self._status = QLabel(self)
        self._status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._status.setWordWrap(True)
        self._status.setBackgroundRole(QPalette.ColorRole.Window)
        self._status.setForegroundRole(QPalette.ColorRole.WindowText)
        self._status.setAutoFillBackground(True)
        self._stack.addWidget(self._status)

        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(15_000)
        self._timeout.timeout.connect(self._show_unavailable)
        self._show_status("noSelection")

    def set_document(self, document: CanvasDocument | None) -> None:
        if document is None or not document.elements:
            self._set_snapshot(document.document_id if document else None, "")
            self._show_status("noSelection" if document is None else "empty")
            self._send_snapshot()
            return

        try:
            snapshot = _validate_snapshot(
                {"elements": document.elements, "viewport": None, "theme": document.theme}
            )
            payload = json.dumps(snapshot, ensure_ascii=True, allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            logger.warning("Could not serialize the canvas preview")
            self._set_snapshot(document.document_id, "")
            self._show_unavailable()
            self._send_snapshot()
            return

        if (
            document.document_id == self._document_id
            and payload == self._payload
            and (self._rendered or self._timeout.isActive())
        ):
            return
        self._set_snapshot(document.document_id, payload)
        if self._view is None:
            dist = resolve_drawnix_dist(self._dist_dir)
            if dist is None:
                self._show_unavailable()
                return
            try:
                self._start_host(dist)
            except OSError:
                logger.exception("Could not start the canvas preview")
                self._show_unavailable()
                return
        self._show_status("loading")
        self._timeout.start()
        self._send_snapshot()

    def _set_snapshot(self, document_id: str | None, payload: str) -> None:
        self._revision += 1
        self._document_id = document_id
        self._payload = payload
        self._rendered = False
        self._timeout.stop()

    def _start_host(self, dist: Path) -> None:
        handler = partial(_BoundedHandler, directory=str(dist))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self._stop_host = partial(_stop_server, server, thread)
        self.destroyed.connect(self._stop_host)
        origin = QUrl(f"http://127.0.0.1:{server.server_port}")
        entry = QUrl(f"{origin.toString()}/index.html?mode=preview&lang={current_language()}")

        view = QWebEngineView(self)
        view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        view.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        view.setAcceptDrops(False)
        profile = QWebEngineProfile(view)
        profile.downloadRequested.connect(lambda download: download.cancel())
        interceptor = _CanvasRequestInterceptor(origin, profile)
        profile.setUrlRequestInterceptor(interceptor)
        page = _PreviewPage(profile, entry, profile)
        for setting in (
            QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows,
            QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard,
            QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls,
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls,
        ):
            page.settings().setAttribute(setting, False)
        view.setPage(page)
        channel = QWebChannel(page)
        bridge = _PreviewBridge(channel)
        bridge.connected.connect(self._web_ready)
        bridge.completed.connect(self._snapshot_rendered)
        channel.registerObject("nativePreview", bridge)
        page.setWebChannel(channel)

        self._view = view
        self._channel = channel
        self._bridge = bridge
        self._stack.addWidget(view)
        view.loadStarted.connect(self._web_loading)
        view.loadFinished.connect(self._web_loaded)
        view.renderProcessTerminated.connect(self._web_terminated)
        view.load(entry)

    def _web_loading(self) -> None:
        self._connected = False

    def _web_loaded(self, ok: bool) -> None:
        if not ok:
            self._web_terminated()

    def _web_terminated(self, *_args) -> None:
        had_snapshot = bool(self._payload)
        self.shutdown()
        if had_snapshot:
            self._show_unavailable()

    def _web_ready(self) -> None:
        self._connected = True
        self._send_snapshot()

    def _send_snapshot(self) -> None:
        if self._bridge is not None and self._connected:
            self._bridge.snapshotChanged.emit(self._revision, self._payload)

    def _snapshot_rendered(self, revision: int, ok: bool) -> None:
        if revision != self._revision or not self._payload:
            return
        self._timeout.stop()
        if ok and self._view is not None:
            self._rendered = True
            self._stack.setCurrentWidget(self._view)
            self._status.hide()
        else:
            self._show_unavailable()

    def _show_unavailable(self) -> None:
        self._rendered = False
        self._timeout.stop()
        self._show_status("unavailable")

    def _show_status(self, state: str) -> None:
        self._status.setText(t(f"canvas.preview.{state}"))
        self._status.show()
        self._stack.setCurrentWidget(self._status)

    def shutdown(self) -> None:
        """Release the local preview host and invalidate callbacks in flight."""
        self._set_snapshot(None, "")
        self._connected = False
        if self._view is not None:
            view, self._view = self._view, None
            self._channel = None
            self._bridge = None
            view.loadStarted.disconnect(self._web_loading)
            view.loadFinished.disconnect(self._web_loaded)
            view.renderProcessTerminated.disconnect(self._web_terminated)
            view.stop()
            view.page().deleteLater()
            self._stack.removeWidget(view)
            view.hide()
            view.deleteLater()
        if self._stop_host is not None:
            self.destroyed.disconnect(self._stop_host)
            self._stop_host()
            self._stop_host = None
