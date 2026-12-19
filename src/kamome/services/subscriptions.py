"""Subscriptions: follow a manga, deliver every new chapter automatically.

Each check asks Suwayomi to refresh the manga from its source, queues a
chapter job (download -> KCC -> Kindle e-mail) for every chapter not seen
before, and retries the failed deliveries of the previous pass. The owner is
e-mailed only when something keeps failing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kamome.adapters.suwayomi.interface import SuwayomiError, SuwayomiGateway
from kamome.adapters.suwayomi.models import MangaDetail
from kamome.db.models import Job, Subscription, SubscriptionChapter, utcnow
from kamome.domain.delivery import Kind
from kamome.domain.subscriptions import (
    BURST_LIMIT,
    StartMode,
    chapter_key,
    clamp_interval,
    initial_split,
    new_chapters,
    next_check,
    triage,
)
from kamome.domain.volumes import ChapterEntry
from kamome.logging_setup import get_logger
from kamome.services.jobs import JobQueue, JobRequest
from kamome.services.manga_refs import MangaNotFoundError, MangaRefs
from kamome.services.notify import Notifier
from kamome.services.settings import SettingsService
from kamome.web.i18n import coerce_lang, translate

log = get_logger(__name__)
INTERVAL_KEY = "subscriptions.interval_minutes"
MAX_JOB_RUNS = 3  # a delivery is tried this many times, one try per check
FAILED_CHECKS_BEFORE_NOTICE = 3
PAUSE_BETWEEN_MANGAS = 2.0  # seconds, to stay gentle with the sources


class SubscriptionError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Alert:
    lang: str
    key: str  # i18n key of the notice line
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class SubscriptionView:
    sub: Subscription
    last_number: str = ""
    last_at: datetime | None = None
    pending: int = 0
    failed: int = 0


class SubscriptionService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        suwayomi: SuwayomiGateway,
        queue: JobQueue,
        prefs: SettingsService,
        notifier: Notifier,
        *,
        link: str = "",
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        pause: float = PAUSE_BETWEEN_MANGAS,
        refs: MangaRefs | None = None,
    ) -> None:
        self.sessions = sessions
        self.suwayomi = suwayomi
        self.queue = queue
        self.prefs = prefs
        self.notifier = notifier
        self.link = link
        self.clock = clock
        self.sleep = sleep
        self.pause = pause
        self.refs = refs or MangaRefs(suwayomi, clock)
        self.wakeup = asyncio.Event()

    # ------------------------------------------------------------- settings
    async def interval(self, db: AsyncSession) -> int:
        return clamp_interval(int(await self.prefs.get(db, INTERVAL_KEY)))

    async def set_interval(self, db: AsyncSession, minutes: int) -> int:
        minutes = clamp_interval(minutes)
        await self.prefs.set_many(db, {INTERVAL_KEY: minutes})
        now = self.clock()
        for sub in (await db.scalars(select(Subscription))).all():
            sub.next_check_at = max(now, next_check(sub.last_checked_at or now, minutes))
        await db.commit()
        self.wakeup.set()
        return minutes

    # ----------------------------------------------------------- owner acts
    async def get(self, db: AsyncSession, manga_id: int) -> Subscription | None:
        return await db.scalar(select(Subscription).where(Subscription.manga_id == manga_id))

    async def subscribe(
        self, db: AsyncSession, manga_id: int, mode: StartMode, catch_up: int, lang: str
    ) -> Subscription:
        existing = await self.get(db, manga_id)
        if existing is not None:
            return existing
        manga = await self._fresh_manga(manga_id)
        if manga.source is not None and manga.source.is_local:
            raise SubscriptionError("subscription.local_source")
        now = self.clock()
        sub = Subscription(
            manga_id=manga.id,
            manga_title=manga.title[:500],
            author=(manga.author or "")[:300],
            thumbnail_url=(manga.thumbnail_url or "")[:500],
            lang=coerce_lang(lang) or "fr",
            source_id=manga.source_id[:32],
            manga_url=manga.url[:600],
            status="active",
            created_at=now,
            last_checked_at=now,
            next_check_at=next_check(now, await self.interval(db)),
        )
        db.add(sub)
        await db.flush()
        deliver, seen = initial_split(triage(manga.chapters), mode, catch_up)
        for key in sorted(seen):
            db.add(self._row(sub, key, "seen"))
        for entry in deliver:
            await self._queue(db, sub, entry)
        await db.commit()
        log.info("subscription.created", manga_id=manga_id, mode=mode.value, queued=len(deliver))
        return sub

    async def _fresh_manga(self, manga_id: int) -> MangaDetail:
        """The full chapter list from the source: subscribing on a partial list
        would make every older chapter look new at the first check."""
        try:
            return await self.suwayomi.refresh_manga(manga_id)
        except SuwayomiError as exc:
            manga = await self.suwayomi.get_manga(manga_id)
            if not manga.initialized:
                raise SubscriptionError(exc.code) from exc
            log.info("subscription.refresh_failed_using_stored", manga_id=manga_id)
            return manga

    async def set_status(self, db: AsyncSession, sub_id: int, status: str) -> bool:
        sub = await db.get(Subscription, sub_id)
        if sub is None or status not in ("active", "paused"):
            return False
        sub.status = status
        if status == "active":
            sub.failures, sub.last_error, sub.notified_at = 0, "", None
            sub.next_check_at = self.clock()
            self.wakeup.set()
        await db.commit()
        return True

    async def unsubscribe(self, db: AsyncSession, sub_id: int) -> bool:
        sub = await db.get(Subscription, sub_id)
        if sub is None:
            return False
        await db.execute(
            delete(SubscriptionChapter).where(SubscriptionChapter.subscription_id == sub_id)
        )
        await db.delete(sub)
        await db.commit()
        log.info("subscription.removed", manga_id=sub.manga_id)
        return True

    async def check_now(self, db: AsyncSession) -> None:
        await db.execute(
            update(Subscription)
            .where(Subscription.status == "active")
            .values(next_check_at=self.clock())
        )
        await db.commit()
        self.wakeup.set()

    async def overview(self, db: AsyncSession) -> list[SubscriptionView]:
        subs = (await db.scalars(select(Subscription).order_by(Subscription.manga_title))).all()
        views = []
        for sub in subs:
            rows = (
                await db.execute(
                    select(SubscriptionChapter, Job)
                    .outerjoin(Job, Job.id == SubscriptionChapter.job_id)
                    .where(
                        SubscriptionChapter.subscription_id == sub.id,
                        SubscriptionChapter.state != "seen",
                    )
                )
            ).all()
            view = SubscriptionView(sub=sub)
            for row, joined in rows:
                job: Job | None = joined  # outer join: no job for "seen" rows
                view.failed += row.state == "failed"
                if job is None:
                    continue
                if job.status in ("queued", "running"):
                    view.pending += 1
                finished = job.finished_at if job.status == "done" else None
                if finished is not None and (view.last_at is None or finished >= view.last_at):
                    view.last_at, view.last_number = finished, row.number
            views.append(view)
        return views

    # --------------------------------------------------------------- checks
    async def run_due(self) -> int:
        """Check every active subscription whose time has come."""
        now = self.clock()
        async with self.sessions() as db:
            ids = list(
                (
                    await db.scalars(
                        select(Subscription.id)
                        .where(
                            Subscription.status == "active",
                            (Subscription.next_check_at.is_(None))
                            | (Subscription.next_check_at <= now),
                        )
                        .order_by(Subscription.next_check_at, Subscription.id)
                    )
                ).all()
            )
        alerts: list[Alert] = []
        for index, sub_id in enumerate(ids):
            if index:
                await self.sleep(self.pause)
            try:
                alerts += await self.check(sub_id)
            except Exception:
                log.exception("subscription.check_crashed", subscription_id=sub_id)
        if alerts:
            await self._notify(alerts)
        return len(ids)

    async def next_due(self) -> datetime | None:
        async with self.sessions() as db:
            return await db.scalar(
                select(Subscription.next_check_at)
                .where(Subscription.status == "active")
                .order_by(Subscription.next_check_at)
                .limit(1)
            )

    async def check(self, sub_id: int) -> list[Alert]:
        async with self.sessions() as db:
            sub = await db.get(Subscription, sub_id)
            if sub is None or sub.status != "active":
                return []
            alerts = await self._follow_jobs(db, sub)
            now = self.clock()
            sub.last_checked_at = now
            sub.next_check_at = next_check(now, await self.interval(db))
            try:
                manga = await self._refresh(db, sub)
            except SuwayomiError as exc:
                alerts += self._check_failed(sub, exc.code)
                await db.commit()
                return alerts
            sub.failures, sub.last_error, sub.notified_at = 0, "", None
            sub.manga_title = manga.title[:500] or sub.manga_title
            sub.thumbnail_url = (manga.thumbnail_url or sub.thumbnail_url)[:500]
            alerts += await self._take_new(db, sub, manga)
            await db.commit()
            return alerts

    async def _refresh(self, db: AsyncSession, sub: Subscription) -> MangaDetail:
        """The manga, fresh from its source. If Suwayomi no longer knows its id
        (lost database), it is found again from its source and URL first."""
        old_id = sub.manga_id  # resolve() may move ``sub`` to the new id
        try:
            manga = await self.suwayomi.refresh_manga(old_id)
        except SuwayomiError as exc:
            try:
                manga_id = await self.refs.resolve(db, old_id)
            except MangaNotFoundError:
                raise exc from None
            if manga_id == old_id:
                raise
            await db.refresh(sub)
            log.info("subscription.manga_found_again", manga_id=manga_id)
            manga = await self.suwayomi.refresh_manga(manga_id)
        if not sub.source_id and manga.source_id and manga.url:
            sub.source_id, sub.manga_url = manga.source_id[:32], manga.url[:600]
        return manga

    def _check_failed(self, sub: Subscription, code: str) -> list[Alert]:
        sub.failures += 1
        sub.last_error = code
        log.warning("subscription.check_failed", manga_id=sub.manga_id, error=code)
        if sub.failures < FAILED_CHECKS_BEFORE_NOTICE or sub.notified_at is not None:
            return []
        sub.notified_at = self.clock()
        return [
            Alert(
                sub.lang,
                "notify.check_failed",
                {"title": sub.manga_title, "n": sub.failures, "error": f"error.{code}"},
            )
        ]

    async def _take_new(
        self, db: AsyncSession, sub: Subscription, manga: MangaDetail
    ) -> list[Alert]:
        seen = set(
            (
                await db.scalars(
                    select(SubscriptionChapter.key).where(
                        SubscriptionChapter.subscription_id == sub.id
                    )
                )
            ).all()
        )
        listing = triage(manga.chapters)
        for key in sorted(listing.other_keys - seen):
            db.add(self._row(sub, key, "seen"))
        fresh = new_chapters(listing, seen)
        if len(fresh) > BURST_LIMIT:
            for entry in fresh:
                db.add(self._row(sub, self._key(entry), "skipped", str(entry.number)))
            sub.last_error = "subscription.burst"
            log.warning("subscription.burst", manga_id=sub.manga_id, count=len(fresh))
            return [Alert(sub.lang, "notify.burst", {"title": sub.manga_title, "n": len(fresh)})]
        for entry in fresh:
            await self._queue(db, sub, entry)
        if fresh:
            log.info("subscription.new_chapters", manga_id=sub.manga_id, count=len(fresh))
        return []

    async def _follow_jobs(self, db: AsyncSession, sub: Subscription) -> list[Alert]:
        """Settle the deliveries queued by earlier checks; retry failed ones."""
        rows = (
            await db.execute(
                select(SubscriptionChapter, Job)
                .outerjoin(Job, Job.id == SubscriptionChapter.job_id)
                .where(
                    SubscriptionChapter.subscription_id == sub.id,
                    SubscriptionChapter.state == "queued",
                )
            )
        ).all()
        alerts = []
        now = self.clock()
        for row, job in rows:
            if job is None or job.status == "cancelled":
                row.state, row.updated_at = "skipped", now
            elif job.status == "done":
                row.state, row.updated_at = "delivered", now
            elif job.status == "failed":
                if job.attempts < MAX_JOB_RUNS:
                    await self.queue.retry(db, job.id)
                    continue
                row.state, row.updated_at = "failed", now
                alerts.append(
                    Alert(
                        sub.lang,
                        "notify.delivery_failed",
                        {
                            "title": sub.manga_title,
                            "number": row.number,
                            "n": job.attempts,
                            "error": f"error.{job.error}",
                        },
                    )
                )
        return alerts

    # -------------------------------------------------------------- helpers
    @staticmethod
    def _key(entry: ChapterEntry) -> str:
        # Only numbered entries reach here (see domain.subscriptions.triage).
        return chapter_key(entry.number) if entry.number is not None else ""

    def _row(
        self, sub: Subscription, key: str, state: str, number: str = "", job_id: int | None = None
    ) -> SubscriptionChapter:
        now = self.clock()
        return SubscriptionChapter(
            subscription_id=sub.id,
            key=key,
            number=number,
            state=state,
            job_id=job_id,
            created_at=now,
            updated_at=now,
        )

    async def _queue(self, db: AsyncSession, sub: Subscription, entry: ChapterEntry) -> None:
        if entry.number is None:
            return
        job, _ = await self.queue.submit(
            db,
            JobRequest(
                kind=Kind.CHAPTER,
                manga_id=sub.manga_id,
                manga_title=sub.manga_title,
                author=sub.author,
                thumbnail_url=sub.thumbnail_url,
                lang=sub.lang,
                number=entry.number,
                chapter_ids=[entry.preferred.id],
                chapter_numbers=[entry.label],
                source_id=sub.source_id,
                manga_url=sub.manga_url,
            ),
        )
        db.add(self._row(sub, self._key(entry), "queued", str(entry.number), job.id))

    async def _notify(self, alerts: Sequence[Alert]) -> None:
        lang = coerce_lang(alerts[0].lang) or "fr"

        def text(key: str, params: dict[str, Any]) -> str:
            local = {k: translate(lang, v) if k == "error" else v for k, v in params.items()}
            return translate(lang, key, **local)

        lines = [f"- {text(a.key, a.params)}" for a in alerts]
        footer = translate(lang, "notify.footer", link=self.link) if self.link else ""
        body = "\n".join([translate(lang, "notify.intro"), "", *lines, "", footer]).strip()
        await self.notifier.notify(translate(lang, "notify.title", n=len(alerts)), body + "\n")
