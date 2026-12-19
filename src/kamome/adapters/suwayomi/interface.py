"""The contract the rest of kamome relies on. Tests swap in a fake."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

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


class SuwayomiError(Exception):
    """Suwayomi call failed. ``code`` is a stable, translatable identifier."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class SuwayomiGateway(Protocol):
    async def about(self) -> ServerInfo: ...

    async def get_flaresolverr(self) -> FlareSolverrState: ...

    async def configure(
        self, *, download_as_cbz: bool | None = None, flaresolverr: FlareSolverrState | None = None
    ) -> None: ...

    async def list_extension_stores(self) -> list[ExtensionStore]: ...

    async def add_extension_store(self, index_url: str) -> ExtensionStore: ...

    async def remove_extension_store(self, index_url: str) -> None: ...

    async def fetch_extensions(self) -> list[Extension]: ...

    async def list_extensions(self) -> list[Extension]: ...

    async def install_extension(self, pkg_name: str) -> Extension: ...

    async def uninstall_extension(self, pkg_name: str) -> Extension: ...

    async def list_sources(self) -> list[Source]: ...

    async def search_source(self, source_id: str, query: str, page: int = 1) -> list[MangaSummary]:
        """Search one source (Suwayomi asks the extension, so it can be slow)."""
        ...

    async def get_manga(self, manga_id: int) -> MangaDetail:
        """Manga and chapters as stored by Suwayomi (no call to the source)."""
        ...

    async def refresh_manga(self, manga_id: int) -> MangaDetail:
        """Ask the source for fresh details and chapter list."""
        ...

    async def enqueue_downloads(self, chapter_ids: list[int]) -> None:
        """Queue chapters in Suwayomi's downloader and make sure it runs."""
        ...

    async def dequeue_downloads(self, chapter_ids: list[int]) -> None:
        """Take chapters out of Suwayomi's download queue (not yet downloaded)."""
        ...

    async def delete_downloaded(self, chapter_ids: list[int]) -> None:
        """Delete the CBZ files of downloaded chapters from Suwayomi's disk."""
        ...

    async def find_manga(self, source_id: str, url: str) -> int | None:
        """Id of the manga Suwayomi knows at this source and URL, if any."""
        ...

    async def download_state(self, chapter_ids: list[int]) -> dict[int, ChapterDownload]: ...

    async def fetch_cbz(self, chapter_id: int, destination: Path, max_bytes: int) -> int:
        """Copy a downloaded chapter (CBZ) to ``destination``; returns its size."""
        ...
