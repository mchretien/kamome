"""Persistent job queue (SQLite): submit, dedupe, recover, retry, cancel, logs."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.db.models import Job, JobLog, LibraryFile, SubscriptionChapter, utcnow
from kamome.domain.delivery import Kind, book_title, dedupe_key
from kamome.logging_setup import get_logger

log = get_logger(__name__)
ACTIVE = ("queued", "running")
MAX_INTERRUPTED_ATTEMPTS = 3


@dataclass(frozen=True, slots=True)
class JobRequest:
    kind: Kind
    manga_id: int
    manga_title: str
    number: Decimal
    chapter_ids: Sequence[int]
    chapter_numbers: Sequence[str]
    author: str = ""
    thumbnail_url: str = ""
    lang: str = "fr"
    source_id: str = ""  # where the manga lives in its source (see MangaRefs)
    manga_url: str = ""
    force_email: bool = False  # deliver again, even if already delivered
    download_only: bool = False  # for the browser: no e-mail, no Dropbox


class JobQueue:
    def __init__(self, clock: Callable[[], datetime] = utcnow) -> None:
        self.clock = clock
        self.wakeup = asyncio.Event()

    def notify(self) -> None:
        self.wakeup.set()

    async def log(
        self, db: AsyncSession, job: Job, event: str, level: str = "info", **params: Any
    ) -> None:
        db.add(
            JobLog(
                job_id=job.id,
                at=self.clock(),
                level=level,
                event=event,
                params=json.dumps(params, ensure_ascii=False, default=str),
            )
        )

    async def submit(self, db: AsyncSession, request: JobRequest) -> tuple[Job, bool]:
        """Queue a chapter/volume job; returns (job, created). Never duplicates an
        active job for the same manga + kind + number."""
        key = dedupe_key(request.manga_id, request.kind, request.number)
        existing = await db.scalar(
            select(Job).where(Job.dedupe_key == key, Job.status.in_(ACTIVE)).limit(1)
        )
        if existing is not None:
            return existing, False
        now = self.clock()
        job = Job(
            kind=request.kind.value,
            status="queued",
            manga_id=request.manga_id,
            manga_title=request.manga_title[:500],
            author=request.author[:300],
            thumbnail_url=request.thumbnail_url[:500],
            number=str(request.number),
            title=book_title(request.manga_title, request.kind, request.number, request.lang)[:600],
            lang=request.lang,
            chapter_ids=json.dumps(list(request.chapter_ids)),
            chapter_numbers=json.dumps(list(request.chapter_numbers)),
            dedupe_key=key,
            source_id=request.source_id[:32],
            manga_url=request.manga_url[:600],
            force_email=request.force_email,
            download_only=request.download_only,
            created_at=now,
            updated_at=now,
        )
        db.add(job)
        await db.flush()
        await self.log(db, job, "job.queued", chapters=len(request.chapter_ids))
        await db.commit()
        self.notify()
        return job, True

    async def submit_send(self, db: AsyncSession, file: LibraryFile, *, force: bool) -> Job:
        """E-mail an existing library file to the Kindle."""
        key = f"send:{file.id}"
        existing = await db.scalar(
            select(Job).where(Job.dedupe_key == key, Job.status.in_(ACTIVE)).limit(1)
        )
        if existing is not None:
            return existing
        now = self.clock()
        job = Job(
            kind="send",
            status="queued",
            manga_id=file.manga_id,
            manga_title=file.manga_title,
            thumbnail_url=file.thumbnail_url,
            number=file.number,
            title=file.title,
            dedupe_key=key,
            file_id=file.id,
            force_email=force,
            created_at=now,
            updated_at=now,
        )
        db.add(job)
        await db.flush()
        await self.log(db, job, "job.queued_send")
        await db.commit()
        self.notify()
        return job

    async def next_queued(self, db: AsyncSession) -> Job | None:
        return await db.scalar(
            select(Job).where(Job.status == "queued").order_by(Job.created_at, Job.id).limit(1)
        )

    async def recover(self, db: AsyncSession) -> int:
        """Jobs left 'running' by a restart go back to the queue."""
        stuck = (await db.scalars(select(Job).where(Job.status == "running"))).all()
        for job in stuck:
            job.updated_at = self.clock()
            if job.attempts >= MAX_INTERRUPTED_ATTEMPTS:
                # Interrupted again and again: most likely the job itself takes
                # the app down (out of memory). Stop instead of crash-looping.
                job.status, job.finished_at = "failed", self.clock()
                job.error, job.error_detail = "job.interrupted", job.step
                await self.log(db, job, "job.failed", "error", error="job.interrupted")
                continue
            job.status = "queued"
            await self.log(db, job, "job.resumed", step=job.step)
        await db.commit()
        if stuck:
            log.info("jobs.recovered", count=len(stuck))
        return len(stuck)

    async def retry(self, db: AsyncSession, job_id: int) -> bool:
        job = await db.get(Job, job_id)
        if job is None or job.status not in ("failed", "cancelled"):
            return False
        clash = await db.scalar(
            select(Job.id).where(
                Job.dedupe_key == job.dedupe_key, Job.status.in_(ACTIVE), Job.id != job.id
            )
        )
        if clash is not None:
            return False
        job.status, job.error, job.error_detail = "queued", "", ""
        job.progress, job.updated_at, job.finished_at = 0, self.clock(), None
        await self.log(db, job, "job.retried")
        await db.commit()
        self.notify()
        return True

    async def cancel(self, db: AsyncSession, job_id: int) -> bool:
        job = await db.get(Job, job_id)
        if job is None or job.status != "queued":
            return False
        job.status, job.updated_at, job.finished_at = "cancelled", self.clock(), self.clock()
        await self.log(db, job, "job.cancelled")
        await db.commit()
        return True

    async def abandon(self, db: AsyncSession, job_id: int) -> bool:
        """Cancel a job shown as running that the worker is not processing (left
        behind by an error): without this it would spin as 'running' forever."""
        job = await db.get(Job, job_id)
        if job is None or job.status != "running":
            return False
        job.status, job.updated_at, job.finished_at = "cancelled", self.clock(), self.clock()
        await self.log(db, job, "job.cancelled")
        await db.commit()
        log.warning("job.abandoned", job_id=job_id)
        return True

    async def delete(self, db: AsyncSession, job_ids: Sequence[int]) -> int:
        """Remove finished jobs from the history (active ones are kept; the
        library file a job produced stays in the library)."""
        ids = list(
            (
                await db.scalars(
                    select(Job.id).where(Job.id.in_(job_ids), Job.status.not_in(ACTIVE))
                )
            ).all()
        )
        if not ids:
            return 0
        # A subscription waiting on a delivered job would otherwise count the
        # chapter as skipped once the job is gone.
        done = select(Job.id).where(Job.id.in_(ids), Job.status == "done")
        await db.execute(
            update(SubscriptionChapter)
            .where(SubscriptionChapter.job_id.in_(done), SubscriptionChapter.state == "queued")
            .values(state="delivered", updated_at=self.clock())
        )
        await db.execute(
            update(SubscriptionChapter)
            .where(SubscriptionChapter.job_id.in_(ids))
            .values(job_id=None)
        )
        await db.execute(delete(JobLog).where(JobLog.job_id.in_(ids)))
        await db.execute(delete(Job).where(Job.id.in_(ids)))
        await db.commit()
        log.info("jobs.deleted", count=len(ids))
        return len(ids)

    async def finished_ids(self, db: AsyncSession) -> list[int]:
        return list((await db.scalars(select(Job.id).where(Job.status.not_in(ACTIVE)))).all())

    async def recent(self, db: AsyncSession, limit: int = 50) -> list[Job]:
        active = (
            await db.scalars(select(Job).where(Job.status.in_(ACTIVE)).order_by(Job.created_at))
        ).all()
        done = (
            await db.scalars(
                select(Job)
                .where(Job.status.not_in(ACTIVE))
                .order_by(Job.updated_at.desc(), Job.id.desc())
                .limit(limit)
            )
        ).all()
        return [*active, *done]

    async def logs(self, db: AsyncSession, job_id: int) -> list[JobLog]:
        return list(
            (
                await db.scalars(
                    select(JobLog).where(JobLog.job_id == job_id).order_by(JobLog.at, JobLog.id)
                )
            ).all()
        )
