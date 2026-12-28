from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field

from app.api.deps import AdminPrincipal, ServicesDep, require_admin
from app.schemas.api import (
    AdminMetrics,
    DueRuns,
    PendingJob,
    SyncJobList,
    SyncJobRunResult,
    SyncJobView,
    SyncPreview,
    TurnOnRequest,
)
from app.schemas.auth import (
    ApiTokenRequest,
    AppPasswordRequest,
    AppPasswordUpdate,
    AuthEvent,
    CredentialView,
    IcsFeedRequest,
    IssuedCredential,
    IssuedFeed,
)
from app.schemas.base import Schema
from app.schemas.contact import (
    AccountConfig,
    AccountConfigRequest,
    AccountView,
    AddressBook,
    BulkMergeResult,
    MergePlan,
    ReviewQueueItem,
    ReviewResolutionRequest,
    SharedIdentifierList,
    SharedIdentifierRequest,
    SharedIdentifierResult,
    SignInSetup,
    SyncJob,
    SyncJobCreateRequest,
    SyncJobUpdateRequest,
    TenantConfig,
    TenantConfigRequest,
)
from app.services.conflicts import ConflictValueError
from app.services.editing import MANUAL
from app.services.notify import NotifyStatus, NotifyTestResult
from app.services.review_actions import ReviewActionError
from app.services.shared_identifiers import SharedIdentifierError
from app.services.sync.activity import SyncActivity, SyncActivityDetail, UndoRequest, UndoResult
from app.services.sync.carddav_client import CardDAVError
from app.services.sync.icloud import ICloudSyncError, dialect_for
from app.services.sync.job_types import CardDAVJobConfig, JobConfigError
from app.services.sync.jobs import JobBusyError

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@router.get("/sync/jobs", response_model=SyncJobList)
def list_admin_sync_jobs(svc: ServicesDep) -> SyncJobList:
    return SyncJobList(jobs=[SyncJobView.of(job) for job in svc.sync_jobs.list_jobs()], runs=svc.store.list_sync_job_runs())


@router.post("/sync/jobs", response_model=SyncJobView)
def create_admin_sync_job(body: SyncJobCreateRequest, svc: ServicesDep) -> SyncJobView:
    try:
        return SyncJobView.of(svc.sync_jobs.create_job(SyncJob(**body.model_dump())))
    except JobConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/sync/jobs/{job_id}", response_model=SyncJobView)
def update_admin_sync_job(job_id: str, body: SyncJobUpdateRequest, svc: ServicesDep) -> SyncJobView:
    try:
        return SyncJobView.of(svc.sync_jobs.update_job(job_id, **body.model_dump(exclude_unset=True)))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except JobConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except JobBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/sync/jobs/{job_id}/run", response_model=SyncJobRunResult)
def run_admin_sync_job(job_id: str, svc: ServicesDep) -> dict:
    try:
        job, run = svc.sync_jobs.run_job(job_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except JobBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"job": SyncJobView.of(job), "run": run}


@router.get("/sync/pending", response_model=list[PendingJob])
def sync_pending(svc: ServicesDep, job_id: str | None = Query(default=None)) -> list[dict]:
    """What every export job's next run would push, per contact. Read-only."""
    return svc.sync_jobs.pending(job_id)


@router.post("/sync/jobs/{job_id}/preview", response_model=SyncPreview)
def preview_sync_job(job_id: str, svc: ServicesDep) -> dict:
    """What turning a job on would add, change and delete there. Writes nothing to the source. A
    two-way job that has never run reads the source's contacts into Weaver first."""
    return _job_errors(lambda: svc.sync_jobs.preview(job_id))


@router.post("/sync/jobs/{job_id}/turn-on", response_model=SyncJobView, responses={409: {"description": "What it would change is no longer what you previewed, or it's running"}})
def turn_on_sync_job(job_id: str, body: TurnOnRequest, svc: ServicesDep) -> SyncJobView:
    """Turn a job on (or resume it): from now on, changes and deletions sync by themselves, both ways."""
    return SyncJobView.of(_job_errors(lambda: svc.sync_jobs.turn_on(job_id, body.plan_key)))


def _job_errors(fn):
    try:
        return fn()
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/sync/activity", response_model=list[SyncActivity])
def list_sync_activity(svc: ServicesDep, limit: int = Query(default=50, ge=1, le=200), before: datetime | None = Query(default=None, description="Only runs started before this, for the next page")) -> list[SyncActivity]:
    """What the syncs changed, newest first. Runs that changed nothing are left out."""
    return svc.sync_activity.list(limit=limit, before=before)


@router.get("/sync/activity/{sync_run_id}", response_model=SyncActivityDetail)
def get_sync_activity(sync_run_id: str, svc: ServicesDep) -> SyncActivityDetail:
    """Each contact one sync added, changed or deleted."""
    return _job_errors(lambda: svc.sync_activity.detail(sync_run_id))


@router.post("/sync/activity/{sync_run_id}/undo", response_model=UndoResult)
def undo_sync_activity(sync_run_id: str, body: UndoRequest, svc: ServicesDep, principal: AdminPrincipal) -> UndoResult:
    """Undo what a sync changed in Weaver, all of it or some; the next syncs carry that everywhere.
    A contact that changed again since is left alone."""
    return _job_errors(lambda: svc.sync_activity.undo(sync_run_id, body.item_ids, replace(MANUAL, actor=principal.username)))


@router.post("/sync/jobs/run-due", response_model=DueRuns)
def run_due_sync_jobs(svc: ServicesDep) -> dict:
    return {"runs": [run.model_dump(mode="json") for run in svc.sync_jobs.run_due_jobs()]}


@router.get("/reviews", response_model=list[ReviewQueueItem])
def list_admin_reviews(svc: ServicesDep, state: str | None = Query(default=None)) -> list[dict]:
    svc.reviews.ensure_conflict_reviews()
    return [review.model_dump(mode="json") for review in svc.store.list_reviews(state)]


@router.post("/reviews/find-name-duplicates", response_model=dict[str, int])
def find_name_duplicates(svc: ServicesDep) -> dict[str, int]:
    """Open duplicate reviews for contacts with the same first and last name from different sources that
    share no phone or email (imports do this for new contacts; this covers the ones already here)."""
    return {"opened": svc.bulk_merge.find_name_duplicates()}


@router.post("/reviews/merge-matching", response_model=BulkMergeResult)
def merge_matching_reviews(svc: ServicesDep, principal: AdminPrincipal, dry_run: bool = Query(default=True, description="List what would be merged without merging"), limit: int = Query(default=100, ge=1, le=500)) -> BulkMergeResult:
    """Merge the open duplicate reviews whose contacts all have the same first and last name. Others stay open.
    Dry run by default. Merges at most `limit` per call; `remaining` says how many are left."""
    return svc.bulk_merge.run(principal.username, dry_run=dry_run, limit=limit)


@router.get("/reviews/{review_id}/merge-choices", response_model=MergePlan)
def review_merge_choices(review_id: str, svc: ServicesDep, contact_id: list[str] | None = Query(default=None, description="Merge only these of the review's contacts; default those that look like the same person")) -> MergePlan:
    """Who a duplicate review would merge, and the fields they disagree on (a company, a title, a display name), each
    with its options and a suggestion. Pass `contact_ids` and your picks as `field_choices` when resolving with `merge`."""
    try:
        return svc.review_actions.merge_plan(review_id, contact_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ReviewActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/reviews/{review_id}/resolve", response_model=ReviewQueueItem)
def resolve_admin_review(review_id: str, body: ReviewResolutionRequest, svc: ServicesDep, principal: AdminPrincipal) -> dict:
    # The actor is whoever is authenticated, not a free-form field the caller can set.
    try:
        return svc.review_actions.resolve(review_id, body.state, principal.username, body.chosen_action, body.resolution_note, body.chosen_value, body.field_choices, body.contact_ids).model_dump(mode="json")
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:  # ReviewActionError, MergeError
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/metrics", response_model=AdminMetrics)
def admin_metrics(svc: ServicesDep) -> dict:
    store = svc.store
    return {"environment": svc.settings.environment, "tenant": svc.settings.weaver_tenant_slug, "contacts": store.count(), "sync_runs": store.count_sync_runs(), "sync_jobs": store.count_sync_jobs(), "review_queue_open": store.count_reviews("open"), "review_queue_total": store.count_reviews()}


@router.post("/tenants", response_model=TenantConfig)
def create_tenant(body: TenantConfigRequest, svc: ServicesDep) -> dict:
    return svc.store.upsert_tenant(TenantConfig(**body.model_dump())).model_dump(mode="json")


@router.get("/tenants", response_model=list[TenantConfig])
def list_tenants(svc: ServicesDep) -> list[dict]:
    return [tenant.model_dump(mode="json") for tenant in svc.store.list_tenants()]


@router.post("/accounts", response_model=AccountView)
def create_account(body: AccountConfigRequest, svc: ServicesDep) -> AccountView:
    """Integration accounts. `secret_value` is write-only: it's encrypted at rest and never returned."""
    account = svc.auth.protect_account(AccountConfig(**body.model_dump()))
    return AccountView.of(svc.store.upsert_account(account))


@router.get("/integrations", response_model=list[SignInSetup])
def list_sign_in_setup(svc: ServicesDep) -> list[SignInSetup]:
    """Which providers you can sign in to from here, and what the others still need (no secrets shown)."""
    return [
        SignInSetup(provider="microsoft", configured=svc.microsoft_auth.configured, settings=["WEAVER_MS_CLIENT_ID", "WEAVER_MS_CLIENT_SECRET"], guide="docs/Microsoft-Sync.md"),
        SignInSetup(provider="google", configured=svc.google_auth.configured, settings=["WEAVER_GOOGLE_CLIENT_ID", "WEAVER_GOOGLE_CLIENT_SECRET"], guide="docs/Google-Sync.md"),
    ]


@router.get("/accounts", response_model=list[AccountView])
def list_accounts(svc: ServicesDep) -> list[AccountView]:
    return [AccountView.of(account) for account in svc.store.list_accounts()]


# ---------------------------------------------------------------- credentials


@router.get("/api-tokens", response_model=list[CredentialView])
def list_api_tokens(svc: ServicesDep) -> list[CredentialView]:
    return [CredentialView.of(c) for c in svc.store.list_credentials(kind="api_token")]


@router.post("/api-tokens", response_model=IssuedCredential, status_code=201)
def create_api_token(body: ApiTokenRequest, svc: ServicesDep, principal: AdminPrincipal) -> IssuedCredential:
    """Issue a bearer token for an agent or script. The token is shown once, in this response only."""
    return svc.auth.create_api_token(principal.account_id, body.label, list(body.scopes), expires_in_days=body.expires_in_days, actor=principal)


@router.delete("/api-tokens/{credential_id}", response_model=CredentialView)
def revoke_api_token(credential_id: str, svc: ServicesDep, principal: AdminPrincipal) -> CredentialView:
    return CredentialView.of(_revoke(svc, credential_id, "api_token", principal))


@router.get("/app-passwords", response_model=list[CredentialView])
def list_app_passwords(svc: ServicesDep) -> list[CredentialView]:
    return [CredentialView.of(c) for c in svc.store.list_credentials(kind="app_password")]


@router.post("/app-passwords", response_model=IssuedCredential, status_code=201)
def create_app_password(body: AppPasswordRequest, svc: ServicesDep, principal: AdminPrincipal) -> IssuedCredential:
    """Issue a CardDAV password for one device (username = your Weaver username). Shown once."""
    return svc.auth.create_app_password(principal.account_id, body.label, actor=principal, carddav_profile=body.carddav_profile, carddav_write=body.carddav_write)


@router.patch("/app-passwords/{credential_id}", response_model=CredentialView)
def update_app_password(credential_id: str, body: AppPasswordUpdate, svc: ServicesDep) -> CredentialView:
    """Pin a device to a vCard profile (`apple` / `generic`, or `null` to detect it again), and/or
    allow or stop its writes (`carddav_write`). Only the fields sent change."""
    credential = svc.store.get_credential(credential_id)
    if credential is None or credential.kind != "app_password":
        raise HTTPException(status_code=404, detail="App password not found")
    if "carddav_profile" in body.model_fields_set or not body.model_fields_set:
        credential.carddav_profile = body.carddav_profile
    if body.carddav_write is not None:
        credential.carddav_write = body.carddav_write
    return CredentialView.of(svc.store.upsert_credential(credential))


@router.get("/ics-feeds", response_model=list[CredentialView])
def list_ics_feeds(svc: ServicesDep) -> list[CredentialView]:
    """Calendar feeds of contact dates. Their URLs are never shown again."""
    return [CredentialView.of(c) for c in svc.store.list_credentials(kind="ics_feed")]


@router.post("/ics-feeds", response_model=IssuedFeed, status_code=201)
def create_ics_feed(body: IcsFeedRequest, svc: ServicesDep, principal: AdminPrincipal) -> IssuedFeed:
    """A read-only calendar feed (birthdays, anniversaries, other dates) for a calendar app to
    subscribe to, optionally only one tag's contacts. The URL holds the secret and is shown once."""
    issued, token = svc.auth.create_ics_feed(principal.account_id, body.label, tag=body.tag, actor=principal)
    return IssuedFeed(**issued.model_dump(), url=f"{svc.settings.weaver_base_url.rstrip('/')}/feeds/{token}.ics")


@router.delete("/ics-feeds/{credential_id}", response_model=CredentialView)
def revoke_ics_feed(credential_id: str, svc: ServicesDep, principal: AdminPrincipal) -> CredentialView:
    """Stop a feed: its URL answers 404 from now on."""
    return CredentialView.of(_revoke(svc, credential_id, "ics_feed", principal))


@router.get("/shared-identifiers", response_model=SharedIdentifierList)
def list_shared_identifiers(svc: ServicesDep) -> SharedIdentifierList:
    """Phone numbers and emails marked shared (an office line, info@), plus suggestions: values three or more contacts have."""
    return svc.shared_identifiers.overview()


@router.post("/shared-identifiers", response_model=SharedIdentifierResult)
def mark_shared_identifier(body: SharedIdentifierRequest, svc: ServicesDep, principal: AdminPrincipal) -> SharedIdentifierResult:
    """Mark a phone or email as shared. It stays on contacts, but duplicate detection ignores it from now on, and open
    duplicate reviews drop contacts matched only by it (resolving a review that has nothing else in common)."""
    try:
        return svc.shared_identifiers.mark(body.kind, body.value, body.note, principal.username)
    except SharedIdentifierError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/shared-identifiers/{kind}/{value}", status_code=204)
def unmark_shared_identifier(kind: Literal["phone", "email"], value: str, svc: ServicesDep) -> None:
    """Count this value in duplicate detection again (for later imports; changed reviews stay as they are)."""
    try:
        removed = svc.shared_identifiers.unmark(kind, value)
    except SharedIdentifierError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=404, detail="Not marked shared")


@router.get("/address-books", response_model=list[AddressBook])
def list_address_books(svc: ServicesDep) -> list[AddressBook]:
    """CardDAV address books: the built-in `contacts` (everything) plus tag-filtered ones."""
    return svc.carddav.books()


@router.put("/address-books/{book_id}", response_model=AddressBook)
def put_address_book(book_id: str, body: AddressBook, svc: ServicesDep) -> AddressBook:
    """Create or change a tag-filtered address book (e.g. `work` = contacts tagged Work)."""
    if book_id != body.book_id:
        raise HTTPException(status_code=422, detail="book_id in the path and body differ")
    if book_id == "contacts":
        raise HTTPException(status_code=409, detail="The built-in `contacts` address book can't be changed")
    if not body.tag:
        raise HTTPException(status_code=422, detail="An extra address book needs a tag")
    return svc.store.upsert_address_book(body)


@router.delete("/address-books/{book_id}", status_code=204)
def delete_address_book(book_id: str, svc: ServicesDep) -> None:
    if book_id == "contacts":
        raise HTTPException(status_code=409, detail="The built-in `contacts` address book can't be removed")
    if not svc.store.delete_address_book(book_id):
        raise HTTPException(status_code=404, detail="Address book not found")


@router.delete("/app-passwords/{credential_id}", response_model=CredentialView)
def revoke_app_password(credential_id: str, svc: ServicesDep, principal: AdminPrincipal) -> CredentialView:
    return CredentialView.of(_revoke(svc, credential_id, "app_password", principal))


@router.get("/auth-events", response_model=list[AuthEvent])
def list_auth_events(svc: ServicesDep, limit: int = Query(default=200, ge=1, le=1000), kind: str | None = None) -> list[dict]:
    return [event.model_dump(mode="json") for event in svc.store.list_auth_events(limit=limit, kind=kind)]


def _revoke(svc: ServicesDep, credential_id: str, kind: str, principal: AdminPrincipal):
    credential = svc.store.get_credential(credential_id)
    if credential is None or credential.kind != kind:
        raise HTTPException(status_code=404, detail="Credential not found")
    return svc.auth.revoke_credential(credential_id, actor=principal)


# ---------------------------------------------------------------------- notifications


@router.get("/notifications", response_model=NotifyStatus)
def notification_status(svc: ServicesDep) -> NotifyStatus:
    """Which reminder channels are configured (from the environment; no secrets shown)."""
    return svc.notifier.status()


@router.post("/notifications/test", response_model=NotifyTestResult)
def notification_test(svc: ServicesDep) -> NotifyTestResult:
    """Send a test message to every configured channel."""
    if not svc.notifier.channels:
        raise HTTPException(status_code=409, detail="No notification channel is configured")
    return svc.notifier.test()


class CardDAVDiscoverRequest(Schema):
    account_id: str = Field(description="A `carddav` account (login and app password)")
    server_url: str = Field(min_length=1, description="The server's address, e.g. https://cloud.example.com or https://carddav.fastmail.com")


class DiscoveredBook(Schema):
    url: str
    display_name: str | None = None
    supports_sync: bool
    vcard_versions: list[str] = Field(description="From supported-address-data; empty when the server doesn't say (vCard 3.0)")
    dialect: str = Field(description="What a `dialect: auto` job would write: `apple` (vCard 3.0) or `vcard` (4.0)")


@router.post("/carddav/discover", response_model=list[DiscoveredBook])
def discover_carddav(body: CardDAVDiscoverRequest, svc: ServicesDep) -> list[DiscoveredBook]:
    """The account's address books on a CardDAV server, to choose one for a `carddav` job.
    Follows /.well-known/carddav, the principal and its address book home."""
    try:
        books = svc.carddav_sync.discover(body.account_id, body.server_url)
    except ICloudSyncError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (CardDAVError, httpx.HTTPError) as exc:
        raise HTTPException(status_code=502, detail=f"Discovery failed: {exc}" if isinstance(exc, CardDAVError) else f"Discovery failed: {type(exc).__name__}") from exc
    auto = CardDAVJobConfig(account_id=body.account_id, server_url=body.server_url)
    return [DiscoveredBook(url=b.url, display_name=b.display_name, supports_sync=b.supports_sync, vcard_versions=list(b.versions), dialect=dialect_for(auto, b.versions)) for b in books]


class SelfContactSetting(Schema):
    contact_id: str | None = Field(default=None, description="The contact that is you; null to unset")


@router.put("/self-contact", response_model=SelfContactSetting)
def set_self_contact(body: SelfContactSetting, svc: ServicesDep) -> SelfContactSetting:
    """Pick the contact that is you. It anchors the network graph; its email addresses never
    link other contacts (duplicate suggestions, calendar matching); agents can say `me`."""
    if body.contact_id is not None:
        contact = svc.store.get(body.contact_id)
        if contact is None or contact.retention_state != "active":
            raise HTTPException(status_code=422, detail="Pick an active contact")
    svc.store.set_setting("self_contact_id", body.contact_id)
    return SelfContactSetting(contact_id=svc.store.self_contact_id())
