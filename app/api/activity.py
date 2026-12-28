"""Interactions, the journal and the contact timeline. Weaver-only data: none of it syncs to
devices, Outlook or Google."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import ServicesDep, WritePrincipal, require_read, require_write
from app.schemas.activity import (
    InteractionCreate,
    InteractionKind,
    InteractionUpdate,
    InteractionView,
    JournalCreate,
    JournalEntryView,
    JournalPage,
    JournalUpdate,
    TimelinePage,
)
from app.services.activity import ActivityError, ActivityNotFound

read_router = APIRouter(tags=["activity"], dependencies=[Depends(require_read)])
write_router = APIRouter(tags=["activity"], dependencies=[Depends(require_write)])

MANUAL = "manual"


def _errors(fn):
    try:
        return fn()
    except ActivityNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ActivityError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


# ---------------------------------------------------------------------- interactions


@read_router.get("/interactions", response_model=list[InteractionView])
def list_interactions(
    svc: ServicesDep,
    contact_id: str | None = Query(default=None, description="Only interactions with this contact"),
    since: datetime | None = Query(default=None, description="Only those that happened at or after this time"),
    until: datetime | None = Query(default=None, description="Only those that happened before this time"),
    kind: InteractionKind | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[InteractionView]:
    """Logged interactions, most recent first."""
    items = svc.activity.activity.list_interactions(contact_id=contact_id, since=since, until=until, kind=kind, limit=limit, offset=offset)
    return svc.activity.interaction_views(items)


@read_router.get("/interactions/{interaction_id}", response_model=InteractionView)
def get_interaction(interaction_id: str, svc: ServicesDep) -> InteractionView:
    return svc.activity.interaction_views([_errors(lambda: svc.activity.get_interaction(interaction_id))])[0]


@write_router.post("/interactions", response_model=InteractionView, status_code=201)
def create_interaction(body: InteractionCreate, svc: ServicesDep, principal: WritePrincipal) -> InteractionView:
    """Log an interaction with the people in `contact_ids` (at least one)."""
    interaction = _errors(lambda: svc.activity.log_interaction(body, logged_by=principal.username, source=MANUAL))
    return svc.activity.interaction_views([interaction])[0]


@write_router.post("/contacts/{contact_id}/interactions", response_model=InteractionView, status_code=201)
def log_contact_interaction(contact_id: str, body: InteractionCreate, svc: ServicesDep, principal: WritePrincipal) -> InteractionView:
    """Log an interaction with this contact, and with anyone else in `contact_ids`."""
    interaction = _errors(lambda: svc.activity.log_interaction(body, logged_by=principal.username, source=MANUAL, contact_ids=[contact_id]))
    return svc.activity.interaction_views([interaction])[0]


@write_router.patch("/interactions/{interaction_id}", response_model=InteractionView)
def update_interaction(interaction_id: str, body: InteractionUpdate, svc: ServicesDep) -> InteractionView:
    """Change the fields given. `contact_ids` replaces the people involved."""
    return svc.activity.interaction_views([_errors(lambda: svc.activity.update_interaction(interaction_id, body))])[0]


@write_router.delete("/interactions/{interaction_id}", status_code=204)
def delete_interaction(interaction_id: str, svc: ServicesDep) -> None:
    _errors(lambda: svc.activity.delete_interaction(interaction_id))


# ---------------------------------------------------------------------- journal


@read_router.get("/journal", response_model=JournalPage)
def list_journal(
    svc: ServicesDep,
    contact_id: str | None = Query(default=None, description="Only entries about this contact"),
    general: bool = Query(default=False, description="Only entries about nobody in particular"),
    q: str | None = Query(default=None, max_length=200, description="Every word must appear in the entry or in the name of a contact it's about"),
    since: datetime | None = Query(default=None),
    until: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> JournalPage:
    """Journal entries, newest first, with the total count."""
    return svc.activity.journal(contact_id=contact_id, general=general, query=q, since=since, until=until, limit=limit, offset=offset)


@read_router.get("/journal/{entry_id}", response_model=JournalEntryView)
def get_journal_entry(entry_id: str, svc: ServicesDep) -> JournalEntryView:
    return svc.activity.entry_views([_errors(lambda: svc.activity.get_entry(entry_id))])[0]


@write_router.post("/journal", response_model=JournalEntryView, status_code=201)
def create_journal_entry(body: JournalCreate, svc: ServicesDep, principal: WritePrincipal) -> JournalEntryView:
    return svc.activity.entry_views([_errors(lambda: svc.activity.add_entry(body, author=principal.username))])[0]


@write_router.patch("/journal/{entry_id}", response_model=JournalEntryView)
def update_journal_entry(entry_id: str, body: JournalUpdate, svc: ServicesDep) -> JournalEntryView:
    return svc.activity.entry_views([_errors(lambda: svc.activity.update_entry(entry_id, body))])[0]


@write_router.delete("/journal/{entry_id}", status_code=204)
def delete_journal_entry(entry_id: str, svc: ServicesDep) -> None:
    _errors(lambda: svc.activity.delete_entry(entry_id))


# ---------------------------------------------------------------------- timeline


@read_router.get("/contacts/{contact_id}/timeline", response_model=TimelinePage)
def contact_timeline(
    contact_id: str,
    svc: ServicesDep,
    cursor: str | None = Query(default=None, description="`next_cursor` from the previous page"),
    limit: int = Query(default=50, ge=1, le=200),
) -> TimelinePage:
    """Interactions, journal entries, merges, new versions from sources and resolved conflicts,
    newest first."""
    return _errors(lambda: svc.activity.timeline(contact_id, cursor=cursor, limit=limit))
