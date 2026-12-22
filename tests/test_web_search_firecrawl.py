"""Offline tests for the opt-in Firecrawl web-search backend."""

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


def test_firecrawl_sends_a_keyed_post_and_maps_markdown():
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured["headers"] = kwargs.get("headers")
        captured["json"] = kwargs.get("json")
        return _FakeResp(
            {
                "success": True,
                "data": {
                    "web": [
                        {
                            "title": "Example",
                            "url": "https://example.com",
                            "description": "A snippet",
                            "markdown": "# Example page",
                        },
                        {
                            "title": "Plain",
                            "url": "https://plain.example",
                            "description": "Only a description",
                        },
                    ]
                },
            }
        )

    tool = WebSearchTool(provider="firecrawl", api_key="fc-test", timeout=5)
    with mock.patch("httpx.post", fake_post):
        result = tool.execute({"query": "nemo", "count": 5})

    assert result["status"] == "success"
    assert result["data"]["provider"] == "firecrawl"
    assert result["data"]["results"] == [
        {
            "title": "Example",
            "url": "https://example.com",
            "snippet": "A snippet",
            "content": "# Example page",
        },
        {"title": "Plain", "url": "https://plain.example", "snippet": "Only a description"},
    ]
    assert captured["url"] == "https://api.firecrawl.dev/v2/search"
    assert captured["headers"]["Authorization"] == "Bearer fc-test"
    assert captured["json"] == {
        "query": "nemo",
        "limit": 5,
        "sources": ["web"],
        "scrapeOptions": {"formats": [{"type": "markdown"}]},
    }


def test_firecrawl_without_a_key_falls_back_to_duckduckgo():
    captured = []

    def fake_post(url, **kwargs):
        captured.append(url)
        return httpx.Response(200, text="<html></html>")

    tool = WebSearchTool(provider="firecrawl", api_key="", timeout=5)
    with mock.patch("httpx.post", fake_post):
        result = tool.execute({"query": "nemo", "count": 5})

    assert result["status"] == "success"
    assert result["data"]["provider"] == "ddg"
    assert captured == ["https://html.duckduckgo.com/html/"]


def test_firecrawl_is_listed_and_the_default_provider_is_unchanged():
    from pathlib import Path

    text = Path("app/config/config.py").read_text(encoding="utf-8")
    assert '"keenable", "firecrawl", "searchapi"])' in text
    assert 'SearchProvider", "bocha"' in text

    from app.i18n.en import EN
    from app.i18n.zh import ZH

    for table in (EN, ZH):
        assert "settings.tools.providerFirecrawl" in table
        assert "settings.tools.keyHintFirecrawl" in table
