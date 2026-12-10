"""Search history and recently opened mangas, so a search never has to be
typed again. Kept short: older entries are dropped as new ones come in."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.db.models import RecentManga, SearchHistory, utcnow

SEARCHES_KEPT = 20
MANGAS_KEPT = 12
QUERY_MAX = 300


def tidy(query: str) -> str:
    return " ".join(query.split())[:QUERY_MAX]


class HistoryService:
    def __init__(self, clock: Callable[[], datetime] = utcnow) -> None:
        self.clock = clock

    async def record_search(self, db: AsyncSession, query: str) -> None:
        text = tidy(query)
        if not text:
            return
        key = text.casefold()
        entry = await db.scalar(select(SearchHistory).where(SearchHistory.key == key))
        if entry is None:
            entry = SearchHistory(key=key)
            db.add(entry)
        entry.query, entry.searched_at = text, self.clock()
        await db.flush()
        old = (
            select(SearchHistory.id)
            .order_by(SearchHistory.searched_at.desc(), SearchHistory.id.desc())
            .offset(SEARCHES_KEPT)
        )
        await db.execute(delete(SearchHistory).where(SearchHistory.id.in_(old)))
        await db.commit()

    async def searches(self, db: AsyncSession, limit: int = SEARCHES_KEPT) -> list[str]:
        rows = await db.scalars(
            select(SearchHistory.query)
            .order_by(SearchHistory.searched_at.desc(), SearchHistory.id.desc())
            .limit(limit)
        )
        return list(rows.all())

    async def record_manga(
        self, db: AsyncSession, manga_id: int, title: str, thumbnail_url: str
    ) -> None:
        entry = await db.get(RecentManga, manga_id)
        if entry is None:
            entry = RecentManga(manga_id=manga_id)
            db.add(entry)
        entry.title, entry.thumbnail_url = title[:500], thumbnail_url[:500]
        entry.opened_at = self.clock()
        await db.flush()
        old = (
            select(RecentManga.manga_id).order_by(RecentManga.opened_at.desc()).offset(MANGAS_KEPT)
        )
        await db.execute(delete(RecentManga).where(RecentManga.manga_id.in_(old)))
        await db.commit()

    async def mangas(self, db: AsyncSession, limit: int = MANGAS_KEPT) -> list[RecentManga]:
        rows = await db.scalars(
            select(RecentManga).order_by(RecentManga.opened_at.desc()).limit(limit)
        )
        return list(rows.all())

    async def clear(self, db: AsyncSession) -> None:
        await db.execute(delete(SearchHistory))
        await db.execute(delete(RecentManga))
        await db.commit()
