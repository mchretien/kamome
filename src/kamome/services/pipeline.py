"""Runs one job: download -> fetch CBZ -> merge -> KCC -> library -> e-mail.

Every step can be resumed: chapters already downloaded are not requested
again, a job that already produced its EPUB goes straight to delivery, and
the deliveries ledger guarantees a book is never e-mailed twice by accident.

Nothing stays on disk: once a job ends, its chapters' CBZ files are deleted
from Suwayomi, and a delivered EPUB is deleted from the library (its history
entry stays, so the book can be built again from its source).
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kamome.adapters.cbz import CbzError, ComicInfo, merge_cbz
from kamome.adapters.dropbox import DropboxError, DropboxGateway, kobo_path
from kamome.adapters.kcc import KccError, KccJob
from kamome.adapters.smtp import SmtpError
from kamome.adapters.suwayomi.interface import SuwayomiError, SuwayomiGateway
from kamome.db.models import Delivery, Job, LibraryFile, utcnow
from kamome.domain import readers
from kamome.domain.delivery import Channel, Kind, route, safe_filename
from kamome.domain.kindle import attachment_limit_bytes
from kamome.domain.readers import kobo_filename
from kamome.logging_setup import get_logger
from kamome.services.jobs import JobQueue
from kamome.services.kindle_mail import MailerFactory, kindle_message, smtp_config
from kamome.services.library import LibraryService
from kamome.services.notify import Notifier
from kamome.services.settings import SettingsService
from kamome.web.i18n import coerce_lang, translate

log = get_logger(__name__)
MAX_CHAPTER_BYTES = 1024 * 1024 * 1024
MAX_DOWNLOAD_RETRIES = 2
UNQUEUED_POLLS = 5  # polls before re-asking for a chapter missing from the queue
# Waiting jobs whose chapters are handed to Suwayomi ahead of time. Kept small:
# queueing a 50-volume batch at once made the running job wait behind all the
# others, and cancelled volumes went on downloading.
PREFETCH_AHEAD = 2
CANCEL_WAIT = 5.0  # seconds the cancel button waits for the job to stop


class Converter(Protocol):
    async def convert(self, job: KccJob) -> Path: ...


class StepError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


KNOWN_ERRORS = (StepError, SuwayomiError, CbzError, KccError, SmtpError, DropboxError)
DROPBOX_MARGIN = 8 * 1024 * 1024  # keep a little space free after an upload


@dataclass(frozen=True, slots=True)
class JobSpec:
    """The parts of a job row the pipeline needs, read once."""

    id: int
    kind: str
    manga_id: int
    manga_title: str
    author: str
    thumbnail_url: str
    number: str
    title: str
    lang: str
    chapter_ids: list[int]
    chapter_numbers: list[str]
    file_id: int | None
    force_email: bool
    download_only: bool = False
    source_id: str = ""
    manga_url: str = ""

    @classmethod
    def of(cls, job: Job) -> JobSpec:
        return cls(
            id=job.id,
            kind=job.kind,
            manga_id=job.manga_id,
            manga_title=job.manga_title,
            author=job.author,
            thumbnail_url=job.thumbnail_url,
            number=job.number,
            title=job.title,
            lang=job.lang,
            chapter_ids=[int(c) for c in json.loads(job.chapter_ids or "[]")],
            chapter_numbers=[str(n) for n in json.loads(job.chapter_numbers or "[]")],
            file_id=job.file_id,
            force_email=job.force_email,
            download_only=job.download_only,
            source_id=job.source_id,
            manga_url=job.manga_url,
        )


class Pipeline:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        queue: JobQueue,
        suwayomi: SuwayomiGateway,
        prefs: SettingsService,
        converter: Converter,
        library: LibraryService,
        mailer_factory: MailerFactory,
        work_dir: Path,
        *,
        poll_interval: float = 3.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        notifier: Notifier | None = None,
        dropbox: DropboxGateway | None = None,
    ) -> None:
        self.sessions = sessions
        self.queue = queue
        self.suwayomi = suwayomi
        self.prefs = prefs
        self.converter = converter
        self.library = library
        self.mailer_factory = mailer_factory
        self.work_dir = work_dir
        self.poll_interval = poll_interval
        self.sleep = sleep
        self.monotonic = monotonic
        self._prefetched: set[int] = set()
        self.notifier = notifier
        self.dropbox = dropbox
        self._current: int | None = None  # job the worker is on, from its first step
        self._running: tuple[int, asyncio.Task[None]] | None = None
        self._cancelled: set[int] = set()
        self._stopped: dict[int, asyncio.Event] = {}

    def cancel(self, job_id: int) -> bool:
        """Stop the job being processed (KCC included); its workspace is
        cleaned up and it ends as 'cancelled'. False if the worker is not on it.

        Also works in the instant between the job being marked running and its
        steps starting: they are then cancelled as soon as they start."""
        if self._current != job_id:
            return False
        self._cancelled.add(job_id)
        if self._running is not None and self._running[0] == job_id:
            self._running[1].cancel()
        log.info("job.cancel_requested", job_id=job_id)
        return True

    async def wait_stopped(self, job_id: int) -> bool:
        """Wait (a little) for a job being cancelled to actually stop, so the
        page shown next already says 'cancelled'. False if it is still going."""
        event = self._stopped.get(job_id)
        if event is None:
            return True
        try:
            async with asyncio.timeout(CANCEL_WAIT):
                await event.wait()
        except TimeoutError:
            return False
        return True

    async def release_downloads(self, job_id: int, *, dequeue: bool = True) -> None:
        """Take a finished job's chapters out of Suwayomi: out of its download
        queue (``dequeue``, for a job that did not get them all) and off its
        disk, unless another waiting or running job needs them. Best effort:
        a failure is logged, never raised."""
        self._prefetched.discard(job_id)
        async with self.sessions() as db:
            job = await db.get(Job, job_id)
            if job is None or job.kind == "send":
                return
            mine = set(JobSpec.of(job).chapter_ids)
            others = await db.scalars(
                select(Job).where(
                    Job.status.in_(("queued", "running")), Job.id != job_id, Job.kind != "send"
                )
            )
            needed = {cid for other in others for cid in JobSpec.of(other).chapter_ids}
        ids = sorted(mine - needed)
        if not ids:
            return
        if dequeue:
            try:
                # Chapters no longer in Suwayomi's queue (already downloaded) are ignored.
                await self.suwayomi.dequeue_downloads(ids)
                log.info("pipeline.dequeued", job_id=job_id, chapters=len(ids))
            except SuwayomiError as exc:
                log.info("pipeline.dequeue_failed", job_id=job_id, error=exc.code)
        try:
            await self.suwayomi.delete_downloaded(ids)
            log.info("pipeline.chapters_deleted", job_id=job_id, chapters=len(ids))
        except SuwayomiError as exc:
            log.warning("pipeline.chapters_delete_failed", job_id=job_id, error=exc.code)
        except Exception:
            log.exception("pipeline.chapters_delete_crashed", job_id=job_id)

    # ----------------------------------------------------------- bookkeeping
    async def _update(self, job_id: int, event: str | None = None, **changes: Any) -> None:
        params = changes.pop("params", {})
        level = changes.pop("level", "info")
        async with self.sessions() as db:
            job = await db.get(Job, job_id)
            if job is None:
                return
            for name, value in changes.items():
                setattr(job, name, value)
            job.updated_at = utcnow()
            if event:
                await self.queue.log(db, job, event, level, **params)
            await db.commit()

    async def _step(self, job_id: int, step: str, progress: int) -> None:
        await self._update(job_id, step=step, progress=progress)

    # -------------------------------------------------------------- prefetch
    async def prefetch(self, exclude: int | None = None) -> None:
        """Ask Suwayomi to download the chapters of every waiting job now, so
        they are ready by the time the worker reaches them (best effort)."""
        async with self.sessions() as db:
            jobs = (
                await db.scalars(
                    select(Job).where(Job.status == "queued", Job.kind != "send").order_by(Job.id)
                )
            ).all()
            upcoming = [job for job in jobs if job.id != exclude][:PREFETCH_AHEAD]
            wanted = [job for job in upcoming if job.id not in self._prefetched]
            ids = [cid for job in wanted for cid in JobSpec.of(job).chapter_ids]
        if not ids:
            return
        try:
            state = await self.suwayomi.download_state(ids)
            missing = [cid for cid in ids if not (state.get(cid) and state[cid].downloaded)]
            if missing:
                await self.suwayomi.enqueue_downloads(missing)
        except SuwayomiError as exc:
            log.info("pipeline.prefetch_failed", error=exc.code)
            return
        self._prefetched.update(job.id for job in wanted)
        log.info("pipeline.prefetched", jobs=len(wanted), chapters=len(missing))

    # ----------------------------------------------------------------- entry
    async def process(self, job_id: int) -> None:
        self._current = job_id
        stopped = self._stopped.setdefault(job_id, asyncio.Event())
        try:
            await self._process(job_id)
        finally:
            self._current = None
            self._cancelled.discard(job_id)
            self._stopped.pop(job_id, None)
            stopped.set()

    async def _process(self, job_id: int) -> None:
        async with self.sessions() as db:
            job = await db.get(Job, job_id)
            if job is None or job.status != "queued":
                return
            job.status, job.attempts = "running", job.attempts + 1
            job.started_at = job.updated_at = utcnow()
            job.error = job.error_detail = ""
            await self.queue.log(db, job, "job.started", attempt=job.attempts)
            await db.commit()
            spec = JobSpec.of(job)
        workspace = self.work_dir / f"job-{job_id}"
        steps = self._send_existing(spec) if spec.kind == "send" else self._build(spec, workspace)
        task = asyncio.create_task(steps, name=f"kamome-job-{job_id}")
        self._running = (job_id, task)
        if job_id in self._cancelled:  # cancelled while it was being marked running
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if job_id not in self._cancelled or (current is not None and current.cancelling()):
                raise  # the app is stopping: the job resumes after the restart
            log.info("job.cancelled", job_id=job_id)
            await self._finish(job_id, "cancelled")
            await self.release_downloads(job_id)
        except KNOWN_ERRORS as exc:
            log.warning("job.failed", job_id=job_id, error=exc.code)
            await self._finish(job_id, "failed", exc.code, exc.detail)
            await self.release_downloads(job_id)
        except Exception as exc:
            log.exception("job.crashed", job_id=job_id)
            await self._finish(job_id, "failed", "job.unexpected", type(exc).__name__)
            await self.release_downloads(job_id)
        else:
            await self._finish(job_id, "done")
            await self.release_downloads(job_id, dequeue=False)
        finally:
            self._running = None
            await asyncio.to_thread(shutil.rmtree, workspace, True)

    async def _finish(self, job_id: int, status: str, error: str = "", detail: str = "") -> None:
        now = utcnow()
        changes: dict[str, Any] = {"status": status, "finished_at": now}
        if status == "done":
            changes["progress"] = 100
            await self._update(job_id, "job.done", **changes)
        elif status == "cancelled":
            await self._update(job_id, "job.cancelled", **changes)
        else:
            changes |= {"error": error, "error_detail": detail[:500]}
            await self._update(
                job_id, "job.failed", level="error", params={"error": error}, **changes
            )

    # ------------------------------------------------------------- the steps
    async def _build(self, spec: JobSpec, workspace: Path) -> None:
        file = await self._existing_file(spec)
        if file is None:
            await self._download(spec)
            sources = await self._fetch(spec, workspace)
            book, pages = await self._merge(spec, sources, workspace)
            epub = await self._convert(spec, book, workspace, pages)
            file = await self._store(spec, epub)
        else:
            await self._update(spec.id, "job.reuse_file", params={"file": file.filename})
        if spec.download_only:
            # Built for the browser: the owner takes it from the Activity page.
            await self._update(spec.id, "job.ready_to_download")
            return
        # An explicit resend skips the automatic rules (size limit aside).
        await self._deliver(spec, file.id, automatic=not spec.force_email)

    async def _existing_file(self, spec: JobSpec) -> LibraryFile | None:
        """A retried job whose EPUB is still in the library skips the build;
        once the file is gone, the book is built again from its source."""
        if spec.file_id is None:
            return None
        async with self.sessions() as db:
            file = await db.get(LibraryFile, spec.file_id)
            return file if file is not None and self.library.available(file) else None

    async def _download(self, spec: JobSpec) -> None:
        ids = spec.chapter_ids
        if not ids:
            raise StepError("job.no_chapters")
        await self._step(spec.id, "download", 2)
        state = await self.suwayomi.download_state(ids)
        missing = [cid for cid in ids if not (state.get(cid) and state[cid].downloaded)]
        if not missing:
            await self._update(spec.id, "job.already_downloaded", params={"count": len(ids)})
            return
        await self.suwayomi.enqueue_downloads(missing)
        await self._update(spec.id, "job.download_enqueued", params={"count": len(missing)})
        async with self.sessions() as db:
            minutes = int(await self.prefs.get(db, "downloads.timeout_minutes"))
        deadline = self.monotonic() + max(minutes, 1) * 60
        retries: dict[int, int] = {}
        unqueued: dict[int, int] = {}
        numbers = dict(zip(ids, spec.chapter_numbers, strict=False))
        while True:
            await self.sleep(self.poll_interval)
            state = await self.suwayomi.download_state(ids)
            pending = [cid for cid in ids if not (state.get(cid) and state[cid].downloaded)]
            if not pending:
                break
            for cid in pending:
                item = state.get(cid)
                status = item.state if item is not None else None
                if status is not None and status != "ERROR":
                    unqueued.pop(cid, None)
                    continue
                if status is None:
                    # Neither downloaded nor in Suwayomi's queue: the request
                    # was lost (restart, cleared queue). Ask again after a while.
                    unqueued[cid] = unqueued.get(cid, 0) + 1
                    if unqueued[cid] < UNQUEUED_POLLS:
                        continue
                unqueued.pop(cid, None)
                retries[cid] = retries.get(cid, 0) + 1
                if retries[cid] > MAX_DOWNLOAD_RETRIES:
                    raise StepError("download.failed", numbers.get(cid, str(cid)))
                await self._update(
                    spec.id,
                    "job.download_retry",
                    level="warning",
                    params={"chapter": numbers.get(cid, str(cid))},
                )
                await self.suwayomi.enqueue_downloads([cid])
            if self.monotonic() > deadline:
                raise StepError("download.timeout", f"{len(pending)}/{len(ids)}")
            partial = sum(state[c].progress for c in pending if state.get(c))
            done = len(ids) - len(pending) + partial
            await self._step(spec.id, "download", 2 + int(48 * done / len(ids)))
        await self._update(spec.id, "job.download_done", progress=50, params={"count": len(ids)})

    async def _fetch(self, spec: JobSpec, workspace: Path) -> list[Path]:
        await self._step(spec.id, "fetch", 50)
        paths: list[Path] = []
        total = 0
        for index, cid in enumerate(spec.chapter_ids, start=1):
            path = workspace / "chapters" / f"{index:04d}.cbz"
            total += await self.suwayomi.fetch_cbz(cid, path, MAX_CHAPTER_BYTES)
            paths.append(path)
            await self._step(spec.id, "fetch", 50 + int(10 * index / len(spec.chapter_ids)))
        await self._update(spec.id, "job.fetched", params={"count": len(paths), "size": _mb(total)})
        return paths

    async def _merge(self, spec: JobSpec, sources: list[Path], workspace: Path) -> tuple[Path, int]:
        await self._step(spec.id, "merge", 60)
        info = ComicInfo(
            series=spec.manga_title,
            title=spec.title,
            number=spec.number if spec.kind == Kind.CHAPTER else "",
            volume=spec.number if spec.kind == Kind.VOLUME else "",
            language=spec.lang,
        )
        book = workspace / "book.cbz"
        pages = await asyncio.to_thread(merge_cbz, sources, book, info)
        for source in sources:
            source.unlink(missing_ok=True)
        await self._update(spec.id, "job.merged", progress=65, params={"pages": pages})
        return book, pages

    async def _convert(self, spec: JobSpec, book: Path, workspace: Path, pages: int) -> Path:
        await self._step(spec.id, "convert", 66)
        async with self.sessions() as db:
            kobo = await self.prefs.get(db, "reader.kind") == readers.KOBO
            profile = str(await self.prefs.get(db, "kobo.profile" if kobo else "kindle.profile"))
        epub = await self.converter.convert(
            KccJob(
                source=book,
                output_dir=workspace / "out",
                filename=safe_filename(spec.title),
                title=spec.title,
                profile=profile,
                author=spec.author,
                language=spec.lang,
                pages=pages,
            )
        )
        await self._update(
            spec.id,
            "job.converted",
            progress=95,
            params={"profile": profile, "size": _mb(epub.stat().st_size)},
        )
        return epub

    async def _store(self, spec: JobSpec, epub: Path) -> LibraryFile:
        await self._step(spec.id, "store", 96)
        async with self.sessions() as db:
            file = await self.library.store(
                db,
                epub,
                manga_id=spec.manga_id,
                manga_title=spec.manga_title,
                thumbnail_url=spec.thumbnail_url,
                kind=spec.kind,
                number=spec.number,
                title=spec.title,
                author=spec.author,
                lang=spec.lang,
                chapter_numbers=spec.chapter_numbers,
                source_id=spec.source_id,
                manga_url=spec.manga_url,
            )
            row = await self._ledger(db, spec.manga_id, spec.kind, spec.number, Channel.LIBRARY)
            row.status, row.file_id, row.delivered_at = "sent", file.id, utcnow()
            row.attempts += 1
            job = await db.get(Job, spec.id)
            if job is not None:
                job.file_id = file.id
                await self.queue.log(db, job, "job.stored", file=file.filename)
            await db.commit()
            db.expunge(file)
            return file

    # -------------------------------------------------------------- delivery
    @staticmethod
    async def _ledger(
        db: AsyncSession, manga_id: int, kind: str, number: str, channel: Channel
    ) -> Delivery:
        row = await db.scalar(
            select(Delivery).where(
                Delivery.manga_id == manga_id,
                Delivery.kind == kind,
                Delivery.number == number,
                Delivery.channel == channel.value,
            )
        )
        if row is None:
            row = Delivery(
                manga_id=manga_id,
                kind=kind,
                number=number,
                channel=channel.value,
                status="pending",
                attempts=0,
                last_error="",
            )
            db.add(row)
            await db.flush()
        return row

    async def _send_existing(self, spec: JobSpec) -> None:
        if spec.file_id is None:
            raise StepError("library.file_missing")
        await self._deliver(spec, spec.file_id, automatic=False)

    async def _deliver(self, spec: JobSpec, file_id: int, *, automatic: bool) -> None:
        """E-mail the file to the Kindle when the rules (or the user) ask for it.

        automatic: a freshly built book, routed by kind and size. Otherwise the
        user pressed "send" in the Library: only the size limit applies.
        """
        await self._step(spec.id, "deliver", 97)
        async with self.sessions() as db:
            kobo = await self.prefs.get(db, "reader.kind") == readers.KOBO
        if kobo:
            await self._deliver_kobo(spec, file_id, automatic=automatic)
            return
        async with self.sessions() as db:
            file = await db.get(LibraryFile, file_id)
            path = self.library.path_of(file) if file is not None else None
            if file is None or path is None or not path.is_file():
                raise StepError("library.file_missing")
            limit = attachment_limit_bytes(int(await self.prefs.get(db, "mail.max_attachment_mb")))
            routing = route(Kind(file.kind), file.size_bytes, limit)
            if automatic and not routing.email:
                event = "job.email_offered" if routing.email_possible else "job.library_only"
                await self._update(spec.id, event, params={"size": _mb(file.size_bytes)})
                return
            if not routing.email_possible:
                raise StepError("delivery.too_large", _mb(file.size_bytes))
            to = str(await self.prefs.get(db, "kindle.email"))
            config = await smtp_config(self.prefs, db)
            if not to or config is None or not config.sender:
                if not automatic:
                    raise StepError("delivery.mail_not_configured")
                await self._update(spec.id, "job.email_not_configured", level="warning")
                return
            row = await self._ledger(db, file.manga_id, file.kind, file.number, Channel.EMAIL)
            if row.status == "sent" and not spec.force_email:
                await db.commit()
                await self._update(spec.id, "job.email_already_sent")
                return
            row.file_id, row.attempts = file.id, row.attempts + 1
            await db.commit()
            ledger_id, filename, title = row.id, file.filename, file.title
        data = await asyncio.to_thread(path.read_bytes)
        message = kindle_message(
            sender=config.sender, to=to, filename=filename, data=data, subject=title
        )
        try:
            await self.mailer_factory(config).send(message)
        except SmtpError as exc:
            await self._mark(ledger_id, "failed", exc.code)
            await self._update(
                spec.id, "job.email_failed", level="error", params={"error": exc.code}
            )
            raise
        await self._mark(ledger_id, "sent", "")
        await self._update(spec.id, "job.email_sent", params={"size": _mb(len(data))})
        await self._drop_file(spec, file_id)
        await self._announce(spec, title, len(data))

    async def _deliver_kobo(self, spec: JobSpec, file_id: int, *, automatic: bool) -> None:
        """Put the book in the Kobo's Dropbox folder (every book, whatever its
        size: the Kobo downloads it at its next sync). Without Dropbox the
        book simply waits in the library for a USB copy."""
        async with self.sessions() as db:
            file = await db.get(LibraryFile, file_id)
            path = self.library.path_of(file) if file is not None else None
            if file is None or path is None or not path.is_file():
                raise StepError("library.file_missing")
            app_key = str(await self.prefs.get(db, "dropbox.app_key"))
            refresh = str(await self.prefs.get(db, "dropbox.refresh_token"))
            if self.dropbox is None or not app_key or not refresh:
                if not automatic:
                    raise StepError("delivery.dropbox_not_configured")
                await self._update(spec.id, "job.kobo_usb", params={"size": _mb(file.size_bytes)})
                return
            row = await self._ledger(db, file.manga_id, file.kind, file.number, Channel.DROPBOX)
            if row.status == "sent" and not spec.force_email:
                await db.commit()
                await self._update(spec.id, "job.dropbox_already_sent")
                return
            row.file_id, row.attempts = file.id, row.attempts + 1
            await db.commit()
            ledger_id, filename, title, size = row.id, file.filename, file.title, file.size_bytes
        try:
            token = await self.dropbox.access_token(app_key, refresh)
            await self._make_room(spec, token, size, keep=ledger_id)
            await self.dropbox.upload(token, path, kobo_path(kobo_filename(filename)))
        except DropboxError as exc:
            await self._mark(ledger_id, "failed", exc.code)
            await self._update(
                spec.id, "job.dropbox_failed", level="error", params={"error": exc.code}
            )
            raise
        await self._mark(ledger_id, "sent", "")
        await self._update(spec.id, "job.dropbox_sent", params={"size": _mb(size)})
        await self._drop_file(spec, file_id)
        await self._announce(spec, title, size, kobo=True)

    async def _drop_file(self, spec: JobSpec, file_id: int) -> None:
        """Delivered: the EPUB has nothing left to do on this disk. Its history
        entry stays, and the book can be built again from its source."""
        async with self.sessions() as db:
            await self.library.delete(db, file_id)
        await self._update(spec.id, "job.file_dropped")

    async def _make_room(self, spec: JobSpec, token: str, size: int, *, keep: int) -> None:
        """A full Dropbox (2 GB on a free account) drops the oldest books
        kamome put there, and only those, until the new one fits."""
        assert self.dropbox is not None  # noqa: S101 - checked by the caller
        free = await self.dropbox.free_space(token)
        if free is None or free >= size + DROPBOX_MARGIN:
            return
        async with self.sessions() as db:
            rows = (
                await db.execute(
                    select(Delivery, LibraryFile)
                    .join(LibraryFile, Delivery.file_id == LibraryFile.id)
                    .where(
                        Delivery.channel == Channel.DROPBOX.value,
                        Delivery.status == "sent",
                        Delivery.id != keep,
                    )
                    .order_by(Delivery.delivered_at, Delivery.id)
                )
            ).all()
            for row, old in rows:
                if free >= size + DROPBOX_MARGIN:
                    break
                await self.dropbox.delete(token, kobo_path(kobo_filename(old.filename)))
                row.status = "removed"
                free += old.size_bytes
                await db.commit()
                await self._update(spec.id, "job.dropbox_removed", params={"file": old.title})
        if free < size:
            raise DropboxError("dropbox.full", _mb(size))

    async def _announce(self, spec: JobSpec, title: str, size: int, *, kobo: bool = False) -> None:
        """Tell the owner a book is on its way to the e-reader (best effort)."""
        if self.notifier is None:
            return
        async with self.sessions() as db:
            if not await self.prefs.get(db, "notify.kindle_sent"):
                return
        lang = coerce_lang(spec.lang) or "fr"
        key = "kobo_sent" if kobo else "kindle_sent"
        sent = await self.notifier.notify(
            translate(lang, f"notify.{key}.title", title=title),
            translate(lang, f"notify.{key}.body", title=title, mb=_mb(size)),
        )
        if sent:
            await self._update(spec.id, "job.owner_notified")

    async def _mark(self, ledger_id: int, status: str, error: str) -> None:
        async with self.sessions() as db:
            row = await db.get(Delivery, ledger_id)
            if row is not None:
                row.status, row.last_error = status, error
                if status == "sent":
                    row.delivered_at = utcnow()
                await db.commit()


def _mb(size: int) -> str:
    return f"{Decimal(size) / (1024 * 1024):.1f}"
