"""Where each manga lives in its source, and finding it again in Suwayomi.

kamome indexes everything by Suwayomi's internal manga id. Those ids mean
nothing once Suwayomi's database is lost (it happened in production): the
same number may then point at nothing, or at another manga. So kamome also
remembers, for every manga it uses (subscriptions, library entries, jobs),
the source id and the manga's URL inside that source. When an id no longer
leads to that manga, the manga is found again from its source and URL, and
the new id replaces the old one everywhere.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kamome.adapters.suwayomi.interface import SuwayomiError, SuwayomiGateway
from kamome.adapters.suwayomi.models import MangaDetail
from kamome.db.models import (
    Delivery,
    Job,
    LibraryFile,
    MangaDexOptOut,
    MangaLink,
    RecentManga,
    Subscription,
    SubscriptionChapter,
    VolumeOverride,
    utcnow,
)
from kamome.logging_setup import get_logger

log = get_logger(__name__)
# Suwayomi answers a GraphQL error for an id it does not know.
UNKNOWN_MANGA = "suwayomi.graphql_error"
REF_TABLES: tuple[type[Subscription] | type[LibraryFile] | type[Job], ...] = (
    Subscription,
    LibraryFile,
    Job,
)


@dataclass(frozen=True, slots=True)
class MangaRef:
    source_id: str
    url: str
    title: str


class MangaNotFoundError(Exception):
    """The manga is gone from Suwayomi and could not be found again."""

    code = "manga.not_found"


class MangaRefs:
    def __init__(self, suwayomi: SuwayomiGateway, clock: Callable[[], datetime] = utcnow) -> None:
        self.suwayomi = suwayomi
        self.clock = clock

    # ------------------------------------------------------------ remember
    async def stored(self, db: AsyncSession, manga_id: int) -> MangaRef | None:
        """The source and URL recorded for this manga id, if any."""
        for table in REF_TABLES:
            row = (
                await db.execute(
                    select(table.source_id, table.manga_url, table.manga_title)
                    .where(table.manga_id == manga_id, table.source_id != "", table.manga_url != "")
                    .limit(1)
                )
            ).first()
            if row is not None:
                return MangaRef(row[0], row[1], row[2])
        return None

    async def remember(self, db: AsyncSession, manga: MangaDetail) -> None:
        """Record the manga's source and URL where they are still unknown."""
        if not manga.source_id or not manga.url:
            return
        for table in REF_TABLES:
            await db.execute(
                update(table)
                .where(
                    table.manga_id == manga.id,
                    or_(table.source_id == "", table.manga_url == ""),
                )
                .values(source_id=manga.source_id[:32], manga_url=manga.url[:600])
            )

    async def backfill(self, sessions: async_sessionmaker[AsyncSession]) -> int:
        """Fill in the source and URL of every manga still in Suwayomi (run at
        startup; mangas Suwayomi no longer knows are left as they are)."""
        async with sessions() as db:
            ids: set[int] = set()
            for table in REF_TABLES:
                ids.update(
                    (
                        await db.scalars(
                            select(table.manga_id)
                            .where(or_(table.source_id == "", table.manga_url == ""))
                            .distinct()
                        )
                    ).all()
                )
        filled = 0
        for manga_id in sorted(ids):
            try:
                manga = await self.suwayomi.get_manga(manga_id)
            except SuwayomiError as exc:
                if exc.code != UNKNOWN_MANGA:
                    log.info("manga_refs.backfill_stopped", error=exc.code)
                    break  # Suwayomi is down: try again at the next start
                continue
            async with sessions() as db:
                await self.remember(db, manga)
                await db.commit()
            filled += 1
        if filled:
            log.info("manga_refs.backfilled", count=filled)
        return filled

    # ------------------------------------------------------------- resolve
    async def resolve(self, db: AsyncSession, manga_id: int) -> int:
        """The manga's current Suwayomi id: ``manga_id`` itself while it still
        leads to the same manga, else the id it was found again under (and
        kamome's tables are moved to it). Raises MangaNotFoundError when it
        cannot be found, SuwayomiError when Suwayomi cannot be asked."""
        ref = await self.stored(db, manga_id)
        try:
            manga = await self.suwayomi.get_manga(manga_id)
        except SuwayomiError as exc:
            if exc.code != UNKNOWN_MANGA:
                raise
            if ref is None:
                raise MangaNotFoundError from exc
            manga = None
        if manga is not None:
            if ref is None:
                await self.remember(db, manga)
                await db.commit()
                return manga_id
            if not manga.url or (manga.source_id, manga.url) == (ref.source_id, ref.url):
                return manga_id
            # Same number, another manga: Suwayomi's database was replaced.
            log.warning("manga_refs.id_reused", manga_id=manga_id)
        assert ref is not None  # noqa: S101 - a missing ref has returned or raised above
        new_id = await self.find(ref)
        if new_id is None or new_id == manga_id:
            raise MangaNotFoundError
        await self.rekey(db, manga_id, new_id)
        return new_id

    async def find(self, ref: MangaRef) -> int | None:
        """The manga's id in Suwayomi, found by its source and URL: in
        Suwayomi's database first, else by searching the source for its title
        (which adds the results to Suwayomi's database)."""
        found = await self.suwayomi.find_manga(ref.source_id, ref.url)
        if found is not None:
            return found
        if not ref.title:
            return None
        results = await self.suwayomi.search_source(ref.source_id, ref.title)
        return next((m.id for m in results if m.url == ref.url), None)

    # --------------------------------------------------------------- rekey
    async def rekey(self, db: AsyncSession, old: int, new: int) -> None:
        """Move everything kamome knows about manga ``old`` to manga ``new``.
        Nothing is lost: on a clash, the history (deliveries, subscription
        chapters) is merged, and per-manga settings already set on ``new``
        win."""
        for table in (Job, LibraryFile):
            await db.execute(update(table).where(table.manga_id == old).values(manga_id=new))
        await self._rekey_deliveries(db, old, new)
        await self._rekey_subscription(db, old, new)
        for keyed in (MangaLink, MangaDexOptOut, RecentManga):
            if await db.get(keyed, new) is not None:
                await db.execute(delete(keyed).where(keyed.manga_id == old))
            else:
                await db.execute(update(keyed).where(keyed.manga_id == old).values(manga_id=new))
        taken = set(
            await db.scalars(select(VolumeOverride.volume).where(VolumeOverride.manga_id == new))
        )
        await db.execute(
            delete(VolumeOverride).where(
                VolumeOverride.manga_id == old, VolumeOverride.volume.in_(taken)
            )
        )
        await db.execute(
            update(VolumeOverride).where(VolumeOverride.manga_id == old).values(manga_id=new)
        )
        await db.commit()
        log.info("manga_refs.rekeyed", old=old, new=new)

    @staticmethod
    async def _rekey_deliveries(db: AsyncSession, old: int, new: int) -> None:
        """One ledger row per book and channel: a 'sent' row wins, so a book is
        never delivered twice because its manga changed id."""
        current = {
            (row.kind, row.number, row.channel): row
            for row in (await db.scalars(select(Delivery).where(Delivery.manga_id == new))).all()
        }
        for row in (await db.scalars(select(Delivery).where(Delivery.manga_id == old))).all():
            clash = current.get((row.kind, row.number, row.channel))
            if clash is None:
                row.manga_id = new
            elif row.status == "sent" and clash.status != "sent":
                await db.delete(clash)
                await db.flush()
                row.manga_id = new
            else:
                await db.delete(row)
        await db.flush()

    @staticmethod
    async def _rekey_subscription(db: AsyncSession, old: int, new: int) -> None:
        """A manga has one subscription: if both ids have one, the old one
        (and its history) is kept, and the new one's chapters join it."""
        sub = await db.scalar(select(Subscription).where(Subscription.manga_id == old))
        if sub is None:
            return
        other = await db.scalar(select(Subscription).where(Subscription.manga_id == new))
        if other is not None:
            keys = set(
                await db.scalars(
                    select(SubscriptionChapter.key).where(
                        SubscriptionChapter.subscription_id == sub.id
                    )
                )
            )
            await db.execute(
                update(SubscriptionChapter)
                .where(
                    SubscriptionChapter.subscription_id == other.id,
                    SubscriptionChapter.key.not_in(keys),
                )
                .values(subscription_id=sub.id)
            )
            await db.execute(
                delete(SubscriptionChapter).where(SubscriptionChapter.subscription_id == other.id)
            )
            await db.delete(other)
            await db.flush()
        sub.manga_id = new
        await db.flush()


async def backfill_later(
    refs: MangaRefs, sessions: async_sessionmaker[AsyncSession], delay: float
) -> None:
    """Run the backfill once Suwayomi had time to start (best effort)."""
    await asyncio.sleep(delay)
    try:
        await refs.backfill(sessions)
    except Exception:
        log.exception("manga_refs.backfill_failed")
