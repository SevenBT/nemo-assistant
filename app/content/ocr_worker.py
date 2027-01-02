"""Small private worker used to keep RapidOCR out of the desktop process.

The worker only accepts two application-defined payloads.  It has no socket,
shell, or user-script surface.  A process boundary is used because ONNX
Runtime, OpenCV, and OpenBLAS do not reliably return their native allocations
to Python after the model has been loaded.
"""
from __future__ import annotations

import time
from multiprocessing.connection import Connection
from typing import Any

from app.content.ocr_staged import run_staged_recognition


class _WorkerClosed(Exception):
    """Signal that the parent closed the worker while a request was active."""


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _ocr_entries(result: Any) -> Any:
    """Extract RapidOCR entries from its ``(entries, elapse)`` return value.

    The IPC contract returned to callers is always ``(entries_or_none, elapsed)``
    where the second item is a scalar number of seconds. RapidOCR itself returns
    an elapse list as its second item; keep that detail inside the worker so the
    parent, UI workers and FileParser all consume the same shape.
    """
    if isinstance(result, tuple) and len(result) == 2:
        return result[0]
    return result


def _legacy_entries(result: Any) -> Any:
    """Convert RapidOCR 3 result objects to the legacy entry list shape.

    RapidOCR 2 returned ``[[box, text, score], ...]`` directly.  RapidOCR 3
    returns a result object with ``boxes``/``txts``/``scores`` (or ``None``
    when nothing was recognized).  The rest of the application keeps consuming
    the legacy list of plain Python values.
    """
    if result is None:
        return None
    if isinstance(result, tuple) and len(result) == 2 and not hasattr(result, "boxes"):
        result = result[0]

    boxes = getattr(result, "boxes", None)
    txts = getattr(result, "txts", None)
    if boxes is not None and txts is not None:
        scores = getattr(result, "scores", None) or ()
        entries = []
        for index, (box, text) in enumerate(zip(boxes, txts)):
            score = scores[index] if index < len(scores) else 0.0
            box_list = (
                box.tolist()
                if hasattr(box, "tolist")
                else [[float(point[0]), float(point[1])] for point in box]
            )
            entries.append([box_list, str(text), float(score)])
        return entries or None

    if isinstance(result, (list, tuple)):
        return result
    if hasattr(result, "boxes"):
        return None
    return result


def _array_from_request(request: dict[str, Any]):
    import numpy as np

    return np.frombuffer(
        request["data"],
        dtype=np.dtype(request["dtype"]),
    ).reshape(tuple(request["shape"]))


def _make_control_checker(connection: Connection, request_id: Any):
    state = {"cancelled": False}

    def check() -> bool:
        if state["cancelled"]:
            return True
        while connection.poll(0):
            try:
                message = connection.recv()
            except (EOFError, OSError) as exc:
                raise _WorkerClosed() from exc
            if message is None:
                raise _WorkerClosed()
            if (
                isinstance(message, dict)
                and message.get("type") == "cancel"
                and message.get("request_id") == request_id
            ):
                state["cancelled"] = True
                return True
        return False

    return check


def run_ocr_worker(connection: Connection) -> None:
    """Load RapidOCR once and serve serialized requests until shutdown."""
    try:
        from app.content.ocr_models import create_rapidocr_engine

        engine = create_rapidocr_engine()
        connection.send(("ready", None))
    except BaseException as exc:
        try:
            connection.send(("startup_error", _error_text(exc)))
        finally:
            try:
                connection.close()
            except OSError:
                pass
        return

    try:
        while True:
            request = connection.recv()
            if request is None:
                return
            if isinstance(request, dict) and request.get("type") == "cancel":
                # A cancel for the previous request can arrive after its
                # result was already sent; drop it and wait for real work.
                continue

            try:
                kind = request.get("kind")
                if request.get("staged"):
                    if kind != "array":
                        raise ValueError("分阶段 OCR 仅支持图像数组")
                    request_id = request.get("request_id")
                    array = _array_from_request(request)

                    def emit(payload: dict) -> None:
                        connection.send(("event", payload))

                    entries, elapsed = run_staged_recognition(
                        engine,
                        array,
                        emit=emit,
                        is_cancelled=_make_control_checker(connection, request_id),
                        request_id=request_id,
                    )
                    connection.send(("result", (entries, elapsed)))
                    continue

                started = time.perf_counter()
                if kind == "path":
                    raw = engine(request["value"])
                elif kind == "array":
                    raw = engine(_array_from_request(request))
                else:
                    raise ValueError("未知的 OCR 请求类型")
                result = _legacy_entries(raw)
                connection.send(("result", (result, time.perf_counter() - started)))
            except _WorkerClosed:
                return
            except (BrokenPipeError, EOFError, OSError):
                return
            except BaseException as exc:
                try:
                    connection.send(("request_error", _error_text(exc)))
                except (BrokenPipeError, EOFError, OSError):
                    return
    except (EOFError, OSError):
        return
    finally:
        try:
            connection.close()
        except OSError:
            pass
