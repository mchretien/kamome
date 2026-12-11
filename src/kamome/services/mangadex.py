"""MangaDex lookups with a SQLite cache, manga <-> MangaDex links, and the
volumes the owner defines by hand on top of them."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.adapters.mangadex import MangaDexError, MangaDexGateway, MangaDexManga
from kamome.db.models import MangaDexCache, MangaDexOptOut, MangaLink, VolumeOverride, utcnow
from kamome.domain.matching import best_similarity, fold_title, similarity
from kamome.domain.volumes import (
    Aggregate,
    SourceChapter,
    VolumeMap,
    VolumeRange,
    apply_overrides,
    build_volume_map,
    fill_volume_map,
    mapping_languages,
    merge_volume_maps,
    parse_number,
    range_problem,
    source_number,
    volume_item_number,
)
from kamome.logging_setup import get_logger
from kamome.services.settings import SettingsService

log = get_logger(__name__)
SUGGESTION_THRESHOLD = 0.85  # above this, the best match is pre-selected
MAX_OVERRIDES = 300  # manual volumes per manga


@dataclass(frozen=True, slots=True)
class Suggestion:
    manga: MangaDexManga
    score: float

    @property
    def strong(self) -> bool:
        return self.score >= SUGGESTION_THRESHOLD


def clear_winner(ranked: list[Suggestion]) -> Suggestion | None:
    """The best suggestion if it is strong and no other title scores as well."""
    if not ranked or not ranked[0].strong:
        return None
    best = ranked[0]
    tied = any(s.score == best.score and s.manga.id != best.manga.id for s in ranked[1:])
    return None if tied else best


@dataclass(frozen=True, slots=True)
class VolumeLookup:
    """Volume map for a manga, or why there is none."""

    link: MangaLink | None
    vmap: VolumeMap | None
    error: str | None = None
    stale: bool = False
    overrides: tuple[VolumeRange, ...] = ()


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

    async def link(
        self, db: AsyncSession, manga_id: int, mangadex_id: str, *, automatic: bool = False
    ) -> MangaLink:
        manga = await self.gateway.get_manga(mangadex_id)
        row = await db.get(MangaLink, manga_id)
        if row is None:
            row = MangaLink(manga_id=manga_id, mangadex_id=manga.id)
            db.add(row)
        row.mangadex_id = manga.id
        row.title = manga.title[:500]
        row.chapter_numbers_reset = manga.chapter_numbers_reset
        row.automatic = automatic
        row.linked_at = self.clock()
        await db.execute(delete(MangaDexOptOut).where(MangaDexOptOut.manga_id == manga_id))
        await db.commit()
        log.info(
            "mangadex.linked",
            manga_id=manga_id,
            automatic=automatic,
            numbers_reset=manga.chapter_numbers_reset,
        )
        return row

    async def auto_link(self, db: AsyncSession, manga_id: int, title: str) -> MangaLink | None:
        """Link a manga to its best MangaDex match when that match is clear
        (almost always the right one), so its chapters are grouped into volumes
        straight away. The owner can still change or remove it; once removed,
        it is never linked again on its own. Best effort: None on any doubt."""
        if await db.get(MangaLink, manga_id) is not None:
            return None
        if await db.get(MangaDexOptOut, manga_id) is not None:
            return None
        try:
            best = clear_winner(await self.suggestions(db, title))
            if best is None:
                return None
            return await self.link(db, manga_id, best.manga.id, automatic=True)
        except MangaDexError as exc:
            log.info("mangadex.auto_link_skipped", manga_id=manga_id, error=exc.code)
            return None

    async def unlink(self, db: AsyncSession, manga_id: int) -> None:
        await db.execute(delete(MangaLink).where(MangaLink.manga_id == manga_id))
        if await db.get(MangaDexOptOut, manga_id) is None:
            db.add(MangaDexOptOut(manga_id=manga_id))
        await db.commit()

    # ------------------------------------------------------------ manual volumes
    async def overrides(self, db: AsyncSession, manga_id: int) -> list[VolumeRange]:
        rows = await db.scalars(select(VolumeOverride).where(VolumeOverride.manga_id == manga_id))
        ranges = [_to_range(row) for row in rows]
        return sorted((r for r in ranges if r is not None), key=lambda r: r.volume)

    async def set_override(
        self, db: AsyncSession, manga_id: int, volume: str, first: str, last: str
    ) -> str | None:
        """Save (or replace) a manual volume. Returns an error code, or None."""
        numbers = [parse_number(v.replace(",", ".")) for v in (volume, first, last)]
        vol, start, end = numbers
        if vol is None or start is None or end is None or vol == 0:
            return "overrides.invalid"
        new = VolumeRange(vol, start, end)
        existing = await self.overrides(db, manga_id)
        if problem := range_problem(new, existing):
            return f"overrides.{problem}"
        if len(existing) >= MAX_OVERRIDES and all(r.volume != vol for r in existing):
            return "overrides.too_many"
        row = await db.get(VolumeOverride, (manga_id, str(vol)))
        if row is None:
            row = VolumeOverride(manga_id=manga_id, volume=str(vol))
            db.add(row)
        row.first_chapter, row.last_chapter = str(start), str(end)
        await db.commit()
        log.info("volumes.override_saved", manga_id=manga_id, volume=str(vol))
        return None

    async def remove_override(self, db: AsyncSession, manga_id: int, volume: str) -> None:
        number = parse_number(volume)
        if number is None:
            return
        await db.execute(
            delete(VolumeOverride).where(
                VolumeOverride.manga_id == manga_id, VolumeOverride.volume == str(number)
            )
        )
        await db.commit()

    # ------------------------------------------------------------ volume map
    async def volume_lookup(
        self,
        db: AsyncSession,
        manga_id: int,
        source_lang: str | None = None,
        chapters: Iterable[SourceChapter] = (),
    ) -> VolumeLookup:
        """MangaDex map, with the owner's manual volumes on top."""
        ranges = tuple(await self.overrides(db, manga_id))
        lookup = await self._mangadex_lookup(db, manga_id, source_lang)
        if not ranges:
            return lookup
        vmap = apply_overrides(lookup.vmap, ranges, _source_numbers(chapters))
        return replace(lookup, vmap=vmap, overrides=ranges)

    async def _mangadex_lookup(
        self, db: AsyncSession, manga_id: int, source_lang: str | None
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


def _to_range(row: VolumeOverride) -> VolumeRange | None:
    volume, first, last = (
        parse_number(v) for v in (row.volume, row.first_chapter, row.last_chapter)
    )
    if volume is None or first is None or last is None:
        return None
    return VolumeRange(volume, first, last)


def _source_numbers(chapters: Iterable[SourceChapter]) -> set[Decimal]:
    """Chapter numbers the source offers (whole-volume items left out)."""
    return {
        n
        for c in chapters
        if volume_item_number(c.name) is None and (n := source_number(c.number)) is not None
    }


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
