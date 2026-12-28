"""Sync jobs: leased execution with retries and backoff.

A worker runs a job only while it holds the job's lease. The lease is taken with one atomic
conditional UPDATE and expires on its own, so a worker that dies mid-job never blocks the next
run: once the lease lapses, any worker takes the job over and marks the dead worker's run failed.

On failure the job retries with exponential backoff (1, 2, 4, … minutes, capped at its schedule).
After `max_attempts` consecutive failures it opens one `sync_failure` review (updated, not
duplicated, on later failures) and falls back to its normal schedule.

A run stopped by the sync engine's circuit breaker pauses the job straight away and opens
a `sync_failure` review; resolving it with `allow_once` resumes the job and lets one run through. What that run plans but
doesn't write stays allowed (see `engine.py`), so the same plan doesn't pause the job again.
"""

from __future__ import annotations

import hashlib
import logging
import os
import socket
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.core.storage import ContactStore
from app.schemas.contact import SyncJob, SyncJobRun
from app.services.reviews import ReviewQueueService
from app.services.sync.engine import CircuitOpen, automatic, fingerprint, is_change
from app.services.sync.icloud import ICloudSyncService
from app.services.sync.job_types import (
    CALENDAR_JOB_CONFIGS,
    CardDAVJobConfig,
    GooglePeopleJobConfig,
    ICloudJobConfig,
    JobConfigError,
    MicrosoftJobConfig,
    validate_job_config,
)
from app.services.sync.microsoft import MicrosoftSyncService

logger = logging.getLogger("weaver.jobs")


class JobBusyError(RuntimeError):
    """Another worker holds a live lease on the job."""


class PreviewChanged(RuntimeError):
    """The changes a job would make aren't the ones previewed."""


class SyncJobService:
    def __init__(self, store: ContactStore, microsoft: MicrosoftSyncService, reviews: ReviewQueueService, *, lease: timedelta = timedelta(minutes=10), worker_id: str | None = None, clock: Callable[[], datetime] | None = None, icloud: ICloudSyncService | None = None, google=None, calendars=None, carddav: ICloudSyncService | None = None) -> None:
        self.store = store
        self.microsoft = microsoft
        self.icloud = icloud
        self.google = google  # GooglePeopleService
        self.calendars = calendars  # CalendarSyncService
        self.carddav = carddav  # CardDAVSyncService: any CardDAV server
        self.reviews = reviews
        self.lease = lease
        self.worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:8]}"
        self.clock = clock or (lambda: datetime.now(UTC))

    def create_job(self, job: SyncJob) -> SyncJob:
        job.config = validate_job_config(job.source_system, job.config, direction=job.direction)
        job.next_run_at = job.next_run_at or (self.clock() + timedelta(minutes=max(1, job.schedule_minutes)) if job.enabled else None)
        return self.store.upsert_sync_job(job)

    def update_job(self, job_id: str, **changes) -> SyncJob:
        """Change a job's name, direction, schedule, enabled flag, retry limit or config (validated
        again, against the new direction). Enabling schedules the next run; disabling clears it and
        resets the failure count. A job that starts exporting plans everything on its first export."""
        job = self.store.get_sync_job(job_id)
        if job is None:
            raise LookupError(f"Sync job not found: {job_id}")
        now = self.clock()
        direction = changes.pop("direction", None) or job.direction
        if "config" in changes or direction != job.direction:
            job.config = validate_job_config(job.source_system, changes.pop("config", job.config), direction=direction)
            job.direction = direction
        was_enabled = job.enabled
        for field, value in changes.items():
            setattr(job, field, value)
        if not job.enabled:
            job.next_run_at = None
        elif not was_enabled or "schedule_minutes" in changes:
            job.next_run_at = now + timedelta(minutes=max(1, job.schedule_minutes))
            job.attempts = 0
            job.last_error = None
        job.updated_at = now
        if not self.store.update_sync_job_settings(job, now):
            raise JobBusyError(f"Sync job {job_id} is running; change it once the run finishes")
        return self.store.get_sync_job(job_id)

    def list_jobs(self) -> list[SyncJob]:
        return self.store.list_sync_jobs()

    def _runner(self, source_system: str):
        """(service, config model) of a connector that can export, or None."""
        if source_system == "microsoft_365":
            return self.microsoft, MicrosoftJobConfig
        if source_system == "icloud_carddav" and self.icloud is not None:
            return self.icloud, ICloudJobConfig
        if source_system == "carddav" and self.carddav is not None:
            return self.carddav, CardDAVJobConfig
        if source_system == "google_people" and self.google is not None:
            return self.google, GooglePeopleJobConfig
        return None

    def pending(self, job_id: str | None = None, *, max_items: int = 200, every_run: bool = False) -> list[dict]:
        """Per export job, what its next run would push: the plan, computed without
        calling the remote, opening reviews or saving anything. `every_run`: count the writes left
        for later runs as what they are, not as `deferred`."""
        out = []
        for job in self.store.list_sync_jobs():
            runner = self._runner(job.source_system)
            if (job_id and job.job_id != job_id) or job.direction not in ("export", "two_way") or runner is None:
                continue
            entry = {"job_id": job.job_id, "name": job.name, "source_system": job.source_system, "direction": job.direction, "enabled": job.enabled, "apply": bool(job.config.get("apply")), "counts": {}, "items": [], "error": None}
            try:
                service, config_model = runner
                items = service.preview(job, config_model.model_validate(job.config))
            except Exception as exc:  # a broken job shows its error instead of hiding every other job's preview
                entry["error"] = f"{type(exc).__name__}: {exc}"
                out.append(entry)
                continue
            counts = dict.fromkeys(("create", "update", "delete", "delete_here", "needs_review", "blocked", "deferred"), 0)
            for item in items:
                if item.detail.get("reason") == "write_budget" and not every_run:
                    counts["deferred"] += 1
                elif item.status == "planned" or item.detail.get("reason") == "write_budget":
                    counts[item.action] += 1
                elif item.action == "delete_here":
                    counts["delete_here"] += 1
                elif item.action == "delete_needs_review":
                    counts["needs_review"] += 1
                else:
                    counts["blocked"] += 1
            names: dict[str, str | None] = {}
            for item in items[:max_items]:
                if item.contact_id and item.contact_id not in names:
                    contact = self.store.get(item.contact_id)
                    names[item.contact_id] = contact.display_name if contact else None
            entry["counts"] = counts
            entry["truncated"] = len(items) > max_items
            entry["items"] = [{"contact_id": i.contact_id, "display_name": names.get(i.contact_id or ""), "record_id": i.source_record_id, "action": i.action, "status": i.status, "fields": (i.detail.get("fields") or sorted((i.detail.get("body") or {}).keys())) if i.action == "update" else [], "reason": i.detail.get("reason")} for i in items[:max_items]]
            out.append(entry)
        return out

    # ------------------------------------------------------------------ on and paused

    def preview(self, job_id: str) -> dict:
        """What turning the job on would change, before it changes anything. A two-way job that has
        never run reads first, so that who is already on both sides is known."""
        job = self.store.get_sync_job(job_id)
        if job is None:
            raise LookupError(f"Sync job not found: {job_id}")
        if job.last_run_at is None and job.direction == "two_way" and not automatic(job):
            _, run = self.run_job(job_id)
            if run.status == "failed":
                raise ValueError(run.error_summary or "Reading the contacts failed")
        found = self.pending(job_id, max_items=2000, every_run=True)
        if not found:  # an import: nothing is written there
            return {"job_id": job.job_id, "name": job.name, "source_system": job.source_system, "direction": job.direction, "enabled": job.enabled, "apply": False, "counts": {}, "items": [], "error": None, "plan_key": ""}
        return {**found[0], "plan_key": "" if found[0]["error"] else self._plan(job)[0]}

    def _plan(self, job: SyncJob) -> tuple[str, list[str]]:
        """The updates and deletes the next export plans: a key for "still the same ones?", and their fingerprints."""
        service, config_model = self._runner(job.source_system)
        items = service.preview(job, config_model.model_validate(job.config))
        writes = [i for i in items if is_change(i)]
        key = hashlib.sha256(repr(sorted((i.action, i.source_record_id) for i in items if i in writes or i.action == "delete_here")).encode()).hexdigest()
        return key, [fingerprint(i) for i in writes]

    def turn_on(self, job_id: str, plan_key: str | None = None) -> SyncJob:
        """Let a job write and delete by itself, starting now. The first time takes the key of the
        preview you saw: what it listed is allowed, however many contacts that is, and if the plan is
        a different one by now, it's refused."""
        job = self.store.get_sync_job(job_id)
        if job is None:
            raise LookupError(f"Sync job not found: {job_id}")
        now = self.clock()
        busy = JobBusyError(f"{job.name} is syncing right now; try again in a moment")
        if not automatic(job):
            key, allowed = self._plan(job)
            if key != plan_key:
                raise PreviewChanged("What this would change is different now. Look at the new preview first.")
            # Without `planned_seq` the first run looks at every contact, as the preview did.
            state = {**{k: v for k, v in job.state.items() if k != "planned_seq"}, "allowed_changes": sorted({*job.state.get("allowed_changes", []), *allowed})}
            if not self.store.update_sync_job_state(job_id, state, enabled=False, next_run_at=None, now=now):
                raise busy
            job = self.update_job(job_id, config={**job.config, "apply": True})
        if not self.store.update_sync_job_state(job_id, job.state, enabled=True, next_run_at=now, now=now):
            raise busy
        return self.store.get_sync_job(job_id)

    def run_job(self, job_id: str, triggered_by: str = "operator") -> tuple[SyncJob, SyncJobRun]:
        """Run a job now (operator trigger), if no other worker holds it."""
        now = self.clock()
        job = self.store.claim_job(job_id, self.worker_id, now, self.lease)
        if job is None:
            current = self.store.get_sync_job(job_id)
            if current is None:
                raise LookupError(f"Sync job not found: {job_id}")
            raise JobBusyError(f"Sync job {job_id} is running on {current.locked_by} (lease until {current.lease_expires_at})")
        return self._execute(job, triggered_by, now)

    def run_due_jobs(self) -> list[SyncJobRun]:
        now = self.clock()
        runs: list[SyncJobRun] = []
        for job_id in self.store.due_job_ids(now):
            job = self.store.claim_job(job_id, self.worker_id, now, self.lease, due_only=True)
            if job is not None:  # another worker got there first
                runs.append(self._execute(job, "scheduler", now)[1])
        return runs

    # ------------------------------------------------------------------ execution

    def _execute(self, job: SyncJob, trigger: str, now: datetime) -> tuple[SyncJob, SyncJobRun]:
        stale = self.store.fail_stale_job_runs(job.job_id, now, "The worker running this job stopped before finishing (lease expired)")
        if stale:
            logger.warning("job_lease_taken_over job_id=%s stale_runs=%d", job.job_id, stale)
        run = SyncJobRun(job_id=job.job_id, started_at=now, status="running", trigger=trigger, metadata={"worker_id": self.worker_id, "attempt": job.attempts + 1})
        self.store.upsert_sync_job_run(run)
        failure: Exception | None = None
        try:
            self._dispatch(job, run)
            job.state.pop("allow_mass_change", None)  # allow_once covers one whole run (and what it left unwritten)
        except CircuitOpen as exc:  # too much at once; pause until someone looks
            failure = exc
            job.enabled = False
            self._breaker_review(job, run, exc)
        except Exception as exc:  # any failure is recorded on the run; the scheduler keeps going
            failure = exc
        finished = self.clock()
        run.completed_at = finished
        job.last_run_at = finished
        job.updated_at = finished
        interval = timedelta(minutes=max(1, job.schedule_minutes))
        if failure is None:
            job.attempts = 0
            job.last_error = None
            next_run = finished + interval
        else:
            run.status = "failed"
            run.error_summary = f"{type(failure).__name__}: {failure}"
            job.attempts += 1
            job.last_error = run.error_summary
            if isinstance(failure, CircuitOpen):
                next_run = None
            elif job.attempts >= job.max_attempts:
                self._failure_review(job, run)
                next_run = finished + interval
            else:
                next_run = finished + min(timedelta(minutes=2 ** (job.attempts - 1)), interval)
        job.next_run_at = next_run if job.enabled else None
        self.store.upsert_sync_job_run(run)
        if not self.store.release_job(job, self.worker_id):
            logger.warning("job_lease_lost job_id=%s worker=%s", job.job_id, self.worker_id)
        return job, run

    def _dispatch(self, job: SyncJob, run: SyncJobRun) -> None:
        try:
            config = validate_job_config(job.source_system, job.config, direction=job.direction)
        except JobConfigError as exc:
            raise ValueError(str(exc)) from exc
        if job.source_system in CALENDAR_JOB_CONFIGS and self.calendars is not None:
            result = self.calendars.run_job(job, CALENDAR_JOB_CONFIGS[job.source_system].model_validate(config))
            run.status = "completed"
            run.records_seen = result.seen
            run.records_changed = result.created + result.updated + result.removed
            run.metadata = {**run.metadata, "calendar": result.as_dict()}
            return
        if job.source_system == "icloud_carddav" and self.icloud is not None:
            sync_runs = self.icloud.run_job(job, ICloudJobConfig.model_validate(config))
        elif job.source_system == "carddav" and self.carddav is not None:
            sync_runs = self.carddav.run_job(job, CardDAVJobConfig.model_validate(config))
        elif job.source_system == "google_people" and self.google is not None:
            sync_runs = self.google.run_job(job, GooglePeopleJobConfig.model_validate(config))
        elif job.source_system == "microsoft_365":
            sync_runs = self.microsoft.run_job(job, MicrosoftJobConfig.model_validate(config))
        else:
            raise ValueError(f"No runner for {job.source_system}")
        run.status = "failed" if any(r.status == "failed" for r in sync_runs) else "completed"
        run.sync_run_id = sync_runs[-1].sync_run_id if sync_runs else None
        run.records_seen = sum(r.records_seen for r in sync_runs)
        run.records_changed = sum(r.records_created + r.records_updated + r.records_tombstoned for r in sync_runs)
        run.error_summary = "; ".join(r.error_summary for r in sync_runs if r.error_summary) or None
        run.metadata = {**run.metadata, "sync_runs": [{"sync_run_id": r.sync_run_id, "direction": r.direction, "dry_run": r.direction == "export" and not r.config.get("apply")} for r in sync_runs]}

    def _breaker_review(self, job: SyncJob, run: SyncJobRun, exc: CircuitOpen) -> None:
        reason = f"Sync job {job.name!r} was paused: {exc}"
        payload = {"job_id": job.job_id, "circuit_breaker": {"direction": exc.direction, "changes": exc.changes, "linked": exc.linked, "limit": exc.limit}, "last_job_run_id": run.job_run_id}
        related = run.sync_run_id = exc.sync_run_id
        existing = next((r for r in self.store.list_reviews("open") if r.review_type == "sync_failure" and r.payload.get("job_id") == job.job_id), None)
        if existing:
            existing.reason = reason
            existing.payload = {**existing.payload, **payload}
            existing.related_sync_run_id = related or existing.related_sync_run_id
            existing.updated_at = self.clock()
            self.store.upsert_review(existing)
        else:
            self.reviews.enqueue(review_type="sync_failure", reason=reason, related_sync_run_id=related, payload=payload)

    def allow_once(self, job_id: str) -> SyncJob:
        """Let a job's next run through the circuit breaker, and resume it."""
        job = self.store.get_sync_job(job_id)
        if job is None:
            raise LookupError(f"Sync job not found: {job_id}")
        now = self.clock()
        if not self.store.update_sync_job_state(job_id, {**job.state, "allow_mass_change": True}, enabled=True, next_run_at=now, now=now):
            raise JobBusyError(f"Sync job {job_id} is running; try again once the run finishes")
        return self.store.get_sync_job(job_id)

    def _failure_review(self, job: SyncJob, run: SyncJobRun) -> None:
        reason = f"Sync job {job.name!r} failed {job.attempts} times in a row: {job.last_error}"
        payload = {"job_id": job.job_id, "attempts": job.attempts, "last_error": job.last_error, "last_job_run_id": run.job_run_id}
        existing = next((r for r in self.store.list_reviews("open") if r.review_type == "sync_failure" and r.payload.get("job_id") == job.job_id), None)
        if existing:
            existing.reason = reason
            existing.payload = {**existing.payload, **payload}
            existing.related_sync_run_id = run.sync_run_id or existing.related_sync_run_id
            existing.updated_at = self.clock()
            self.store.upsert_review(existing)
        else:
            self.reviews.enqueue(review_type="sync_failure", reason=reason, related_sync_run_id=run.sync_run_id, payload=payload)
