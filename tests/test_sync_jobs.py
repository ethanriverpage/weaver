from __future__ import annotations

from datetime import UTC, datetime, timedelta

from tests.helpers import api_client, microsoft_account


def test_sync_jobs_schedule_and_background_run_path(store, services, app):
    account, _ = microsoft_account(services, [{"id": "graph-1", "displayName": "Ethan Page", "givenName": "Ethan", "surname": "Page"}])
    with api_client(app) as client:
        created = client.post("/admin/sync/jobs", json={"name": "nightly import", "source_system": "microsoft_365", "schedule_minutes": 5, "config": {"account_id": account.account_id}})
        assert created.status_code == 200
        job_id = created.json()["job_id"]
        job = store.get_sync_job(job_id)
        job.next_run_at = datetime.now(UTC) - timedelta(minutes=1)
        store.upsert_sync_job(job)
        ran = client.post("/admin/sync/jobs/run-due")
        assert ran.status_code == 200
        assert ran.json()["runs"][0]["status"] == "completed"
        listing = client.get("/admin/sync/jobs")
        assert listing.status_code == 200
        assert listing.json()["runs"][0]["job_id"] == job_id
