from __future__ import annotations

import pytest

from kamome.adapters.suwayomi.interface import SuwayomiError
from kamome.services.catalog import CatalogService
from tests.fakes import SOURCE, chapter, seeded_suwayomi


async def test_sources_local_last() -> None:
    sources = await CatalogService(seeded_suwayomi()).sources()
    assert [s.id for s in sources] == [SOURCE.id, "0"]


async def test_search_source_timeout() -> None:
    fake = seeded_suwayomi()
    fake.slow_sources.add(SOURCE.id)
    with pytest.raises(SuwayomiError) as info:
        await CatalogService(fake, timeout=0.05).search_source(SOURCE.id, "saga")
    assert info.value.code == "suwayomi.source_timeout"


async def test_load_refreshes_only_when_needed() -> None:
    fake = seeded_suwayomi()
    catalog = CatalogService(fake)
    await catalog.load_manga(7)
    assert fake.refresh_calls == 0
    fake.fresh_chapters[7] = (chapter(1, 1.0), chapter(99, 13.0))
    loaded = await catalog.load_manga(7, refresh=True)
    assert [c.id for c in loaded.manga.chapters] == [1, 99]


async def test_refresh_failure_keeps_known_data() -> None:
    fake = seeded_suwayomi()
    fake.refresh_fails = True
    loaded = await CatalogService(fake).load_manga(7, refresh=True)
    assert loaded.refresh_error == "suwayomi.unreachable"
    assert len(loaded.manga.chapters) == 12
