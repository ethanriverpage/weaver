from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Response, UploadFile
from pydantic import Field

from app.api.deps import ServicesDep, WritePrincipal, require_read, require_write
from app.core.storage import StaleWrite
from app.schemas.api import ConflictListItem, ContactMedia, ContactRaw, MergeEventView, SourceRevision, SyncRunDetail
from app.schemas.base import Schema
from app.schemas.contact import (
    AppleImportRequest,
    Conflict,
    ConflictResolutionRequest,
    Contact,
    ContactMergeRequest,
    ContactUpsertRequest,
    GoogleImportRequest,
    SyncRun,
    Tombstone,
    TombstoneWriteRequest,
)
from app.schemas.imports import ImportReport
from app.services.activity import merge_view
from app.services.conflicts import ConflictValueError
from app.services.editing import (
    MANUAL,
    ContactDraft,
    ContactPatch,
    EditError,
    NotEditable,
    StaleItem,
    etag_of,
    parse_if_match,
)
from app.services.exporters.service import UnknownExportTarget
from app.services.history import ContactVersion, VersionInfo
from app.services.ingest import mark_manual_edits
from app.services.media import browser_photo
from app.services.sync.merge import MergeError

# Every route on these routers requires the scope. The guard runs as a router dependency, so a new
# route can't be added without it. tests/test_auth.py sweeps all routes to prove it.
read_router = APIRouter(tags=["contacts"], dependencies=[Depends(require_read)])
write_router = APIRouter(tags=["contacts"], dependencies=[Depends(require_write)])

DEFAULT_PAGE_SIZE = 500
MAX_PAGE_SIZE = 1000
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
EXPORT_RESPONSE = {200: {"description": "A file download (vCard, CSV or Graph JSON, by target)", "content": {"text/vcard": {}, "text/csv": {}, "application/json": {"schema": {"type": "array", "items": {"type": "object"}}}}}}


def _decode_upload(data: bytes) -> str:
    """UTF-8 (with or without BOM) first; older Outlook/Windows exports are often Windows-1252."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _contact_or_404(svc: ServicesDep, contact_id: str) -> Contact:
    contact = svc.store.get(contact_id)
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")
    return contact


@read_router.get("/contacts", response_model=list[Contact])
def list_contacts(
    svc: ServicesDep,
    response: Response,
    q: str | None = Query(default=None, description="Every word must match somewhere: any field, a phone however it's formatted, or the text of the contact's interactions and journal entries"),
    limit: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    offset: int = Query(default=0, ge=0),
    include_hidden: bool = Query(default=False, description="Also list contacts that were merged into another or deleted"),
    retention_state: Literal["active", "merged", "deleted"] | None = Query(default=None, description="Only contacts in this state (`deleted` is the Trash)"),
    sort: Literal["name", "last_interaction"] = Query(default="name", description="`last_interaction`: most recently in touch first, never-contacted last"),
    archived: Literal["exclude", "include", "only"] = Query(default="exclude", description="Archived contacts are left out by default; `include` lists them too, `only` lists just them"),
) -> list[Contact]:
    response.headers["X-Total-Count"] = str(svc.store.count(q, include_hidden=include_hidden, retention_state=retention_state, archived=archived))
    return svc.store.list(q, limit=limit, offset=offset, include_hidden=include_hidden, retention_state=retention_state, sort=sort, archived=archived)


class SelfContact(Schema):
    contact_id: str | None = Field(default=None, description="The contact that is you, or null when it isn't set")
    display_name: str | None = None


class SelfContactRequest(Schema):
    contact_id: str | None = Field(default=None, description="null to unset")


@read_router.get("/self-contact", response_model=SelfContact)
def get_self_contact(svc: ServicesDep) -> SelfContact:
    """The contact that is you: agents can also say `me` wherever a contact id goes."""
    me = svc.store.self_contact_id()
    contact = svc.store.get(me) if me else None
    return SelfContact(contact_id=me, display_name=contact.display_name if contact else None)


@write_router.post("/contacts/{contact_id}/archive", response_model=Contact)
def archive_contact(contact_id: str, svc: ServicesDep) -> Contact:
    """Archive a contact: it leaves the default list, dates, keep in touch and reminders, but
    is still served over CardDAV and synced. Its ETag doesn't change."""
    return _set_archived(svc, contact_id, datetime.now(UTC))


@write_router.post("/contacts/{contact_id}/unarchive", response_model=Contact)
def unarchive_contact(contact_id: str, svc: ServicesDep) -> Contact:
    return _set_archived(svc, contact_id, None)


def _set_archived(svc: ServicesDep, contact_id: str, when: datetime | None) -> Contact:
    contact = svc.store.get(contact_id)
    if contact is None:
        raise HTTPException(status_code=404, detail="Contact not found")
    if contact.retention_state != "active":
        raise HTTPException(status_code=409, detail="Only active contacts can be archived")
    if (contact.archived_at is None) != (when is None):
        svc.store.set_archived(contact_id, when)
    return svc.store.get(contact_id)


@read_router.get("/custom-field-keys", response_model=list[str])
def custom_field_keys(svc: ServicesDep) -> list[str]:
    """Custom-field keys already in use, most used first: suggestions for new ones."""
    return svc.store.custom_field_keys()


@read_router.get("/contacts/{contact_id}", response_model=Contact)
def get_contact(contact_id: str, svc: ServicesDep, response: Response) -> Contact:
    """The contact. Its `ETag` header is the version to send as `If-Match` when editing it."""
    contact = _contact_or_404(svc, contact_id)
    response.headers["ETag"] = etag_of(contact)
    return contact


@read_router.get("/contacts/{contact_id}/raw", response_model=ContactRaw)
def get_contact_raw(contact_id: str, svc: ServicesDep) -> dict[str, object]:
    contact = _contact_or_404(svc, contact_id)
    return {"contact_id": contact.contact_id, "source_records": [record.model_dump(mode="json") for record in contact.source_records], "raw_fields": [field.model_dump(mode="json") for field in contact.raw_fields], "photos": [photo.model_dump(mode="json") for photo in contact.photos], "conflicts": [conflict.model_dump(mode="json") for conflict in contact.conflicts], "tombstones": [tombstone.model_dump(mode="json") for tombstone in contact.tombstones]}


@read_router.get("/contacts/{contact_id}/photo", response_class=Response, responses={200: {"content": {"image/*": {}}}, 304: {"description": "Unchanged"}, 404: {"description": "No such contact, or no photo a browser can show"}})
def get_contact_photo(contact_id: str, svc: ServicesDep, if_none_match: str | None = Header(default=None)) -> Response:
    """The contact's photo as an image (its small thumbnail when there is one)."""
    found = browser_photo(_contact_or_404(svc, contact_id))
    if found is None:
        raise HTTPException(status_code=404, detail="This contact has no photo")
    data, mime = found
    headers = {"ETag": f'"{hashlib.sha256(data).hexdigest()[:32]}"', "Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"}
    if if_none_match == headers["ETag"]:
        return Response(status_code=304, headers=headers)
    return Response(data, media_type=mime, headers=headers)


@read_router.get("/contacts/{contact_id}/media", response_model=ContactMedia)
def get_contact_media(contact_id: str, svc: ServicesDep) -> dict[str, object]:
    contact = _contact_or_404(svc, contact_id)
    return {"contact_id": contact.contact_id, "photos": [photo.model_dump(mode="json") for photo in contact.photos]}


def _export_response(svc: ServicesDep, contacts: list[Contact], target: str, filename: str) -> Response:
    try:
        spec = svc.exports.target(target)
    except UnknownExportTarget as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    body = svc.exports.render(contacts, target)
    return Response(content=body, media_type=spec.media_type, headers={"Content-Disposition": f'attachment; filename="{filename}.{spec.extension}"'})


@read_router.get("/contacts/{contact_id}/export/{target}", response_class=Response, responses=EXPORT_RESPONSE)
def export_contact(contact_id: str, target: str, svc: ServicesDep) -> Response:
    """One contact as a file: `apple` (vCard 3.0), `vcard` (vCard 4.0), `google` (CSV) or `microsoft` (Graph JSON)."""
    contact = _contact_or_404(svc, contact_id)
    return _export_response(svc, [contact], target, f"weaver-{contact.contact_id}")


@read_router.get("/export/{target}", response_class=Response, responses=EXPORT_RESPONSE)
def export_all(target: str, svc: ServicesDep) -> Response:
    """Every active contact as one file, in the same formats as the single-contact export."""
    return _export_response(svc, svc.store.list(), target, "weaver-contacts")


@read_router.get("/contacts/{contact_id}/revisions", response_model=list[SourceRevision])
def list_contact_revisions(contact_id: str, svc: ServicesDep) -> list[SourceRevision]:
    """Every distinct payload each of the contact's source records has sent, oldest first."""
    contact = _contact_or_404(svc, contact_id)
    revisions = [SourceRevision(**row) for record in contact.source_records for row in svc.store.list_revisions(record.source, record.source_record_id)]
    return sorted(revisions, key=lambda r: r.first_seen_at)


@read_router.get("/contacts/{contact_id}/history", response_model=list[ContactVersion])
def list_contact_history(contact_id: str, svc: ServicesDep) -> list[ContactVersion]:
    """Every change to this contact, newest first: when, who or what made it, and what it changed.
    `POST /contacts/{id}/history/{version_id}/restore` puts a version back."""
    _contact_or_404(svc, contact_id)
    return svc.history.versions(contact_id)


@read_router.get("/history/deletions", response_model=list[VersionInfo])
def list_deletions(svc: ServicesDep) -> list[VersionInfo]:
    """How each contact that is deleted now came to be: when, and by you, a device or a sync.
    Contacts deleted before history was kept have no entry."""
    return svc.history.deletions()


@read_router.get("/contacts/{contact_id}/merges", response_model=list[MergeEventView])
def list_contact_merges(contact_id: str, svc: ServicesDep) -> list[MergeEventView]:
    """Merge events this contact took part in (newest first). The pre-merge snapshots stay in the
    store for unmerge; the names of the contacts folded in are given instead."""
    _contact_or_404(svc, contact_id)
    return [merge_view(event) for event in svc.store.list_merge_events(contact_id)]


@read_router.get("/conflicts", response_model=list[ConflictListItem])
def list_conflicts(svc: ServicesDep, status: str | None = Query(default=None)) -> list[dict]:
    return svc.conflicts.list_conflicts(status=status)


@read_router.get("/sync/runs", response_model=list[SyncRun])
def list_sync_runs(svc: ServicesDep) -> list[dict]:
    return [run.model_dump(mode="json") for run in svc.store.list_sync_runs()]


@read_router.get("/sync/runs/{sync_run_id}", response_model=SyncRunDetail)
def get_sync_run(sync_run_id: str, svc: ServicesDep) -> dict:
    run, items = svc.store.get_sync_run(sync_run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Sync run not found")
    return {"run": run.model_dump(mode="json"), "items": [item.model_dump(mode="json") for item in items]}


@write_router.post("/contacts", response_model=Contact)
def upsert_contact(request: ContactUpsertRequest, svc: ServicesDep) -> Contact:
    contact = request.contact
    return svc.store.upsert(mark_manual_edits(svc.store.get(contact.contact_id), contact, datetime.now(UTC)))


ETAG_HEADER = {"ETag": {"description": "The contact's new version, for the next If-Match", "schema": {"type": "string"}}}


def edit_errors(fn):
    """Map the edit service's errors to HTTP statuses."""
    try:
        return fn()
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Contact not found") from exc
    except StaleWrite as exc:
        raise HTTPException(status_code=412, detail="The contact changed since you read it. Reload it and make the edit again.") from exc
    except (NotEditable, StaleItem) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except EditError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def require_if_match(if_match: str | None) -> int:
    seq = parse_if_match(if_match)
    if seq is None:
        raise HTTPException(status_code=428, detail="Send If-Match with the contact's ETag (from GET /contacts/{id})")
    return seq


@write_router.patch("/contacts/{contact_id}", response_model=Contact, responses={200: {"headers": ETAG_HEADER}, 409: {"description": "An indexed list edit no longer matches, or the contact is merged or deleted"}, 412: {"description": "The contact changed since the If-Match version"}, 428: {"description": "If-Match is missing"}})
def edit_contact(contact_id: str, patch: ContactPatch, svc: ServicesDep, principal: WritePrincipal, response: Response, if_match: str | None = Header(default=None, description="The ETag from GET /contacts/{id}")) -> Contact:
    """Edit fields: set or clear scalars, add / change / remove list items, replace tags. What
    you change becomes a manual edit; values a source owns that you remove stay removed when that
    source is imported again, and the next export to it removes them there."""
    seq = require_if_match(if_match)
    editor = replace(MANUAL, actor=principal.username)
    contact = edit_errors(lambda: svc.edits.edit(contact_id, patch, editor, seq))
    response.headers["ETag"] = etag_of(contact)
    return contact


@write_router.post("/contacts/new", response_model=Contact, status_code=201, responses={201: {"headers": ETAG_HEADER}})
def create_contact(draft: ContactDraft, svc: ServicesDep, response: Response) -> Contact:
    """A new contact typed in by hand. If it shares an email or phone (or the full name) with an
    existing contact, it's flagged and a merge review opens."""
    contact = edit_errors(lambda: svc.edits.create(draft))
    response.headers["ETag"] = etag_of(contact)
    return contact


@write_router.delete("/contacts/{contact_id}", response_model=Contact, responses={409: {"description": "Already deleted, or merged"}, 412: {"description": "The contact changed since the If-Match version"}})
def delete_contact(contact_id: str, svc: ServicesDep, if_match: str | None = Header(default=None, description="Optional: the ETag you read; refused if the contact changed since")) -> Contact:
    """Move a contact to the Trash (soft, restorable with `POST /contacts/{id}/restore`). Devices
    stop seeing it, and the next syncs delete it from every connected address book."""
    return edit_errors(lambda: svc.edits.delete(contact_id, parse_if_match(if_match)))


@write_router.post("/contacts/import/apple", response_model=ImportReport)
def import_apple_contact(request: AppleImportRequest, svc: ServicesDep) -> ImportReport:
    """Import vCards (any number). Idempotent: re-importing the same export changes nothing."""
    return _auto_merged(svc, svc.apple_importer.import_text(request.raw_payload, label=request.label, full_snapshot=request.full_snapshot))


@write_router.post("/contacts/import/google", response_model=ImportReport)
def import_google_contacts(request: GoogleImportRequest, svc: ServicesDep) -> ImportReport:
    return _auto_merged(svc, svc.google_importer.import_text(request.csv_payload, label=request.label))


@write_router.post("/contacts/import/file", response_model=ImportReport)
async def import_contact_file(svc: ServicesDep, file: UploadFile = File(...), full_snapshot: bool = Form(default=False)) -> ImportReport:
    """Upload a `.vcf` (vCard 2.1–4.0, e.g. an Apple Contacts export) or a Google Contacts `.csv`."""
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=f"File is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
    text = _decode_upload(data)
    name = file.filename or "upload"
    if name.lower().endswith(".csv") or (not name.lower().endswith((".vcf", ".vcard")) and "BEGIN:VCARD" not in text.upper()):
        return _auto_merged(svc, svc.google_importer.import_text(text, label=name))
    return _auto_merged(svc, svc.apple_importer.import_text(text, label=name, full_snapshot=full_snapshot))


def _auto_merged(svc, report: ImportReport) -> ImportReport:
    """Merge the possible duplicates whose names match too (unless WEAVER_AUTO_MERGE=false)."""
    if report.possible_duplicates:
        report.auto_merged = svc.bulk_merge.auto_merge()
    return report


@write_router.post("/contacts/{contact_id}/tombstones", response_model=Contact)
def write_tombstone(contact_id: str, request: TombstoneWriteRequest, svc: ServicesDep) -> Contact:
    contact = svc.store.mark_tombstone(contact_id, Tombstone(**request.model_dump()))
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")
    svc.reviews.enqueue(review_type="tombstone", reason="Downstream delete/tombstone requires review", related_contact_ids=[contact_id], payload=request.model_dump(mode="json"))
    return contact


@write_router.post("/contacts/merge", response_model=Contact)
def merge_contacts(request: ContactMergeRequest, svc: ServicesDep, principal: WritePrincipal) -> Contact:
    """Merge contacts into the highest-ranked one. Reversible with `POST /contacts/{id}/unmerge`."""
    try:
        return svc.merger.merge_contacts(contact_ids=request.contact_ids, source_priority=request.source_priority, conflict_policy=request.conflict_policy, actor=principal.username)
    except MergeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@write_router.post("/contacts/{contact_id}/unmerge", response_model=list[Contact])
def unmerge_contact(contact_id: str, svc: ServicesDep, principal: WritePrincipal, force: bool = Query(default=False, description="Unmerge even if the merged contact changed since (those changes are lost)")) -> list[Contact]:
    """Undo the latest merge this contact took part in, restoring every contact as it was."""
    try:
        return svc.merger.unmerge(contact_id, actor=principal.username, force=force)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except MergeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@write_router.post("/contacts/{contact_id}/restore", response_model=Contact)
def restore_contact(contact_id: str, svc: ServicesDep, principal: WritePrincipal) -> Contact:
    """Bring back a deleted contact (from the Trash, or hidden by an approved tombstone review).
    Open reviews asking to delete it from a connector are closed."""
    return edit_errors(lambda: svc.edits.restore(contact_id, principal.username))


@write_router.post("/contacts/{contact_id}/history/{version_id}/restore", response_model=Contact, responses={409: {"description": "The contact is merged into another"}, 412: {"description": "The contact changed at the same moment"}})
def restore_contact_version(contact_id: str, version_id: int, svc: ServicesDep, principal: WritePrincipal) -> Contact:
    """Put a contact back as it was at one version of its history (and bring it back if it was
    deleted). It counts as an edit in Weaver: syncs carry it to your other address books, and it's a
    version itself, so it can be undone the same way."""
    return edit_errors(lambda: svc.edits.restore_version(contact_id, version_id, replace(MANUAL, actor=principal.username)))


@write_router.post("/conflicts/{conflict_id}/resolve", response_model=Conflict)
def resolve_conflict(conflict_id: str, request: ConflictResolutionRequest, svc: ServicesDep) -> dict:
    try:
        return svc.conflicts.resolve_conflict(conflict_id, request.status, request.winner_source, request.resolved_by, request.resolution_note, request.chosen_value).model_dump(mode="json")
    except ConflictValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
