from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.adapters.crypto import SecretBox, load_or_create_key
from kamome.db.engine import create_engine, run_migrations, sessionmaker
from kamome.services.settings import SettingsService
from kamome.services.sources import (
    ExtensionFilter,
    SourcesError,
    SourcesService,
    filter_extensions,
    validate_repo_url,
)
from tests.fakes import REPO, FakeSuwayomi, make_extension

OTHER = "https://other.example.net/index.min.json"


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[AsyncSession]:
    path = tmp_path / "t.db"
    run_migrations(path)
    engine = create_engine(path)
    async with sessionmaker(engine)() as session:
        yield session
    await engine.dispose()


@pytest.fixture
def gateway() -> FakeSuwayomi:
    return FakeSuwayomi()


@pytest.fixture
def service(tmp_path: Path, gateway: FakeSuwayomi) -> SourcesService:
    prefs = SettingsService(SecretBox(load_or_create_key(tmp_path / "k")), environ={})
    return SourcesService(gateway, prefs, "http://flaresolverr:8191")


@pytest.mark.parametrize("value", ["", "ftp://x.example.org/i.json", "not a url", "https://"])
def test_invalid_repo_urls(value: str) -> None:
    with pytest.raises(SourcesError):
        validate_repo_url(value)


def test_filter_and_order() -> None:
    exts = [
        make_extension("org.example.b", "Beta", "fr"),
        make_extension("org.example.a", "Alpha", "en"),
        make_extension("org.example.c", "Gamma", "en", installed=True),
    ]
    assert [e.name for e in filter_extensions(exts, ExtensionFilter())] == [
        "Gamma",
        "Alpha",
        "Beta",
    ]
    assert [e.name for e in filter_extensions(exts, ExtensionFilter(lang="fr"))] == ["Beta"]
    assert [e.name for e in filter_extensions(exts, ExtensionFilter(query="alp"))] == ["Alpha"]
    assert [e.name for e in filter_extensions(exts, ExtensionFilter(installed_only=True))] == [
        "Gamma"
    ]


async def test_set_repo_replaces_previous(
    service: SourcesService, gateway: FakeSuwayomi, db: AsyncSession
) -> None:
    extensions = await service.set_repo(db, f"  {REPO} ")
    assert len(extensions) == 3
    assert await service.prefs.get(db, "sources.repo_url") == REPO
    await service.set_repo(db, OTHER)
    assert [s.index_url for s in gateway.stores] == [OTHER]


async def test_rejected_repo_is_not_saved(
    service: SourcesService, gateway: FakeSuwayomi, db: AsyncSession
) -> None:
    gateway.reject_repos = True
    with pytest.raises(SourcesError) as info:
        await service.set_repo(db, REPO)
    assert info.value.code == "sources.repo_rejected"
    assert await service.prefs.get(db, "sources.repo_url") == ""


async def test_sync_restores_repo_and_settings(
    service: SourcesService, gateway: FakeSuwayomi, db: AsyncSession
) -> None:
    await service.set_repo(db, REPO)
    await service.set_flaresolverr(db, True)
    gateway.stores.clear()
    gateway.download_as_cbz = False
    await service.sync(db)
    assert gateway.download_as_cbz
    assert gateway.flaresolverr.enabled
    assert gateway.flaresolverr.url == "http://flaresolverr:8191"
    assert [s.index_url for s in gateway.stores] == [REPO]


async def test_remove_repo(
    service: SourcesService, gateway: FakeSuwayomi, db: AsyncSession
) -> None:
    await service.set_repo(db, REPO)
    await service.remove_repo(db)
    assert gateway.stores == []
    assert await service.prefs.get(db, "sources.repo_url") == ""


async def test_flaresolverr_health(tmp_path: Path, gateway: FakeSuwayomi) -> None:
    prefs = SettingsService(SecretBox(load_or_create_key(tmp_path / "k")), environ={})

    def ok(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/health"
        return httpx.Response(200, json={"status": "ok"})

    def down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    up = SourcesService(gateway, prefs, "http://f:8191", transport=httpx.MockTransport(ok))
    dead = SourcesService(gateway, prefs, "http://f:8191", transport=httpx.MockTransport(down))
    assert await up.flaresolverr_healthy()
    assert not await dead.flaresolverr_healthy()
