"""Response shapes for the HTTP API.

Declared as `response_model`s so the OpenAPI document describes every response, and the
console's TypeScript types are generated from it (`npm run gen:api`) instead of written by hand.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from app.schemas.base import Schema
from app.schemas.contact import (
    Conflict,
    Photo,
    RawField,
    SourceRecord,
    SyncJob,
    SyncJobRun,
    SyncRun,
    SyncRunItem,
    Tombstone,
)


class SignInMethods(Schema):
    password: bool = Field(description="Whether the username and password form works")
    sso: str | None = Field(default=None, description="The single sign-on provider's name, when it's configured (GET /auth/oidc/start)")


class SessionInfo(Schema):
    username: str
    scopes: list[str]
    csrf_token: str | None = None
    environment: str
    tenant: str
    via: str | None = None


class SignedOut(Schema):
    status: str = "signed_out"


class ContactRaw(Schema):
    contact_id: str
    source_records: list[SourceRecord]
    raw_fields: list[RawField]
    photos: list[Photo]
    conflicts: list[Conflict]
    tombstones: list[Tombstone]


class ContactMedia(Schema):
    contact_id: str
    photos: list[Photo]


class SourceRevision(Schema):
    """One distinct payload a source sent for a record, oldest first."""

    source: str
    source_record_id: str
    content_hash: str
    raw_payload: str
    first_seen_at: datetime
    last_seen_at: datetime


class MergeEventView(Schema):
    merge_event_id: str
    winner_id: str
    loser_ids: list[str]
    loser_names: list[str] = Field(default_factory=list)
    merged_at: datetime
    actor: str | None = None
    review_id: str | None = None
    unmerged_at: datetime | None = None
    unmerged_by: str | None = None


class ConflictListItem(Schema):
    contact_id: str
    display_name: str | None = None
    conflict: Conflict


class SyncRunDetail(Schema):
    run: SyncRun
    items: list[SyncRunItem]


class PendingItem(Schema):
    contact_id: str | None = None
    display_name: str | None = None
    record_id: str
    action: str  # create, update, delete, delete_needs_review, blocked_by_conflict, blocked_by_merge_review
    status: str  # planned (would be written) or skipped
    fields: list[str] = Field(default_factory=list)  # what an update would change
    reason: str | None = None


class PendingJob(Schema):
    """What one export job's next run would push."""

    job_id: str
    name: str
    source_system: str
    direction: str
    enabled: bool
    apply: bool  # false: the job isn't turned on, so nothing is written
    counts: dict[str, int]  # create / update / delete / delete_here (in Weaver) / needs_review / blocked / deferred
    items: list[PendingItem]
    truncated: bool = False
    error: str | None = None


class SyncPreview(PendingJob):
    """What turning a job on would change there (nothing is written yet)."""

    plan_key: str = Field(description="Send it back to `turn-on` to say you've seen this")


class TurnOnRequest(Schema):
    plan_key: str | None = Field(default=None, description="From the preview. Needed the first time a job that writes is turned on.")


class SyncJobView(Schema):
    """A job as the API shows it (its runner's internal state is left out)."""

    mode: Literal["on", "paused", "not_on"] = Field(description="`on`: changes and deletions sync by themselves. `paused`: nothing moves. `not_on`: it reads, and writes nothing until it's turned on")
    needs_preview: bool = Field(description="Turning it on takes the key of a preview")
    job_id: str
    name: str
    source_system: str
    direction: str
    enabled: bool
    schedule_minutes: int
    config: dict[str, Any]
    last_run_at: datetime | None = None
    next_run_at: datetime | None = None
    lease_expires_at: datetime | None = None
    locked_by: str | None = None
    attempts: int = 0
    max_attempts: int = 5
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, job: SyncJob) -> SyncJobView:
        ready = job.direction == "import" or bool(job.config.get("apply"))
        return cls(**job.model_dump(exclude={"state", "locked_at"}), mode="paused" if not job.enabled else "on" if ready else "not_on", needs_preview=not ready)


class SyncJobList(Schema):
    jobs: list[SyncJobView]
    runs: list[SyncJobRun]


class SyncJobRunResult(Schema):
    job: SyncJobView
    run: SyncJobRun


class DueRuns(Schema):
    runs: list[SyncJobRun]


class AdminMetrics(Schema):
    environment: str
    tenant: str
    contacts: int
    sync_runs: int
    sync_jobs: int
    review_queue_open: int
    review_queue_total: int


__all__ = ["AdminMetrics", "ConflictListItem", "ContactMedia", "ContactRaw", "DueRuns", "MergeEventView", "SessionInfo", "SignedOut", "SourceRevision", "SyncJobList", "SyncJobRunResult", "SyncJobView", "SyncPreview", "SyncRunDetail", "TurnOnRequest"]
