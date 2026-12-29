"""Offline tests for the opt-in SearchApi web-search backend."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import httpx
import pytest

from app.tools.web_search import WebSearchTool

KEY = "fixture-key"


def _search(response, *, api_key=KEY, count=5):
    get = mock.Mock(return_value=response)
    tool = WebSearchTool(provider="searchapi", api_key=api_key, timeout=5)
    with mock.patch("httpx.get", get):
        return tool.execute({"query": "nemo", "count": count}), get


def test_searchapi_sends_a_keyed_get_and_names_the_site_behind_redirects():
    redirect = "https://www.google.com/goto?url=opaque"
    result, get = _search(
        httpx.Response(
            200,
            json={
                "search_metadata": {"status": "Success"},
                "organic_results": [
                    {"title": "Direct", "link": "https://a.example", "domain": "a.example", "snippet": "A"},
                    {"title": "Redirect", "link": redirect, "link_token": "t", "domain": "b.example"},
                    {"title": "No site", "link": redirect, "link_token": "t", "snippet": None},
                    {"title": "No link"},
                    "not a row",
                    {"title": "Over the count", "link": "https://c.example"},
                ],
            },
        ),
        count=3,
    )

    assert result["status"] == "success"
    assert result["data"]["provider"] == "searchapi"
    assert result["data"]["results"] == [
        {"title": "Direct", "url": "https://a.example", "snippet": "A"},
        {"title": "Redirect (b.example)", "url": redirect, "snippet": ""},
        {"title": "No site", "url": redirect, "snippet": ""},
    ]
    get.assert_called_once_with(
        "https://www.searchapi.io/api/v1/search",
        headers={"Authorization": f"Bearer {KEY}"},
        params={"engine": "google", "q": "nemo"},
        timeout=10,
    )


@pytest.mark.parametrize(
    "body",
    [
        {"search_metadata": {}, "error": "Google didn't return any results."},
        {"search_metadata": {"status": "Success"}},
        {"search_metadata": {"status": "Success"}, "organic_results": []},
    ],
)
def test_searchapi_without_matches_is_an_empty_success(body):
    result, _ = _search(httpx.Response(200, json=body))
    assert result["status"] == "success"
    assert result["data"]["results"] == []


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(401, json={"error": f"bad {KEY}"}), "SearchApi returned HTTP 401"),
        (httpx.Response(200, json={"error": f"bad {KEY}"}), "SearchApi could not complete the search"),
        (httpx.Response(200, json={}), "SearchApi returned an unexpected response"),
        (httpx.Response(200, json=[]), "SearchApi returned an unexpected response"),
        (
            httpx.Response(200, json={"organic_results": [{"title": "No link"}]}),
            "SearchApi returned an unexpected response",
        ),
    ],
)
def test_searchapi_errors_do_not_expose_the_key_or_the_response(response, message):
    result, _ = _search(response)
    assert result == {"status": "error", "data": {"message": message}}


@pytest.mark.parametrize("api_key", ["fixture-kéy", "fixture\nkey"])
def test_searchapi_rejects_a_key_that_cannot_be_a_header(api_key):
    result, get = _search(None, api_key=api_key)
    assert result["data"]["message"] == "SearchApi API key contains invalid characters"
    get.assert_not_called()


def test_searchapi_without_a_key_falls_back_to_duckduckgo():
    post = mock.Mock(return_value=httpx.Response(200, text="<html></html>"))
    tool = WebSearchTool(provider="searchapi", api_key="", timeout=5)
    with mock.patch("httpx.post", post):
        result = tool.execute({"query": "nemo"})

    assert result["status"] == "success"
    assert result["data"]["provider"] == "ddg"
    assert post.call_args.args == ("https://html.duckduckgo.com/html/",)


def test_searchapi_is_listed_and_the_default_provider_is_unchanged():
    text = Path("app/config/config.py").read_text(encoding="utf-8")
    assert '"firecrawl", "searchapi"])' in text
    assert 'SearchProvider", "bocha"' in text

    from app.i18n.en import EN
    from app.i18n.zh import ZH

    for table in (EN, ZH):
        assert "settings.tools.providerSearchApi" in table
        assert "settings.tools.keyHintSearchApi" in table
