"""Subscriptions: chapter triage, checks, retries, notices and the scheduler."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.message import EmailMessage
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kamome.adapters.crypto import SecretBox, load_or_create_key
from kamome.db.engine import create_engine, run_migrations, sessionmaker
from kamome.db.models import Job, Subscription, SubscriptionChapter
from kamome.domain.subscriptions import (
    BURST_LIMIT,
    MIN_INTERVAL_MINUTES,
    StartMode,
    clamp_interval,
    initial_split,
    new_chapters,
    triage,
)
from kamome.services.jobs import JobQueue
from kamome.services.notify import EmailNotifier
from kamome.services.settings import SettingsService
from kamome.services.subscriptions import SubscriptionError, SubscriptionService
from kamome.worker.scheduler import SubscriptionScheduler
from tests.fakes import LOCAL, FakeMailer, FakeSuwayomi, chapter, seeded_suwayomi

D = Decimal


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@dataclass
class FakeNotifier:
    sent: list[tuple[str, str]] = field(default_factory=list)

    async def notify(self, title: str, body: str) -> bool:
        self.sent.append((title, body))
        return True


async def no_sleep(_seconds: float) -> None:
    return None


@dataclass
class Env:
    sessions: async_sessionmaker[AsyncSession]
    service: SubscriptionService
    suwayomi: FakeSuwayomi
    notifier: FakeNotifier
    clock: Clock

    async def subscribe(self, mode: StartMode = StartMode.NEXT, n: int = 0) -> Subscription:
        async with self.sessions() as db:
            return await self.service.subscribe(db, 7, mode, n, "fr")

    async def jobs(self) -> list[Job]:
        async with self.sessions() as db:
            return list((await db.scalars(select(Job).order_by(Job.id))).all())

    async def rows(self) -> dict[str, SubscriptionChapter]:
        async with self.sessions() as db:
            rows = (await db.scalars(select(SubscriptionChapter))).all()
            return {r.key: r for r in rows}

    async def sub(self) -> Subscription:
        async with self.sessions() as db:
            sub = await db.scalar(select(Subscription))
            assert sub is not None
            return sub

    async def set_job(self, job_id: int, **values: object) -> None:
        async with self.sessions() as db:
            job = await db.get(Job, job_id)
            assert job is not None
            for name, value in values.items():
                setattr(job, name, value)
            await db.commit()

    def release(self, *chapters: tuple[int, float]) -> None:
        """The source now also lists these (id, number) chapters."""
        manga = self.suwayomi.mangas[7]
        extra = tuple(chapter(cid, number) for cid, number in chapters)
        self.suwayomi.fresh_chapters[7] = (*manga.chapters, *extra)


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    db_path = tmp_path / "kamome.db"
    run_migrations(db_path)
    engine = create_engine(db_path)
    sessions = sessionmaker(engine)
    prefs = SettingsService(SecretBox(load_or_create_key(tmp_path / "secret.key")), environ={})
    suwayomi, notifier, clock = seeded_suwayomi(), FakeNotifier(), Clock()
    service = SubscriptionService(
        sessions,
        suwayomi,
        JobQueue(),
        prefs,
        notifier,
        link="http://localhost:8080/subscriptions",
        clock=clock,
        sleep=no_sleep,
    )
    yield Env(sessions, service, suwayomi, notifier, clock)
    await engine.dispose()


# ------------------------------------------------------------------ domain
def test_triage_and_initial_split() -> None:
    chapters = [
        chapter(1, 1.0),
        chapter(2, 2.0),
        chapter(3, 2.0, scanlator="Team B"),
        chapter(4, 3.0),
        chapter(5, -1.0, "Extra"),
        chapter(6, 4.0, "Volume 4"),
    ]
    listing = triage(chapters)
    assert [e.number for e in listing.deliverable] == [D(1), D(2), D(3)]
    assert listing.keys() == {"1", "2", "3", "id:5", "v:4"}
    deliver, seen = initial_split(listing, StartMode.NEXT, 5)
    assert deliver == [] and seen == listing.keys()
    deliver, seen = initial_split(listing, StartMode.CATCH_UP, 2)
    assert [e.number for e in deliver] == [D(2), D(3)]
    assert seen == {"1", "id:5", "v:4"}
    assert [e.number for e in new_chapters(listing, {"1", "3"})] == [D(2)]


def test_interval_is_clamped() -> None:
    assert clamp_interval(1) == MIN_INTERVAL_MINUTES
    assert clamp_interval(60) == 60
    assert clamp_interval(10**9) == 7 * 24 * 60


# --------------------------------------------------------------- subscribe
async def test_subscribe_from_next_chapter_marks_everything_seen(env: Env) -> None:
    sub = await env.subscribe()
    assert env.suwayomi.refresh_calls == 1  # full list from the source first
    assert await env.jobs() == []
    rows = await env.rows()
    assert set(rows) == {str(n) for n in range(1, 11)} | {"id:12"}
    assert {r.state for r in rows.values()} == {"seen"}
    assert sub.next_check_at == env.clock.now + timedelta(minutes=60)
    async with env.sessions() as db:  # subscribing again changes nothing
        again = await env.service.subscribe(db, 7, StartMode.CATCH_UP, 5, "fr")
    assert again.id == sub.id and await env.jobs() == []


async def test_subscribe_with_catch_up_queues_latest_chapters(env: Env) -> None:
    await env.subscribe(StartMode.CATCH_UP, 2)
    jobs = await env.jobs()
    assert [(j.title, j.chapter_ids) for j in jobs] == [
        ("Sample Saga - Chapitre 9", "[9]"),
        ("Sample Saga - Chapitre 10", "[10]"),
    ]
    rows = await env.rows()
    assert rows["10"].state == "queued" and rows["10"].job_id == jobs[1].id
    assert rows["8"].state == "seen"


async def test_local_source_cannot_be_followed(env: Env) -> None:
    env.suwayomi.mangas[7] = replace(env.suwayomi.mangas[7], source=LOCAL)
    with pytest.raises(SubscriptionError) as error:
        await env.subscribe()
    assert error.value.code == "subscription.local_source"


async def test_unloaded_manga_needs_the_source(env: Env) -> None:
    env.suwayomi.mangas[7] = replace(env.suwayomi.mangas[7], initialized=False)
    env.suwayomi.refresh_fails = True
    with pytest.raises(SubscriptionError):
        await env.subscribe()


# ------------------------------------------------------------------ checks
async def test_check_queues_only_new_chapter_numbers(env: Env) -> None:
    await env.subscribe()
    env.release((13, 11.0), (14, 5.0))  # 11 is new; 5 is another team's copy
    env.clock.now += timedelta(minutes=61)
    assert await env.service.run_due() == 1
    jobs = await env.jobs()
    assert [(j.number, j.chapter_ids) for j in jobs] == [("11", "[13]")]
    assert await env.service.run_due() == 0  # not due again before an hour
    env.clock.now += timedelta(minutes=61)
    await env.service.run_due()
    assert len(await env.jobs()) == 1
    assert env.notifier.sent == []


async def test_third_failure_in_run_due_sends_one_notice(env: Env) -> None:
    await env.subscribe()
    env.suwayomi.refresh_fails = True
    for _ in range(4):
        env.clock.now += timedelta(minutes=61)
        await env.service.run_due()
    assert len(env.notifier.sent) == 1
    title, body = env.notifier.sent[0]
    assert "problème" in title
    assert "Sample Saga : 3 vérifications de suite en échec" in body
    assert "Suwayomi est injoignable" in body
    assert "http://localhost:8080/subscriptions" in body
    sub = await env.sub()
    assert sub.failures == 4 and sub.last_error == "suwayomi.unreachable"
    env.suwayomi.refresh_fails = False
    env.clock.now += timedelta(minutes=61)
    await env.service.run_due()
    sub = await env.sub()
    assert (sub.failures, sub.last_error, sub.notified_at) == (0, "", None)


async def test_failed_delivery_is_retried_then_reported(env: Env) -> None:
    await env.subscribe()
    env.release((13, 11.0))
    sub_id = (await env.sub()).id
    await env.service.check(sub_id)
    [job] = await env.jobs()
    await env.set_job(job.id, status="failed", attempts=1, error="smtp.auth_failed")
    await env.service.check(sub_id)
    [job] = await env.jobs()
    assert job.status == "queued"  # retried on the next pass, same job
    await env.set_job(job.id, status="failed", attempts=3, error="smtp.auth_failed")
    env.clock.now += timedelta(minutes=61)
    await env.service.run_due()
    assert (await env.rows())["11"].state == "failed"
    [(_, body)] = env.notifier.sent
    assert "le chapitre 11 n'a pas pu être livré après 3 essais" in body
    async with env.sessions() as db:
        [view] = await env.service.overview(db)
    assert view.failed == 1 and view.last_number == ""


async def test_delivered_chapter_shows_in_overview(env: Env) -> None:
    await env.subscribe()
    env.release((13, 11.0))
    sub_id = (await env.sub()).id
    await env.service.check(sub_id)
    [job] = await env.jobs()
    async with env.sessions() as db:
        [view] = await env.service.overview(db)
    assert view.pending == 1
    await env.set_job(job.id, status="done", finished_at=env.clock.now)
    async with env.sessions() as db:
        [view] = await env.service.overview(db)
    assert (view.last_number, view.pending) == ("11", 0)
    await env.service.check(sub_id)
    assert (await env.rows())["11"].state == "delivered"


async def test_burst_of_chapters_is_not_sent(env: Env) -> None:
    await env.subscribe()
    env.release(*[(100 + n, float(11 + n)) for n in range(BURST_LIMIT + 1)])
    await env.service.check((await env.sub()).id)
    assert await env.jobs() == []
    assert (await env.sub()).last_error == "subscription.burst"
    assert (await env.rows())["11"].state == "skipped"


async def test_pause_resume_unsubscribe(env: Env) -> None:
    sub = await env.subscribe()
    async with env.sessions() as db:
        assert await env.service.set_status(db, sub.id, "paused")
    env.clock.now += timedelta(days=1)
    assert await env.service.run_due() == 0
    async with env.sessions() as db:
        assert await env.service.set_status(db, sub.id, "active")
        assert not await env.service.set_status(db, sub.id, "bogus")
    assert (await env.sub()).next_check_at == env.clock.now
    async with env.sessions() as db:
        assert await env.service.unsubscribe(db, sub.id)
        assert await env.service.get(db, 7) is None
    assert await env.rows() == {}


async def test_interval_and_check_now(env: Env) -> None:
    await env.subscribe()
    async with env.sessions() as db:
        assert await env.service.set_interval(db, 5) == MIN_INTERVAL_MINUTES
        assert await env.service.interval(db) == MIN_INTERVAL_MINUTES
    assert (await env.sub()).next_check_at == env.clock.now + timedelta(minutes=15)
    async with env.sessions() as db:
        await env.service.check_now(db)
    assert await env.service.next_due() == env.clock.now
    assert env.service.wakeup.is_set()


# --------------------------------------------------------------- notifier
async def test_email_notifier(env: Env, tmp_path: Path) -> None:
    mailer = FakeMailer()
    prefs = env.service.prefs
    notifier = EmailNotifier(env.sessions, prefs, mailer.factory)
    assert not await notifier.notify("Subject", "Body")  # SMTP not configured
    async with env.sessions() as db:
        await prefs.set_many(
            db, {"smtp.host": "smtp.example.org", "smtp.username": "bot@example.org"}
        )
    assert await notifier.notify("Subject", "Body")
    assert mailer.sent[-1]["To"] == "bot@example.org"  # no owner address: to oneself
    async with env.sessions() as db:
        await prefs.set_many(db, {"owner.email": "me@example.org"})
    assert await notifier.notify("Subject", "Body")
    message: EmailMessage = mailer.sent[-1]
    assert message["To"] == "me@example.org" and message["Subject"] == "Subject"
    mailer.fail = True
    assert not await notifier.notify("Subject", "Body")


# --------------------------------------------------------------- scheduler
async def test_scheduler_runs_due_checks_and_wakes_up(env: Env) -> None:
    await env.subscribe()
    env.release((13, 11.0))
    scheduler = SubscriptionScheduler(env.service, startup_delay=0, clock=env.clock)
    scheduler.start()
    try:
        await asyncio.sleep(0.2)
        assert await env.jobs() == []  # not due yet
        async with env.sessions() as db:
            await env.service.check_now(db)
        for _ in range(50):
            if await env.jobs():
                break
            await asyncio.sleep(0.05)
        assert [j.number for j in await env.jobs()] == ["11"]
    finally:
        await scheduler.stop()


async def test_a_subscription_follows_its_manga_to_a_new_suwayomi_id(env: Env) -> None:
    sub = await env.subscribe()
    assert (sub.source_id, sub.manga_url) == ("1001", "/manga/sample-saga")
    # Suwayomi lost its database: the manga is back under id 42, ids renumbered.
    saga = env.suwayomi.mangas.pop(7)
    env.suwayomi.mangas[42] = replace(
        saga,
        id=42,
        chapters=(*(replace(c, id=c.id + 500) for c in saga.chapters), chapter(513, 13.0)),
    )
    env.clock.now += timedelta(days=1)
    await env.service.check(sub.id)
    sub = await env.sub()
    assert sub.manga_id == 42 and sub.failures == 0
    [job] = await env.jobs()  # only chapter 13 is new: no flood of old chapters
    assert (job.manga_id, job.number, job.chapter_ids) == (42, "13", "[513]")
    assert job.manga_url == "/manga/sample-saga"
