"""Interactions, journal entries and the contact timeline.

These live in their own tables, not in the contact JSON, and stay in Weaver: they are never
exported to devices, vCards, Outlook or Google.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from app.schemas.api import MergeEventView
from app.schemas.base import Schema
from app.schemas.contact import Conflict

InteractionKind = Literal["call", "email", "meeting", "message", "activity", "other"]
MAX_TEXT = 4000
MAX_BODY = 20000
MAX_CONTACTS = 50


class Interaction(Schema):
    """Something that happened with one or more people (a call, a meeting, a hike together)."""

    interaction_id: str = Field(default_factory=lambda: str(uuid4()))
    kind: InteractionKind = "other"
    title: str | None = None
    summary: str = ""
    location: str | None = None
    occurred_at: datetime
    ends_at: datetime | None = None
    logged_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    logged_by: str
    # "manual" (the console), "agent" (the agent API), later a calendar connector.
    source: str = "manual"
    # The connector's id for the event, so a calendar re-sync doesn't log it twice.
    external_id: str | None = None
    contact_ids: list[str] = Field(default_factory=list)


class _InteractionFields(Schema):
    kind: InteractionKind | None = None
    title: str | None = Field(default=None, max_length=300)
    summary: str | None = Field(default=None, max_length=MAX_TEXT)
    location: str | None = Field(default=None, max_length=300)
    occurred_at: datetime | None = None
    ends_at: datetime | None = None


class InteractionCreate(_InteractionFields):
    kind: InteractionKind = "other"
    occurred_at: datetime | None = Field(default=None, description="When it happened. Default: now.")
    contact_ids: list[str] = Field(default_factory=list, max_length=MAX_CONTACTS, description="The people involved. On `POST /contacts/{id}/interactions` these are added to that contact.")

    @model_validator(mode="after")
    def _check(self) -> InteractionCreate:
        if not (self.title or "").strip() and not (self.summary or "").strip():
            raise ValueError("Give a title or a summary")
        if self.ends_at and self.occurred_at and self.ends_at < self.occurred_at:
            raise ValueError("ends_at is before occurred_at")
        return self


class InteractionUpdate(_InteractionFields):
    """Only the fields given change; `null` clears title, location or ends_at."""

    contact_ids: list[str] | None = Field(default=None, min_length=1, max_length=MAX_CONTACTS, description="Replaces the people involved (at least one).")


class JournalEntry(Schema):
    """A dated note kept in Weaver: about one person, several, or none."""

    entry_id: str = Field(default_factory=lambda: str(uuid4()))
    body: str  # Markdown
    occurred_at: datetime
    created_at: datetime
    updated_at: datetime
    author: str
    contact_ids: list[str] = Field(default_factory=list)


class JournalCreate(Schema):
    body: str = Field(min_length=1, max_length=MAX_BODY, description="Markdown.")
    occurred_at: datetime | None = Field(default=None, description="The day it's about. Default: now.")
    contact_ids: list[str] = Field(default_factory=list, max_length=MAX_CONTACTS, description="The people it's about; none for a general entry.")


class JournalUpdate(Schema):
    body: str | None = Field(default=None, min_length=1, max_length=MAX_BODY)
    occurred_at: datetime | None = None
    contact_ids: list[str] | None = Field(default=None, max_length=MAX_CONTACTS)


class ContactRef(Schema):
    contact_id: str
    display_name: str | None = None
    retention_state: str = "active"


class InteractionView(Interaction):
    contacts: list[ContactRef] = Field(default_factory=list)


class JournalEntryView(JournalEntry):
    contacts: list[ContactRef] = Field(default_factory=list)


class JournalPage(Schema):
    items: list[JournalEntryView]
    total: int


class RevisionRef(Schema):
    """A new version a source sent (its payload is on the contact's Sources tab)."""

    source: str
    source_record_id: str
    content_hash: str
    first_seen_at: datetime
    last_seen_at: datetime


TimelineType = Literal["interaction", "journal", "merge", "revision", "conflict"]


class TimelineItem(Schema):
    """One event in a contact's history. Exactly one of the payload fields is set, by `type`."""

    type: TimelineType
    at: datetime
    id: str
    interaction: InteractionView | None = None
    journal: JournalEntryView | None = None
    merge: MergeEventView | None = None
    revision: RevisionRef | None = None
    conflict: Conflict | None = None


class TimelinePage(Schema):
    items: list[TimelineItem]
    next_cursor: str | None = None
