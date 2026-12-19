"""httpx-based GraphQL client for Suwayomi-Server (``/api/graphql``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from kamome.adapters.suwayomi import queries as q
from kamome.adapters.suwayomi.interface import SuwayomiError
from kamome.adapters.suwayomi.models import (
    ChapterDownload,
    Extension,
    ExtensionStore,
    FlareSolverrState,
    MangaDetail,
    MangaSummary,
    ServerInfo,
    Source,
)
from kamome.domain.volumes import SourceChapter
from kamome.logging_setup import get_logger

log = get_logger(__name__)

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=5.0)
# Fetching extension indexes or installing an APK can take a while.
SLOW_TIMEOUT = httpx.Timeout(180.0, connect=5.0)
# Download mutations reply late or never (see enqueue_downloads); the work is
# already queued when they start waiting, so there is no point waiting long.
ENQUEUE_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


def _extension(data: dict[str, Any]) -> Extension:
    return Extension(
        pkg_name=data["pkgName"],
        name=data["name"],
        lang=data["lang"],
        version=data["versionName"],
        icon_url=data["iconUrl"],
        installed=data["isInstalled"],
        has_update=data["hasUpdate"],
        obsolete=data["isObsolete"],
        content_warning=data["contentWarning"],
        store_index_url=data.get("storeIndexUrl"),
    )


def _source(data: dict[str, Any]) -> Source:
    return Source(
        id=str(data["id"]),
        name=data["name"],
        display_name=data.get("displayName") or data["name"],
        lang=data["lang"],
        icon_url=data.get("iconUrl") or "",
        content_warning=data.get("contentWarning") or "SAFE",
    )


def _chapter(data: dict[str, Any]) -> SourceChapter:
    try:
        uploaded = int(data.get("uploadDate") or 0)
    except (TypeError, ValueError):
        uploaded = 0
    return SourceChapter(
        id=int(data["id"]),
        number=float(data["chapterNumber"]),
        name=data.get("name") or "",
        scanlator=data.get("scanlator") or "",
        upload_date=uploaded,
        downloaded=bool(data.get("isDownloaded")),
    )


def _manga(data: dict[str, Any], chapters: list[dict[str, Any]]) -> MangaDetail:
    source = data.get("source")
    return MangaDetail(
        id=int(data["id"]),
        title=data["title"],
        author=data.get("author") or "",
        artist=data.get("artist") or "",
        description=data.get("description") or "",
        status=data.get("status") or "UNKNOWN",
        thumbnail_url=data.get("thumbnailUrl"),
        initialized=bool(data.get("initialized")),
        source=_source(source) if source else None,
        chapters=tuple(_chapter(c) for c in chapters),
        source_id=str(data.get("sourceId") or (source or {}).get("id") or ""),
        url=data.get("url") or "",
    )


class SuwayomiClient:
    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=DEFAULT_TIMEOUT,
            transport=transport,
            headers={"User-Agent": "kamome"},
        )

    @property
    def http(self) -> httpx.AsyncClient:
        """Raw client, used by the image proxy."""
        return self._http

    async def aclose(self) -> None:
        await self._http.aclose()

    async def execute(
        self,
        document: str,
        variables: dict[str, Any] | None = None,
        *,
        http_timeout: httpx.Timeout = DEFAULT_TIMEOUT,
    ) -> dict[str, Any]:
        try:
            response = await self._http.post(
                "/api/graphql",
                json={"query": document, "variables": variables or {}},
                timeout=http_timeout,
            )
        except httpx.TimeoutException as exc:
            raise SuwayomiError("suwayomi.timeout") from exc
        except httpx.HTTPError as exc:
            raise SuwayomiError("suwayomi.unreachable", type(exc).__name__) from exc
        if response.status_code >= 500 or response.status_code in {401, 403, 404}:
            raise SuwayomiError("suwayomi.http_error", str(response.status_code))
        try:
            payload = response.json()
        except ValueError as exc:
            raise SuwayomiError("suwayomi.bad_response") from exc
        if payload.get("errors"):
            message = str(payload["errors"][0].get("message", ""))[:300]
            log.warning("suwayomi.graphql_error", message=message)
            raise SuwayomiError("suwayomi.graphql_error", message)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise SuwayomiError("suwayomi.bad_response")
        return data

    # ----------------------------------------------------------------- server
    async def about(self) -> ServerInfo:
        data = (await self.execute(q.ABOUT))["aboutServer"]
        return ServerInfo(name=data["name"], version=data["version"], build_type=data["buildType"])

    async def get_flaresolverr(self) -> FlareSolverrState:
        data = (await self.execute(q.GET_FLARESOLVERR))["settings"]
        return FlareSolverrState(enabled=data["flareSolverrEnabled"], url=data["flareSolverrUrl"])

    async def configure(
        self, *, download_as_cbz: bool | None = None, flaresolverr: FlareSolverrState | None = None
    ) -> None:
        patch: dict[str, Any] = {}
        if download_as_cbz is not None:
            patch["downloadAsCbz"] = download_as_cbz
        if flaresolverr is not None:
            patch["flareSolverrEnabled"] = flaresolverr.enabled
            patch["flareSolverrUrl"] = flaresolverr.url
        if patch:
            await self.execute(q.SET_SETTINGS, {"settings": patch})

    # ------------------------------------------------------------- extensions
    async def list_extension_stores(self) -> list[ExtensionStore]:
        nodes = (await self.execute(q.LIST_EXTENSION_STORES))["extensionStores"]["nodes"]
        return [ExtensionStore(index_url=n["indexUrl"], name=n["name"]) for n in nodes]

    async def add_extension_store(self, index_url: str) -> ExtensionStore:
        data = await self.execute(
            q.ADD_EXTENSION_STORE, {"indexUrl": index_url}, http_timeout=SLOW_TIMEOUT
        )
        store = data["addExtensionStore"]["extensionStore"]
        return ExtensionStore(index_url=store["indexUrl"], name=store["name"])

    async def remove_extension_store(self, index_url: str) -> None:
        await self.execute(q.REMOVE_EXTENSION_STORE, {"indexUrl": index_url})

    async def fetch_extensions(self) -> list[Extension]:
        data = await self.execute(q.FETCH_EXTENSIONS, http_timeout=SLOW_TIMEOUT)
        return [_extension(e) for e in data["fetchExtensions"]["extensions"]]

    async def list_extensions(self) -> list[Extension]:
        nodes = (await self.execute(q.LIST_EXTENSIONS))["extensions"]["nodes"]
        return [_extension(e) for e in nodes]

    async def _patch_extension(self, pkg_name: str, patch: dict[str, bool]) -> Extension:
        data = await self.execute(
            q.UPDATE_EXTENSION, {"pkgName": pkg_name, "patch": patch}, http_timeout=SLOW_TIMEOUT
        )
        extension = data["updateExtension"]["extension"]
        if extension is None:
            raise SuwayomiError("suwayomi.extension_not_found", pkg_name)
        return _extension(extension)

    async def install_extension(self, pkg_name: str) -> Extension:
        return await self._patch_extension(pkg_name, {"install": True})

    async def uninstall_extension(self, pkg_name: str) -> Extension:
        return await self._patch_extension(pkg_name, {"uninstall": True})

    async def list_sources(self) -> list[Source]:
        data = await self.execute(q.LIST_SOURCES)
        return [_source(n) for n in data["sources"]["nodes"]]

    async def search_source(self, source_id: str, query: str, page: int = 1) -> list[MangaSummary]:
        data = await self.execute(
            q.SEARCH_SOURCE,
            {"source": source_id, "query": query, "page": page},
            http_timeout=SLOW_TIMEOUT,
        )
        return [
            MangaSummary(
                id=int(m["id"]),
                title=m["title"],
                thumbnail_url=m.get("thumbnailUrl"),
                source_id=str(m["sourceId"]),
                url=m.get("url") or "",
            )
            for m in data["fetchSourceManga"]["mangas"]
        ]

    async def get_manga(self, manga_id: int) -> MangaDetail:
        data = await self.execute(q.GET_MANGA, {"id": manga_id})
        manga = data["manga"]
        return _manga(manga, manga["chapters"]["nodes"])

    async def refresh_manga(self, manga_id: int) -> MangaDetail:
        data = await self.execute(q.FETCH_MANGA, {"id": manga_id}, http_timeout=SLOW_TIMEOUT)
        payload = data["fetchMangaAndChapters"]
        return _manga(payload["manga"], payload["chapters"])

    async def enqueue_downloads(self, chapter_ids: list[int]) -> None:
        """Queue chapters and start the downloader.

        Suwayomi queues the chapters at once, then holds the reply until its
        queue reports them (30 s server-side limit). A fast download (local
        files, small chapters) can finish before that report, so the reply
        times out although the request worked. A timeout here is therefore
        not an error: callers check ``download_state`` and ask again if needed.
        """
        documents = [(q.ENQUEUE_DOWNLOADS, {"ids": chapter_ids})] if chapter_ids else []
        documents.append((q.START_DOWNLOADER, {}))
        for document, variables in documents:
            try:
                await self.execute(document, variables, http_timeout=ENQUEUE_TIMEOUT)
            except SuwayomiError as exc:
                if exc.code != "suwayomi.timeout" and "Timed out" not in exc.detail:
                    raise
                log.info("suwayomi.enqueue_unconfirmed", error=exc.code)

    async def dequeue_downloads(self, chapter_ids: list[int]) -> None:
        if chapter_ids:
            await self.execute(q.DEQUEUE_DOWNLOADS, {"ids": chapter_ids})

    async def delete_downloaded(self, chapter_ids: list[int]) -> None:
        if chapter_ids:
            await self.execute(q.DELETE_DOWNLOADED_CHAPTERS, {"ids": chapter_ids})

    async def find_manga(self, source_id: str, url: str) -> int | None:
        data = await self.execute(q.FIND_MANGA, {"source": source_id, "url": url})
        nodes = data["mangas"]["nodes"]
        return int(nodes[0]["id"]) if nodes else None

    async def download_state(self, chapter_ids: list[int]) -> dict[int, ChapterDownload]:
        data = await self.execute(q.DOWNLOAD_STATE, {"ids": chapter_ids})
        queued = {int(item["chapter"]["id"]): item for item in data["downloadStatus"]["queue"]}
        states: dict[int, ChapterDownload] = {}
        for node in data["chapters"]["nodes"]:
            cid = int(node["id"])
            item = queued.get(cid) or {}
            states[cid] = ChapterDownload(
                chapter_id=cid,
                downloaded=bool(node["isDownloaded"]),
                state=item.get("state"),
                progress=float(item.get("progress") or 0.0),
                tries=int(item.get("tries") or 0),
            )
        return states

    async def fetch_cbz(self, chapter_id: int, destination: Path, max_bytes: int) -> int:
        """Stream Suwayomi's CBZ for a downloaded chapter (REST, not GraphQL)."""
        destination.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        try:
            async with self._http.stream(
                "GET", f"/api/v1/chapter/{chapter_id}/download", timeout=SLOW_TIMEOUT
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise SuwayomiError("suwayomi.cbz_unavailable", str(response.status_code))
                with destination.open("wb") as handle:
                    async for chunk in response.aiter_bytes(1024 * 1024):
                        size += len(chunk)
                        if size > max_bytes:
                            raise SuwayomiError("suwayomi.cbz_too_large")
                        handle.write(chunk)
        except httpx.TimeoutException as exc:
            _discard(destination)
            raise SuwayomiError("suwayomi.timeout") from exc
        except httpx.HTTPError as exc:
            _discard(destination)
            raise SuwayomiError("suwayomi.unreachable", type(exc).__name__) from exc
        except SuwayomiError:
            _discard(destination)
            raise
        return size


def _discard(path: Path) -> None:
    """Remove a partial download."""
    path.unlink(missing_ok=True)
