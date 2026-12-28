"""Scheduler, leases, retries with backoff, and the job type registry."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.schemas.contact import SyncJob, SyncJobRun
from app.services.sync.jobs import JobBusyError, SyncJobService
from app.services.sync.scheduler import Scheduler
from tests.helpers import api_client, microsoft_account

T0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
PAGE = [{"id": "graph-1", "displayName": "Job Person", "emailAddresses": [{"address": "job@example.com"}]}]


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def worker(services, name: str, clock: Clock) -> SyncJobService:
    return SyncJobService(services.store, services.microsoft_sync, services.reviews, lease=timedelta(minutes=10), worker_id=name, clock=clock)


def due_job(services, clock: Clock, **overrides) -> SyncJob:
    account, _ = microsoft_account(services, PAGE)
    fields = {"name": "graph", "source_system": "microsoft_365", "schedule_minutes": 60, "config": {"account_id": account.account_id}} | overrides
    job = worker(services, "setup", clock).create_job(SyncJob(**fields))
    job.next_run_at = clock.now - timedelta(minutes=1)
    return services.store.upsert_sync_job(job)


def test_a_dead_worker_does_not_block_the_next_run(services, store):
    clock = Clock(T0)
    job = due_job(services, clock)
    # Worker A takes the job and dies without releasing it (its run stays "running").
    assert store.claim_job(job.job_id, "worker-a", T0, timedelta(minutes=10), due_only=True) is not None
    store.upsert_sync_job_run(SyncJobRun(job_id=job.job_id, started_at=T0, status="running", trigger="scheduler"))

    b = worker(services, "worker-b", Clock(T0 + timedelta(minutes=5)))
    assert b.run_due_jobs() == []  # A's lease is still live
    with pytest.raises(JobBusyError):
        b.run_job(job.job_id)

    b.clock = Clock(T0 + timedelta(minutes=11))  # A's lease has expired
    [run] = b.run_due_jobs()
    assert run.status == "completed" and run.metadata["worker_id"] == "worker-b"
    runs = {r.job_run_id: r for r in store.list_sync_job_runs(job.job_id)}
    assert sorted(r.status for r in runs.values()) == ["completed", "failed"]
    assert "lease expired" in next(r for r in runs.values() if r.status == "failed").error_summary
    after = store.get_sync_job(job.job_id)
    assert (after.locked_at, after.locked_by, after.lease_expires_at) == (None, None, None)
    assert store.count() == 1

    # A wakes up and tries to write its outcome: it no longer holds the lease, so nothing changes.
    stale = after.model_copy(update={"last_error": "from a zombie"})
    assert store.release_job(stale, "worker-a") is False
    assert store.get_sync_job(job.job_id).last_error is None


def test_only_one_worker_wins_a_claim(services, store):
    job = due_job(services, Clock(T0))
    claims = [store.claim_job(job.job_id, name, T0, timedelta(minutes=10), due_only=True) for name in ("a", "b", "c")]
    assert [c is not None for c in claims] == [True, False, False]
    assert store.due_job_ids(T0) == []


def test_failures_back_off_then_open_one_review(services, store, monkeypatch):
    clock = Clock(T0)
    job = due_job(services, clock, schedule_minutes=3, max_attempts=3)
    w = worker(services, "w", clock)
    monkeypatch.setattr(services.microsoft_sync, "run_job", lambda *_: (_ for _ in ()).throw(RuntimeError("graph is down")))

    gaps = []
    for _ in range(4):
        _, run = w.run_job(job.job_id)
        assert run.status == "failed" and "graph is down" in run.error_summary
        current = store.get_sync_job(job.job_id)
        gaps.append((current.attempts, current.next_run_at - clock.now))
        clock.now += timedelta(minutes=5)
    # 1, 2 minutes, then capped at the 3-minute schedule; after max_attempts the normal schedule.
    assert gaps == [(1, timedelta(minutes=1)), (2, timedelta(minutes=2)), (3, timedelta(minutes=3)), (4, timedelta(minutes=3))]
    [review] = [r for r in store.list_reviews("open") if r.review_type == "sync_failure"]
    assert review.payload["job_id"] == job.job_id and review.payload["attempts"] == 4

    monkeypatch.undo()
    _, run = w.run_job(job.job_id)
    assert run.status == "completed"
    assert (store.get_sync_job(job.job_id).attempts, store.get_sync_job(job.job_id).last_error) == (0, None)


def test_job_configs_are_validated_per_type(app, store):
    client = api_client(app)
    base = {"name": "j", "source_system": "microsoft_365"}
    secret = client.post("/admin/sync/jobs", json=base | {"config": {"access_token": "eyJ..."}})
    assert secret.status_code == 422 and "access_token" in secret.json()["detail"]
    assert client.post("/admin/sync/jobs", json=base | {"source_system": "myspace"}).status_code == 422
    google = client.post("/admin/sync/jobs", json=base | {"source_system": "google_people", "direction": "export", "config": {"account_id": "acct"}})
    assert google.status_code == 422 and "scope" in google.json()["detail"]  # Google is two-way, with a scope
    push = client.post("/admin/sync/jobs", json=base | {"source_system": "icloud_carddav", "direction": "export", "config": {"account_id": "acct"}})
    assert push.status_code == 422 and "scope" in push.json()["detail"]  # iCloud pushes too, but only with a scope
    legacy = client.post("/admin/sync/jobs", json=base | {"config": {"account_id": "a", "contacts": []}})
    assert legacy.status_code == 422 and "contacts" in legacy.json()["detail"]  # no inline contacts
    unscoped = client.post("/admin/sync/jobs", json=base | {"direction": "two_way", "config": {"account_id": "a"}})
    assert unscoped.status_code == 422 and "scope" in unscoped.json()["detail"]
    assert client.post("/admin/sync/jobs", json=base | {"direction": "sideways", "config": {"account_id": "a"}}).status_code == 422
    ok = client.post("/admin/sync/jobs", json=base | {"direction": "two_way", "config": {"account_id": "a1", "tag": "Work"}, "max_attempts": 2})
    assert ok.status_code == 200
    assert ok.json()["config"] == {"account_id": "a1", "tag": "Work", "all_contacts": False, "apply": False, "max_writes": 500, "max_change_percent": 25}
    assert ok.json()["max_attempts"] == 2
    assert client.post("/admin/sync/jobs/missing/run").status_code == 404


def test_operator_run_of_a_busy_job_is_409(app, services, store):
    job = due_job(services, Clock(datetime.now(UTC)))
    store.claim_job(job.job_id, "elsewhere", datetime.now(UTC), timedelta(minutes=10))
    response = api_client(app).post(f"/admin/sync/jobs/{job.job_id}/run")
    assert response.status_code == 409 and "elsewhere" in response.json()["detail"]


def test_scheduler_tick_runs_due_jobs(services, store):
    due_job(services, Clock(datetime.now(UTC)))
    assert asyncio.run(Scheduler(services.sync_jobs, tick_seconds=3600).tick()) == 1
    assert asyncio.run(Scheduler(services.sync_jobs, tick_seconds=3600).tick()) == 0  # rescheduled an hour out
    assert store.count() == 1


def test_scheduler_follows_the_setting(settings, services):
    from app.main import create_app

    on = create_app(dataclasses.replace(settings, scheduler_enabled=True, scheduler_tick_seconds=3600), services)
    with TestClient(on):
        assert on.state.scheduler.running
    assert not on.state.scheduler.running  # stopped on shutdown
    off = create_app(settings, services)
    with TestClient(off):
        assert off.state.scheduler is None


def test_jobs_can_be_edited_disabled_and_reenabled(app, services):
    from datetime import UTC, datetime, timedelta

    from fastapi.testclient import TestClient

    from tests.helpers import bearer_headers

    client = TestClient(app, headers=bearer_headers(app, ["admin"]))
    account = client.post("/admin/accounts", json={"tenant_id": "default", "provider": "apple", "username": "a@example.com", "auth_mode": "basic", "secret_value": "x"}).json()
    job = client.post("/admin/sync/jobs", json={"name": "iCloud", "source_system": "icloud_carddav", "schedule_minutes": 30, "config": {"account_id": account["account_id"]}}).json()
    assert "state" not in job and job["mode"] == "on" and job["next_run_at"]

    off = client.patch(f"/admin/sync/jobs/{job['job_id']}", json={"enabled": False, "name": "iCloud (paused)"}).json()
    assert (off["enabled"], off["next_run_at"], off["name"], off["schedule_minutes"]) == (False, None, "iCloud (paused)", 30)
    on = client.patch(f"/admin/sync/jobs/{job['job_id']}", json={"enabled": True, "schedule_minutes": 15}).json()
    assert on["enabled"] and on["next_run_at"]
    assert client.patch(f"/admin/sync/jobs/{job['job_id']}", json={"config": {"account_id": account["account_id"], "bogus": 1}}).status_code == 422
    assert client.patch("/admin/sync/jobs/nope", json={"enabled": False}).status_code == 404

    held = services.store.claim_job(job["job_id"], "other-worker", datetime.now(UTC), timedelta(minutes=10))
    assert held is not None
    assert client.patch(f"/admin/sync/jobs/{job['job_id']}", json={"enabled": False}).status_code == 409
    assert services.store.get_sync_job(job["job_id"]).locked_by == "other-worker"


def test_a_job_can_change_direction_with_an_export_scope(app, services):
    account, fake = microsoft_account(services)
    client = api_client(app)
    job = client.post("/admin/sync/jobs", json={"name": "PageTek", "source_system": "microsoft_365", "direction": "import", "config": {"account_id": account.account_id}}).json()

    refused = client.patch(f"/admin/sync/jobs/{job['job_id']}", json={"direction": "two_way"})
    assert refused.status_code == 422 and "scope" in refused.json()["detail"].lower()  # exporting needs a scope

    changed = client.patch(f"/admin/sync/jobs/{job['job_id']}", json={"direction": "two_way", "config": {"account_id": account.account_id, "all_contacts": True}})
    assert changed.status_code == 200 and changed.json()["direction"] == "two_way"
    stored = services.store.get_sync_job(job["job_id"])
    assert stored.direction == "two_way" and stored.config["all_contacts"] is True and not stored.config.get("apply")

    _, run = services.sync_jobs.run_job(job["job_id"])
    assert [r["direction"] for r in run.metadata["sync_runs"]] == ["import", "export"]

    back = client.patch(f"/admin/sync/jobs/{job['job_id']}", json={"direction": "import"})
    assert back.status_code == 200 and services.store.get_sync_job(job["job_id"]).direction == "import"
