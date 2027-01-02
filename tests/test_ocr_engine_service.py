"""Tests for the shared, single-flight OCR engine lifecycle."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from app.content.file_parser import FileParser
from app.content.ocr_engine import (
    IDLE_TIMEOUT_SECONDS,
    OcrEngineLoadError,
    OcrEngineService,
    format_ocr_error,
)
from app.content.ocr_worker import _ocr_entries
from app.ui.screenshot_overlay import ScreenshotOverlay


def _wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not met before timeout")


class _SuccessfulService:
    def __init__(self, engine):
        self.engine = engine

    def get_engine(self):
        return self.engine


class _FakeEngine:
    def __call__(self, _image):
        return [[[[0, 0], [10, 0], [10, 10], [0, 10]], "识别结果", 0.99]], 0.01


class _EmptyEngine:
    def __call__(self, _image):
        return None, None


def test_file_parser_distinguishes_ocr_text_from_empty_result():
    parser = FileParser(ocr_engine_service=_SuccessfulService(_FakeEngine()))
    assert parser._parse_image("dummy.png") == "识别结果"

    empty = FileParser(ocr_engine_service=_SuccessfulService(_EmptyEngine()))
    assert empty._parse_image("blank.png") == "[图片未识别到文字]"


def test_ocr_worker_unwraps_rapidocr_entries_and_timing():
    entries = [[[[0, 0], [10, 0], [10, 10], [0, 10]], "文字", 0.99]]
    assert _ocr_entries((entries, [0.1, 0.2, 0.3])) is entries
    assert _ocr_entries((None, None)) is None
    assert _ocr_entries(entries) is entries


def test_format_ocr_error_is_single_line_and_concise():
    assert format_ocr_error(RuntimeError(" first\n  second ")) == "first second"
    long_error = format_ocr_error(RuntimeError("x" * 200))
    assert len(long_error) == 80
    assert long_error.endswith("…")
    assert format_ocr_error(RuntimeError()) == "RuntimeError"


def test_concurrent_get_engine_initializes_only_once():
    calls = 0
    calls_lock = threading.Lock()
    release_factory = threading.Event()
    factory_started = threading.Event()
    engine = object()

    def factory():
        nonlocal calls
        with calls_lock:
            calls += 1
        factory_started.set()
        assert release_factory.wait(2)
        return engine

    service = OcrEngineService(factory=factory)
    assert service.warm_async() is True
    assert factory_started.wait(1)
    assert service.warm_async() is False

    results = []
    threads = [
        threading.Thread(target=lambda: results.append(service.get_engine(2)))
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    release_factory.set()
    for thread in threads:
        thread.join(timeout=2)

    assert calls == 1
    assert results == [engine] * 4
    assert service.is_ready


def test_failed_warmup_retries_on_next_request():
    engine = object()
    attempts = 0

    def factory():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("first load failed")
        return engine

    service = OcrEngineService(factory=factory)
    assert service.warm_async() is True
    _wait_until(lambda: service.state.value == "failed")

    assert service.get_engine(timeout=2) is engine
    assert attempts == 2
    assert service.is_ready


def test_file_parser_uses_injected_shared_engine():
    engine = object()
    parser = FileParser(ocr_engine_service=_SuccessfulService(engine))

    assert parser.ocr_engine is engine


def test_screenshot_ocr_consumes_shared_engine():
    overlay = SimpleNamespace(
        _ocr_engine_service=_SuccessfulService(_FakeEngine())
    )

    assert "识别结果" in ScreenshotOverlay._run_ocr_from_array(overlay, object())


def test_timeout_does_not_duplicate_loading_task():
    release_factory = threading.Event()
    calls = 0

    def factory():
        nonlocal calls
        calls += 1
        release_factory.wait(2)
        return object()

    service = OcrEngineService(factory=factory)
    assert service.warm_async() is True

    with pytest.raises(TimeoutError):
        service.get_engine(timeout=0.01)

    assert service.warm_async() is False
    release_factory.set()
    _wait_until(lambda: service.is_ready)
    assert calls == 1


def test_default_idle_timeout_is_five_minutes():
    assert IDLE_TIMEOUT_SECONDS == 300.0
    assert OcrEngineService().idle_timeout == 300.0


def test_idle_reclaims_engine_and_reloads_on_demand():
    attempts = 0

    def factory():
        nonlocal attempts
        attempts += 1
        return object()

    service = OcrEngineService(factory=factory, idle_timeout=0.15)
    try:
        assert service.warm_async() is True
        _wait_until(lambda: service.is_ready)
        first = service.get_engine(timeout=2)
        assert attempts == 1

        _wait_until(
            lambda: service.state.value == "uninitialized", timeout=2.0
        )
        assert service._engine is None
        assert attempts == 1

        second = service.get_engine(timeout=2)
        assert second is not first
        assert attempts == 2
        assert service.is_ready
    finally:
        service.shutdown()


def test_idle_timer_resets_on_use_and_ignores_stale_generation():
    service = OcrEngineService(factory=lambda: object(), idle_timeout=0.4)
    try:
        service.warm_async()
        _wait_until(lambda: service.is_ready)
        stale_generation = service._idle_generation
        time.sleep(0.2)
        assert service.is_ready

        service.get_engine(timeout=2)
        service._on_idle_timeout(stale_generation)
        assert service.is_ready

        time.sleep(0.12)
        assert service.is_ready
        _wait_until(
            lambda: service.state.value == "uninitialized", timeout=2.0
        )
        assert service.state.value == "uninitialized"
    finally:
        service.shutdown()


def test_shutdown_cancels_idle_timer_and_rejects_restart():
    attempts = 0

    def factory():
        nonlocal attempts
        attempts += 1
        return object()

    service = OcrEngineService(factory=factory, idle_timeout=0.05)
    service.warm_async()
    _wait_until(lambda: service.is_ready)
    service.shutdown()
    time.sleep(0.12)
    assert service.state.value == "uninitialized"
    assert service.warm_async() is False
    with pytest.raises(OcrEngineLoadError):
        service.get_engine(timeout=0.1)
    assert attempts == 1


def test_shutdown_during_load_discards_late_result():
    started = threading.Event()
    release = threading.Event()

    def factory():
        started.set()
        release.wait(2)
        return object()

    service = OcrEngineService(factory=factory, idle_timeout=1.0)
    assert service.warm_async() is True
    assert started.wait(1)
    service.shutdown()
    release.set()
    deadline = time.monotonic() + 2
    while service._thread is not None and service._thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert service.state.value == "uninitialized"
    assert service._engine is None
    assert service.warm_async() is False
