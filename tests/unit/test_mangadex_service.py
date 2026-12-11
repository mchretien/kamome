"""MangaDex cache (TTL, stale fallback), suggestions and links."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.adapters.crypto import SecretBox, load_or_create_key
from kamome.adapters.mangadex import MangaDexError
from kamome.db.engine import create_engine, run_migrations, sessionmaker
from kamome.services.mangadex import MangaDexService
from kamome.services.settings import SettingsService
from tests.fakes import MD_ID, MD_OTHER, FakeMangaDex, md_manga, seeded_mangadex


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[AsyncSession]:
    path = tmp_path / "t.db"
    run_migrations(path)
    engine = create_engine(path)
    async with sessionmaker(engine)() as session:
        yield session
    await engine.dispose()


@pytest.fixture
def gateway() -> FakeMangaDex:
    return seeded_mangadex()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def service(tmp_path: Path, gateway: FakeMangaDex, clock: Clock) -> MangaDexService:
    prefs = SettingsService(SecretBox(load_or_create_key(tmp_path / "k")), environ={})
    return MangaDexService(gateway, prefs, clock=clock)


async def test_aggregate_is_cached_for_ttl(
    service: MangaDexService, gateway: FakeMangaDex, clock: Clock, db: AsyncSession
) -> None:
    await service.aggregate(db, MD_ID)
    await service.aggregate(db, MD_ID)
    assert gateway.calls.count(f"aggregate:{MD_ID}:all") == 1
    clock.now += timedelta(hours=25)
    agg, stale = await service.aggregate(db, MD_ID)
    assert gateway.calls.count(f"aggregate:{MD_ID}:all") == 2
    assert not stale
    assert agg.volumes["1"] == ["1", "2", "3"]


async def test_ttl_is_configurable(
    service: MangaDexService, gateway: FakeMangaDex, clock: Clock, db: AsyncSession
) -> None:
    await service.prefs.set_many(db, {"mangadex.cache_hours": 1})
    await service.aggregate(db, MD_ID)
    clock.now += timedelta(hours=2)
    await service.aggregate(db, MD_ID)
    assert gateway.calls.count(f"aggregate:{MD_ID}:all") == 2


async def test_stale_cache_is_used_when_mangadex_is_down(
    service: MangaDexService, gateway: FakeMangaDex, clock: Clock, db: AsyncSession
) -> None:
    await service.aggregate(db, MD_ID)
    clock.now += timedelta(days=3)
    gateway.down = True
    agg, stale = await service.aggregate(db, MD_ID)
    assert stale and agg.volumes
    with pytest.raises(MangaDexError):
        await service.aggregate(db, MD_OTHER)


async def test_forget_aggregate(
    service: MangaDexService, gateway: FakeMangaDex, db: AsyncSession
) -> None:
    await service.aggregate(db, MD_ID)
    await service.forget_aggregate(db, MD_ID)
    await service.aggregate(db, MD_ID)
    assert gateway.calls.count(f"aggregate:{MD_ID}:all") == 2


async def test_suggestions_are_ranked_and_search_is_cached(
    service: MangaDexService, gateway: FakeMangaDex, db: AsyncSession
) -> None:
    ranked = await service.suggestions(db, "sample saga")
    assert ranked[0].manga.id == MD_ID
    assert ranked[0].strong
    assert not ranked[1].strong
    await service.suggestions(db, "Sample  Saga!")
    assert len([c for c in gateway.calls if c.startswith("search:")]) == 1


async def test_alt_titles_count_for_matching(
    service: MangaDexService, gateway: FakeMangaDex, db: AsyncSession
) -> None:
    ranked = await service.suggestions(db, "Saga d'exemple")
    assert ranked[0].manga.id == MD_ID and ranked[0].score == 1.0


async def test_link_and_volume_lookup(service: MangaDexService, db: AsyncSession) -> None:
    assert (await service.volume_lookup(db, 7)).vmap is None
    link = await service.link(db, 7, MD_ID)
    assert link.title == "Sample Saga"
    lookup = await service.volume_lookup(db, 7)
    assert lookup.vmap is not None
    assert lookup.vmap.chapter_to_volume[Decimal(4)] == Decimal(2)
    await service.link(db, 7, MD_OTHER)  # relink replaces
    assert (await service.get_link(db, 7)).mangadex_id == MD_OTHER  # type: ignore[union-attr]
    await service.unlink(db, 7)
    assert await service.get_link(db, 7) is None


async def test_numbers_reset_flag_disables_mapping(
    service: MangaDexService, gateway: FakeMangaDex, db: AsyncSession
) -> None:
    gateway.titles[MD_ID] = md_manga(MD_ID, "Sample Saga", reset=True)
    await service.link(db, 7, MD_ID)
    lookup = await service.volume_lookup(db, 7)
    assert lookup.vmap is not None and not lookup.vmap.reliable


async def test_lookup_reports_mangadex_errors(
    service: MangaDexService, gateway: FakeMangaDex, db: AsyncSession
) -> None:
    await service.link(db, 7, MD_ID)
    gateway.down = True
    lookup = await service.volume_lookup(db, 7)
    assert lookup.vmap is None and lookup.error == "mangadex.unreachable"
    with pytest.raises(MangaDexError):
        await service.link(db, 8, MD_OTHER)


async def test_mapping_merges_languages_and_never_guesses(
    service: MangaDexService, gateway: FakeMangaDex, db: AsyncSession
) -> None:
    from kamome.domain.volumes import Aggregate

    gateway.lang_aggregates = {
        # French: chapters 1-6; English: 1-8 but puts chapter 6 in volume 3 (disagreement).
        (MD_ID, "fr"): Aggregate(volumes={"1": ["1", "2", "3"], "2": ["4", "5", "6"]}),
        (MD_ID, "en"): Aggregate(
            volumes={"1": ["1", "2", "3"], "2": ["4", "5"], "3": ["6", "7", "8"]}
        ),
    }
    await service.link(db, 7, MD_ID)
    lookup = await service.volume_lookup(db, 7, "fr")
    vmap = lookup.vmap
    assert vmap is not None
    assert vmap.chapter_to_volume[Decimal(4)] == Decimal(2)
    assert vmap.chapter_to_volume[Decimal(8)] == Decimal(3)  # only English knows it
    # French and English disagree on chapter 6: the all-languages majority
    # (volume 2 in the seeded aggregate) settles it.
    assert vmap.chapter_to_volume[Decimal(6)] == Decimal(2)
    assert f"aggregate:{MD_ID}:all" in gateway.calls


async def test_all_languages_aggregate_fills_the_gaps(
    service: MangaDexService, gateway: FakeMangaDex, db: AsyncSession
) -> None:
    from kamome.domain.volumes import Aggregate

    gateway.lang_aggregates = {(MD_ID, "xx"): Aggregate(volumes={})}  # every language empty
    await service.link(db, 7, MD_ID)
    lookup = await service.volume_lookup(db, 7, "fr")
    assert f"aggregate:{MD_ID}:all" in gateway.calls
    assert lookup.vmap is not None and lookup.vmap.chapter_to_volume


async def test_language_maps_win_over_the_majority(
    service: MangaDexService, gateway: FakeMangaDex, db: AsyncSession
) -> None:
    from kamome.domain.volumes import Aggregate

    gateway.lang_aggregates = {(MD_ID, "fr"): Aggregate(volumes={"1": ["1", "2", "3", "4"]})}
    await service.link(db, 7, MD_ID)
    vmap = (await service.volume_lookup(db, 7, "fr")).vmap
    assert vmap is not None
    assert vmap.chapter_to_volume[Decimal(4)] == Decimal(1)  # French says 1, majority says 2
    assert vmap.chapter_to_volume[Decimal(7)] == Decimal(3)  # only the majority knows it


async def test_aggregate_cache_keeps_counts_and_reads_old_entries(
    service: MangaDexService, gateway: FakeMangaDex, db: AsyncSession
) -> None:
    from kamome.db.models import MangaDexCache, utcnow
    from kamome.domain.volumes import Aggregate

    gateway.aggregates[MD_ID] = Aggregate(volumes={"1": ["1"]}, counts={("1", "1"): 5})
    first, _ = await service.aggregate(db, MD_ID)
    cached, _ = await service.aggregate(db, MD_ID)
    assert cached.counts == {("1", "1"): 5} and first == cached
    db.add(MangaDexCache(key="aggregate:old:all", payload='{"2": ["3"]}', fetched_at=utcnow()))
    await db.commit()
    old, _ = await service.aggregate(db, "old")
    assert dict(old.volumes) == {"2": ["3"]} and old.counts == {}


async def test_expired_cache_entry_is_replaced(
    service: MangaDexService, gateway: FakeMangaDex, db: AsyncSession
) -> None:
    from datetime import timedelta

    from kamome.db.models import MangaDexCache

    await service.aggregate(db, MD_ID)
    row = await db.get(MangaDexCache, f"aggregate:{MD_ID}:all")
    assert row is not None
    row.fetched_at = service.clock() - timedelta(days=3)
    await db.commit()
    await service.aggregate(db, MD_ID)  # refetched and upserted, no duplicate key error
    assert gateway.calls.count(f"aggregate:{MD_ID}:all") == 2


async def test_main_title_match_ranks_first(
    service: MangaDexService, gateway: FakeMangaDex, db: AsyncSession
) -> None:
    gateway.titles = {
        MD_OTHER: md_manga(MD_OTHER, "Sample Saga Academy", alt=("Sample Saga",)),
        MD_ID: md_manga(MD_ID, "Sample Saga"),
    }
    ranked = await service.suggestions(db, "Sample Saga")
    assert [s.manga.id for s in ranked] == [MD_ID, MD_OTHER]


async def test_manual_volumes_are_saved_validated_and_applied(
    service: MangaDexService, gateway: FakeMangaDex, db: AsyncSession
) -> None:
    from tests.fakes import chapter

    chapters = [chapter(i, float(i)) for i in range(1, 13)]
    assert await service.set_override(db, 7, "4", "11", "12") is None
    assert await service.set_override(db, 7, "4", "11", "13") is None  # replaced
    assert await service.set_override(db, 7, "5", "13", "14") == "overrides.overlap"
    assert await service.set_override(db, 7, "x", "1", "2") == "overrides.invalid"
    assert await service.set_override(db, 7, "0", "1", "2") == "overrides.invalid"
    assert await service.set_override(db, 7, "6", "20", "19") == "overrides.order"
    assert await service.set_override(db, 7, "5", "14,5", "15") is None  # comma accepted

    ranges = await service.overrides(db, 7)
    assert [(r.volume, r.first, r.last) for r in ranges] == [
        (Decimal(4), Decimal(11), Decimal(13)),
        (Decimal(5), Decimal("14.5"), Decimal(15)),
    ]
    assert await service.overrides(db, 8) == []

    # Without a MangaDex link, the manual volumes alone make a map.
    lookup = await service.volume_lookup(db, 7, chapters=chapters)
    assert lookup.link is None and lookup.vmap is not None
    assert lookup.vmap.chapter_to_volume[Decimal(12)] == Decimal(4)
    assert len(lookup.overrides) == 2

    # With a link, they sit on top of MangaDex (chapter 10 has no volume there).
    await service.link(db, 7, MD_ID)
    lookup = await service.volume_lookup(db, 7, chapters=chapters)
    assert lookup.vmap is not None
    assert lookup.vmap.chapter_to_volume[Decimal(1)] == Decimal(1)
    assert lookup.vmap.chapter_to_volume[Decimal(11)] == Decimal(4)
    assert lookup.vmap.manual == {Decimal(4), Decimal(5)}

    # MangaDex down: the manual volumes still apply.
    gateway.down = True
    await service.forget_aggregate(db, MD_ID)
    lookup = await service.volume_lookup(db, 7, chapters=chapters)
    assert lookup.error == "mangadex.unreachable"
    assert lookup.vmap is not None and Decimal(12) in lookup.vmap.chapter_to_volume

    await service.remove_override(db, 7, "4")
    await service.remove_override(db, 7, "not a number")
    assert [r.volume for r in await service.overrides(db, 7)] == [Decimal(5)]


async def test_clear_best_match_is_linked_automatically(
    service: MangaDexService, db: AsyncSession
) -> None:
    link = await service.auto_link(db, 7, "Sample Saga")
    assert link is not None and link.mangadex_id == MD_ID and link.automatic
    assert await service.auto_link(db, 7, "Sample Saga") is None  # already linked


async def test_weak_match_is_not_linked(service: MangaDexService, db: AsyncSession) -> None:
    assert await service.auto_link(db, 7, "Completely Different Title") is None
    assert await service.get_link(db, 7) is None


async def test_removed_link_is_never_made_again_on_its_own(
    service: MangaDexService, db: AsyncSession
) -> None:
    await service.auto_link(db, 7, "Sample Saga")
    await service.unlink(db, 7)
    assert await service.auto_link(db, 7, "Sample Saga") is None
    # Picking a title by hand still works, and is not flagged as automatic.
    link = await service.link(db, 7, MD_ID)
    assert not link.automatic


async def test_auto_link_skips_when_mangadex_is_down(
    service: MangaDexService, db: AsyncSession, gateway: FakeMangaDex
) -> None:
    gateway.down = True
    assert await service.auto_link(db, 7, "Sample Saga") is None
