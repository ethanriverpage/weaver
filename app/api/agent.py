"""The agent API: a small, stable surface for assistants.

Use an API token (`POST /admin/api-tokens`): `read` to search and read, `write` to add and edit
contacts, relationships, notes, journal entries, interactions and reminders. Nothing here deletes
or merges a contact, and an agent can only rewrite the journal entries and interactions it wrote
itself, because those have no history to go back to. `GET /api/v1/openapi.json` describes only
these operations, for tool use.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request
from fastapi.openapi.utils import get_openapi
from pydantic import Field, ValidationError

from app.api.contacts import edit_errors, require_if_match
from app.api.dates import today_in
from app.api.deps import ReadPrincipal, ServicesDep, WritePrincipal, require_read, require_write
from app.schemas.activity import (
    MAX_CONTACTS,
    Interaction,
    InteractionCreate,
    InteractionKind,
    InteractionUpdate,
    JournalCreate,
    JournalEntry,
    JournalEntryView,
    JournalUpdate,
)
from app.schemas.base import Schema
from app.schemas.contact import Contact
from app.schemas.reminders import (
    MAX_KEEP_IN_TOUCH_DAYS,
    RecurFrom,
    Recurrence,
    Reminder,
    ReminderCreate,
    ReminderUpdate,
    ReminderView,
)
from app.services.activity import ActivityError, ActivityNotFound
from app.services.agent import AGENT_SOURCE, _clean
from app.services.auth import Principal
from app.services.editing import ContactDraft, ContactPatch, Editor
from app.services.relationships import AddRelationshipRequest, LinkRequest, RelationshipError, UnlinkRequest

TAGS = ["agent"]
read_router = APIRouter(prefix="/api/v1", tags=TAGS, dependencies=[Depends(require_read)])
write_router = APIRouter(prefix="/api/v1", tags=TAGS, dependencies=[Depends(require_write)])

ContactId = Annotated[str, Path(description="A contact_id from search_contacts. An id of a contact that was since merged still works.")]


class NoteRequest(Schema):
    text: str = Field(min_length=1, max_length=4000, description="The note, in plain text or Markdown. It's kept in Weaver as a dated journal entry about the contact; it isn't synced to devices.", examples=["Prefers to be called Ada. Allergic to shellfish."])


class InteractionRequest(Schema):
    kind: InteractionKind = Field(default="other", description="How you were in touch: `call`, `email`, `meeting`, `message`, `activity` (something done together) or `other`.")
    summary: str = Field(min_length=1, max_length=4000, description="What happened, in a sentence or two.", examples=["Coffee in Midtown; she's starting at Analytical Engines in March."])
    title: str | None = Field(default=None, max_length=300, description="A short title, e.g. the meeting's name.")
    location: str | None = Field(default=None, max_length=300)
    occurred_at: datetime | None = Field(default=None, description="When it happened (ISO 8601). Default: now.")
    ends_at: datetime | None = Field(default=None, description="When it ended, for meetings and activities.")
    contact_ids: list[str] = Field(default_factory=list, max_length=MAX_CONTACTS, description="Other people who were there (contact_ids from search_contacts). The contact in the path is always included.")


class JournalRequest(Schema):
    text: str = Field(min_length=1, max_length=20000, description="The entry, in plain text or Markdown.", examples=["Ada and Charles are planning a trip to Turin in May."])
    occurred_at: datetime | None = Field(default=None, description="The day it's about (ISO 8601). Default: now.")
    contact_ids: list[str] = Field(default_factory=list, max_length=MAX_CONTACTS, description="The people it's about (contact_ids from search_contacts); none for a general entry.")


class SearchResult(Schema):
    contact_id: str
    name: str | None = None
    company: str | None = None
    title: str | None = None
    emails: list[str] = []
    phones: list[str] = []
    tags: list[str] = []


def _contact(svc: ServicesDep, contact_id: str) -> Contact:
    contact = svc.agent.resolve(contact_id)
    if contact is None:
        raise HTTPException(status_code=404, detail=f"No contact {contact_id} (it may have been deleted)")
    return contact


def _author(svc: ServicesDep, principal: Principal) -> str:
    if principal.via == "api_token" and principal.credential_id:
        credential = svc.store.get_credential(principal.credential_id)
        if credential is not None:
            return credential.label
    return principal.username


@read_router.get("/contacts/search", operation_id="search_contacts", response_model=list[SearchResult], response_model_exclude_defaults=True, summary="Find contacts")
def search_contacts(
    svc: ServicesDep,
    q: str = Query(min_length=1, max_length=200, description="Words to look for. Every word must match somewhere: name, nickname, company, job title, email, phone (any format), address, website, tag, relationship or note.", examples=["ada analytical"]),
    limit: int = Query(default=10, ge=1, le=50, description="At most this many results, best match first."),
) -> list[dict[str, Any]]:
    """Search people. Returns short summaries; call `get_contact` with a `contact_id` for details."""
    return svc.agent.search(q, limit)


@read_router.get("/contacts/{contact_id}", operation_id="get_contact", summary="Read one contact")
def get_contact(contact_id: ContactId, svc: ServicesDep, view: Literal["compact", "full"] = Query(default="compact", description="`compact`: what a person would want to know, no bookkeeping. `full`: the canonical record with provenance and raw fields.")) -> dict[str, Any]:
    """Everything known about a person: names, organization, every email, phone, address and date, relationships, tags, the contact card's notes, when you were last in touch, and a `timeline` of the 20 most recent interactions and journal entries (newest first)."""
    contact = _contact(svc, contact_id)
    return svc.agent.compact(contact) if view == "compact" else contact.model_dump(mode="json")


@read_router.get("/contacts/{contact_id}/interactions", operation_id="list_interactions", response_model=list[Interaction], summary="List interactions")
def list_interactions(contact_id: ContactId, svc: ServicesDep, limit: int = Query(default=50, ge=1, le=500)) -> list[Interaction]:
    """Logged interactions with the person, most recent first."""
    return svc.activity.activity.list_interactions(contact_id=_contact(svc, contact_id).contact_id, limit=limit)


def _activity_errors(fn):
    try:
        return fn()
    except ActivityNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ActivityError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@write_router.post("/contacts/{contact_id}/notes", operation_id="add_note", status_code=201, summary="Add a note")
def add_note(contact_id: ContactId, body: NoteRequest, svc: ServicesDep, principal: WritePrincipal) -> dict[str, Any]:
    """Write down something about the person. It's kept in Weaver as a dated journal entry (it isn't synced to devices; to change the contact card's own notes use `update_contact`). For a record of a call or meeting use `log_interaction`. Returns the contact's compact view, whose `timeline` now starts with the note."""
    contact = _contact(svc, contact_id)
    _activity_errors(lambda: svc.agent.add_note(contact, body.text, _author(svc, principal)))
    return svc.agent.compact(_contact(svc, contact.contact_id))


@write_router.post("/contacts/{contact_id}/interactions", operation_id="log_interaction", status_code=201, response_model=Interaction, summary="Log an interaction")
def log_interaction(contact_id: ContactId, body: InteractionRequest, svc: ServicesDep, principal: WritePrincipal) -> Interaction:
    """Record that you were in touch (a call, email, meeting, message, or an activity together), with one person or several (`contact_ids`). Interactions stay in Weaver and are never synced to devices."""
    contact = _contact(svc, contact_id)
    try:
        data = InteractionCreate(kind=body.kind, title=body.title, summary=body.summary, location=body.location, occurred_at=body.occurred_at, ends_at=body.ends_at)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()[0]["msg"]) from exc
    return _activity_errors(lambda: svc.activity.log_interaction(data, logged_by=_author(svc, principal), source=AGENT_SOURCE, contact_ids=[contact.contact_id, *body.contact_ids]))


@write_router.post("/journal", operation_id="add_journal_entry", status_code=201, response_model=JournalEntry, summary="Add a journal entry")
def add_journal_entry(body: JournalRequest, svc: ServicesDep, principal: WritePrincipal) -> JournalEntry:
    """Write a dated journal entry about one person, several, or nobody in particular. Entries stay in Weaver and are never synced to devices. To add one about a single person, `add_note` does the same."""
    return _activity_errors(lambda: svc.activity.add_entry(JournalCreate(body=body.text, occurred_at=body.occurred_at), author=_author(svc, principal), contact_ids=body.contact_ids))


@write_router.patch(
    "/contacts/{contact_id}",
    operation_id="update_contact",
    summary="Edit a contact",
    responses={409: {"description": "A list edit's index no longer holds the value you read"}, 412: {"description": "The contact changed since you read it: read it again and retry"}, 428: {"description": "If-Match is missing"}},
)
def update_contact(contact_id: ContactId, body: ContactPatch, svc: ServicesDep, principal: WritePrincipal, if_match: str | None = Header(default=None, description="The `etag` from get_contact, so an edit never overwrites a change you haven't seen.")) -> dict[str, Any]:
    """Correct or add contact details: set fields such as `organization.title` or `nickname` (null clears), add / update / remove emails, phones, addresses, websites (`urls`), dates (`events`), relationships and notes, or replace the tags. List indexes are positions in the lists of the version you read (in the compact view: `emails`, `phones`, `addresses`, `websites`, `dates`, `relationships`, `notes`; for address parts and social or IM handles use `view=full`). Changes sync to devices and Outlook like any edit. Returns the compact view with the new `etag`."""
    seq = require_if_match(if_match)
    contact = _contact(svc, contact_id)
    editor = Editor(AGENT_SOURCE, _author(svc, principal), actor=_author(svc, principal))
    return svc.agent.compact(edit_errors(lambda: svc.edits.edit(contact.contact_id, body, editor, seq)))


class AgentReminderRequest(Schema):
    message: str = Field(min_length=1, max_length=500, description="What to do, in a few words.", examples=["Ask how the Turin trip went"])
    due_at: datetime = Field(description="When (ISO 8601, with a time zone).")
    contact_id: str | None = Field(default=None, description="The person it's about (from search_contacts); leave out for a general reminder.")
    recurrence: Recurrence = Field(default="once", description="`once`, `weekly`, `monthly`, `quarterly`, `six_months`, `yearly`, or `rrule` with `rrule`.")
    rrule: str | None = Field(default=None, max_length=300, description='An RFC 5545 RRULE when recurrence is `rrule`, e.g. "FREQ=MONTHLY;BYDAY=1MO".')
    recur_from: RecurFrom = Field(default="due_date", description="`due_date` keeps the schedule; `completion` counts each next one from when it's completed.")


def _reminder(svc: ServicesDep, reminder: Reminder) -> dict[str, Any]:
    view = reminder if isinstance(reminder, ReminderView) else svc.reminders.views([reminder])[0]
    return _clean({"reminder_id": view.reminder_id, "message": view.message, "due_at": view.next_at.isoformat(), "contact_id": view.contact_id, "name": view.contact.display_name if view.contact else None, "recurrence": None if view.recurrence == "once" else view.recurrence, "rrule": view.rrule, "overdue": view.overdue or None, "done": view.completed_at.isoformat() if view.completed_at else None})


@read_router.get("/due", operation_id="list_due", summary="What's due")
def list_due(svc: ServicesDep, days: int = Query(default=7, ge=0, le=60, description="Look this many days ahead (0: only what's due now).")) -> dict[str, Any]:
    """What needs attention: reminders due now or in the next `days` days (`overdue` when already due), people you're overdue to be in touch with (`keep_in_touch_days`, last interaction), and birthdays and other dates coming up."""
    now = datetime.now(UTC)
    due = svc.reminders.due(until=now + timedelta(days=days), today=today_in(svc.settings.timezone), days=max(days, 1), now=now)
    return {
        "reminders": [_reminder(svc, r) for r in due.reminders],
        "overdue_contacts": [_clean({"contact_id": k.contact_id, "name": k.display_name, "keep_in_touch_days": k.keep_in_touch_days, "last_interaction_at": k.last_interaction_at.isoformat() if k.last_interaction_at else None, "days_overdue": k.days_overdue, "never_in_touch": k.last_interaction_at is None or None}) for k in due.overdue_contacts],
        "upcoming_dates": [_clean({"contact_id": d.contact_id, "name": d.display_name, "kind": d.kind, "label": d.label, "date": d.date.isoformat(), "in_days": d.days_until, "years": d.years}) for d in due.dates],
    }


@write_router.post("/reminders", operation_id="create_reminder", status_code=201, summary="Create a reminder")
def create_reminder(body: AgentReminderRequest, svc: ServicesDep, principal: WritePrincipal) -> dict[str, Any]:
    """Remind the owner to do something, about a person or in general, once or on a schedule. Reminders stay in Weaver (they show in the console and its calendar feed)."""
    contact_id = _contact(svc, body.contact_id).contact_id if body.contact_id else None
    try:
        data = ReminderCreate(message=body.message, due_at=body.due_at, contact_id=contact_id, recurrence=body.recurrence, rrule=body.rrule, recur_from=body.recur_from)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()[0]["msg"]) from exc
    return _reminder(svc, _activity_errors(lambda: svc.reminders.create(data, created_by=_author(svc, principal))))


@write_router.post("/reminders/{reminder_id}/complete", operation_id="complete_reminder", summary="Complete a reminder")
def complete_reminder(reminder_id: str, svc: ServicesDep) -> dict[str, Any]:
    """Mark a reminder done (`reminder_id` from list_due). A repeating one moves to its next date, which the response shows."""
    return _reminder(svc, _activity_errors(lambda: svc.reminders.complete(reminder_id)))


# ---------------------------------------------------------------------- the token itself


@read_router.get("/token", operation_id="get_token", summary="What this token may do")
def get_token(svc: ServicesDep, principal: ReadPrincipal) -> dict[str, Any]:
    """The token's label (what your changes are attributed to) and its scopes: with `write` you can add and edit, not only read."""
    return {"label": _author(svc, principal), "scopes": sorted(principal.scopes), "can_write": "write" in principal.scopes}


# ---------------------------------------------------------------------- the journal


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _entry(view: JournalEntryView) -> dict[str, Any]:
    return _clean({"entry_id": view.entry_id, "at": _iso(view.occurred_at), "text": view.body, "author": view.author, "people": [{"contact_id": c.contact_id, "name": c.display_name} for c in view.contacts], "edited_at": _iso(view.updated_at) if view.updated_at != view.created_at else None})


def _own(author: str, me: str, what: str) -> None:
    if author != me:
        raise HTTPException(status_code=403, detail=f"This {what} was written by {author}, so only the owner can change it. Add a new one instead.")


@read_router.get("/journal", operation_id="list_journal", summary="Read the journal")
def list_journal(
    svc: ServicesDep,
    q: str | None = Query(default=None, max_length=200, description="Every word must appear in the entry or in the name of someone it's about."),
    contact_id: str | None = Query(default=None, description="Only entries about this person (from search_contacts, or `me`)."),
    general: bool = Query(default=False, description="Only entries about nobody in particular."),
    since: datetime | None = Query(default=None, description="Entries about this time or later (ISO 8601)."),
    until: datetime | None = Query(default=None, description="Entries about before this time (ISO 8601)."),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Journal entries and notes, newest first, with who each is about. `total` counts every match."""
    cid = _contact(svc, contact_id).contact_id if contact_id else None
    page = svc.activity.journal(contact_id=cid, general=general, query=q, since=since, until=until, limit=limit, offset=offset)
    return {"total": page.total, "entries": [_entry(e) for e in page.items]}


class JournalEditRequest(Schema):
    text: str | None = Field(default=None, min_length=1, max_length=20000, description="The whole new text (replaces the old).")
    occurred_at: datetime | None = Field(default=None, description="The day it's about (ISO 8601).")
    contact_ids: list[str] | None = Field(default=None, max_length=MAX_CONTACTS, description="Everyone it's about (replaces the list; empty for nobody).")


@write_router.patch("/journal/{entry_id}", operation_id="update_journal_entry", summary="Edit a journal entry", responses={403: {"description": "Someone else wrote it"}})
def update_journal_entry(entry_id: str, body: JournalEditRequest, svc: ServicesDep, principal: WritePrincipal) -> dict[str, Any]:
    """Correct a journal entry or note you wrote (`entry_id` from list_journal or a contact's `timeline`). Entries the owner wrote can't be changed here."""
    _own(_activity_errors(lambda: svc.activity.get_entry(entry_id)).author, _author(svc, principal), "entry")
    changes = {{"text": "body"}.get(k, k): v for k, v in body.model_dump(exclude_none=True).items()}
    return _entry(svc.activity.entry_views([_activity_errors(lambda: svc.activity.update_entry(entry_id, JournalUpdate(**changes)))])[0])


class InteractionEditRequest(Schema):
    kind: InteractionKind | None = None
    title: str | None = Field(default=None, max_length=300)
    summary: str | None = Field(default=None, max_length=4000)
    location: str | None = Field(default=None, max_length=300)
    occurred_at: datetime | None = None
    ends_at: datetime | None = None
    contact_ids: list[str] | None = Field(default=None, min_length=1, max_length=MAX_CONTACTS, description="Everyone who was there (replaces the list).")


@write_router.patch("/interactions/{interaction_id}", operation_id="update_interaction", response_model=Interaction, summary="Edit an interaction", responses={403: {"description": "Someone else logged it"}})
def update_interaction(interaction_id: str, body: InteractionEditRequest, svc: ServicesDep, principal: WritePrincipal) -> Interaction:
    """Correct an interaction you logged (`interaction_id` from list_interactions). Only the fields given change. Ones the owner or a calendar logged can't be changed here."""
    current = _activity_errors(lambda: svc.activity.get_interaction(interaction_id))
    _own(current.logged_by, _author(svc, principal), "interaction")
    return _activity_errors(lambda: svc.activity.update_interaction(interaction_id, InteractionUpdate(**body.model_dump(exclude_none=True))))


# ---------------------------------------------------------------------- the network


def _relationship_errors(fn):
    try:
        return edit_errors(fn)
    except RelationshipError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _connections(svc: ServicesDep, contact: Contact) -> dict[str, Any]:
    view = svc.relationships.view(contact.contact_id)
    return _clean({
        "contact_id": contact.contact_id,
        "name": contact.display_name,
        "relationships": [
            {"name": r.value, "label": r.label, "contact_id": r.linked.contact_id if r.linked else None, "suggested_contact_id": r.suggestion.contact_id if r.suggestion else None}
            for r in view.relationships
        ],
        "named_by": [{"contact_id": r.contact.contact_id, "name": r.contact.display_name, "label": r.label} for r in view.reciprocal],
        "seen_together": svc.agent.seen_together(contact),
    })


@read_router.get("/contacts/{contact_id}/network", operation_id="get_connections", summary="Who someone is connected to")
def get_connections(contact_id: ContactId, svc: ServicesDep) -> dict[str, Any]:
    """The people around one person. `relationships`: what their card says ("spouse", "manager"), with the `contact_id` when it's linked to a contact, or a `suggested_contact_id` when one contact has that name. `named_by`: people whose cards name them. `seen_together`: people they shared logged interactions with, most often first."""
    return _connections(svc, _contact(svc, contact_id))


@read_router.get("/network", operation_id="get_network", summary="The whole network")
def get_network(
    svc: ServicesDep,
    tag: str | None = Query(default=None, description="Only people with this tag, and you."),
    limit: int = Query(default=100, ge=1, le=300, description="At most this many people, best connected first."),
    interactions: bool = Query(default=True, description="Also connect people who shared interactions."),
) -> dict[str, Any]:
    """Everyone who is connected to someone, best connected first, and the connections between them: linked relationships (`label` is what `to` is to `from`) and interactions they shared (`times`)."""
    graph = svc.relationships.graph(tag=tag, limit=limit, include_interactions=interactions)
    names = {n.id: n.name for n in graph.nodes}
    return {
        "people": [_clean({"contact_id": n.id, "name": n.name, "connections": n.degree, "tags": n.tags, "is_you": n.is_self or None}) for n in graph.nodes],
        "connections": [_clean({"from": e.source, "from_name": names[e.source], "to": e.target, "to_name": names[e.target], "label": e.label, "times": e.weight if e.kind == "interaction" else None, "kind": e.kind}) for e in graph.edges],
        "total_people": graph.total_nodes,
        "truncated": graph.truncated,
    }


@write_router.post("/contacts/{contact_id}/relationships", operation_id="add_relationship", status_code=201, summary="Connect two people")
def add_relationship(contact_id: ContactId, body: AddRelationshipRequest, svc: ServicesDep, principal: WritePrincipal) -> dict[str, Any]:
    """Say that `target_id` is this person's `label` (spouse, child, manager, friend…) and link the two. It adds the name to this person's card, which syncs to devices; the other person's page shows the reverse. If the card already has that relationship, it's only linked. Returns this person's connections."""
    contact, target, me = _contact(svc, contact_id), _contact(svc, body.target_id), _author(svc, principal)
    request = AddRelationshipRequest(target_id=target.contact_id, label=body.label)
    _relationship_errors(lambda: svc.relationships.add(contact.contact_id, request, Editor(AGENT_SOURCE, me, actor=me)))
    return _connections(svc, _contact(svc, contact.contact_id))


@write_router.put("/contacts/{contact_id}/relationships/link", operation_id="link_relationship", summary="Link a relationship to a contact")
def link_relationship(contact_id: ContactId, body: LinkRequest, svc: ServicesDep, principal: WritePrincipal) -> dict[str, Any]:
    """Say which contact a relationship already on the card means (`value` and `label` exactly as get_connections shows its `name` and `label`), e.g. to accept a `suggested_contact_id`. The card doesn't change."""
    contact, target = _contact(svc, contact_id), _contact(svc, body.target_id)
    request = LinkRequest(value=body.value, label=body.label, target_id=target.contact_id)
    _relationship_errors(lambda: svc.relationships.link(contact.contact_id, request, _author(svc, principal)))
    return _connections(svc, contact)


@write_router.post("/contacts/{contact_id}/relationships/unlink", operation_id="unlink_relationship", summary="Unlink a relationship")
def unlink_relationship(contact_id: ContactId, body: UnlinkRequest, svc: ServicesDep) -> dict[str, Any]:
    """Undo a wrong link. The relationship's text stays on the card (remove that with `update_contact`)."""
    contact = _contact(svc, contact_id)
    _relationship_errors(lambda: svc.relationships.unlink(contact.contact_id, body))
    return _connections(svc, contact)


# ---------------------------------------------------------------------- contacts: new, archived, history


@write_router.post("/contacts", operation_id="create_contact", status_code=201, summary="Add a contact")
def create_contact(body: ContactDraft, svc: ServicesDep, principal: WritePrincipal) -> dict[str, Any]:
    """Add a new person (search first: they may already be there). It syncs to devices and every connected address book. If they share an email, phone or name with someone, a duplicate review opens for the owner (`possible_duplicate`)."""
    me = _author(svc, principal)
    contact = edit_errors(lambda: svc.edits.create(body, Editor(AGENT_SOURCE, me, actor=me)))
    return {**svc.agent.compact(contact), **({"possible_duplicate": True} if contact.link_state == "needs-review" else {})}


class ArchiveRequest(Schema):
    archived: bool = Field(description="true to archive, false to bring back.")


@write_router.put("/contacts/{contact_id}/archived", operation_id="set_archived", summary="Archive or unarchive a contact")
def set_archived(contact_id: ContactId, body: ArchiveRequest, svc: ServicesDep) -> dict[str, Any]:
    """Archive someone the owner no longer keeps up with, or bring them back. An archived contact leaves the list, upcoming dates, keep in touch and reminders; it stays on devices and can still be found."""
    contact = _contact(svc, contact_id)
    if bool(contact.archived_at) != body.archived:
        svc.store.set_archived(contact.contact_id, datetime.now(UTC) if body.archived else None)
    return svc.agent.compact(_contact(svc, contact.contact_id))


@read_router.get("/contacts/{contact_id}/history", operation_id="get_history", summary="How a contact changed")
def get_history(contact_id: ContactId, svc: ServicesDep, limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
    """Changes to the contact card, newest first: when, by whom (`you` is the owner), and each value before and after. `version_id` is what `restore_version` takes."""
    contact = _contact(svc, contact_id)
    versions = svc.history.versions(contact.contact_id)
    return {"total": len(versions), "versions": [_clean({"version_id": v.version_id, "at": _iso(v.recorded_at), "action": v.action, "by": v.origin, "actor": v.actor, "source": v.source, "note": v.note, "current": v.current or None, "changes": [c.model_dump() for c in v.changes]}) for v in versions[:limit]]}


@write_router.post("/contacts/{contact_id}/history/{version_id}/restore", operation_id="restore_version", summary="Put a contact back as it was")
def restore_version(contact_id: ContactId, version_id: int, svc: ServicesDep, principal: WritePrincipal) -> dict[str, Any]:
    """Put the card back as it was at `version_id` (from get_history), e.g. to undo a bad edit. It syncs out like any edit and is a new version itself, so it can be undone too."""
    contact, me = _contact(svc, contact_id), _author(svc, principal)
    return svc.agent.compact(edit_errors(lambda: svc.edits.restore_version(contact.contact_id, version_id, Editor(AGENT_SOURCE, me, actor=me))))


# ---------------------------------------------------------------------- reminders and keep in touch


@read_router.get("/reminders", operation_id="list_reminders", summary="List reminders")
def list_reminders(
    svc: ServicesDep,
    state: Literal["open", "done", "all"] = Query(default="open", description="`open`: still to do, soonest first. `done`: finished."),
    contact_id: str | None = Query(default=None, description="Only reminders about this person."),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[dict[str, Any]]:
    """Every reminder, however far ahead (list_due shows only the next days)."""
    cid = _contact(svc, contact_id).contact_id if contact_id else None
    return [_reminder(svc, r) for r in svc.reminders.views(svc.reminders.list(state=state, contact_id=cid, limit=limit))]


class ReminderEditRequest(Schema):
    message: str | None = Field(default=None, min_length=1, max_length=500)
    due_at: datetime | None = Field(default=None, description="A new date (ISO 8601); a repeating reminder counts on from it.")
    recurrence: Recurrence | None = None
    rrule: str | None = Field(default=None, max_length=300)
    recur_from: RecurFrom | None = None


@write_router.patch("/reminders/{reminder_id}", operation_id="update_reminder", summary="Edit a reminder")
def update_reminder(reminder_id: str, body: ReminderEditRequest, svc: ServicesDep) -> dict[str, Any]:
    """Change a reminder's words, date or repeat. Only the fields given change. To put it off once, use `snooze_reminder`."""
    try:
        patch = ReminderUpdate(**body.model_dump(exclude_none=True))
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()[0]["msg"]) from exc
    return _reminder(svc, _activity_errors(lambda: svc.reminders.update(reminder_id, patch)))


class SnoozeReminderRequest(Schema):
    until: datetime = Field(description="When to bring it back (ISO 8601, with a time zone).")


@write_router.post("/reminders/{reminder_id}/snooze", operation_id="snooze_reminder", summary="Snooze a reminder")
def snooze_reminder(reminder_id: str, body: SnoozeReminderRequest, svc: ServicesDep) -> dict[str, Any]:
    """Put a reminder off until a time. A repeating one keeps its schedule."""
    return _reminder(svc, _activity_errors(lambda: svc.reminders.snooze(reminder_id, body.until)))


class KeepInTouchEdit(Schema):
    days: int | None = Field(ge=1, le=MAX_KEEP_IN_TOUCH_DAYS, description="Be in touch at least every this many days; null turns it off.")


@write_router.put("/contacts/{contact_id}/keep-in-touch", operation_id="set_keep_in_touch", summary="Set how often to be in touch")
def set_keep_in_touch(contact_id: ContactId, body: KeepInTouchEdit, svc: ServicesDep) -> dict[str, Any]:
    """How often the owner wants to be in touch with someone. When it's been longer, they show up in list_due; logging an interaction resets it."""
    contact = _contact(svc, contact_id)
    k = _activity_errors(lambda: svc.reminders.set_keep_in_touch(contact.contact_id, body.days))
    return _clean({"contact_id": k.contact_id, "name": k.display_name, "keep_in_touch_days": k.keep_in_touch_days, "last_interaction_at": _iso(k.last_interaction_at), "due_at": _iso(k.due_at), "overdue": k.overdue or None})


@read_router.get("/openapi.json", include_in_schema=False)
def agent_openapi(request: Request, _: ReadPrincipal) -> dict[str, Any]:
    """An OpenAPI document with only the agent operations, ready to hand to a tool-using model."""
    routes = [r for r in (*read_router.routes, *write_router.routes) if getattr(r, "include_in_schema", False)]
    return get_openapi(
        title="Weaver contacts (agent API)",
        version="1",
        description="Search, read, add and edit the people in Weaver, see how they are connected, log interactions, keep a journal, and manage reminders. Authenticate with `Authorization: Bearer <token>`.",
        routes=routes,
        servers=[{"url": str(request.base_url).rstrip("/")}],
    )
