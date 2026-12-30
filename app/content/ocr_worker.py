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


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def run_ocr_worker(connection: Connection) -> None:
    """Load RapidOCR once and serve serialized requests until shutdown."""
    try:
        from rapidocr_onnxruntime import RapidOCR

        engine = RapidOCR()
        connection.send(("ready", None))
    except BaseException as exc:
        try:
            connection.send(("startup_error", _error_text(exc)))
        finally:
            connection.close()
        return

    try:
        while True:
            request = connection.recv()
            if request is None:
                return

            try:
                started = time.perf_counter()
                kind = request.get("kind")
                if kind == "path":
                    result = engine(request["value"])
                elif kind == "array":
                    import numpy as np

                    array = np.frombuffer(
                        request["data"],
                        dtype=np.dtype(request["dtype"]),
                    ).reshape(tuple(request["shape"]))
                    result = engine(array)
                else:
                    raise ValueError("未知的 OCR 请求类型")
                connection.send(("result", (result, time.perf_counter() - started)))
            except BaseException as exc:
                connection.send(("request_error", _error_text(exc)))
    except (EOFError, OSError):
        return
    finally:
        connection.close()
