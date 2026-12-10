"""MangaDex lookups with a SQLite cache, and manga <-> MangaDex links."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.adapters.mangadex import MangaDexError, MangaDexGateway, MangaDexManga
from kamome.db.models import MangaDexCache, MangaLink, utcnow
from kamome.domain.matching import best_similarity, fold_title, similarity
from kamome.domain.volumes import (
    Aggregate,
    VolumeMap,
    build_volume_map,
    fill_volume_map,
    mapping_languages,
    merge_volume_maps,
)
from kamome.logging_setup import get_logger
from kamome.services.settings import SettingsService

log = get_logger(__name__)
SUGGESTION_THRESHOLD = 0.85  # above this, the best match is pre-selected


@dataclass(frozen=True, slots=True)
class Suggestion:
    manga: MangaDexManga
    score: float

    @property
    def strong(self) -> bool:
        return self.score >= SUGGESTION_THRESHOLD


@dataclass(frozen=True, slots=True)
class VolumeLookup:
    """Volume map for a manga, or why there is none."""

    link: MangaLink | None
    vmap: VolumeMap | None
    error: str | None = None
    stale: bool = False


class MangaDexService:
    def __init__(
        self,
        gateway: MangaDexGateway,
        prefs: SettingsService,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.gateway = gateway
        self.prefs = prefs
        self.clock = clock

    # ------------------------------------------------------------ cache
    async def _cached[T](
        self,
        db: AsyncSession,
        key: str,
        load: Callable[[], Awaitable[T]],
        encode: Callable[[T], Any],
        decode: Callable[[Any], T],
    ) -> tuple[T, bool]:
        """Return (value, stale). Falls back to an expired entry if MangaDex fails."""
        ttl = timedelta(hours=max(0, int(await self.prefs.get(db, "mangadex.cache_hours"))))
        row = await db.get(MangaDexCache, key)
        if row is not None and self.clock() - row.fetched_at < ttl:
            return decode(json.loads(row.payload)), False
        try:
            value = await load()
        except MangaDexError:
            if row is None:
                raise
            log.warning("mangadex.using_stale_cache", key=key.split(":", maxsplit=1)[0])
            return decode(json.loads(row.payload)), True
        payload = json.dumps(encode(value), ensure_ascii=False)
        # Upsert: two page loads can fetch the same key at the same time.
        now = self.clock()
        await db.execute(
            sqlite_insert(MangaDexCache)
            .values(key=key, payload=payload, fetched_at=now)
            .on_conflict_do_update(
                index_elements=[MangaDexCache.key], set_={"payload": payload, "fetched_at": now}
            )
        )
        await db.commit()
        return value, False

    async def search(self, db: AsyncSession, title: str) -> list[MangaDexManga]:
        query = title.strip()[:200]
        if not query:
            return []

        def decode(data: Any) -> list[MangaDexManga]:
            return [
                MangaDexManga(**{**item, "alt_titles": tuple(item["alt_titles"])}) for item in data
            ]

        results, _ = await self._cached(
            db,
            f"search:{fold_title(query)}",
            lambda: self.gateway.search(query),
            lambda items: [dataclasses.asdict(m) for m in items],
            decode,
        )
        return results

    async def aggregate(
        self, db: AsyncSession, mangadex_id: str, language: str | None = None
    ) -> tuple[Aggregate, bool]:
        return await self._cached(
            db,
            f"aggregate:{mangadex_id}:{language or 'all'}",
            lambda: self.gateway.aggregate(mangadex_id, language),
            _encode_aggregate,
            _decode_aggregate,
        )

    async def forget_aggregate(self, db: AsyncSession, mangadex_id: str) -> None:
        await db.execute(
            delete(MangaDexCache).where(MangaDexCache.key.startswith(f"aggregate:{mangadex_id}:"))
        )
        await db.commit()

    # ------------------------------------------------------------ suggestions
    async def suggestions(self, db: AsyncSession, title: str) -> list[Suggestion]:
        found = await self.search(db, title)
        ranked = [
            Suggestion(m, round(best_similarity(title, [m.title, *m.alt_titles]), 3)) for m in found
        ]
        # Same score: a match on the main title beats one on an alternative title.
        return sorted(
            ranked, key=lambda s: (s.score, similarity(title, s.manga.title)), reverse=True
        )

    # ------------------------------------------------------------ links
    async def get_link(self, db: AsyncSession, manga_id: int) -> MangaLink | None:
        return await db.get(MangaLink, manga_id)

    async def link(self, db: AsyncSession, manga_id: int, mangadex_id: str) -> MangaLink:
        manga = await self.gateway.get_manga(mangadex_id)
        row = await db.get(MangaLink, manga_id)
        if row is None:
            row = MangaLink(manga_id=manga_id, mangadex_id=manga.id)
            db.add(row)
        row.mangadex_id = manga.id
        row.title = manga.title[:500]
        row.chapter_numbers_reset = manga.chapter_numbers_reset
        row.linked_at = self.clock()
        await db.commit()
        log.info("mangadex.linked", manga_id=manga_id, numbers_reset=manga.chapter_numbers_reset)
        return row

    async def unlink(self, db: AsyncSession, manga_id: int) -> None:
        await db.execute(delete(MangaLink).where(MangaLink.manga_id == manga_id))
        await db.commit()

    async def volume_lookup(
        self, db: AsyncSession, manga_id: int, source_lang: str | None = None
    ) -> VolumeLookup:
        """Source language and English first (merged, they must agree), then the
        all-languages aggregate (majority vote) for the chapters they leave out."""
        link = await self.get_link(db, manga_id)
        if link is None:
            return VolumeLookup(link=None, vmap=None)
        reset = link.chapter_numbers_reset
        maps: list[VolumeMap] = []
        any_stale = False
        try:
            for language in mapping_languages(source_lang):
                aggregate, stale = await self.aggregate(db, link.mangadex_id, language)
                any_stale |= stale
                if aggregate.volumes:
                    maps.append(build_volume_map(replace(aggregate, chapter_numbers_reset=reset)))
            everything, stale = await self.aggregate(db, link.mangadex_id, None)
            any_stale |= stale
        except MangaDexError as exc:
            return VolumeLookup(link=link, vmap=None, error=exc.code)
        fallback = build_volume_map(replace(everything, chapter_numbers_reset=reset), vote=True)
        vmap = fill_volume_map(merge_volume_maps(maps), fallback) if maps else fallback
        if maps and not vmap.reliable:
            vmap = VolumeMap({}, {}, reliable=False)
        return VolumeLookup(link=link, vmap=vmap, stale=any_stale)


def _encode_aggregate(aggregate: Aggregate) -> dict[str, Any]:
    return {
        "volumes": {k: list(v) for k, v in aggregate.volumes.items()},
        "counts": [[v, c, n] for (v, c), n in aggregate.counts.items()],
    }


def _decode_aggregate(data: Any) -> Aggregate:
    if isinstance(data.get("volumes"), dict):
        counts = {(str(v), str(c)): int(n) for v, c, n in data.get("counts", [])}
        return Aggregate(volumes=data["volumes"], counts=counts)
    return Aggregate(volumes=data)  # cache written before counts were kept
