"""Idempotent, provenance-aware ingestion of source records into canonical contacts.

Every importer (vCard, Google CSV, Microsoft Graph) parses a source record into a *fragment*: a
Contact holding only that record's values, with provenance on every list item and a
`field_provenance` entry for every scalar it sets. `IngestService.ingest` then:

1. looks the record up by `(source, source_record_id)`. An unchanged payload (same SHA-256 as the
   latest revision) is a no-op.
2. creates a contact for a new record. If it shares a normalized email or phone with existing
   contacts, it is flagged `needs-review` and a merge review is opened; it is never merged
   automatically.
3. otherwise applies the fragment to the existing contact:
   - list values owned by this record are replaced, and everyone else's are kept; a value two
     sources share is stored once, owned by both (see app/services/values.py)
   - scalars owned by this record are overwritten (or cleared if the record dropped them); a
     changed scalar that another source or a manual edit owns becomes a conflict
   - raw lines and the source record itself are replaced; the old payload stays in revisions
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.core.change_context import changing
from app.core.identifiers import identifiers_from_canonical
from app.core.names import companies_agree, full_name_key
from app.core.storage import ContactStore
from app.schemas.contact import Conflict, Contact, Provenance, ReviewQueueItem, SourceRecord, Suppression, Tombstone
from app.schemas.imports import ImportItem
from app.services.reviews import ReviewQueueService
from app.services.values import reapply, release, value_key

LIST_FIELDS = ("emails", "phones", "addresses", "urls", "relationships", "events", "notes", "photos", "social_profiles", "im_handles", "custom_fields", "past_organizations")
SCALAR_FIELDS = (
    "display_name",
    "name.prefix",
    "name.first",
    "name.middle",
    "name.last",
    "name.suffix",
    "name.phonetic_first",
    "name.phonetic_middle",
    "name.phonetic_last",
    "organization.company",
    "organization.department",
    "organization.title",
    "nickname",
    "kind",
    "pronouns",
    "addressing_grammar",
    "gender",
    "deceased",
    "how_we_met",
    "food_preferences",
)
SCALAR_DEFAULTS: dict[str, Any] = {"kind": "individual", "deceased": False}
BOOL_FIELDS = ("deceased",)


def get_path(contact: Contact, path: str) -> Any:
    target: Any = contact
    for part in path.split("."):
        target = getattr(target, part)
    return target


def set_path(contact: Contact, path: str, value: Any) -> None:
    *parents, leaf = path.split(".")
    target: Any = contact
    for part in parents:
        target = getattr(target, part)
    setattr(target, leaf, value)


def content_hash(raw_payload: str) -> str:
    return hashlib.sha256(raw_payload.encode()).hexdigest()


class FragmentBuilder:
    """Helps importers build a fragment with consistent provenance."""

    def __init__(self, source: str, source_record_id: str, imported_at: datetime) -> None:
        self.source = source
        self.source_record_id = source_record_id
        self.imported_at = imported_at
        self.contact = Contact(created_at=imported_at, updated_at=imported_at)

    def prov(self, source_field: str, label_field: str | None = None) -> Provenance:
        return Provenance(source=self.source, source_record_id=self.source_record_id, source_field=source_field, imported_at=self.imported_at, label_field=label_field)

    def set(self, path: str, value: Any, source_field: str) -> None:
        """Set a scalar and record that this record owns it. Empty values are ignored."""
        if value is None or value == "" or value == {}:
            return
        set_path(self.contact, path, value)
        self.contact.field_provenance[path] = self.prov(source_field)


@dataclass(slots=True)
class ParsedRecord:
    source: str
    source_record_id: str
    raw_payload: str
    fragment: Contact
    record: SourceRecord


class IngestService:
    def __init__(self, store: ContactStore, reviews: ReviewQueueService) -> None:
        self.store = store
        self.reviews = reviews

    def ingest(self, parsed: ParsedRecord, *, index: int = 0) -> ImportItem:
        with changing(source=parsed.source):
            return self._ingest(parsed, index=index)

    def _ingest(self, parsed: ParsedRecord, *, index: int) -> ImportItem:
        now = datetime.now(UTC)
        digest = content_hash(parsed.raw_payload)
        base = {"index": index, "source": parsed.source, "source_record_id": parsed.source_record_id}
        contact_id = self.store.find_contact_id_by_source(parsed.source, parsed.source_record_id)

        if contact_id is not None:
            if self.store.latest_revision_hash(parsed.source, parsed.source_record_id) == digest:
                return ImportItem(**base, action="unchanged", contact_id=contact_id, display_name=parsed.fragment.display_name)
            existing = self.store.get(contact_id)
            assert existing is not None
            opened = apply_record(existing, parsed, now, region=self.store.default_region)
            self.store.record_revision(parsed.source, parsed.source_record_id, digest, parsed.raw_payload, now)
            self.store.upsert(existing)
            return ImportItem(**base, action="updated", contact_id=existing.contact_id, display_name=existing.display_name, conflicts_opened=len(opened))

        contact = parsed.fragment
        contact.created_at = contact.updated_at = now
        contact.source_records = [parsed.record]
        matches = self.store.find_contacts_sharing_identifiers(identifiers_from_canonical(contact.model_dump(mode="json"), self.store.default_region))
        name_matches = [] if matches else same_name_elsewhere(self.store, contact, parsed.source)
        fuller = None if matches or name_matches else fuller_namesake(self.store, contact, self.store.find_same_name(contact, first_name_alone=True))
        if matches or name_matches or fuller:
            contact.link_state = "needs-review"
        self.store.record_revision(parsed.source, parsed.source_record_id, digest, parsed.raw_payload, now)
        self.store.upsert(contact)
        review_id = None
        if matches:
            shared = sorted({value for pairs in matches.values() for _, value in pairs})
            review = self.reviews.enqueue(
                review_type="merge",
                reason=f"Possible duplicate: {contact.display_name or 'new contact'} shares {', '.join(shared)} with {len(matches)} existing contact(s)",
                related_contact_ids=[contact.contact_id, *matches],
                payload={"new_contact_id": contact.contact_id, "source": parsed.source, "source_record_id": parsed.source_record_id, "candidates": [{"contact_id": cid, "shared": [{"kind": k, "value": v} for k, v in pairs]} for cid, pairs in matches.items()]},
            )
            review_id = review.review_id
        elif name_matches:
            review_id = open_name_review(self.reviews, contact, name_matches, parsed.source, parsed.source_record_id).review_id
        elif fuller:
            review_id = open_empty_review(self.reviews, contact, fuller, parsed.source, parsed.source_record_id).review_id
        return ImportItem(**base, action="created", contact_id=contact.contact_id, display_name=contact.display_name, match_review_id=review_id)

    def tombstone_missing(self, source: str, seen_record_ids: set[str], *, label: str | None, start_index: int) -> list[ImportItem]:
        """For a full snapshot import: records of `source` that weren't in it are tombstoned, never deleted."""
        items: list[ImportItem] = []
        for contact_id, record_id in sorted(key for key in self.store.list_source_keys(source) if key[1] not in seen_record_ids):
            item = self.tombstone_record(source, record_id, reason=f"{source} record {record_id} was missing from a full import", index=start_index + len(items), payload={"import_label": label}, contact_id=contact_id)
            if item is not None:
                items.append(item)
        return items

    def tombstone_record(self, source: str, record_id: str, *, reason: str, index: int = 0, payload: dict | None = None, sync_run_id: str | None = None, contact_id: str | None = None) -> ImportItem | None:
        """The source deleted this record: tombstone it and open a review (never a delete). None if
        the record isn't known or is already tombstoned."""
        contact_id = contact_id or self.store.find_contact_id_by_source(source, record_id)
        contact = self.store.get(contact_id) if contact_id else None
        if contact is None or any(t.source == source and t.source_record_id == record_id for t in contact.tombstones):
            return None
        self.store.mark_tombstone(contact.contact_id, Tombstone(source=source, source_record_id=record_id, source_deleted_at=datetime.now(UTC), source_deleted_by_sync_run=sync_run_id, weaver_retention_state="tombstoned"))
        self.reviews.enqueue(review_type="tombstone", reason=reason, related_contact_ids=[contact.contact_id], related_sync_run_id=sync_run_id, payload={"source": source, "source_record_id": record_id, **(payload or {})})
        return ImportItem(index=index, action="tombstoned", source=source, source_record_id=record_id, contact_id=contact.contact_id, display_name=contact.display_name)


def apply_record(existing: Contact, parsed: ParsedRecord, now: datetime, *, region: str = "US") -> list[Conflict]:
    """Merge a re-imported record into its contact (see module docstring). Returns new conflicts."""
    source, record_id, fragment = parsed.source, parsed.source_record_id, parsed.fragment
    # Contacts created before field-level provenance existed: if this is their only record, they own everything.
    sole_record = all(r.source == source and r.source_record_id == record_id for r in existing.source_records)

    def owned(prov: Provenance | None) -> bool:
        if prov is None:
            return sole_record
        return prov.source == source and prov.source_record_id == record_id

    # Values edited or removed by hand while this record still has them: keep them out.
    mine = [s for s in existing.suppressed if (s.source, s.source_record_id) == (source, record_id)]
    dropped: list[Suppression] = []  # the record no longer says it, so it no longer needs holding back

    for name in LIST_FIELDS:
        incoming = list(getattr(fragment, name))
        blocked = {s.value: s for s in mine if s.field == name}
        if blocked:
            keys = [list_key(name, item, region) for item in incoming]
            dropped += [s for key, s in blocked.items() if key not in keys]
            incoming = [item for item, key in zip(incoming, keys, strict=True) if key not in blocked]
        setattr(existing, name, reapply(name, getattr(existing, name), incoming, owned, region))

    existing.raw_fields = [f for f in existing.raw_fields if not ((f.source, f.source_record_id) == (source, record_id) or (f.source is None and sole_record))] + list(fragment.raw_fields)
    blocked_tags = {s.value: s for s in mine if s.field == "tags"}
    record_tags = {t.casefold() for t in fragment.tags}
    dropped += [s for key, s in blocked_tags.items() if key not in record_tags]
    existing.tags = list(dict.fromkeys([*existing.tags, *(t for t in fragment.tags if t.casefold() not in blocked_tags)]))
    existing.source_records = [r for r in existing.source_records if (r.source, r.source_record_id) != (source, record_id)] + [parsed.record]
    # The record is present again, so it is no longer deleted at the source.
    kept = [t for t in existing.tombstones if not (t.source == source and t.source_record_id == record_id)]
    if existing.retention_state == "deleted" and len(kept) < len(existing.tombstones):
        existing.retention_state = "active"  # deleted because the source had deleted it, and now it's back there
    existing.tombstones = kept

    opened: list[Conflict] = []
    for path in SCALAR_FIELDS:
        current = get_path(existing, path)
        owner = existing.field_provenance.get(path)
        in_record = path in fragment.field_provenance
        incoming = get_path(fragment, path) if in_record else SCALAR_DEFAULTS.get(path)
        owns = owned(owner)
        held = None if owns else next((s for s in mine if s.field == path), None)
        if held is not None and (incoming == current or not in_record or _conflict_value(incoming) != held.value):
            dropped.append(held)  # the source changed or dropped what you replaced: stop holding it back
        elif held is not None:
            continue  # the source still has the value you replaced or cleared: yours stands
        if incoming == current:
            if in_record and (owner is None or owns):
                existing.field_provenance[path] = fragment.field_provenance[path]
            continue
        if not in_record and not owns:
            continue  # this record never set the field; someone else's value stands
        if held is None and (owns or current is None or current == SCALAR_DEFAULTS.get(path)):
            set_path(existing, path, incoming)
            if in_record:
                existing.field_provenance[path] = fragment.field_provenance[path]
            else:
                existing.field_provenance.pop(path, None)
            continue
        values = [_conflict_value(current), _conflict_value(incoming)]
        # The same disagreement again: whether still open or already decided, don't reopen it.
        if any(c.field == path and c.values == values for c in existing.conflicts):
            continue
        conflict = Conflict(field=path, values=values, value_sources=[owner, fragment.field_provenance.get(path)], reason=f"{source} record {record_id} changed a value set by {_set_by(owner)}", winner_source=owner.source if owner else None)
        existing.conflicts.append(conflict)
        opened.append(conflict)

    if dropped:
        existing.suppressed = [s for s in existing.suppressed if not any(s is d for d in dropped)]
    existing.updated_at = now
    return opened


def _set_by(owner: Provenance | None) -> str:
    """Who set the current value, in words, for a conflict's reason."""
    if owner is None or owner.source == MANUAL_SOURCE:
        return "a manual edit in Weaver"
    if owner.source == "agent":
        return f"an agent ({owner.source_record_id})"
    return f"{owner.source} record {owner.source_record_id}"


def list_key(field: str, item: Any, region: str = "US") -> str:
    """A list value's identity as stored in a Suppression."""
    return json.dumps(list(value_key(field, item, region)))


def forget_suppressions(contact: Contact, source: str, record_id: str) -> None:
    """A record became a mirror (Weaver wrote to it, or it's merged three ways): its last-seen
    payload is the base from now on, so suppressions for it are no longer needed."""
    contact.suppressed = [s for s in contact.suppressed if (s.source, s.source_record_id) != (source, record_id)]


MANUAL_SOURCE = "manual"
DICT_FIELDS = ("pronouns", "addressing_grammar")


def detach_record(contact: Contact, source: str, record_id: str) -> Contact:
    """Remove one source record and every value it owns from a contact (an approved deletion of a
    record when the contact still has other sources). Values owned by others are untouched."""

    def owned(prov: Provenance | None) -> bool:
        return prov is not None and prov.source == source and prov.source_record_id == record_id

    for name in LIST_FIELDS:
        setattr(contact, name, release(getattr(contact, name), owned))  # shared values pass to their next owner
    for path in SCALAR_FIELDS:
        if owned(contact.field_provenance.get(path)):
            set_path(contact, path, SCALAR_DEFAULTS.get(path))
            contact.field_provenance.pop(path)
    contact.raw_fields = [f for f in contact.raw_fields if (f.source, f.source_record_id) != (source, record_id)]
    contact.source_records = [r for r in contact.source_records if (r.source, r.source_record_id) != (source, record_id)]
    forget_suppressions(contact, source, record_id)
    return contact


def parse_scalar(path: str, text: str) -> Any:
    """A conflict value (always a string) back to the field's type."""
    if path in DICT_FIELDS:
        return json.loads(text) if text else None
    if path in BOOL_FIELDS:
        return text.strip().lower() in ("true", "1", "yes")
    return text or SCALAR_DEFAULTS.get(path)


def mark_manual_edits(previous: Contact | None, updated: Contact, now: datetime) -> Contact:
    """Record scalars changed through the API/console as manual edits, so later imports raise a
    conflict instead of silently overwriting them. List items carry their own provenance."""
    if previous is None:
        return updated
    for path in SCALAR_FIELDS:
        if get_path(updated, path) != get_path(previous, path):
            updated.field_provenance[path] = Provenance(source=MANUAL_SOURCE, source_record_id=updated.contact_id, source_field=path, imported_at=now)
    return updated


def _conflict_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict | list):
        return json.dumps(value, sort_keys=True)
    return str(value)


# ---------------------------------------------------------------------- same-name duplicates


def is_stub(contact: Contact) -> bool:
    """Whether the contact holds nothing but a name and perhaps a company (tags aside): no way to reach the
    person and nothing about them. Needs its child rows loaded."""
    if any(getattr(contact, name) for name in LIST_FIELDS):
        return False
    if any(get_path(contact, path) not in (None, "", {}, SCALAR_DEFAULTS.get(path)) for path in SCALAR_FIELDS if path not in ("display_name", "organization.company") and not path.startswith("name.")):
        return False
    return not any(set(r.metadata.get("raw_only") or ()) - {"fileAs"} for r in contact.source_records)  # Outlook fields Weaver keeps but doesn't show


def fuller_namesake(store: ContactStore, contact: Contact, namesakes: list[Contact]) -> Contact | None:
    """The one other contact with this name, if exactly one of the two is a stub ("Nene" with no details
    beside "Nene" with a number) and their companies don't differ. With several namesakes it's anyone's guess, so none."""
    if len(namesakes) != 1:
        return None
    other = store.get(namesakes[0].contact_id)
    if other is None or other.archived_at or contact.archived_at or is_stub(other) == is_stub(contact) or not companies_agree([other, contact]):
        return None
    return other


def same_name_elsewhere(store: ContactStore, contact: Contact, source: str) -> list[Contact]:
    """Contacts with the same first and last name that came from a *different* source. A name is
    weak evidence, so two same-named contacts from one source (two people in iCloud) aren't flagged,
    and neither is a first name alone."""
    if full_name_key(contact) is None:
        return []
    found = store.find_same_name(contact)
    sources = store.sources_of([c.contact_id for c in found])
    return [c for c in found if sources.get(c.contact_id) and source not in sources[c.contact_id]]


def open_name_review(reviews: ReviewQueueService, contact: Contact, matches: list[Contact], source: str | None, source_record_id: str | None) -> ReviewQueueItem:
    """A duplicate review on name alone (payload match="name"), so bulk merge can apply its stricter rule."""
    return reviews.enqueue(
        review_type="merge",
        reason=f"Possible duplicate: {contact.display_name or 'new contact'} has the same name as {len(matches)} contact(s) from another source (no shared phone or email)",
        related_contact_ids=[contact.contact_id, *[c.contact_id for c in matches]],
        payload={"new_contact_id": contact.contact_id, "source": source, "source_record_id": source_record_id, "match": "name", "candidates": [{"contact_id": c.contact_id, "shared": [], "name_match": True} for c in matches]},
    )


def open_empty_review(reviews: ReviewQueueService, contact: Contact, other: Contact, source: str | None, source_record_id: str | None) -> ReviewQueueItem:
    """A duplicate review for a stub beside its fuller namesake (payload match="empty")."""
    return reviews.enqueue(
        review_type="merge",
        reason=f"Possible duplicate: there are two contacts named {contact.display_name}, and one has no phone, email or other details",
        related_contact_ids=[contact.contact_id, other.contact_id],
        payload={"new_contact_id": contact.contact_id, "source": source, "source_record_id": source_record_id, "match": "empty", "candidates": [{"contact_id": other.contact_id, "shared": [], "name_match": True}]},
    )
