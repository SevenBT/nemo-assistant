"""Run the bundled diagram converter on the Qt GUI thread."""

from __future__ import annotations

from concurrent.futures import Future
from functools import partial
from http.server import ThreadingHTTPServer
import json
from threading import Thread
from time import monotonic

from PyQt6.QtCore import QObject, QTimer, QUrl, pyqtSignal, pyqtSlot

from app.canvas.chat_creation import ConvertedCanvas
from app.i18n import t
from app.storage.canvas_store import MAX_THUMBNAIL_BYTES, decode_canvas_thumbnail

_MAX_CONVERSION_CHARS = 8_000_000 + (MAX_THUMBNAIL_BYTES + 2) // 3 * 4 + 256


class CanvasConversionHost(QObject):
    _requested = pyqtSignal(object, str, str)

    def __init__(self, parent=None, *, dist_dir=None):
        super().__init__(parent)
        self._dist_dir = dist_dir
        self._request = None
        self._page = None
        self._profile = None
        self._server = None
        self._thread = None
        self._closed = False
        self._requested.connect(self._start)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(50)
        self._poll_timer.timeout.connect(self._poll)

    def convert(self, kind, source, cancel_token):
        future = Future()
        self._requested.emit(future, kind, source)
        deadline = monotonic() + 20
        while True:
            if cancel_token and cancel_token.is_cancelled():
                future.cancel()
                raise RuntimeError(t("canvas.chat.cancelled"))
            if monotonic() >= deadline:
                future.cancel()
                raise TimeoutError()
            try:
                return future.result(timeout=0.05)
            except TimeoutError:
                if future.done():
                    raise

    @pyqtSlot(object, str, str)
    def _start(self, future, kind, source):
        if future.cancelled():
            return
        if self._closed or self._request is not None:
            if future.set_running_or_notify_cancel():
                future.set_exception(RuntimeError(t("canvas.chat.converterBusy")))
            return
        from PyQt6.QtWebEngineCore import QWebEngineProfile, QWebEngineSettings
        from app.ui.canvas_window import (
            _BoundedHandler, _CanvasRequestInterceptor, _LocalPage, resolve_drawnix_dist,
        )

        dist = resolve_drawnix_dist(self._dist_dir)
        if dist is None:
            if future.set_running_or_notify_cancel():
                future.set_exception(RuntimeError(t("canvas.chat.converterUnavailable")))
            return
        self._request = future
        try:
            handler = partial(_BoundedHandler, directory=str(dist))
            self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            self._thread = Thread(
                target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True,
            )
            self._thread.start()
            origin = QUrl(f"http://127.0.0.1:{self._server.server_port}")
            self._profile = QWebEngineProfile(self)
            self._profile.setUrlRequestInterceptor(_CanvasRequestInterceptor(origin, self._profile))
            self._profile.downloadRequested.connect(lambda download: download.cancel())
            page = self._page = _LocalPage(self._profile, origin, self._profile)
            for setting in (
                QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows,
                QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard,
                QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls,
                QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls,
            ):
                page.settings().setAttribute(setting, False)
            page.loadFinished.connect(lambda ok: self._loaded(future, ok, kind, source))
            page.renderProcessTerminated.connect(lambda *_: self._failed(future))
            self._poll_timer.start()
            self._reading = False
            self._loaded_page = False
            page.load(QUrl(f"{origin.toString()}/index.html?mode=generate"))
        except (OSError, RuntimeError):
            self._failed(future)

    def _loaded(self, future, ok, kind, source):
        if future is not self._request or future.cancelled():
            return
        if not ok:
            self._failed(future)
            return
        args = json.dumps([kind, source], ensure_ascii=True)
        self._page.runJavaScript(
            """
            window.nemoConversionResult = null;
            Promise.resolve().then(() => window.nemoConvertDiagram(...%s)).then(
                result => { window.nemoConversionResult = JSON.stringify(result); }
            ).catch(error => {
                window.nemoConversionResult = JSON.stringify({
                    error: String(error?.message || error).slice(0, 500)
                });
            });
            """ % args,
        )
        self._loaded_page = True

    def _poll(self):
        future = self._request
        if future is None:
            return
        if future.cancelled():
            self._release()
        elif self._loaded_page and not self._reading:
            self._reading = True
            self._page.runJavaScript("window.nemoConversionResult", lambda value: self._read(future, value))

    def _read(self, future, value):
        if future is not self._request or future.cancelled():
            return
        self._reading = False
        if value is None:
            return
        from app.ui.canvas_window import _validate_snapshot

        try:
            if not isinstance(value, str) or len(value) > _MAX_CONVERSION_CHARS:
                raise ValueError(t("canvas.chat.invalidDefinition"))
            data = json.loads(value)
            if "error" in data:
                raise ValueError(data["error"])
            snapshot = _validate_snapshot({"elements": data["elements"], "viewport": None, "theme": None})
            elements = snapshot["elements"]
            if not elements:
                raise ValueError(t("canvas.chat.invalidDefinition"))
        except (KeyError, TypeError, ValueError, RecursionError) as exc:
            self._finish(future, error=ValueError(str(exc)))
            return
        converted = ConvertedCanvas(elements, decode_canvas_thumbnail(data.get("thumbnail")))
        self._finish(future, converted=converted)

    def _failed(self, future):
        self._finish(future, error=RuntimeError(t("canvas.chat.converterUnavailable")))

    def _finish(self, future, *, converted=None, error=None):
        if future is not self._request:
            return
        if future.set_running_or_notify_cancel():
            if error is None:
                future.set_result(converted)
            else:
                future.set_exception(error)
        self._release()

    def _release(self):
        self._request = None
        self._poll_timer.stop()
        if self._page is not None:
            self._page.deleteLater()
            self._page = None
        if self._profile is not None:
            self._profile.deleteLater()
            self._profile = None
        if self._server is not None:
            if self._thread and self._thread.is_alive():
                self._server.shutdown()
            self._server.server_close()
            if self._thread is not None:
                self._thread.join(timeout=1)
            self._server = None
            self._thread = None

    def shutdown(self):
        self._closed = True
        if self._request is not None:
            self._request.cancel()
        self._release()
