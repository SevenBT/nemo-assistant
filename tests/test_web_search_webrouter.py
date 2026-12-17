"""Offline tests for the opt-in WebRouter web-search backend."""

from __future__ import annotations

import sys
import types
from types import SimpleNamespace
from unittest import mock

from app.tools.web_search import WebSearchTool


def _install_fake_webrouter(monkeypatch, response=None, error=None):
    calls = {"init": [], "search": [], "closed": 0}

    class FakeWebRouter:
        def __init__(self, **kwargs):
            calls["init"].append(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            calls["closed"] += 1
            return False

        def search(self, query, **kwargs):
            calls["search"].append((query, kwargs))
            if error is not None:
                raise error
            return response

    module = types.ModuleType("web_router")
    module.WebRouter = FakeWebRouter
    monkeypatch.setitem(sys.modules, "web_router", module)
    return calls


def _item(title, url, description="", content=None):
    return SimpleNamespace(title=title, url=url, description=description, content=content)


def test_webrouter_is_keyless_and_maps_results(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "must-not-be-read")
    calls = _install_fake_webrouter(
        monkeypatch,
        response=SimpleNamespace(
            results=[
                _item("Example", "https://example.com", "A snippet"),
                _item("", "https://example.com/no-title", "dropped"),
                _item("Relative", "/go/v1/relative", "dropped"),
                _item("Body only", "https://example.com/body", "", "x" * 900),
            ]
        ),
    )

    tool = WebSearchTool(provider="webrouter", api_key="", timeout=5)
    with mock.patch("httpx.post") as post:
        result = tool.execute({"query": "nemo", "count": 5})

    post.assert_not_called()
    assert calls["init"] == [{"use_environment": False}]
    assert calls["search"] == [
        ("nemo", {"max_results": 5, "timeout": 10, "data_apis": False})
    ]
    assert calls["closed"] == 1
    assert result["status"] == "success"
    assert result["data"]["provider"] == "webrouter"
    results = result["data"]["results"]
    assert results[0] == {"title": "Example", "url": "https://example.com", "snippet": "A snippet"}
    assert [r["url"] for r in results] == ["https://example.com", "https://example.com/body"]
    assert len(results[1]["snippet"]) == 500


def test_webrouter_ignores_a_stored_search_key(monkeypatch):
    calls = _install_fake_webrouter(monkeypatch, response=SimpleNamespace(results=[]))

    tool = WebSearchTool(provider="webrouter", api_key="bocha-key", timeout=5)
    result = tool.execute({"query": "nemo", "count": 3})

    assert result["status"] == "success"
    assert result["data"]["provider"] == "webrouter"
    assert calls["init"] == [{"use_environment": False}]


def test_webrouter_errors_are_reported_not_raised(monkeypatch):
    _install_fake_webrouter(monkeypatch, error=RuntimeError("all providers failed"))

    tool = WebSearchTool(provider="webrouter", api_key="", timeout=5)
    result = tool.execute({"query": "nemo", "count": 3})

    assert result["status"] == "error"
    assert "all providers failed" in result["data"]["message"]


def test_webrouter_missing_package_gives_install_hint(monkeypatch):
    monkeypatch.setitem(sys.modules, "web_router", None)

    tool = WebSearchTool(provider="webrouter", api_key="", timeout=5)
    result = tool.execute({"query": "nemo", "count": 3})

    assert result["status"] == "error"
    assert "webrouter" in result["data"]["message"]
