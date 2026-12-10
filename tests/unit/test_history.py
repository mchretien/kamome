"""Search history and recent mangas stay short, newest first."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.db.engine import create_engine, run_migrations, sessionmaker
from kamome.services.history import MANGAS_KEPT, SEARCHES_KEPT, HistoryService


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[AsyncSession]:
    path = tmp_path / "kamome.db"
    run_migrations(path)
    engine = create_engine(path)
    async with sessionmaker(engine)() as session:
        yield session
    await engine.dispose()


def ticking() -> HistoryService:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    ticks = iter(range(10_000))
    return HistoryService(clock=lambda: start + timedelta(seconds=next(ticks)))


async def test_history_keeps_the_latest_entries(db: AsyncSession) -> None:
    history = ticking()
    for i in range(SEARCHES_KEPT + 5):
        await history.record_search(db, f"saga {i}")
    await history.record_search(db, "SAGA 7")  # an old one, searched again
    searches = await history.searches(db)
    assert len(searches) == SEARCHES_KEPT
    assert searches[0] == "SAGA 7" and searches[1] == f"saga {SEARCHES_KEPT + 4}"
    assert "saga 0" not in searches

    for i in range(MANGAS_KEPT + 3):
        await history.record_manga(db, i, f"Manga {i}", "")
    mangas = await history.mangas(db)
    assert len(mangas) == MANGAS_KEPT and mangas[0].manga_id == MANGAS_KEPT + 2

    await history.clear(db)
    assert await history.searches(db) == [] and await history.mangas(db) == []
