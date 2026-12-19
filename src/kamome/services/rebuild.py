"""Building again, from its source, a book whose file kamome no longer keeps.

The Library's "Download" and "Send" buttons on an entry without a file queue
a new job for the same manga, kind, number and language. It goes through the
whole pipeline again: download from the source in Suwayomi, conversion,
delivery (or a download in the browser, from the Activity page).
"""

from __future__ import annotations

import json
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.adapters.suwayomi.interface import SuwayomiError, SuwayomiGateway
from kamome.adapters.suwayomi.models import MangaDetail
from kamome.db.models import Job, LibraryFile
from kamome.domain.delivery import Kind
from kamome.domain.volumes import chapters_for_labels, parse_number
from kamome.logging_setup import get_logger
from kamome.services.jobs import JobQueue, JobRequest
from kamome.services.manga_refs import MangaNotFoundError, MangaRefs

log = get_logger(__name__)


class RebuildMode(StrEnum):
    DOWNLOAD = "download"  # for the browser
    SEND = "send"  # to the e-reader (Kindle e-mail, Kobo Dropbox), even again


class RebuildError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class RebuildService:
    def __init__(self, suwayomi: SuwayomiGateway, queue: JobQueue, refs: MangaRefs) -> None:
        self.suwayomi = suwayomi
        self.queue = queue
        self.refs = refs

    async def rebuild(self, db: AsyncSession, file: LibraryFile, mode: RebuildMode) -> Job:
        """Queue the job that builds ``file`` again (or return the one already
        waiting or running for the same book)."""
        number = parse_number(file.number)
        if number is None or file.kind not in (Kind.CHAPTER, Kind.VOLUME):
            raise RebuildError("rebuild.unknown_book")
        labels = await self._labels(db, file, number)
        if not labels:
            raise RebuildError("rebuild.no_chapters")
        try:
            manga_id = await self.refs.resolve(db, file.manga_id)
        except SuwayomiError as exc:
            raise RebuildError(exc.code) from exc
        except MangaNotFoundError as exc:
            raise RebuildError(exc.code) from exc
        manga = await self._chapters(manga_id)
        # The ids of back then may be gone: find the chapters again by number.
        ids = chapters_for_labels(manga.chapters, labels)
        if ids is None:
            raise RebuildError("rebuild.chapters_gone")
        await db.refresh(file)  # resolve() may have moved it to a new manga id
        job, created = await self.queue.submit(
            db,
            JobRequest(
                kind=Kind(file.kind),
                manga_id=manga_id,
                manga_title=file.manga_title,
                number=number,
                chapter_ids=ids,
                chapter_numbers=labels,
                author=file.author,
                thumbnail_url=file.thumbnail_url,
                lang=file.lang,
                source_id=manga.source_id or file.source_id,
                manga_url=manga.url or file.manga_url,
                force_email=mode is RebuildMode.SEND,
                download_only=mode is RebuildMode.DOWNLOAD,
            ),
        )
        log.info("library.rebuild", file_id=file.id, job_id=job.id, created=created, mode=mode)
        return job

    async def _labels(self, db: AsyncSession, file: LibraryFile, number: Decimal) -> list[str]:
        """The chapters the book was made of: kept with the entry, else from
        the latest job that built it; a chapter is made of itself."""
        try:
            labels = [str(n) for n in json.loads(file.chapter_numbers or "[]")]
        except ValueError:
            labels = []
        if labels:
            return labels
        job = await db.scalar(
            select(Job)
            .where(
                Job.manga_id == file.manga_id,
                Job.kind == file.kind,
                Job.number == file.number,
            )
            .order_by(Job.id.desc())
            .limit(1)
        )
        if job is not None:
            labels = [str(n) for n in json.loads(job.chapter_numbers or "[]")]
        if not labels and file.kind == Kind.CHAPTER:
            labels = [str(number)]
        return labels

    async def _chapters(self, manga_id: int) -> MangaDetail:
        """The chapter list as the source has it now (Suwayomi's stored list
        when the source cannot be reached)."""
        try:
            return await self.suwayomi.refresh_manga(manga_id)
        except SuwayomiError as exc:
            log.info("library.rebuild_refresh_failed", manga_id=manga_id, error=exc.code)
            try:
                return await self.suwayomi.get_manga(manga_id)
            except SuwayomiError as inner:
                raise RebuildError(inner.code) from inner
