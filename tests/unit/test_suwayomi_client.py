"""SuwayomiClient against a mocked transport (no network)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from kamome.adapters.suwayomi.client import SuwayomiClient
from kamome.adapters.suwayomi.interface import SuwayomiError
from kamome.adapters.suwayomi.models import FlareSolverrState

EXT = {
    "pkgName": "org.example.alpha",
    "name": "Alpha",
    "lang": "en",
    "versionName": "1.0",
    "iconUrl": "/api/v1/extension/icon/a.apk",
    "isInstalled": False,
    "hasUpdate": False,
    "isObsolete": False,
    "contentWarning": "SAFE",
    "storeIndexUrl": "https://repo.example.org/index.min.json",
}


def client_with(handler: Any) -> tuple[SuwayomiClient, list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        result: httpx.Response = handler(body)
        return result

    return SuwayomiClient("http://suwayomi:4567", transport=httpx.MockTransport(wrapped)), seen


async def test_about() -> None:
    client, seen = client_with(
        lambda _b: httpx.Response(
            200,
            json={"data": {"aboutServer": {"name": "S", "version": "v1", "buildType": "Stable"}}},
        )
    )
    info = await client.about()
    assert info.version == "v1"
    assert "aboutServer" in seen[0]["query"]


async def test_configure_sends_partial_settings() -> None:
    client, seen = client_with(
        lambda _b: httpx.Response(200, json={"data": {"setSettings": {"settings": {}}}})
    )
    await client.configure(
        download_as_cbz=True, flaresolverr=FlareSolverrState(enabled=True, url="http://f:8191")
    )
    assert seen[0]["variables"]["settings"] == {
        "downloadAsCbz": True,
        "flareSolverrEnabled": True,
        "flareSolverrUrl": "http://f:8191",
    }


async def test_configure_without_changes_sends_nothing() -> None:
    client, seen = client_with(lambda _b: httpx.Response(500))
    await client.configure()
    assert seen == []


async def test_install_extension() -> None:
    client, seen = client_with(
        lambda _b: httpx.Response(
            200, json={"data": {"updateExtension": {"extension": {**EXT, "isInstalled": True}}}}
        )
    )
    ext = await client.install_extension("org.example.alpha")
    assert ext.installed
    assert seen[0]["variables"] == {"pkgName": "org.example.alpha", "patch": {"install": True}}


async def test_graphql_errors_are_raised() -> None:
    client, _ = client_with(lambda _b: httpx.Response(200, json={"errors": [{"message": "boom"}]}))
    with pytest.raises(SuwayomiError) as info:
        await client.list_extensions()
    assert info.value.code == "suwayomi.graphql_error"


async def test_unreachable() -> None:
    def fail(_b: Any) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client, _ = client_with(fail)
    with pytest.raises(SuwayomiError) as info:
        await client.about()
    assert info.value.code == "suwayomi.unreachable"


async def test_server_error() -> None:
    client, _ = client_with(lambda _b: httpx.Response(503))
    with pytest.raises(SuwayomiError) as info:
        await client.about()
    assert info.value.code == "suwayomi.http_error"


SOURCE_NODE = {
    "id": "1001",
    "name": "Example Source",
    "displayName": "Example Source (FR)",
    "lang": "fr",
    "iconUrl": "/api/v1/extension/icon/example.apk",
    "contentWarning": "SAFE",
}
MANGA_NODE = {
    "id": 7,
    "title": "Sample Saga",
    "author": None,
    "artist": None,
    "description": None,
    "status": "ONGOING",
    "thumbnailUrl": "/api/v1/manga/7/thumbnail",
    "initialized": True,
    "sourceId": "1001",
    "url": "/manga/sample-saga",
    "source": SOURCE_NODE,
}
CHAPTER_NODE = {
    "id": 70,
    "name": "Chapter 4.5",
    "chapterNumber": 4.5,
    "scanlator": None,
    "uploadDate": "1700000000000",
    "isDownloaded": False,
}


async def test_list_sources() -> None:
    client, _ = client_with(
        lambda _b: httpx.Response(200, json={"data": {"sources": {"nodes": [SOURCE_NODE]}}})
    )
    (source,) = await client.list_sources()
    assert source.id == "1001" and not source.is_local


async def test_search_source() -> None:
    client, seen = client_with(
        lambda _b: httpx.Response(
            200,
            json={
                "data": {
                    "fetchSourceManga": {
                        "hasNextPage": False,
                        "mangas": [
                            {
                                "id": 7,
                                "title": "Sample Saga",
                                "thumbnailUrl": None,
                                "sourceId": "1001",
                                "url": "/manga/sample-saga",
                            }
                        ],
                    }
                }
            },
        )
    )
    (manga,) = await client.search_source("1001", "saga")
    assert manga.id == 7 and manga.url == "/manga/sample-saga"
    assert seen[0]["variables"] == {"source": "1001", "query": "saga", "page": 1}


async def test_get_manga_parses_chapters() -> None:
    client, _ = client_with(
        lambda _b: httpx.Response(
            200,
            json={"data": {"manga": {**MANGA_NODE, "chapters": {"nodes": [CHAPTER_NODE]}}}},
        )
    )
    manga = await client.get_manga(7)
    assert manga.author == ""
    assert manga.source is not None and manga.source.lang == "fr"
    assert (manga.source_id, manga.url) == ("1001", "/manga/sample-saga")
    (chapter,) = manga.chapters
    assert chapter.number == 4.5 and chapter.upload_date == 1700000000000


async def test_refresh_manga_uses_fetch_manga_and_chapters() -> None:
    client, seen = client_with(
        lambda _b: httpx.Response(
            200,
            json={
                "data": {"fetchMangaAndChapters": {"manga": MANGA_NODE, "chapters": [CHAPTER_NODE]}}
            },
        )
    )
    manga = await client.refresh_manga(7)
    assert len(manga.chapters) == 1
    assert "fetchMangaAndChapters" in seen[0]["query"]


async def test_find_manga_by_source_and_url() -> None:
    replies = iter([[{"id": 42}], []])
    client, seen = client_with(
        lambda _b: httpx.Response(200, json={"data": {"mangas": {"nodes": next(replies)}}})
    )
    assert await client.find_manga("1001", "/manga/sample-saga") == 42
    assert await client.find_manga("1001", "/manga/unknown") is None
    assert seen[0]["variables"] == {"source": "1001", "url": "/manga/sample-saga"}


# --------------------------------------------------------------- downloads
async def test_delete_downloaded_chapters() -> None:
    client, seen = client_with(
        lambda _b: httpx.Response(
            200, json={"data": {"deleteDownloadedChapters": {"chapters": [{"id": 3}]}}}
        )
    )
    await client.delete_downloaded([3, 4])
    await client.delete_downloaded([])  # nothing to delete: no call
    assert len(seen) == 1
    assert "deleteDownloadedChapters" in seen[0]["query"]
    assert seen[0]["variables"] == {"ids": [3, 4]}


async def test_enqueue_starts_the_downloader() -> None:
    client, seen = client_with(lambda _b: httpx.Response(200, json={"data": {}}))
    await client.enqueue_downloads([5, 6])
    assert seen[0]["variables"] == {"ids": [5, 6]}
    assert "enqueueChapterDownloads" in seen[0]["query"]
    assert "startDownloader" in seen[1]["query"]


async def test_download_state_merges_queue_and_chapters() -> None:
    data = {
        "chapters": {"nodes": [{"id": 5, "isDownloaded": True}, {"id": 6, "isDownloaded": False}]},
        "downloadStatus": {
            "state": "STARTED",
            "queue": [{"state": "DOWNLOADING", "progress": 0.4, "tries": 1, "chapter": {"id": 6}}],
        },
    }
    client, _ = client_with(lambda _b: httpx.Response(200, json={"data": data}))
    states = await client.download_state([5, 6])
    assert states[5].downloaded and states[5].state is None
    assert not states[6].downloaded
    assert (states[6].state, states[6].progress, states[6].tries) == ("DOWNLOADING", 0.4, 1)


def rest_client(handler: Any) -> SuwayomiClient:
    return SuwayomiClient("http://suwayomi:4567", transport=httpx.MockTransport(handler))


async def test_fetch_cbz_streams_to_disk(tmp_path: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/chapter/42/download"
        return httpx.Response(200, content=b"PK" + b"x" * 100)

    target = tmp_path / "c" / "42.cbz"
    size = await rest_client(handler).fetch_cbz(42, target, max_bytes=1000)
    assert size == 102 and target.read_bytes().startswith(b"PK")


@pytest.mark.parametrize(
    ("response", "limit", "code"),
    [
        (httpx.Response(400, text="ChapterId 42 not found"), 1000, "suwayomi.cbz_unavailable"),
        (httpx.Response(200, content=b"x" * 2000), 1000, "suwayomi.cbz_too_large"),
    ],
)
async def test_fetch_cbz_errors_leave_no_file(
    tmp_path: Any, response: httpx.Response, limit: int, code: str
) -> None:
    target = tmp_path / "42.cbz"
    with pytest.raises(SuwayomiError) as err:
        await rest_client(lambda _r: response).fetch_cbz(42, target, max_bytes=limit)
    assert err.value.code == code
    assert not target.exists()


async def test_fetch_cbz_unreachable(tmp_path: Any) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(SuwayomiError) as err:
        await rest_client(fail).fetch_cbz(42, tmp_path / "42.cbz", max_bytes=10)
    assert err.value.code == "suwayomi.unreachable"


async def test_enqueue_tolerates_late_replies() -> None:
    """Suwayomi may time out waiting for its own queue report after queueing."""

    def handler(body: dict[str, Any]) -> httpx.Response:
        if "enqueueChapterDownloads" in body["query"]:
            return httpx.Response(
                200, json={"errors": [{"message": "Timed out waiting for 30000 ms"}], "data": None}
            )
        raise httpx.ReadTimeout("slow")

    client, seen = client_with(handler)
    await client.enqueue_downloads([5])
    assert len(seen) == 2


async def test_enqueue_other_errors_are_raised() -> None:
    client, _ = client_with(
        lambda _b: httpx.Response(200, json={"errors": [{"message": "boom"}], "data": None})
    )
    with pytest.raises(SuwayomiError):
        await client.enqueue_downloads([5])
