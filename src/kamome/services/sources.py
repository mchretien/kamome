"""Source configuration, all through Suwayomi's API: extension repository,
FlareSolverr and extensions. kamome never names or ships a source."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.adapters.suwayomi.interface import SuwayomiError, SuwayomiGateway
from kamome.adapters.suwayomi.models import Extension, FlareSolverrState
from kamome.logging_setup import get_logger
from kamome.services.settings import SettingsService

log = get_logger(__name__)


class SourcesError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ExtensionFilter:
    query: str = ""
    lang: str = ""
    installed_only: bool = False


def validate_repo_url(value: str) -> str:
    url = value.strip()
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise SourcesError("sources.invalid_url")
    return url


def filter_extensions(extensions: list[Extension], flt: ExtensionFilter) -> list[Extension]:
    query = flt.query.strip().lower()
    selected = [
        e
        for e in extensions
        if (not query or query in e.name.lower() or query in e.pkg_name.lower())
        and (not flt.lang or e.lang == flt.lang)
        and (not flt.installed_only or e.installed)
    ]
    # Installed first, then by name; obsolete ones last.
    return sorted(selected, key=lambda e: (e.obsolete, not e.installed, e.name.lower(), e.lang))


class SourcesService:
    def __init__(
        self,
        suwayomi: SuwayomiGateway,
        prefs: SettingsService,
        flaresolverr_url: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.suwayomi = suwayomi
        self.prefs = prefs
        self.flaresolverr_url = flaresolverr_url
        self._transport = transport

    async def sync(self, db: AsyncSession) -> None:
        """Re-apply kamome's expectations to Suwayomi (idempotent, at startup)."""
        enabled = await self.prefs.get(db, "sources.flaresolverr_enabled")
        await self.suwayomi.configure(
            download_as_cbz=True,
            flaresolverr=FlareSolverrState(enabled=enabled, url=self.flaresolverr_url),
        )
        repo = await self.prefs.get(db, "sources.repo_url")
        if repo:
            stores = await self.suwayomi.list_extension_stores()
            if repo not in {s.index_url for s in stores}:
                await self.suwayomi.add_extension_store(repo)
                log.info("sources.repo_restored")

    async def set_repo(self, db: AsyncSession, value: str) -> list[Extension]:
        url = validate_repo_url(value)
        previous = await self.prefs.get(db, "sources.repo_url")
        stores = {s.index_url for s in await self.suwayomi.list_extension_stores()}
        if url not in stores:
            try:
                await self.suwayomi.add_extension_store(url)
            except SuwayomiError as exc:
                log.warning("sources.repo_rejected", error=exc.code)
                raise SourcesError("sources.repo_rejected") from exc
        if previous and previous != url and previous in stores:
            await self.suwayomi.remove_extension_store(previous)
        await self.prefs.set_many(db, {"sources.repo_url": url})
        return await self.suwayomi.fetch_extensions()

    async def remove_repo(self, db: AsyncSession) -> None:
        current = await self.prefs.get(db, "sources.repo_url")
        if current:
            stores = {s.index_url for s in await self.suwayomi.list_extension_stores()}
            if current in stores:
                await self.suwayomi.remove_extension_store(current)
        await self.prefs.clear(db, "sources.repo_url")

    async def install_extension(self, pkg_name: str) -> Extension:
        """Install, refreshing Suwayomi's catalogue once if it looks stale.

        Suwayomi remembers each extension's APK URL, which dies when the
        repository publishes a new release. That surfaces as a GraphQL error;
        other failures (timeout, unreachable...) would not be cured by a refresh.
        """
        try:
            return await self.suwayomi.install_extension(pkg_name)
        except SuwayomiError as exc:
            if exc.code != "suwayomi.graphql_error":
                raise
            log.info("sources.catalogue_refresh", pkg=pkg_name, error=exc.code)
        try:
            await self.suwayomi.fetch_extensions()
        except SuwayomiError as exc:
            log.warning("sources.catalogue_refresh_failed", pkg=pkg_name, error=exc.code)
            raise SourcesError("sources.install_failed") from exc
        try:
            extension = await self.suwayomi.install_extension(pkg_name)
        except SuwayomiError as exc:
            log.warning("sources.install_retry_failed", pkg=pkg_name, error=exc.code)
            raise SourcesError("sources.install_failed") from exc
        log.info("sources.install_retry_succeeded", pkg=pkg_name)
        return extension

    async def find_extension(self, pkg_name: str) -> Extension | None:
        """The extension as Suwayomi knows it; None if unknown or Suwayomi fails."""
        try:
            extensions = await self.suwayomi.list_extensions()
        except SuwayomiError:
            return None
        return next((e for e in extensions if e.pkg_name == pkg_name), None)

    async def set_flaresolverr(self, db: AsyncSession, enabled: bool) -> None:
        await self.suwayomi.configure(
            flaresolverr=FlareSolverrState(enabled=enabled, url=self.flaresolverr_url)
        )
        await self.prefs.set_many(db, {"sources.flaresolverr_enabled": enabled})

    async def flaresolverr_healthy(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5.0, transport=self._transport) as client:
                response = await client.get(f"{self.flaresolverr_url}/health")
        except httpx.HTTPError:
            return False
        return response.status_code == 200
