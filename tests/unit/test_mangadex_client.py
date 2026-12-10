"""MangaDex client against a mocked transport (no network)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from kamome.adapters.mangadex import (
    USER_AGENT,
    MangaDexClient,
    MangaDexError,
    extract_id,
    parse_aggregate,
    parse_manga,
)
from tests.fakes import MD_ID

MANGA = {
    "id": MD_ID,
    "type": "manga",
    "attributes": {
        "title": {"ja-ro": "Sanpuru Saga"},
        "altTitles": [{"en": "Sample Saga"}, {"fr": "Saga d'exemple"}, {"en": "Sample Saga"}],
        "year": 2001,
        "status": "ongoing",
        "contentRating": "safe",
        "chapterNumbersResetOnNewVolume": False,
        "lastVolume": "3",
        "lastChapter": "",
    },
}


def client(handler: Any) -> MangaDexClient:
    return MangaDexClient(transport=httpx.MockTransport(handler), min_interval=0)


def test_parse_manga_picks_a_title_and_dedupes_alt_titles() -> None:
    manga = parse_manga(MANGA)
    assert manga.title == "Sanpuru Saga"
    assert manga.alt_titles == ("Sample Saga", "Saga d'exemple")
    assert manga.year == 2001
    assert manga.url.endswith(MD_ID)


def test_parse_aggregate_handles_empty_arrays_and_none() -> None:
    payload = {
        "result": "ok",
        "volumes": {
            "1": {
                "volume": "1",
                "count": 2,
                "chapters": {"1": {"chapter": "1"}, "2": {"chapter": "2"}},
            },
            "none": {
                "volume": "none",
                "count": 1,
                "chapters": {"3": {"chapter": "3"}, "x": {"chapter": "none"}},
            },
            "2": {"volume": "2", "count": 0, "chapters": []},
        },
    }
    agg = parse_aggregate(payload)
    assert agg.volumes == {"1": ["1", "2"], "none": ["3", "none"], "2": []}
    assert parse_aggregate({"result": "ok", "volumes": []}).volumes == {}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (MD_ID, MD_ID),
        (f"https://mangadex.org/title/{MD_ID}/sample-saga", MD_ID),
        (f"  {MD_ID.upper()} ", MD_ID),
        ("https://mangadex.org/title/nope", None),
        ("", None),
    ],
)
def test_extract_id(value: str, expected: str | None) -> None:
    assert extract_id(value) == expected


async def test_search_sends_params_and_user_agent() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"result": "ok", "data": [MANGA]})

    results = await client(handler).search("Sample Saga")
    assert results[0].id == MD_ID
    request = seen[0]
    assert request.url.path == "/manga"
    assert request.url.params["title"] == "Sample Saga"
    assert request.url.params["order[relevance]"] == "desc"
    assert request.headers["User-Agent"] == USER_AGENT
    assert "Mozilla" not in USER_AGENT


async def test_aggregate_includes_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/manga/{MD_ID}/aggregate"
        assert request.url.params["includeUnavailable"] == "1"
        return httpx.Response(200, json={"result": "ok", "volumes": []})

    assert (await client(handler).aggregate(MD_ID)).volumes == {}


async def test_rejects_malformed_ids_without_calling() -> None:
    def handler(_r: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    with pytest.raises(MangaDexError) as info:
        await client(handler).aggregate("../../etc")
    assert info.value.code == "mangadex.bad_id"


async def test_429_is_retried_once() -> None:
    calls = 0

    def handler(_r: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json={"result": "ok", "data": []})

    assert await client(handler).search("x") == []
    assert calls == 2


async def test_persistent_429_gives_up() -> None:
    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "0"})

    with pytest.raises(MangaDexError) as info:
        await client(handler).search("x")
    assert info.value.code == "mangadex.rate_limited"


async def test_long_retry_after_is_not_waited() -> None:
    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "600"})

    with pytest.raises(MangaDexError) as info:
        await client(handler).search("x")
    assert info.value.code == "mangadex.rate_limited"


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(404), "mangadex.not_found"),
        (httpx.Response(503), "mangadex.http_error"),
        (httpx.Response(200, text="<html>"), "mangadex.bad_response"),
        (httpx.Response(200, json={"result": "error", "errors": []}), "mangadex.bad_response"),
    ],
)
async def test_error_mapping(response: httpx.Response, code: str) -> None:
    with pytest.raises(MangaDexError) as info:
        await client(lambda _r: response).get_manga(MD_ID)
    assert info.value.code == code


async def test_unreachable() -> None:
    def handler(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(MangaDexError) as info:
        await client(handler).search("x")
    assert info.value.code == "mangadex.unreachable"


async def test_aggregate_per_language() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params.get_list("translatedLanguage[]") == ["fr"]
        return httpx.Response(200, json={"result": "ok", "volumes": []})

    await client(handler).aggregate(MD_ID, "fr")
    with pytest.raises(MangaDexError) as info:
        await client(handler).aggregate(MD_ID, "fr&x=1")
    assert info.value.code == "mangadex.bad_language"
