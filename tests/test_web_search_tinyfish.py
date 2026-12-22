"""Offline tests for the opt-in TinyFish (TinySearch) web-search backend."""

from __future__ import annotations

from unittest import mock

import httpx
import pytest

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


def test_tinyfish_sends_a_keyed_get_and_maps_results():
    captured = {}

    def fake_get(url, **kwargs):
        captured["url"] = url
        captured["headers"] = kwargs.get("headers")
        captured["params"] = kwargs.get("params")
        return _FakeResp(
            {
                "query": "nemo",
                "results": [
                    {"position": 1, "site_name": "example.com", "title": "Example", "url": "https://example.com", "snippet": "A snippet"},
                    "not a row",
                    {"position": 2, "title": "Second", "url": "https://second.example", "snippet": "Two"},
                    {"position": 3, "title": "Third", "url": "https://third.example", "snippet": "Three"},
                ],
                "total_results": 3,
                "page": 0,
            }
        )

    tool = WebSearchTool(provider="tinyfish", api_key=" tf-test\n", timeout=5)
    with mock.patch("httpx.get", fake_get):
        result = tool.execute({"query": "nemo " + "q" * 2500, "count": 2})

    assert result["status"] == "success"
    assert result["data"]["provider"] == "tinyfish"
    assert result["data"]["results"] == [
        {"title": "Example", "url": "https://example.com", "snippet": "A snippet"},
        {"title": "Second", "url": "https://second.example", "snippet": "Two"},
    ]
    assert captured["url"] == "https://api.search.tinyfish.ai"
    assert captured["headers"] == {"X-API-Key": "tf-test", "X-TF-Client-Name": "nemo-assistant"}
    assert captured["params"] == {"query": ("nemo " + "q" * 2500)[:2000]}


@pytest.mark.parametrize("key", ["tf-SEC\nRETKEY", "tf-SEC\rRETKEY", "tf-SECRÉTKEY", "tf SECRETKEY"])
def test_tinyfish_refuses_a_malformed_key_without_a_request_or_echo(key):
    with mock.patch("httpx.get", side_effect=AssertionError("no request expected")):
        result = WebSearchTool(provider="tinyfish", api_key=key, timeout=5).execute({"query": "nemo"})

    assert result["status"] == "error"
    assert "TinyFish API key is malformed" in result["data"]["message"]
    assert "SEC" not in result["data"]["message"]


def test_tinyfish_http_errors_are_reported():
    fake_get = mock.Mock(return_value=_FakeResp({"error": {"code": "INVALID_API_KEY"}}, 401))
    with mock.patch("httpx.get", fake_get):
        result = WebSearchTool(provider="tinyfish", api_key="tf-bad", timeout=5).execute({"query": "nemo"})

    assert fake_get.call_args.args[0] == "https://api.search.tinyfish.ai"
    assert result["status"] == "error"
    assert "tf-bad" not in result["data"]["message"]


def test_tinyfish_null_results_mean_no_results():
    fake_get = mock.Mock(return_value=_FakeResp({"query": "nemo", "results": None}))
    with mock.patch("httpx.get", fake_get):
        result = WebSearchTool(provider="tinyfish", api_key="tf-test", timeout=5).execute({"query": "nemo"})

    assert fake_get.called
    assert result == {"status": "success", "data": {"query": "nemo", "provider": "tinyfish", "results": []}}


def test_tinyfish_without_a_key_falls_back_to_duckduckgo():
    captured = []

    def fake_post(url, **kwargs):
        captured.append(url)
        return httpx.Response(200, text="<html></html>")

    tool = WebSearchTool(provider="tinyfish", api_key="", timeout=5)
    with mock.patch("httpx.post", fake_post):
        result = tool.execute({"query": "nemo", "count": 5})

    assert result["status"] == "success"
    assert result["data"]["provider"] == "ddg"
    assert captured == ["https://html.duckduckgo.com/html/"]


def test_tinyfish_is_listed_and_the_default_provider_is_unchanged():
    from pathlib import Path

    text = Path("app/config/config.py").read_text(encoding="utf-8")
    assert '"firecrawl", "tinyfish"])' in text
    assert 'SearchProvider", "bocha"' in text

    from app.i18n.en import EN
    from app.i18n.zh import ZH

    for table in (EN, ZH):
        assert "settings.tools.providerTinyFish" in table
        assert "settings.tools.keyHintTinyFish" in table
