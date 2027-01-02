"""Thread-safe, shared RapidOCR lifecycle with a private worker process.

RapidOCR's native dependencies are large and retain their allocations for the
life of the hosting process.  The default service therefore keeps those
dependencies in a private child process.  Injected factories still use the
in-process path so unit tests and lightweight callers retain the original
engine contract.

The engine loads lazily, reports idle time from readiness or the end of its
last use, and reclaims the cached model (and exits the child process) after
``IDLE_TIMEOUT_SECONDS``.  Later use restarts it on demand.
"""
from __future__ import annotations

import itertools
import logging
import multiprocessing
import sys
import threading
import time
from collections.abc import Callable
from enum import Enum
from multiprocessing.connection import Connection
from typing import Any

from app.content.ocr_worker import run_ocr_worker

logger = logging.getLogger(__name__)

IDLE_TIMEOUT_SECONDS = 300.0


class OcrEngineState(str, Enum):
    UNINITIALIZED = "uninitialized"
    LOADING = "loading"
    READY = "ready"
    FAILED = "failed"


class OcrEngineLoadError(RuntimeError):
    """Raised when the OCR engine cannot be initialized."""


class OcrRecognitionCancelled(RuntimeError):
    """Raised when a staged recognition is cancelled before completion."""


class _StagedConnectionError(Exception):
    """Internal wrapper around an IPC failure during staged streaming."""

    def __init__(self, cause: BaseException):
        super().__init__(str(cause))
        self.cause = cause


class _LoadCancelled(Exception):
    """Internal signal that an in-flight load was invalidated."""


class _OcrWorkerExpired(RuntimeError):
    """Internal signal that the idle worker was reclaimed."""


def format_ocr_error(error: BaseException | str, limit: int = 80) -> str:
    """Return a concise single-line OCR error for visible UI feedback."""
    message = " ".join(str(error).split())
    if not message:
        message = type(error).__name__
    if len(message) > limit:
        message = message[: max(1, limit - 1)] + "…"
    return message


class _ProcessOcrEngine:
    """Callable proxy that keeps the public RapidOCR call shape."""

    def __init__(self, service: "OcrEngineService"):
        self._service = service

    def __call__(self, image: Any):
        try:
            return self._service._recognize(image)
        except _OcrWorkerExpired:
            # The idle timeout may reclaim the worker while a caller still
            # holds an earlier proxy.  Restart transparently on demand.
            self._service.get_engine()
            return self._service._recognize(image)


class OcrEngineService:
    """Own one lazily initialized OCR engine for the whole application."""

    def __init__(
        self,
        factory: Callable[[], Any] | None = None,
        *,
        idle_timeout: float = IDLE_TIMEOUT_SECONDS,
    ):
        self._factory = factory
        self._use_process = factory is None
        self._lock = threading.RLock()
        self._request_lock = threading.Lock()
        self._ready = threading.Event()
        self._engine: Any = None
        self._error: Exception | None = None
        self._thread: threading.Thread | None = None
        self._state = OcrEngineState.UNINITIALIZED
        self._process: multiprocessing.Process | None = None
        self._connection: Connection | None = None
        self._proxy = _ProcessOcrEngine(self)
        self._idle_timeout = max(0.0, float(idle_timeout))
        self._idle_timer: threading.Timer | None = None
        self._idle_generation = 0
        self._active_uses = 0
        self._load_generation = 0
        self._request_ids = itertools.count(1)
        self._closed = False

    @staticmethod
    def _default_factory() -> Any:
        from app.content.ocr_models import create_rapidocr_engine

        return create_rapidocr_engine()

    @property
    def state(self) -> OcrEngineState:
        with self._lock:
            return self._state

    @property
    def is_ready(self) -> bool:
        return self.state is OcrEngineState.READY

    @property
    def idle_timeout(self) -> float:
        return self._idle_timeout

    def warm_async(self) -> bool:
        """Start loading without blocking; return whether a new task started."""
        with self._lock:
            if self._closed:
                return False
            if self._state is OcrEngineState.READY:
                self._schedule_idle_locked()
                return False
            return self._start_locked()

    def get_engine(self, timeout: float | None = None) -> Any:
        """Return the shared engine, waiting for an in-flight initialization."""
        with self._lock:
            if self._closed:
                raise OcrEngineLoadError("OCR 引擎已关闭")
            if self._state is OcrEngineState.READY:
                self._schedule_idle_locked()
                return self._engine
            self._start_locked()
            ready = self._ready

        if not ready.wait(timeout):
            raise TimeoutError("OCR 引擎初始化超时")

        with self._lock:
            if self._state is OcrEngineState.READY and not self._closed:
                self._schedule_idle_locked()
                return self._engine
            error = self._error
        if error is not None:
            raise OcrEngineLoadError(f"OCR 引擎初始化失败: {error}") from error
        raise OcrEngineLoadError("OCR 引擎初始化失败: OCR 引擎未就绪")

    def recognize_staged(
        self,
        image: Any,
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[Any, float]:
        """Recognize one image, streaming staged row events when possible.

        The default private worker emits ``det_done`` and ``partial`` events
        (middle band rows first, then the remaining rows) followed by the
        complete legacy entry list.  Injected in-process factories keep the
        original single-call behavior and return the complete result only.
        """
        if not self._use_process:
            engine = self.get_engine()
            started = time.perf_counter()
            result = engine(image)
            elapsed = time.perf_counter() - started
            if isinstance(result, tuple) and len(result) == 2:
                entries, reported = result
                if isinstance(reported, (int, float)):
                    elapsed = float(reported)
            else:
                entries = result
            if cancel_event is not None and cancel_event.is_set():
                raise OcrRecognitionCancelled()
            return entries, elapsed

        self.get_engine()
        try:
            return self._recognize_staged_process(image, on_event, cancel_event)
        except _OcrWorkerExpired:
            self.get_engine()
            return self._recognize_staged_process(image, on_event, cancel_event)

    def _start_locked(self) -> bool:
        if self._state in (OcrEngineState.LOADING, OcrEngineState.READY):
            return False
        if self._closed:
            return False

        self._cancel_idle_locked()
        self._state = OcrEngineState.LOADING
        self._error = None
        self._ready = threading.Event()
        ready = self._ready
        self._load_generation += 1
        token = self._load_generation
        self._thread = threading.Thread(
            target=self._load,
            args=(token, ready),
            daemon=True,
            name="ocr-engine-loader",
        )
        self._thread.start()
        return True

    def _load(self, token: int, ready: threading.Event) -> None:
        self._lower_thread_priority()
        started = time.perf_counter()
        engine: Any = None
        process: multiprocessing.Process | None = None
        connection: Connection | None = None
        error: Exception | None = None
        cancelled = False
        try:
            if self._use_process:
                engine, process, connection = self._load_process(token)
            else:
                engine = self._factory()
        except _LoadCancelled:
            cancelled = True
        except Exception as exc:
            error = exc

        if not cancelled:
            current = False
            stale = False
            with self._lock:
                if (
                    not self._closed
                    and token == self._load_generation
                    and self._state is OcrEngineState.LOADING
                ):
                    if error is None:
                        self._process = process
                        self._connection = connection
                        self._engine = engine
                        self._error = None
                        self._state = OcrEngineState.READY
                        self._schedule_idle_locked()
                        current = True
                    else:
                        self._process = None
                        self._connection = None
                        self._engine = None
                        self._error = error
                        self._state = OcrEngineState.FAILED
                        current = True
                else:
                    stale = True
            if stale and process is not None:
                self._stop_worker(connection, process)
            elapsed_ms = (time.perf_counter() - started) * 1000
            if current and error is None:
                logger.info(
                    "OCR 引擎就绪，用时 %.0fms%s",
                    elapsed_ms,
                    "（独立进程）" if self._use_process else "",
                )
            elif current and error is not None:
                logger.warning(
                    "OCR 引擎初始化失败，用时 %.0fms: %s",
                    elapsed_ms,
                    error,
                )
        ready.set()

    def _load_process(self, token: int) -> tuple[Any, multiprocessing.Process, Connection]:
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe()
        process = context.Process(target=run_ocr_worker, args=(child,), daemon=True)
        process_started = False
        try:
            process.start()
            process_started = True
            child.close()
            deadline = time.monotonic() + 120.0
            while not parent.poll(0.05):
                with self._lock:
                    if token != self._load_generation or self._closed:
                        raise _LoadCancelled()
                if time.monotonic() >= deadline:
                    raise TimeoutError("OCR 引擎初始化超时")
            event, payload = parent.recv()
            if event == "startup_error":
                raise OcrEngineLoadError(f"OCR 引擎初始化失败: {payload}")
            if event != "ready":
                raise OcrEngineLoadError("OCR 引擎返回了无效的初始化状态")
            with self._lock:
                if token != self._load_generation or self._closed:
                    raise _LoadCancelled()
            return self._proxy, process, parent
        except BaseException:
            if process_started:
                try:
                    child.close()
                except OSError:
                    pass
                self._stop_worker(parent, process)
            else:
                try:
                    parent.close()
                except OSError:
                    pass
                try:
                    child.close()
                except OSError:
                    pass
            raise

    def _recognize(self, image: Any):
        with self._lock:
            if self._closed:
                raise OcrEngineLoadError("OCR 引擎已关闭")
            if self._state is OcrEngineState.UNINITIALIZED:
                raise _OcrWorkerExpired()
            connection = self._connection
            process = self._process
            if self._state is not OcrEngineState.READY or connection is None:
                error = self._error or RuntimeError("OCR 引擎未就绪")
                raise OcrEngineLoadError(str(error)) from error
            if process is not None and not process.is_alive():
                self._state = OcrEngineState.FAILED
                self._error = RuntimeError("OCR worker process exited")
                self._connection = None
                self._process = None
                self._cancel_idle_locked()
                dead = (connection, process)
            else:
                self._begin_use_locked()
                dead = None
        if dead is not None:
            self._stop_worker(*dead)
            raise OcrEngineLoadError("OCR worker process exited")

        try:
            request = self._serialize_request(image)
            with self._request_lock:
                try:
                    connection.send(request)
                    if not connection.poll(120):
                        raise TimeoutError("OCR 处理超时")
                    event, payload = connection.recv()
                except TimeoutError as exc:
                    self._fail_worker(connection, process, exc)
                    raise
                except (EOFError, OSError) as exc:
                    self._fail_worker(connection, process, exc)
                    raise OcrEngineLoadError(f"OCR worker 已退出: {exc}") from exc
            if event == "request_error":
                raise OcrEngineLoadError(f"OCR 处理失败: {payload}")
            if event != "result":
                raise OcrEngineLoadError("OCR worker 返回了无效的处理状态")
            return payload
        finally:
            with self._lock:
                self._end_use_locked()

    def _recognize_staged_process(
        self,
        image: Any,
        on_event: Callable[[dict[str, Any]], None] | None,
        cancel_event: threading.Event | None,
    ) -> tuple[Any, float]:
        with self._lock:
            if self._closed:
                raise OcrEngineLoadError("OCR 引擎已关闭")
            if self._state is OcrEngineState.UNINITIALIZED:
                raise _OcrWorkerExpired()
            connection = self._connection
            process = self._process
            if self._state is not OcrEngineState.READY or connection is None:
                error = self._error or RuntimeError("OCR 引擎未就绪")
                raise OcrEngineLoadError(str(error)) from error
            if process is not None and not process.is_alive():
                self._state = OcrEngineState.FAILED
                self._error = RuntimeError("OCR worker process exited")
                self._connection = None
                self._process = None
                self._cancel_idle_locked()
                dead = (connection, process)
            else:
                self._begin_use_locked()
                dead = None
        if dead is not None:
            self._stop_worker(*dead)
            raise OcrEngineLoadError("OCR worker process exited")

        try:
            request = self._serialize_request(image)
            if request.get("kind") != "array":
                raise TypeError("分阶段 OCR 仅支持图像数组")
            request_id = next(self._request_ids)
            request["staged"] = True
            request["request_id"] = request_id

            with self._request_lock:
                if cancel_event is not None and cancel_event.is_set():
                    raise OcrRecognitionCancelled()
                try:
                    connection.send(request)
                except (EOFError, OSError) as exc:
                    self._fail_worker(connection, process, RuntimeError(str(exc)))
                    raise OcrEngineLoadError(f"OCR worker 已退出: {exc}") from exc
                try:
                    deadline = time.monotonic() + 120.0
                    cancel_sent = False
                    while True:
                        if (
                            cancel_event is not None
                            and cancel_event.is_set()
                            and not cancel_sent
                        ):
                            try:
                                connection.send({
                                    "type": "cancel",
                                    "request_id": request_id,
                                })
                            except (EOFError, OSError):
                                pass
                            cancel_sent = True
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("OCR 处理超时")
                        if not connection.poll(min(0.05, remaining)):
                            continue
                        try:
                            event, payload = connection.recv()
                        except (EOFError, OSError) as exc:
                            raise _StagedConnectionError(exc) from exc
                        if event == "event":
                            if (
                                isinstance(payload, dict)
                                and payload.get("request_id") == request_id
                                and on_event is not None
                                and not (
                                    cancel_event is not None
                                    and cancel_event.is_set()
                                )
                            ):
                                try:
                                    on_event(payload)
                                except Exception:
                                    logger.debug("OCR 分阶段回调失败", exc_info=True)
                            continue
                        if event == "request_error":
                            raise OcrEngineLoadError(f"OCR 处理失败: {payload}")
                        if event == "result":
                            if cancel_event is not None and cancel_event.is_set():
                                raise OcrRecognitionCancelled()
                            if isinstance(payload, tuple) and len(payload) == 2:
                                return payload[0], float(payload[1])
                            raise OcrEngineLoadError("OCR worker 返回了无效的处理状态")
                        raise OcrEngineLoadError("OCR worker 返回了无效的处理状态")
                except TimeoutError as exc:
                    self._fail_worker(connection, process, exc)
                    raise
                except _StagedConnectionError as exc:
                    self._fail_worker(connection, process, RuntimeError(str(exc.cause)))
                    raise OcrEngineLoadError(
                        f"OCR worker 已退出: {exc.cause}"
                    ) from exc.cause
        finally:
            with self._lock:
                self._end_use_locked()

    def _fail_worker(
        self,
        connection: Connection,
        process: multiprocessing.Process | None,
        error: Exception,
    ) -> None:
        with self._lock:
            owns = self._connection is connection
            if owns:
                self._connection = None
                self._process = None
                if not self._closed:
                    self._state = OcrEngineState.FAILED
                    self._error = error
                    self._cancel_idle_locked()
        if owns:
            self._stop_worker(connection, process)

    def _begin_use_locked(self) -> None:
        self._active_uses += 1
        self._cancel_idle_locked()

    def _end_use_locked(self) -> None:
        if self._active_uses > 0:
            self._active_uses -= 1
        if self._active_uses == 0 and self._state is OcrEngineState.READY:
            self._schedule_idle_locked()

    def _cancel_idle_locked(self) -> None:
        self._idle_generation += 1
        timer = self._idle_timer
        self._idle_timer = None
        if timer is not None:
            timer.cancel()

    def _schedule_idle_locked(self) -> None:
        if self._idle_timeout <= 0 or self._state is not OcrEngineState.READY:
            self._cancel_idle_locked()
            return
        self._cancel_idle_locked()
        generation = self._idle_generation
        timer = threading.Timer(
            self._idle_timeout, self._on_idle_timeout, args=(generation,)
        )
        timer.daemon = True
        timer.name = "ocr-idle-reclaim"
        self._idle_timer = timer
        timer.start()

    def _on_idle_timeout(self, generation: int) -> None:
        reclaimed = False
        with self._lock:
            if generation != self._idle_generation:
                return
            if self._state is not OcrEngineState.READY or self._closed:
                return
            if self._active_uses != 0:
                return
            self._idle_timer = None
            self._idle_generation += 1
            process = self._process
            connection = self._connection
            self._process = None
            self._connection = None
            self._engine = None
            self._error = None
            self._state = OcrEngineState.UNINITIALIZED
            self._ready.clear()
            if self._use_process:
                # Stopping under the service lock prevents a concurrent
                # shutdown/new use from racing the old worker's teardown.
                self._stop_worker(connection, process)
            reclaimed = True
        if reclaimed:
            logger.info(
                "OCR 引擎空闲 %.0f 秒，已回收%s",
                self._idle_timeout,
                "并退出独立进程" if self._use_process else "",
            )

    @staticmethod
    def _serialize_request(image: Any) -> dict[str, Any]:
        if isinstance(image, str):
            return {"kind": "path", "value": image}

        if not hasattr(image, "tobytes") or not hasattr(image, "shape"):
            raise TypeError("OCR 输入必须是图片路径或 NumPy 数组")
        return {
            "kind": "array",
            "data": image.tobytes(),
            "dtype": str(image.dtype),
            "shape": tuple(image.shape),
        }

    @staticmethod
    def _stop_worker(
        connection: Connection | None,
        process: multiprocessing.Process | None,
    ) -> None:
        if connection is not None:
            try:
                connection.send(None)
            except (EOFError, OSError):
                pass
            try:
                connection.close()
            except OSError:
                pass
        if process is not None:
            try:
                process.join(timeout=2)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=2)
            except (AssertionError, ValueError):
                pass

    def shutdown(self) -> None:
        """Stop the private worker, cancel pending work, and close the service."""
        with self._lock:
            self._closed = True
            self._load_generation += 1
            self._cancel_idle_locked()
            loading = self._state is OcrEngineState.LOADING
            loader = self._thread if loading else None
            self._error = RuntimeError("OCR 引擎已关闭")
            self._state = OcrEngineState.UNINITIALIZED
            previous_ready = self._ready
            self._ready = threading.Event()
            if loading:
                self._engine = None
                process = None
                connection = None
            else:
                process = self._process
                connection = self._connection
                self._process = None
                self._connection = None
                self._engine = None
            previous_ready.set()
        if loader is not None and self._use_process:
            loader.join(timeout=6.0)
        if connection is not None or process is not None:
            self._stop_worker(connection, process)
        logger.info("OCR 引擎已关闭")

    @staticmethod
    def _lower_thread_priority() -> None:
        """Keep model initialization from competing with the UI thread."""
        if sys.platform != "win32":
            return
        try:
            import ctypes

            # THREAD_PRIORITY_BELOW_NORMAL = -1
            ctypes.windll.kernel32.SetThreadPriority(
                ctypes.windll.kernel32.GetCurrentThread(),
                -1,
            )
        except Exception:
            logger.debug("无法降低 OCR 初始化线程优先级", exc_info=True)


_shared_service: OcrEngineService | None = None
_shared_service_lock = threading.Lock()


def get_shared_ocr_engine_service() -> OcrEngineService:
    """Return the process-wide OCR engine service."""
    global _shared_service
    with _shared_service_lock:
        if _shared_service is None:
            _shared_service = OcrEngineService()
        return _shared_service
