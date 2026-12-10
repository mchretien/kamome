"""Searching installed sources and loading a manga, through Suwayomi."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from kamome.adapters.suwayomi.interface import SuwayomiError, SuwayomiGateway
from kamome.adapters.suwayomi.models import MangaDetail, MangaSummary, Source
from kamome.logging_setup import get_logger

log = get_logger(__name__)
SOURCE_SEARCH_TIMEOUT = 25.0
MAX_RESULTS_PER_SOURCE = 24


@dataclass(frozen=True, slots=True)
class LoadedManga:
    manga: MangaDetail
    refresh_error: str | None = None


class CatalogService:
    def __init__(self, suwayomi: SuwayomiGateway, timeout: float = SOURCE_SEARCH_TIMEOUT) -> None:
        self.suwayomi = suwayomi
        self.timeout = timeout

    async def sources(self) -> list[Source]:
        sources = await self.suwayomi.list_sources()
        # Real sources first (alphabetical), the local folder last.
        return sorted(sources, key=lambda s: (s.is_local, s.display_name.lower()))

    async def search_source(self, source_id: str, title: str) -> list[MangaSummary]:
        try:
            async with asyncio.timeout(self.timeout):
                results = await self.suwayomi.search_source(source_id, title)
        except TimeoutError as exc:
            log.warning("catalog.source_timeout", source=source_id)
            raise SuwayomiError("suwayomi.source_timeout") from exc
        return results[:MAX_RESULTS_PER_SOURCE]

    async def load_manga(self, manga_id: int, *, refresh: bool = False) -> LoadedManga:
        manga = await self.suwayomi.get_manga(manga_id)
        if refresh or not manga.initialized or not manga.chapters:
            try:
                return LoadedManga(await self.suwayomi.refresh_manga(manga_id))
            except SuwayomiError as exc:
                log.warning("catalog.refresh_failed", manga_id=manga_id, error=exc.code)
                return LoadedManga(manga, refresh_error=exc.code)
        return LoadedManga(manga)
