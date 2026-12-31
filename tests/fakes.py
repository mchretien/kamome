"""In-memory stand-ins for external systems (Suwayomi, SMTP)."""

from __future__ import annotations

import asyncio
import io
import zipfile
from dataclasses import dataclass, field, replace
from email.message import EmailMessage
from pathlib import Path

from kamome.adapters.dropbox import DropboxError
from kamome.adapters.kcc import KccError, KccJob
from kamome.adapters.mangadex import MangaDexError, MangaDexManga
from kamome.adapters.smtp import SmtpConfig, SmtpError
from kamome.adapters.suwayomi.interface import SuwayomiError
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
from kamome.domain.volumes import Aggregate, SourceChapter

REPO = "https://repo.example.org/index.min.json"
PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


def make_cbz(pages: int = 3, prefix: str = "") -> bytes:
    """A tiny chapter archive: ``pages`` 1-pixel PNG images."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for page in range(1, pages + 1):
            archive.writestr(f"{prefix}{page:03d}.png", PNG_1PX)
    return buffer.getvalue()


def make_extension(pkg: str, name: str, lang: str = "en", *, installed: bool = False) -> Extension:
    return Extension(
        pkg_name=pkg,
        name=name,
        lang=lang,
        version="1.4.2",
        icon_url=f"/api/v1/extension/icon/{pkg}.apk",
        installed=installed,
        has_update=False,
        obsolete=False,
        content_warning="SAFE",
        store_index_url=REPO,
    )


@dataclass
class FakeSuwayomi:
    stores: list[ExtensionStore] = field(default_factory=list)
    extensions: dict[str, Extension] = field(default_factory=dict)
    flaresolverr: FlareSolverrState = field(
        default_factory=lambda: FlareSolverrState(enabled=False, url="http://localhost:8191")
    )
    download_as_cbz: bool = False
    down: bool = False
    reject_repos: bool = False
    sources: list[Source] = field(default_factory=list)
    catalog: dict[str, list[MangaSummary]] = field(default_factory=dict)
    mangas: dict[int, MangaDetail] = field(default_factory=dict)
    fresh_chapters: dict[int, tuple[SourceChapter, ...]] = field(default_factory=dict)
    slow_sources: set[str] = field(default_factory=set)
    refresh_fails: bool = False
    refresh_calls: int = 0
    downloaded: set[int] = field(default_factory=set)
    download_queue: dict[int, ChapterDownload] = field(default_factory=dict)
    failing_downloads: set[int] = field(default_factory=set)
    stalled_downloads: set[int] = field(default_factory=set)
    enqueued: list[int] = field(default_factory=list)
    dequeued: list[int] = field(default_factory=list)
    fetched: list[int] = field(default_factory=list)
    missing_cbz: set[int] = field(default_factory=set)
    deleted: list[int] = field(default_factory=list)
    delete_fails: bool = False
    stale_extensions: set[str] = field(default_factory=set)  # old APK URL, fixed by a fetch
    broken_extensions: set[str] = field(default_factory=set)  # APK missing even after a fetch
    install_error: str | None = None
    fetch_error: str | None = None
    install_calls: list[str] = field(default_factory=list)
    uninstall_calls: list[str] = field(default_factory=list)
    fetch_calls: int = 0

    def _check(self) -> None:
        if self.down:
            raise SuwayomiError("suwayomi.unreachable")

    async def about(self) -> ServerInfo:
        self._check()
        return ServerInfo(name="Suwayomi-Server", version="v0.0.0-test", build_type="Stable")

    async def get_flaresolverr(self) -> FlareSolverrState:
        self._check()
        return self.flaresolverr

    async def configure(
        self, *, download_as_cbz: bool | None = None, flaresolverr: FlareSolverrState | None = None
    ) -> None:
        self._check()
        if download_as_cbz is not None:
            self.download_as_cbz = download_as_cbz
        if flaresolverr is not None:
            self.flaresolverr = flaresolverr

    async def list_extension_stores(self) -> list[ExtensionStore]:
        self._check()
        return list(self.stores)

    async def add_extension_store(self, index_url: str) -> ExtensionStore:
        self._check()
        if self.reject_repos:
            raise SuwayomiError("suwayomi.graphql_error", "invalid store")
        store = ExtensionStore(index_url=index_url, name="Example store")
        self.stores.append(store)
        return store

    async def remove_extension_store(self, index_url: str) -> None:
        self._check()
        self.stores = [s for s in self.stores if s.index_url != index_url]

    async def fetch_extensions(self) -> list[Extension]:
        self._check()
        self.fetch_calls += 1
        if self.fetch_error:
            raise SuwayomiError(self.fetch_error)
        self.stale_extensions.clear()
        if self.stores and not self.extensions:
            for ext in (
                make_extension("org.example.alpha", "Alpha Comics"),
                make_extension("org.example.beta", "Beta Scans", "fr"),
                make_extension("org.example.gamma", "Gamma Reader", "es"),
            ):
                self.extensions[ext.pkg_name] = ext
        return list(self.extensions.values())

    async def list_extensions(self) -> list[Extension]:
        self._check()
        return list(self.extensions.values())

    async def install_extension(self, pkg_name: str) -> Extension:
        self._check()
        self.install_calls.append(pkg_name)
        if self.install_error:
            raise SuwayomiError(self.install_error)
        if pkg_name in self.stale_extensions | self.broken_extensions:
            raise SuwayomiError("suwayomi.graphql_error", "HTTP error 404")
        if pkg_name not in self.extensions:
            raise SuwayomiError("suwayomi.extension_not_found", pkg_name)
        self.extensions[pkg_name] = replace(self.extensions[pkg_name], installed=True)
        return self.extensions[pkg_name]

    async def uninstall_extension(self, pkg_name: str) -> Extension:
        self._check()
        self.uninstall_calls.append(pkg_name)
        if pkg_name in self.broken_extensions:
            raise SuwayomiError("suwayomi.graphql_error", "cannot uninstall")
        self.extensions[pkg_name] = replace(self.extensions[pkg_name], installed=False)
        return self.extensions[pkg_name]

    async def list_sources(self) -> list[Source]:
        self._check()
        return list(self.sources)

    async def search_source(self, source_id: str, query: str, page: int = 1) -> list[MangaSummary]:
        self._check()
        if source_id in self.slow_sources:
            await asyncio.sleep(3600)
        needle = query.lower()
        return [m for m in self.catalog.get(source_id, []) if needle in m.title.lower()]

    async def get_manga(self, manga_id: int) -> MangaDetail:
        self._check()
        if manga_id not in self.mangas:
            raise SuwayomiError("suwayomi.graphql_error", "manga not found")
        return self.mangas[manga_id]

    async def refresh_manga(self, manga_id: int) -> MangaDetail:
        manga = await self.get_manga(manga_id)
        self.refresh_calls += 1
        if self.refresh_fails:
            raise SuwayomiError("suwayomi.unreachable")
        chapters = self.fresh_chapters.get(manga_id, manga.chapters)
        self.mangas[manga_id] = replace(manga, initialized=True, chapters=chapters)
        return self.mangas[manga_id]

    async def enqueue_downloads(self, chapter_ids: list[int]) -> None:
        self._check()
        for cid in chapter_ids:
            self.enqueued.append(cid)
            if cid not in self.downloaded:
                self.download_queue[cid] = ChapterDownload(cid, downloaded=False, state="QUEUED")

    async def dequeue_downloads(self, chapter_ids: list[int]) -> None:
        self._check()
        for cid in chapter_ids:
            self.dequeued.append(cid)
            self.download_queue.pop(cid, None)

    async def delete_downloaded(self, chapter_ids: list[int]) -> None:
        self._check()
        if self.delete_fails:
            raise SuwayomiError("suwayomi.graphql_error", "cannot delete")
        for cid in chapter_ids:
            self.deleted.append(cid)
            self.downloaded.discard(cid)

    async def find_manga(self, source_id: str, url: str) -> int | None:
        self._check()
        return next(
            (m.id for m in self.mangas.values() if (m.source_id, m.url) == (source_id, url)),
            None,
        )

    async def download_state(self, chapter_ids: list[int]) -> dict[int, ChapterDownload]:
        """Each poll moves queued chapters forward: done, failed or stuck."""
        self._check()
        for cid, item in list(self.download_queue.items()):
            if cid in self.stalled_downloads:
                self.download_queue[cid] = replace(item, state="DOWNLOADING", progress=0.5)
            elif cid in self.failing_downloads:
                self.download_queue[cid] = replace(item, state="ERROR", tries=item.tries + 1)
            else:
                self.downloaded.add(cid)
                del self.download_queue[cid]
        return {
            cid: self.download_queue.get(cid)
            or ChapterDownload(cid, downloaded=cid in self.downloaded)
            for cid in chapter_ids
        }

    async def fetch_cbz(self, chapter_id: int, destination: Path, max_bytes: int) -> int:
        self._check()
        if chapter_id not in self.downloaded or chapter_id in self.missing_cbz:
            raise SuwayomiError("suwayomi.cbz_unavailable", "400")
        data = make_cbz(3, prefix=f"c{chapter_id}-")
        if len(data) > max_bytes:
            raise SuwayomiError("suwayomi.cbz_too_large")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        self.fetched.append(chapter_id)
        return len(data)


SOURCE = Source(
    id="1001",
    name="Example Source",
    display_name="Example Source (FR)",
    lang="fr",
    icon_url="/api/v1/extension/icon/example.apk",
)
LOCAL = Source(
    id="0", name="Local source", display_name="Local source", lang="localsourcelang", icon_url=""
)


def chapter(cid: int, number: float, name: str = "", *, scanlator: str = "") -> SourceChapter:
    return SourceChapter(
        id=cid,
        number=number,
        name=name or f"Chapter {number:g}",
        scanlator=scanlator,
        upload_date=cid,
    )


SAGA_URL = "/manga/sample-saga"


def seeded_suwayomi() -> FakeSuwayomi:
    """A fake with one source, one manga (12 chapters, one duplicate, one unnumbered)."""
    fake = FakeSuwayomi(sources=[LOCAL, SOURCE])
    fake.catalog[SOURCE.id] = [
        MangaSummary(
            id=7,
            title="Sample Saga",
            thumbnail_url="/api/v1/manga/7/thumbnail",
            source_id=SOURCE.id,
            url=SAGA_URL,
        ),
        MangaSummary(
            id=8, title="Other Story", thumbnail_url=None, source_id=SOURCE.id, url="/manga/other"
        ),
    ]
    chapters = [chapter(i, float(i)) for i in range(1, 11)]
    chapters += [chapter(11, 4.0, scanlator="Team B"), chapter(12, -1.0, "Extra: Omake")]
    fake.mangas[7] = MangaDetail(
        id=7,
        title="Sample Saga",
        author="A. Author",
        artist="",
        description="A test manga.",
        status="ONGOING",
        thumbnail_url="/api/v1/manga/7/thumbnail",
        initialized=True,
        source=SOURCE,
        chapters=tuple(chapters),
        source_id=SOURCE.id,
        url=SAGA_URL,
    )
    return fake


MD_ID = "11111111-2222-4333-8444-555555555555"
MD_OTHER = "99999999-8888-4777-8666-555555555555"


@dataclass
class FakeMangaDex:
    titles: dict[str, MangaDexManga] = field(default_factory=dict)
    aggregates: dict[str, Aggregate] = field(default_factory=dict)
    down: bool = False
    calls: list[str] = field(default_factory=list)
    lang_aggregates: dict[tuple[str, str], Aggregate] = field(default_factory=dict)

    def _check(self) -> None:
        if self.down:
            raise MangaDexError("mangadex.unreachable")

    async def search(self, title: str, limit: int = 10) -> list[MangaDexManga]:
        self.calls.append(f"search:{title}")
        self._check()
        return list(self.titles.values())[:limit]

    async def get_manga(self, manga_id: str) -> MangaDexManga:
        self.calls.append(f"manga:{manga_id}")
        self._check()
        if manga_id not in self.titles:
            raise MangaDexError("mangadex.not_found")
        return self.titles[manga_id]

    async def aggregate(self, manga_id: str, language: str | None = None) -> Aggregate:
        """Per-language aggregates if seeded, else the same structure for every language."""
        self.calls.append(f"aggregate:{manga_id}:{language or 'all'}")
        self._check()
        if language is not None and self.lang_aggregates:
            return self.lang_aggregates.get((manga_id, language), Aggregate(volumes={}))
        return self.aggregates.get(manga_id, Aggregate(volumes={}))


def md_manga(
    md_id: str, title: str, *, reset: bool = False, alt: tuple[str, ...] = ()
) -> MangaDexManga:
    return MangaDexManga(
        id=md_id,
        title=title,
        alt_titles=alt,
        year=2001,
        status="ongoing",
        content_rating="safe",
        chapter_numbers_reset=reset,
        last_volume="3",
    )


def seeded_mangadex() -> FakeMangaDex:
    fake = FakeMangaDex()
    fake.titles[MD_ID] = md_manga(MD_ID, "Sample Saga", alt=("Saga d'exemple",))
    fake.titles[MD_OTHER] = md_manga(MD_OTHER, "Sample Saga: Side Stories")
    fake.aggregates[MD_ID] = Aggregate(
        volumes={"1": ["1", "2", "3"], "2": ["4", "5", "6"], "3": ["7", "8", "9"], "none": ["10"]}
    )
    return fake


@dataclass
class FakeMailer:
    sent: list[EmailMessage] = field(default_factory=list)
    fail: bool = False
    fail_code: str = "smtp.auth_failed"
    configs: list[SmtpConfig] = field(default_factory=list)

    async def send(self, message: EmailMessage) -> None:
        if self.fail:
            raise SmtpError(self.fail_code)
        self.sent.append(message)

    def factory(self, config: SmtpConfig) -> FakeMailer:
        self.configs.append(config)
        return self


@dataclass
class FakeKcc:
    """Writes a fake EPUB of ``size`` bytes instead of running KCC."""

    size: int = 4096
    fail: bool = False
    jobs: list[KccJob] = field(default_factory=list)

    async def convert(self, job: KccJob) -> Path:
        self.jobs.append(job)
        if self.fail:
            raise KccError("kcc.failed", "boom")
        job.output_dir.mkdir(parents=True, exist_ok=True)
        output = job.output_dir / f"{job.filename}.epub"
        output.write_bytes(b"PK" + b"0" * (self.size - 2))
        return output


@dataclass
class FakeDropbox:
    """Dropbox as the Kobo sees it: a dict of path -> size, with a quota."""

    files: dict[str, int] = field(default_factory=dict)
    free: int | None = 10 * 1024**3
    folder: bool = True
    fail: str | None = None
    verifiers: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    revoked: list[str] = field(default_factory=list)

    async def exchange_code(self, app_key: str, code: str, verifier: str) -> str:
        if code != "good-code":
            raise DropboxError("dropbox.bad_code")
        self.verifiers.append(verifier)
        return f"refresh-{app_key}"

    async def access_token(self, app_key: str, refresh_token: str) -> str:
        if refresh_token != f"refresh-{app_key}":
            raise DropboxError("dropbox.auth")
        return "access-token"

    async def revoke(self, token: str) -> None:
        self.revoked.append(token)

    async def account_name(self, token: str) -> str:
        return "Sample Owner"

    async def folder_exists(self, token: str, path: str) -> bool:
        return self.folder

    async def free_space(self, token: str) -> int | None:
        return self.free

    async def upload(self, token: str, source: Path, dest: str) -> None:
        if self.fail:
            raise DropboxError(self.fail)
        size = source.stat().st_size
        if self.free is not None:
            if size > self.free:
                raise DropboxError("dropbox.full")
            self.free -= size
        self.files[dest] = size

    async def delete(self, token: str, path: str) -> None:
        self.deleted.append(path)
        size = self.files.pop(path, 0)
        if self.free is not None:
            self.free += size
