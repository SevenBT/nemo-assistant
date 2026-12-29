"""Offline tests for the opt-in Keenable web-search backend."""

from __future__ import annotations

from unittest import mock

import httpx

from app.tools.web_search import WebSearchTool


class _FakeResp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("error", request=mock.Mock(), response=self)

    def json(self):
        return self._payload


def test_keenable_sends_a_keyed_post_and_maps_snippet():
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured["headers"] = kwargs.get("headers")
        captured["json"] = kwargs.get("json")
        return _FakeResp(
            {
                "results": [
                    {
                        "title": "Example",
                        "url": "https://example.com",
                        "snippet": "A snippet",
                        "description": "",
                    }
                ]
            }
        )

    tool = WebSearchTool(provider="keenable", api_key="test-key", timeout=5)
    with mock.patch("httpx.post", fake_post):
        result = tool.execute({"query": "nemo", "count": 5})

    assert result["status"] == "success"
    assert result["data"]["provider"] == "keenable"
    assert result["data"]["results"] == [
        {"title": "Example", "url": "https://example.com", "snippet": "A snippet"}
    ]
    assert captured["url"] == "https://api.keenable.ai/v1/search"
    assert captured["headers"]["X-API-Key"] == "test-key"
    assert captured["headers"]["X-Keenable-Title"] == "Nemo Assistant"
    assert captured["json"] == {"query": "nemo", "max_results": 5}


def test_keenable_without_a_key_falls_back_to_duckduckgo():
    captured = []

    def fake_post(url, **kwargs):
        captured.append(url)
        return httpx.Response(200, text="<html></html>")

    tool = WebSearchTool(provider="keenable", api_key="", timeout=5)
    with mock.patch("httpx.post", fake_post):
        result = tool.execute({"query": "nemo", "count": 5})

    assert result["status"] == "success"
    assert result["data"]["provider"] == "ddg"
    assert captured == ["https://html.duckduckgo.com/html/"]


def test_keenable_is_listed_and_the_default_provider_is_unchanged():
    from pathlib import Path

    text = Path("app/config/config.py").read_text(encoding="utf-8")
    assert 'OptionsValidator(["ddg", "bing", "tavily", "brave", "bocha", "keenable", "firecrawl", "searchapi"])' in text
    assert 'SearchProvider", "bocha"' in text
