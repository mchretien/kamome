"""Background worker: one job at a time, resumed after a restart."""

from __future__ import annotations

import asyncio
import time
from contextlib import suppress

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from kamome.logging_setup import get_logger
from kamome.services.jobs import JobQueue
from kamome.services.library import LibraryService
from kamome.services.pipeline import Pipeline
from kamome.services.settings import SettingsService

log = get_logger(__name__)
IDLE_POLL = 5.0
PURGE_EVERY = 300.0  # files waiting for a download leave within minutes


class Worker:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        queue: JobQueue,
        pipeline: Pipeline,
        library: LibraryService,
        prefs: SettingsService,
        *,
        idle_poll: float = IDLE_POLL,
    ) -> None:
        self.sessions = sessions
        self.queue = queue
        self.pipeline = pipeline
        self.library = library
        self.prefs = prefs
        self.idle_poll = idle_poll
        self._task: asyncio.Task[None] | None = None
        self._last_purge = float("-inf")

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run(), name="kamome-worker")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def run(self) -> None:
        async with self.sessions() as db:
            await self.queue.recover(db)
        log.info("worker.started")
        while True:
            try:
                worked = await self.run_once()
            except Exception:
                log.exception("worker.loop_error")
                worked = False
            if not worked:
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.queue.wakeup.wait(), self.idle_poll)

    async def run_once(self) -> bool:
        """Process the oldest queued job; returns False when the queue is empty."""
        self.queue.wakeup.clear()
        await self._maybe_purge()  # also between jobs: a long queue must not keep files
        async with self.sessions() as db:
            job = await self.queue.next_queued(db)
            job_id = job.id if job is not None else None
        if job_id is None:
            return False
        prefetch = asyncio.create_task(self.pipeline.prefetch(exclude=job_id))
        try:
            await self.pipeline.process(job_id)
        finally:
            await prefetch
        return True

    async def _maybe_purge(self) -> None:
        now = time.monotonic()
        if now - self._last_purge < PURGE_EVERY:
            return
        self._last_purge = now
        try:
            async with self.sessions() as db:
                hours = int(await self.prefs.get(db, "library.keep_hours"))
                await self.library.purge(db, hours)
        except Exception:
            log.exception("library.purge_failed")
