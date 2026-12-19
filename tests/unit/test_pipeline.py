"""Job queue, pipeline steps, idempotent deliveries and the worker."""

from __future__ import annotations

import asyncio
import itertools
import zipfile
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kamome.adapters.crypto import SecretBox, load_or_create_key
from kamome.adapters.suwayomi.models import MangaSummary
from kamome.db.engine import create_engine, run_migrations, sessionmaker
from kamome.db.models import (
    Delivery,
    Job,
    JobLog,
    LibraryFile,
    MangaLink,
    Subscription,
    SubscriptionChapter,
    VolumeOverride,
    utcnow,
)
from kamome.domain.delivery import Kind
from kamome.services.jobs import JobQueue, JobRequest
from kamome.services.library import LibraryService
from kamome.services.manga_refs import MangaNotFoundError, MangaRefs
from kamome.services.pipeline import Pipeline
from kamome.services.rebuild import RebuildError, RebuildMode, RebuildService
from kamome.services.settings import SettingsService
from kamome.worker.runner import Worker
from tests.fakes import SAGA_URL, SOURCE, FakeKcc, FakeMailer, FakeSuwayomi, seeded_suwayomi

MB = 1024 * 1024
MAIL = {
    "kindle.email": "reader@kindle.com",
    "smtp.host": "smtp.example.org",
    "smtp.username": "bot@example.org",
    "smtp.password": "app-password",
}


async def no_sleep(_seconds: float) -> None:
    return None


@dataclass
class Env:
    sessions: async_sessionmaker[AsyncSession]
    prefs: SettingsService
    queue: JobQueue
    library: LibraryService
    pipeline: Pipeline
    suwayomi: FakeSuwayomi
    kcc: FakeKcc
    mailer: FakeMailer
    root: Path

    async def configure(self, **values: object) -> None:
        async with self.sessions() as db:
            await self.prefs.set_many(db, values)

    async def submit(
        self, kind: Kind = Kind.CHAPTER, number: str = "3", ids: tuple[int, ...] = (3,)
    ) -> int:
        async with self.sessions() as db:
            job, _ = await self.queue.submit(
                db,
                JobRequest(
                    kind=kind,
                    manga_id=7,
                    manga_title="Sample Saga",
                    author="A. Author",
                    number=Decimal(number),
                    chapter_ids=list(ids),
                    chapter_numbers=[str(i) for i in ids],
                ),
            )
            return job.id

    async def run(self, job_id: int) -> Job:
        await self.pipeline.process(job_id)
        return await self.job(job_id)

    async def job(self, job_id: int) -> Job:
        async with self.sessions() as db:
            job = await db.get(Job, job_id)
            assert job is not None
            return job

    async def events(self, job_id: int) -> list[str]:
        async with self.sessions() as db:
            return [entry.event for entry in await self.queue.logs(db, job_id)]

    async def deliveries(self) -> dict[str, Delivery]:
        async with self.sessions() as db:
            rows = (await db.scalars(select(Delivery))).all()
            return {f"{r.kind}:{r.number}:{r.channel}": r for r in rows}

    async def files(self) -> list[LibraryFile]:
        async with self.sessions() as db:
            return await self.library.files(db)


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    db_path = tmp_path / "kamome.db"
    run_migrations(db_path)
    engine = create_engine(db_path)
    sessions = sessionmaker(engine)
    prefs = SettingsService(SecretBox(load_or_create_key(tmp_path / "secret.key")), environ={})
    queue = JobQueue()
    library = LibraryService(tmp_path / "library")
    suwayomi, kcc, mailer = seeded_suwayomi(), FakeKcc(), FakeMailer()
    pipeline = Pipeline(
        sessions,
        queue,
        suwayomi,
        prefs,
        kcc,
        library,
        mailer.factory,
        tmp_path / "work",
        poll_interval=0,
        sleep=no_sleep,
    )
    yield Env(sessions, prefs, queue, library, pipeline, suwayomi, kcc, mailer, tmp_path)
    await engine.dispose()


# ------------------------------------------------------------------- queue
async def test_submit_dedupes_active_jobs(env: Env) -> None:
    first = await env.submit()
    assert await env.submit() == first
    async with env.sessions() as db:
        assert await db.scalar(select(func.count()).select_from(Job)) == 1
    job = await env.job(first)
    assert job.title == "Sample Saga - Chapitre 3"
    assert job.dedupe_key == "7:chapter:3"
    assert env.queue.wakeup.is_set()


async def test_recover_requeues_running_jobs(env: Env) -> None:
    job_id = await env.submit()
    async with env.sessions() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        job.status, job.step = "running", "convert"
        await db.commit()
        assert await env.queue.recover(db) == 1
    assert (await env.job(job_id)).status == "queued"
    assert "job.resumed" in await env.events(job_id)


async def test_cancel_and_retry_rules(env: Env) -> None:
    job_id = await env.submit()
    async with env.sessions() as db:
        assert not await env.queue.retry(db, job_id)  # queued: nothing to retry
        assert await env.queue.cancel(db, job_id)
        assert not await env.queue.cancel(db, job_id)
    other = await env.submit()  # same book, the cancelled one no longer blocks
    assert other != job_id
    async with env.sessions() as db:
        assert not await env.queue.retry(db, job_id)  # another job is active
        assert await env.queue.cancel(db, other)
        assert await env.queue.retry(db, job_id)
    assert (await env.job(job_id)).status == "queued"


# ---------------------------------------------------------------- pipeline
async def test_chapter_is_built_stored_and_emailed(env: Env) -> None:
    await env.configure(**MAIL)
    job = await env.run(await env.submit())
    assert job.status == "done", job.error
    assert job.progress == 100 and job.file_id is not None
    assert env.suwayomi.enqueued == [3] and env.suwayomi.fetched == [3]
    kcc_job = env.kcc.jobs[0]
    assert kcc_job.title == "Sample Saga - Chapitre 3"
    assert kcc_job.profile == "KPW6" and kcc_job.author == "A. Author"
    assert not kcc_job.source.exists()  # the work dir is cleaned after the job
    files = await env.files()
    assert [f.title for f in files] == ["Sample Saga - Chapitre 3"]
    assert files[0].rel_path == "Sample Saga/Sample Saga - Chapitre 3.epub"
    # Delivered: nothing stays on disk, neither the EPUB nor Suwayomi's CBZ.
    path = env.library.path_of(files[0])
    assert path is not None and not path.exists()
    assert files[0].file_purged_at is not None
    assert files[0].chapter_numbers == '["3"]' and files[0].author == "A. Author"
    assert env.suwayomi.deleted == [3] and env.suwayomi.dequeued == []
    message = env.mailer.sent[0]
    assert message["To"] == "reader@kindle.com"
    attachment = next(message.iter_attachments())
    assert attachment.get_filename() == "Sample Saga - Chapitre 3.epub"
    rows = await env.deliveries()
    assert rows["chapter:3:email"].status == "sent"
    assert rows["chapter:3:library"].status == "sent"
    assert not (env.root / "work" / f"job-{job.id}").exists()
    events = await env.events(job.id)
    for event in (
        "job.download_enqueued",
        "job.fetched",
        "job.converted",
        "job.email_sent",
        "job.file_dropped",
    ):
        assert event in events


async def test_volume_merges_chapters_and_stays_in_library(env: Env) -> None:
    await env.configure(**MAIL)
    seen: list[list[str]] = []
    original = env.kcc.convert

    async def capture(job):  # type: ignore[no-untyped-def]
        with zipfile.ZipFile(job.source) as archive:
            seen.append(archive.namelist())
        return await original(job)

    env.kcc.convert = capture  # type: ignore[method-assign]
    job = await env.run(await env.submit(Kind.VOLUME, "1", (1, 2, 3)))
    assert job.status == "done", job.error
    assert job.title == "Sample Saga - Tome 01"
    pages = seen[0]
    assert pages[:4] == ["c0001_p0001.png", "c0001_p0002.png", "c0001_p0003.png", "c0002_p0001.png"]
    assert pages[-1] == "ComicInfo.xml" and len(pages) == 10
    assert env.mailer.sent == []  # a volume is not e-mailed automatically
    assert "job.email_offered" in await env.events(job.id)
    rows = await env.deliveries()
    assert "volume:1:email" not in rows and rows["volume:1:library"].status == "sent"


async def test_large_chapter_goes_to_library_only(env: Env) -> None:
    await env.configure(**MAIL, **{"mail.max_attachment_mb": 1})
    env.kcc.size = 2 * MB
    job = await env.run(await env.submit())
    assert job.status == "done"
    assert env.mailer.sent == []
    assert "job.library_only" in await env.events(job.id)


async def test_without_mail_settings_the_book_is_kept(env: Env) -> None:
    job = await env.run(await env.submit())
    assert job.status == "done"
    assert "job.email_not_configured" in await env.events(job.id)
    assert len(await env.files()) == 1


async def test_already_downloaded_chapters_are_not_requested(env: Env) -> None:
    env.suwayomi.downloaded = {1, 2, 3}
    job = await env.run(await env.submit(Kind.VOLUME, "1", (1, 2, 3)))
    assert job.status == "done"
    assert env.suwayomi.enqueued == []
    assert "job.already_downloaded" in await env.events(job.id)


async def test_never_emails_the_same_chapter_twice(env: Env) -> None:
    await env.configure(**MAIL)
    first = await env.run(await env.submit())
    second = await env.run(await env.submit())
    assert first.id != second.id and second.status == "done"
    assert len(env.mailer.sent) == 1
    assert "job.email_already_sent" in await env.events(second.id)
    assert len(await env.files()) == 1  # the rebuild replaced the same entry
    async with env.sessions() as db:
        assert await db.scalar(select(func.count()).select_from(Delivery)) == 2


async def test_failed_email_is_retried_without_rebuilding(env: Env) -> None:
    await env.configure(**MAIL)
    env.mailer.fail = True
    job_id = await env.submit()
    job = await env.run(job_id)
    assert (job.status, job.error) == ("failed", "smtp.auth_failed")
    rows = await env.deliveries()
    assert rows["chapter:3:email"].status == "failed"
    assert rows["chapter:3:email"].last_error == "smtp.auth_failed"
    assert rows["chapter:3:library"].status == "sent"

    env.mailer.fail = False
    async with env.sessions() as db:
        assert await env.queue.retry(db, job_id)
    job = await env.run(job_id)
    assert job.status == "done" and job.attempts == 2
    assert len(env.kcc.jobs) == 1  # the EPUB was reused
    assert len(env.mailer.sent) == 1
    rows = await env.deliveries()
    assert rows["chapter:3:email"].status == "sent"
    assert rows["chapter:3:email"].attempts == 2
    assert "job.reuse_file" in await env.events(job_id)


async def test_download_error_is_retried_then_fails(env: Env) -> None:
    env.suwayomi.failing_downloads = {2}
    job = await env.run(await env.submit(Kind.VOLUME, "1", (1, 2, 3)))
    assert (job.status, job.error, job.error_detail) == ("failed", "download.failed", "2")
    assert env.suwayomi.enqueued.count(2) == 3  # first request + 2 retries
    assert env.kcc.jobs == []


async def test_download_timeout(env: Env) -> None:
    clock = itertools.count(0, 600)
    env.pipeline.monotonic = lambda: float(next(clock))
    await env.configure(**{"downloads.timeout_minutes": 15})
    env.suwayomi.stalled_downloads = {3}
    job = await env.run(await env.submit())
    assert (job.status, job.error) == ("failed", "download.timeout")


async def test_conversion_failure_is_reported(env: Env) -> None:
    env.kcc.fail = True
    job = await env.run(await env.submit())
    assert (job.status, job.error, job.error_detail) == ("failed", "kcc.failed", "boom")
    assert not (env.root / "work" / f"job-{job.id}").exists()
    assert await env.files() == []


async def test_send_job_from_library(env: Env) -> None:
    await env.configure(**MAIL)
    built = await env.run(await env.submit(Kind.VOLUME, "1", (1, 2, 3)))
    async with env.sessions() as db:
        file = await db.get(LibraryFile, built.file_id)
        assert file is not None
        send = await env.queue.submit_send(db, file, force=False)
    assert (await env.run(send.id)).status == "done"
    assert len(env.mailer.sent) == 1
    [file] = await env.files()
    assert file.file_purged_at is not None  # sent: the file left the disk
    async with env.sessions() as db:
        again = await env.queue.submit_send(db, file, force=True)
    # Without its file a send job cannot work: the Library builds it again instead.
    job = await env.run(again.id)
    assert (job.status, job.error) == ("failed", "library.file_missing")
    assert len(env.mailer.sent) == 1


async def test_send_job_needs_mail_settings(env: Env) -> None:
    built = await env.run(await env.submit())
    async with env.sessions() as db:
        file = await db.get(LibraryFile, built.file_id)
        assert file is not None
        send = await env.queue.submit_send(db, file, force=False)
    job = await env.run(send.id)
    assert (job.status, job.error) == ("failed", "delivery.mail_not_configured")


async def test_unexpected_errors_fail_the_job(env: Env) -> None:
    async def boom(_ids: list[int]) -> dict[int, object]:
        raise RuntimeError

    env.suwayomi.download_state = boom  # type: ignore[assignment,method-assign]
    job = await env.run(await env.submit())
    assert (job.status, job.error) == ("failed", "job.unexpected")


# ----------------------------------------------------------------- library
async def test_delete_removes_the_file_but_keeps_the_history(env: Env) -> None:
    job = await env.run(await env.submit())  # no mail settings: the file waits
    file = (await env.files())[0]
    path = env.library.path_of(file)
    assert path is not None and path.is_file()
    async with env.sessions() as db:
        assert await env.library.delete(db, file.id)
        assert await env.library.delete(db, file.id)  # already gone: still fine
        assert not await env.library.delete(db, 999)
    assert not path.exists() and not path.parent.exists()
    [kept] = await env.files()
    assert kept.id == file.id and kept.file_purged_at is not None
    assert not env.library.available(kept)
    rows = await env.deliveries()
    assert rows["chapter:3:library"].status == "sent"  # the ledger stays too
    assert (await env.job(job.id)).file_id == file.id


async def test_purge_keeps_the_history(env: Env) -> None:
    """Files leave the disk (downloaded a while ago, or waiting too long);
    their entries and deliveries stay."""
    downloaded = await env.run(await env.submit())
    waiting = await env.run(await env.submit(Kind.CHAPTER, "4", (4,)))
    fresh = await env.run(await env.submit(Kind.CHAPTER, "5", (5,)))
    vanished = await env.run(await env.submit(Kind.CHAPTER, "6", (6,)))
    async with env.sessions() as db:
        assert await env.library.purge(db, 6) == 0  # nothing due yet
        by_id = {f.id: f for f in await env.library.files(db)}
        now = utcnow()
        await env.library.mark_downloaded(db, by_id[downloaded.file_id])
        by_id[downloaded.file_id].downloaded_at = now - timedelta(minutes=31)
        by_id[waiting.file_id].created_at = now - timedelta(hours=7)
        await env.library.mark_downloaded(db, by_id[fresh.file_id])  # just now: grace
        gone = env.library.path_of(by_id[vanished.file_id])
        assert gone is not None
        gone.unlink()  # deleted by hand: only marked as such
        await db.commit()
        assert await env.library.purge(db, 6) == 2
    files = {f.id: f for f in await env.files()}
    assert len(files) == 4  # every entry is still there
    purged = {i for i, f in files.items() if f.file_purged_at is not None}
    assert purged == {downloaded.file_id, waiting.file_id, vanished.file_id}
    assert env.library.available(files[fresh.file_id])
    for file_id in purged:
        path = env.library.path_of(files[file_id])
        assert path is not None and not path.exists()
    assert len(await env.deliveries()) == 4  # one library ledger row per book


def test_paths_cannot_escape_the_library(tmp_path: Path) -> None:
    library = LibraryService(tmp_path / "library")
    assert library.path_of(LibraryFile(rel_path="../secret.key")) is None
    assert library.path_of(LibraryFile(rel_path="")) is None
    ok = library.path_of(LibraryFile(rel_path="Saga/book.epub"))
    assert ok == (tmp_path / "library" / "Saga" / "book.epub").resolve()


# ------------------------------------------------------------------ worker
async def test_worker_processes_queue_in_order(env: Env) -> None:
    worker = Worker(env.sessions, env.queue, env.pipeline, env.library, env.prefs)
    first = await env.submit()
    second = await env.submit(Kind.CHAPTER, "4", (4,))
    assert await worker.run_once()
    assert (await env.job(first)).status == "done"
    assert (await env.job(second)).status == "queued"
    assert await worker.run_once()
    assert not await worker.run_once()


async def test_worker_resumes_after_restart(env: Env) -> None:
    job_id = await env.submit()
    async with env.sessions() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        job.status = "running"
        await db.commit()
    worker = Worker(env.sessions, env.queue, env.pipeline, env.library, env.prefs, idle_poll=0.01)
    worker.start()
    for _ in range(200):
        if (await env.job(job_id)).status == "done":
            break
        await asyncio.sleep(0.01)
    await worker.stop()
    assert (await env.job(job_id)).status == "done"
    async with env.sessions() as db:
        logs = (await db.scalars(select(JobLog.event).where(JobLog.job_id == job_id))).all()
    assert logs.index("job.resumed") < logs.index("job.started")


async def test_lost_download_request_is_sent_again(env: Env) -> None:
    original = env.suwayomi.enqueue_downloads
    calls = 0

    async def lose_first(ids: list[int]) -> None:
        nonlocal calls
        calls += 1
        if calls > 1:  # the first request never reaches Suwayomi's queue
            await original(ids)

    env.suwayomi.enqueue_downloads = lose_first  # type: ignore[method-assign]
    job = await env.run(await env.submit())
    assert job.status == "done", job.error
    assert calls == 2
    assert "job.download_retry" in await env.events(job.id)


async def test_repeatedly_interrupted_job_stops(env: Env) -> None:
    job_id = await env.submit()
    async with env.sessions() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        job.status, job.step, job.attempts = "running", "convert", 3
        await db.commit()
        await env.queue.recover(db)
    job = await env.job(job_id)
    assert (job.status, job.error, job.error_detail) == ("failed", "job.interrupted", "convert")


async def test_waiting_jobs_are_downloaded_ahead(env: Env) -> None:
    first = await env.submit()
    second = await env.submit(Kind.VOLUME, "2", (4, 5, 6))
    await env.pipeline.prefetch(exclude=first)
    assert env.suwayomi.enqueued == [4, 5, 6]
    await env.pipeline.prefetch(exclude=first)  # only once per job
    assert env.suwayomi.enqueued == [4, 5, 6]
    assert (await env.run(second)).status == "done"
    assert "job.already_downloaded" in await env.events(second)


async def test_whole_volume_item_is_converted_as_is(env: Env) -> None:
    job = await env.run(await env.submit(Kind.VOLUME, "1", (101,)))
    assert job.status == "done" and env.suwayomi.fetched == [101]


@dataclass
class RecordingNotifier:
    sent: list[tuple[str, str]]
    ok: bool = True

    async def notify(self, title: str, body: str) -> bool:
        self.sent.append((title, body))
        return self.ok


async def test_owner_is_told_when_a_chapter_reaches_the_kindle(env: Env) -> None:
    notifier = RecordingNotifier([])
    env.pipeline.notifier = notifier
    await env.configure(**MAIL)
    job = await env.run(await env.submit())
    [(title, body)] = notifier.sent
    assert title == "Nouveau sur votre Kindle : Sample Saga - Chapitre 3"
    assert "vient d'être envoyé sur votre Kindle" in body
    assert "job.owner_notified" in await env.events(job.id)
    await env.run(await env.submit(Kind.VOLUME, "1", (1, 2, 3)))
    assert len(notifier.sent) == 1  # a volume only goes to the library: no notice


async def test_kindle_notice_can_be_turned_off(env: Env) -> None:
    notifier = RecordingNotifier([], ok=False)
    env.pipeline.notifier = notifier
    await env.configure(**MAIL)
    job = await env.run(await env.submit())
    assert len(notifier.sent) == 1 and job.status == "done"  # a failed notice is harmless
    assert "job.owner_notified" not in await env.events(job.id)
    await env.configure(**{"notify.kindle_sent": False})
    await env.run(await env.submit(Kind.CHAPTER, "4", (4,)))
    assert len(notifier.sent) == 1


async def test_only_the_next_jobs_are_downloaded_ahead(env: Env) -> None:
    first = await env.submit()
    await env.submit(Kind.VOLUME, "2", (4, 5, 6))
    await env.submit(Kind.VOLUME, "3", (7, 8))
    await env.submit(Kind.VOLUME, "4", (9,))
    await env.pipeline.prefetch(exclude=first)
    # A big batch is not handed to Suwayomi at once: only the next two jobs.
    assert env.suwayomi.enqueued == [4, 5, 6, 7, 8]


async def test_cancelled_job_leaves_the_download_queue(env: Env) -> None:
    first = await env.submit()
    second = await env.submit(Kind.VOLUME, "2", (4, 5, 6))
    third = await env.submit(Kind.VOLUME, "3", (6, 7))  # shares chapter 6
    await env.pipeline.prefetch(exclude=first)
    async with env.sessions() as db:
        assert await env.queue.cancel(db, second)
    await env.pipeline.release_downloads(second)
    # Chapter 6 is still wanted by the third job: it stays queued, and on disk.
    assert sorted(env.suwayomi.dequeued) == [4, 5]
    assert sorted(env.suwayomi.deleted) == [4, 5]
    assert 6 in env.suwayomi.download_queue
    assert (await env.job(third)).status == "queued"


async def test_release_downloads_ignores_suwayomi_errors(env: Env) -> None:
    job_id = await env.submit(Kind.VOLUME, "2", (4, 5))
    await env.pipeline.prefetch()
    env.suwayomi.down = True
    await env.pipeline.release_downloads(job_id)  # best effort: no exception
    assert env.suwayomi.dequeued == []


# ------------------------------------------------- nothing stays on the disk
async def test_suwayomi_cbz_are_deleted_once_a_job_ends(env: Env) -> None:
    done = await env.run(await env.submit(Kind.VOLUME, "1", (1, 2, 3)))
    assert done.status == "done"
    assert env.suwayomi.deleted == [1, 2, 3] and env.suwayomi.dequeued == []
    assert not env.suwayomi.downloaded & {1, 2, 3}

    env.kcc.fail = True
    failed = await env.run(await env.submit(Kind.CHAPTER, "4", (4,)))
    assert failed.status == "failed"
    assert env.suwayomi.deleted[-1:] == [4]  # a failed job leaves nothing either
    assert env.suwayomi.dequeued == [4]


async def test_cbz_needed_by_a_waiting_job_are_kept(env: Env) -> None:
    first = await env.submit(Kind.CHAPTER, "6", (6,))
    await env.submit(Kind.VOLUME, "2", (4, 5, 6))  # waits, and needs chapter 6
    assert (await env.run(first)).status == "done"
    assert env.suwayomi.deleted == []
    assert 6 in env.suwayomi.downloaded


async def test_a_failed_cbz_deletion_does_not_fail_the_job(env: Env) -> None:
    env.suwayomi.delete_fails = True
    job = await env.run(await env.submit())
    assert job.status == "done" and env.suwayomi.deleted == []


async def test_a_book_for_the_browser_is_neither_mailed_nor_dropped(env: Env) -> None:
    await env.configure(**MAIL)
    async with env.sessions() as db:
        job, _ = await env.queue.submit(
            db,
            JobRequest(
                kind=Kind.CHAPTER,
                manga_id=7,
                manga_title="Sample Saga",
                number=Decimal(3),
                chapter_ids=[3],
                chapter_numbers=["3"],
                download_only=True,
            ),
        )
    done = await env.run(job.id)
    assert done.status == "done" and env.mailer.sent == []
    assert "job.ready_to_download" in await env.events(job.id)
    [file] = await env.files()
    assert env.library.available(file)  # kept until downloaded (or too old)


# ----------------------------------------------- building a book again later
def rebuilder(env: Env) -> RebuildService:
    return RebuildService(env.suwayomi, env.queue, MangaRefs(env.suwayomi))


def renumber_chapters(fake: FakeSuwayomi, manga_id: int = 7, offset: int = 100) -> None:
    """The source refreshed: same chapters, new Suwayomi ids."""
    manga = fake.mangas[manga_id]
    fake.mangas[manga_id] = replace(
        manga, chapters=tuple(replace(c, id=c.id + offset) for c in manga.chapters)
    )


async def test_an_entry_without_file_is_built_again_from_the_source(env: Env) -> None:
    await env.configure(**MAIL)
    first = await env.run(await env.submit())
    assert len(env.mailer.sent) == 1
    [file] = await env.files()
    assert file.file_purged_at is not None
    renumber_chapters(env.suwayomi)  # the stored chapter ids are stale now
    async with env.sessions() as db:
        await env.queue.delete(db, [first.id])  # even with the job history cleared
        entry = await db.get(LibraryFile, file.id)
        assert entry is not None
        job = await rebuilder(env).rebuild(db, entry, RebuildMode.DOWNLOAD)
        again = await rebuilder(env).rebuild(db, entry, RebuildMode.DOWNLOAD)
    assert again.id == job.id  # the existing dedupe: one active job per book
    assert (job.kind, job.number, job.lang, job.manga_id) == ("chapter", "3", "fr", 7)
    assert job.chapter_ids == "[103]" and job.download_only and not job.force_email
    assert env.suwayomi.refresh_calls == 2  # chapters found again from the source, each time

    rebuilt = await env.run(job.id)
    assert rebuilt.status == "done" and rebuilt.file_id == file.id
    assert env.suwayomi.fetched[-1] == 103
    assert len(env.mailer.sent) == 1  # for the browser: not mailed again
    [entry] = await env.files()
    assert entry.id == file.id and env.library.available(entry)


async def test_send_again_rebuilds_and_delivers_even_if_already_sent(env: Env) -> None:
    await env.configure(**MAIL)
    await env.run(await env.submit(Kind.VOLUME, "1", (1, 2, 3)))  # volume: not mailed
    [file] = await env.files()
    async with env.sessions() as db:
        await env.library.delete(db, file.id)
        entry = await db.get(LibraryFile, file.id)
        assert entry is not None
        job = await rebuilder(env).rebuild(db, entry, RebuildMode.SEND)
    assert job.force_email and job.chapter_numbers == '["1", "2", "3"]'
    assert (await env.run(job.id)).status == "done"
    assert len(env.mailer.sent) == 1  # an explicit send skips the automatic rules
    async with env.sessions() as db:
        entry = await db.get(LibraryFile, file.id)
        assert entry is not None and entry.file_purged_at is not None
        job = await rebuilder(env).rebuild(db, entry, RebuildMode.SEND)
    assert (await env.run(job.id)).status == "done"
    assert len(env.mailer.sent) == 2  # sent again on purpose


async def test_rebuild_fails_cleanly_when_chapters_are_gone(env: Env) -> None:
    await env.run(await env.submit())
    [file] = await env.files()
    manga = env.suwayomi.mangas[7]
    env.suwayomi.mangas[7] = replace(manga, chapters=manga.chapters[3:])  # 1-3 gone
    async with env.sessions() as db:
        with pytest.raises(RebuildError) as error:
            await rebuilder(env).rebuild(db, file, RebuildMode.DOWNLOAD)
    assert error.value.code == "rebuild.chapters_gone"


# ------------------------------------- finding a manga Suwayomi no longer knows
async def seed_history(env: Env) -> LibraryFile:
    """A delivered chapter, a subscription, a MangaDex link and a volume
    override for manga 7, with its source and URL recorded."""
    await env.configure(**MAIL)
    async with env.sessions() as db:
        job, _ = await env.queue.submit(
            db,
            JobRequest(
                kind=Kind.CHAPTER,
                manga_id=7,
                manga_title="Sample Saga",
                number=Decimal(3),
                chapter_ids=[3],
                chapter_numbers=["3"],
                source_id=SOURCE.id,
                manga_url=SAGA_URL,
            ),
        )
        sub = Subscription(manga_id=7, manga_title="Sample Saga", lang="fr")
        db.add(sub)
        db.add(MangaLink(manga_id=7, mangadex_id="md", title="Sample Saga"))
        db.add(VolumeOverride(manga_id=7, volume="9", first_chapter="80", last_chapter="88"))
        await db.flush()
        db.add(SubscriptionChapter(subscription_id=sub.id, key="3", number="3", state="queued"))
        await db.commit()
    assert (await env.run(job.id)).status == "done"
    [file] = await env.files()
    assert (file.source_id, file.manga_url) == (SOURCE.id, SAGA_URL)
    return file


def lose_suwayomi_database(fake: FakeSuwayomi, *, reuse_id: bool) -> None:
    """Suwayomi starts again from an empty database: the manga comes back
    under id 42 (once found), and id 7 is gone or now another manga."""
    saga = fake.mangas.pop(7)
    fake.mangas[42] = replace(
        saga, id=42, chapters=tuple(replace(c, id=c.id + 500) for c in saga.chapters)
    )
    if reuse_id:
        fake.mangas[7] = replace(saga, title="Other Story", url="/manga/other", chapters=())


async def test_a_lost_manga_id_is_found_again_and_replaced_everywhere(env: Env) -> None:
    file = await seed_history(env)
    lose_suwayomi_database(env.suwayomi, reuse_id=False)
    async with env.sessions() as db:
        # A ledger row made under the new id must not beat the 'sent' one.
        db.add(Delivery(manga_id=42, kind="chapter", number="3", channel="email"))
        await db.commit()
        assert await MangaRefs(env.suwayomi).resolve(db, 7) == 42
    async with env.sessions() as db:
        for table in (Job, LibraryFile, Delivery, Subscription, MangaLink, VolumeOverride):
            ids = set((await db.scalars(select(table.manga_id))).all())
            assert ids == {42}, table.__name__
        email = await db.scalar(select(Delivery).where(Delivery.channel == "email"))
        assert email is not None and email.status == "sent"
        assert await db.scalar(select(func.count()).select_from(SubscriptionChapter)) == 1
        entry = await db.get(LibraryFile, file.id)
        assert entry is not None
        job = await rebuilder(env).rebuild(db, entry, RebuildMode.DOWNLOAD)
    assert job.manga_id == 42 and job.chapter_ids == "[503]"
    assert (await env.run(job.id)).status == "done"


async def test_a_reused_manga_id_is_detected_and_searched_in_the_source(env: Env) -> None:
    file = await seed_history(env)
    lose_suwayomi_database(env.suwayomi, reuse_id=True)

    async def not_in_suwayomi(source_id: str, url: str) -> int | None:
        return None  # only a search of the source finds it

    env.suwayomi.find_manga = not_in_suwayomi  # type: ignore[method-assign]
    env.suwayomi.catalog[SOURCE.id] = [
        MangaSummary(id=7, title="Sample Saga 2", thumbnail_url=None, source_id=SOURCE.id),
        MangaSummary(
            id=42, title="Sample Saga", thumbnail_url=None, source_id=SOURCE.id, url=SAGA_URL
        ),
    ]
    async with env.sessions() as db:
        entry = await db.get(LibraryFile, file.id)
        assert entry is not None
        job = await rebuilder(env).rebuild(db, entry, RebuildMode.DOWNLOAD)
    assert job.manga_id == 42
    async with env.sessions() as db:
        assert set((await db.scalars(select(LibraryFile.manga_id))).all()) == {42}


async def test_a_manga_that_cannot_be_found_is_reported(env: Env) -> None:
    file = await seed_history(env)
    lose_suwayomi_database(env.suwayomi, reuse_id=False)
    env.suwayomi.mangas.pop(42)
    async with env.sessions() as db:
        with pytest.raises(MangaNotFoundError):
            await MangaRefs(env.suwayomi).resolve(db, 7)
        with pytest.raises(RebuildError) as error:
            await rebuilder(env).rebuild(db, file, RebuildMode.DOWNLOAD)
    assert error.value.code == "manga.not_found"
    async with env.sessions() as db:  # nothing moved
        assert set((await db.scalars(select(LibraryFile.manga_id))).all()) == {7}


async def test_sources_and_urls_are_filled_in_for_known_mangas(env: Env) -> None:
    await env.run(await env.submit())  # made before kamome recorded them
    async with env.sessions() as db:
        db.add(Subscription(manga_id=99, manga_title="Gone", lang="fr"))
        await db.commit()
    assert await MangaRefs(env.suwayomi).backfill(env.sessions) == 1
    async with env.sessions() as db:
        job = (await db.scalars(select(Job))).one()
        [file] = await env.library.files(db)
        gone = (await db.scalars(select(Subscription))).one()
    assert (job.source_id, job.manga_url) == (SOURCE.id, SAGA_URL)
    assert (file.source_id, file.manga_url) == (SOURCE.id, SAGA_URL)
    assert gone.source_id == ""  # unknown to Suwayomi: left alone
