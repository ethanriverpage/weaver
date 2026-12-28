"""Interactions, the journal and the contact timeline."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Iterable
from datetime import UTC, datetime

from app.core.activity_store import ActivityStore
from app.core.storage import ContactStore
from app.schemas.activity import (
    ContactRef,
    Interaction,
    InteractionCreate,
    InteractionUpdate,
    InteractionView,
    JournalCreate,
    JournalEntry,
    JournalEntryView,
    JournalPage,
    JournalUpdate,
    RevisionRef,
    TimelineItem,
    TimelinePage,
)
from app.schemas.api import MergeEventView
from app.schemas.contact import Contact, MergeEvent

TIMELINE_ORDER = {"interaction": 0, "journal": 1, "conflict": 2, "merge": 3, "revision": 4}


class ActivityError(ValueError):
    """The request can't be applied as given (422)."""


class ActivityNotFound(LookupError):
    """No such interaction, entry or contact (404)."""


def merge_view(event: MergeEvent) -> MergeEventView:
    """A merge event without its snapshots: the names of the contacts folded in instead."""
    names = {snap.get("contact_id"): snap.get("display_name") for snap in event.snapshots}
    return MergeEventView(**event.model_dump(exclude={"snapshots", "links"}), loser_names=[names.get(loser) or "Untitled contact" for loser in event.loser_ids])


class ActivityService:
    def __init__(self, store: ContactStore) -> None:
        self.store = store
        self.activity = ActivityStore(store)

    # ------------------------------------------------------------------ contacts

    def resolve(self, contact_id: str) -> Contact | None:
        """The contact behind an id now: a merged id leads to the contact it was merged into, and
        `me` is the self contact."""
        if contact_id == "me":
            contact_id = self.store.self_contact_id() or ""
        contact = self.store.get(contact_id)
        seen: set[str] = set()
        while contact is not None and contact.retention_state == "merged" and contact.merged_into and contact.contact_id not in seen:
            seen.add(contact.contact_id)
            contact = self.store.get(contact.merged_into)
        return contact

    def _people(self, contact_ids: Iterable[str], *, keep: Iterable[str] = ()) -> list[str]:
        """Active contacts for these ids (merged ids followed), in order, once each. Ids in `keep`
        (already linked) stay even if the contact has since been deleted."""
        kept = set(keep)
        result: list[str] = []
        for cid in contact_ids:
            if cid in kept:
                result.append(cid)
                continue
            contact = self.resolve(cid)
            if contact is None or contact.retention_state != "active":
                raise ActivityError(f"No contact {cid} (it may have been deleted)")
            result.append(contact.contact_id)
        return list(dict.fromkeys(result))

    def _refs(self, contact_ids: Iterable[str]) -> dict[str, ContactRef]:
        found = self.store.get_many(contact_ids, children=False)
        return {cid: ContactRef(contact_id=cid, display_name=c.display_name, retention_state=c.retention_state) for cid, c in found.items()}

    def interaction_views(self, items: list[Interaction]) -> list[InteractionView]:
        refs = self._refs(cid for i in items for cid in i.contact_ids)
        return [InteractionView(**i.model_dump(), contacts=[refs[cid] for cid in i.contact_ids if cid in refs]) for i in items]

    def entry_views(self, entries: list[JournalEntry]) -> list[JournalEntryView]:
        refs = self._refs(cid for e in entries for cid in e.contact_ids)
        return [JournalEntryView(**e.model_dump(), contacts=[refs[cid] for cid in e.contact_ids if cid in refs]) for e in entries]

    # ------------------------------------------------------------------ interactions

    def log_interaction(self, data: InteractionCreate, *, logged_by: str, source: str, contact_ids: Iterable[str] = ()) -> Interaction:
        people = self._people([*contact_ids, *data.contact_ids])
        if not people:
            raise ActivityError("An interaction needs at least one contact")
        interaction = Interaction(
            kind=data.kind,
            title=_clean(data.title),
            summary=(data.summary or "").strip(),
            location=_clean(data.location),
            occurred_at=data.occurred_at or datetime.now(UTC),
            ends_at=data.ends_at,
            logged_by=logged_by,
            source=source,
            contact_ids=people,
        )
        return self.activity.save_interaction(interaction)

    def get_interaction(self, interaction_id: str) -> Interaction:
        interaction = self.activity.get_interaction(interaction_id)
        if interaction is None:
            raise ActivityNotFound(f"No interaction {interaction_id}")
        return interaction

    def update_interaction(self, interaction_id: str, patch: InteractionUpdate) -> Interaction:
        current = self.get_interaction(interaction_id)
        changes = patch.model_dump(include=patch.model_fields_set)
        if "kind" in changes and changes["kind"] is None:
            raise ActivityError("kind can't be empty")
        if "occurred_at" in changes and changes["occurred_at"] is None:
            raise ActivityError("occurred_at can't be empty")
        for key in ("title", "location"):
            if key in changes:
                changes[key] = _clean(changes[key])
        if "summary" in changes:
            changes["summary"] = (changes["summary"] or "").strip()
        if "contact_ids" in changes:
            changes["contact_ids"] = self._people(changes["contact_ids"], keep=current.contact_ids)
        updated = current.model_copy(update=changes)
        if not updated.title and not updated.summary:
            raise ActivityError("Give a title or a summary")
        if updated.ends_at and updated.ends_at < updated.occurred_at:
            raise ActivityError("ends_at is before occurred_at")
        return self.activity.save_interaction(updated, previous_contact_ids=current.contact_ids)

    def delete_interaction(self, interaction_id: str) -> Interaction:
        interaction = self.get_interaction(interaction_id)
        self.activity.delete_interaction(interaction)
        return interaction

    # ------------------------------------------------------------------ journal

    def add_entry(self, data: JournalCreate, *, author: str, contact_ids: Iterable[str] = ()) -> JournalEntry:
        now = datetime.now(UTC)
        entry = JournalEntry(body=data.body.strip(), occurred_at=data.occurred_at or now, created_at=now, updated_at=now, author=author, contact_ids=self._people([*contact_ids, *data.contact_ids]))
        if not entry.body:
            raise ActivityError("The entry is empty")
        return self.activity.save_entry(entry)

    def get_entry(self, entry_id: str) -> JournalEntry:
        entry = self.activity.get_entry(entry_id)
        if entry is None:
            raise ActivityNotFound(f"No journal entry {entry_id}")
        return entry

    def update_entry(self, entry_id: str, patch: JournalUpdate) -> JournalEntry:
        current = self.get_entry(entry_id)
        changes = patch.model_dump(include=patch.model_fields_set)
        if "body" in changes:
            if not (changes["body"] or "").strip():
                raise ActivityError("The entry is empty")
            changes["body"] = changes["body"].strip()
        if "occurred_at" in changes and changes["occurred_at"] is None:
            raise ActivityError("occurred_at can't be empty")
        if "contact_ids" in changes:
            changes["contact_ids"] = self._people(changes["contact_ids"] or [], keep=current.contact_ids)
        updated = current.model_copy(update={**changes, "updated_at": datetime.now(UTC)})
        return self.activity.save_entry(updated, previous_contact_ids=current.contact_ids)

    def delete_entry(self, entry_id: str) -> JournalEntry:
        entry = self.get_entry(entry_id)
        self.activity.delete_entry(entry)
        return entry

    def journal(self, *, contact_id: str | None = None, general: bool = False, query: str | None = None, since: datetime | None = None, until: datetime | None = None, limit: int = 50, offset: int = 0) -> JournalPage:
        entries, total = self.activity.list_entries(contact_id=contact_id, general=general, query=query, since=since, until=until, limit=limit, offset=offset)
        return JournalPage(items=self.entry_views(entries), total=total)

    # ------------------------------------------------------------------ timeline

    def timeline_items(self, contact: Contact) -> list[TimelineItem]:
        """Everything that happened with or to the contact, newest first."""
        cid = contact.contact_id
        items = [TimelineItem(type="interaction", at=i.occurred_at, id=i.interaction_id, interaction=i) for i in self.interaction_views(self.activity.list_interactions(contact_id=cid))]
        entries, _ = self.activity.list_entries(contact_id=cid)
        items += [TimelineItem(type="journal", at=e.occurred_at, id=e.entry_id, journal=e) for e in self.entry_views(entries)]
        items += [TimelineItem(type="merge", at=event.merged_at, id=event.merge_event_id, merge=merge_view(event)) for event in self.store.list_merge_events(cid)]
        for record in contact.source_records:
            for row in self.store.list_revisions(record.source, record.source_record_id):
                revision = RevisionRef(**{k: row[k] for k in RevisionRef.model_fields})
                items.append(TimelineItem(type="revision", at=revision.first_seen_at, id=f"{revision.source}:{revision.source_record_id}:{revision.content_hash}", revision=revision))
        items += [TimelineItem(type="conflict", at=c.resolved_at, id=c.conflict_id, conflict=c) for c in contact.conflicts if c.status != "open" and c.resolved_at]
        return sorted(items, key=_sort_key, reverse=True)

    def timeline(self, contact_id: str, *, cursor: str | None = None, limit: int = 50) -> TimelinePage:
        contact = self.store.get(contact_id)
        if contact is None:
            raise ActivityNotFound(f"No contact {contact_id}")
        items = self.timeline_items(contact)
        if cursor:
            after = _decode_cursor(cursor)
            items = [item for item in items if _sort_key(item) < after]
        page = items[:limit]
        return TimelinePage(items=page, next_cursor=_encode_cursor(page[-1]) if len(items) > limit else None)


def _clean(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


def _sort_key(item: TimelineItem) -> tuple[datetime, int, str]:
    # Same instant: interactions above journal entries above bookkeeping (reverse order).
    return (item.at.astimezone(UTC), -TIMELINE_ORDER[item.type], item.id)


def _encode_cursor(item: TimelineItem) -> str:
    at, order, item_id = _sort_key(item)
    return base64.urlsafe_b64encode(json.dumps([at.isoformat(), order, item_id]).encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, int, str]:
    try:
        at, order, item_id = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        return (datetime.fromisoformat(at), int(order), str(item_id))
    except (ValueError, TypeError, binascii.Error) as exc:
        raise ActivityError("Bad cursor") from exc
