"""In-process scheduler: every tick, run the jobs that are due.

Started from the app lifespan. Safe with several replicas because each job is claimed through a
lease, but `WEAVER_SCHEDULER=off` lets a deployment run it on one replica only.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from app.services.notify import Notifier
from app.services.sync.jobs import SyncJobService
from app.services.webhooks import WebhookService

logger = logging.getLogger("weaver.scheduler")


class Scheduler:
    def __init__(self, jobs: SyncJobService, tick_seconds: float = 30, notifier: Notifier | None = None, webhooks: WebhookService | None = None) -> None:
        self.jobs = jobs
        self.tick_seconds = tick_seconds
        self.notifier = notifier
        self.webhooks = webhooks
        self._task: asyncio.Task | None = None

    async def tick(self) -> int:
        if self.notifier is not None:  # reminders: independent of the sync jobs
            try:
                await asyncio.to_thread(self.notifier.run)
            except Exception:
                logger.exception("notify_tick_failed")
        if self.webhooks is not None:  # webhook deliveries: the outbox, every tick
            try:
                await asyncio.to_thread(self.webhooks.run)
            except Exception:
                logger.exception("webhooks_tick_failed")
        try:
            runs = await asyncio.to_thread(self.jobs.run_due_jobs)
        except Exception:  # a broken tick must not kill the loop
            logger.exception("scheduler_tick_failed")
            return 0
        if runs:
            logger.info("scheduler_ran jobs=%d failed=%d", len(runs), sum(r.status == "failed" for r in runs))
        return len(runs)

    async def _loop(self) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(self.tick_seconds)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="weaver-scheduler")
            logger.info("scheduler_started tick_seconds=%s worker=%s", self.tick_seconds, self.jobs.worker_id)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()
