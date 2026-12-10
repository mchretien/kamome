"""Built-in scheduler: runs the subscription checks when they are due."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime

from kamome.db.models import utcnow
from kamome.logging_setup import get_logger
from kamome.services.subscriptions import SubscriptionService

log = get_logger(__name__)
MAX_SLEEP = 60.0  # re-read the schedule at least this often
STARTUP_DELAY = 30.0  # let Suwayomi finish starting


class SubscriptionScheduler:
    def __init__(
        self,
        service: SubscriptionService,
        *,
        startup_delay: float = STARTUP_DELAY,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.service = service
        self.startup_delay = startup_delay
        self.clock = clock
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run(), name="kamome-scheduler")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def run(self) -> None:
        await self._wait(self.startup_delay)
        log.info("scheduler.started")
        while True:
            self.service.wakeup.clear()
            try:
                await self.service.run_due()
                due = await self.service.next_due()
            except Exception:
                log.exception("scheduler.loop_error")
                due = None
            delay = MAX_SLEEP
            if due is not None:
                delay = min(MAX_SLEEP, max(1.0, (due - self.clock()).total_seconds()))
            await self._wait(delay)

    async def _wait(self, seconds: float) -> None:
        with suppress(TimeoutError):
            await asyncio.wait_for(self.service.wakeup.wait(), seconds)
