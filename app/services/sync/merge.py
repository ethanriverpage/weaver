from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from app.core.names import name_key
from app.core.storage import ContactStore
from app.schemas.contact import Conflict, Contact, MergeDisagreement, MergeEvent, MergeOption
from app.services.ingest import (
    LIST_FIELDS,
    SCALAR_DEFAULTS,
    SCALAR_FIELDS,
    _conflict_value,
    get_path,
    is_stub,
    set_path,
)
from app.services.reviews import ReviewQueueService
from app.services.values import collapse

DEFAULT_PRIORITY = ["apple_icloud", "microsoft_365", "google"]


class MergeError(ValueError):
    pass


class MergeConflictError(MergeError):
    pass


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _from_the_fuller(path: str, values: list[tuple[Contact, Any]]) -> list[tuple[Contact, Any]]:
    """A stub's spelling of the name gives way to a fuller contact's: "nene" beside "Nene" with a number isn't
    a disagreement worth asking about. A different company still is."""
    if path != "display_name" and not path.startswith("name."):
        return values
    return [(c, v) for c, v in values if not is_stub(c)] or values


def _with_current_records(snapshot: dict, winner: Contact) -> dict:
    """A contact from before a merge, with its source records as they are now. A sync may have written
    to them since (the old payload and version stamp would read as somebody else's edit), or have
    deleted one as a leftover copy: without the record, the next sync creates it again."""
    now = {(r.source, r.source_record_id): r.model_dump(mode="json") for r in winner.source_records}
    keys = [(r["source"], r["source_record_id"]) for r in snapshot.get("source_records", [])]
    raw = [f for f in snapshot.get("raw_fields", []) if f.get("source") is None or (f["source"], f.get("source_record_id")) not in keys or (f["source"], f["source_record_id"]) in now]
    return {**snapshot, "source_records": [now[k] for k in keys if k in now], "raw_fields": raw}


class ContactMerger:
    def __init__(self, store: ContactStore, reviews: ReviewQueueService) -> None:
        self.store = store
        self.reviews = reviews

    def merge_contacts(
        self,
        contact_ids: list[str],
        source_priority: list[str] | None = None,
        conflict_policy: str = "preserve",
        *,
        actor: str | None = None,
        review_id: str | None = None,
        choices: dict[str, str] | None = None,
    ) -> Contact:
        """Fold the contacts into the highest-ranked one. Reversible: the losers are hidden (not
        deleted) and a merge event keeps a snapshot of every contact for `unmerge`.

        `choices` maps a scalar field to the contact whose value wins; such a field opens no
        conflict. Unchosen fields that disagree keep the priority winner's value and open one."""
        contact_ids = list(dict.fromkeys(contact_ids))
        contacts = [self.store.get(contact_id) for contact_id in contact_ids]
        loaded = [contact for contact in contacts if contact is not None]
        if len(loaded) != len(contact_ids):
            missing = sorted(set(contact_ids) - {contact.contact_id for contact in loaded})
            raise ValueError(f"Missing contacts: {', '.join(missing)}")
        hidden = [contact.contact_id for contact in loaded if contact.retention_state != "active"]
        if hidden:
            raise MergeError(f"Only active contacts can be merged: {', '.join(hidden)}")
        if len(loaded) < 2:
            raise MergeError("A merge needs at least two contacts")

        priority = source_priority or DEFAULT_PRIORITY
        ranked = sorted(loaded, key=lambda contact: self._contact_rank(contact, priority))
        winner = deepcopy(ranked[0])
        choices = choices or {}
        unknown = sorted(set(choices) - set(SCALAR_FIELDS)) + sorted(f"{f} -> {c}" for f, c in choices.items() if c not in contact_ids)
        if unknown:
            raise MergeError(f"Choices must name a field and one of the merged contacts: {', '.join(unknown)}")

        for path in SCALAR_FIELDS:
            values = [(contact, get_path(contact, path)) for contact in ranked if get_path(contact, path) not in (None, "", {}, SCALAR_DEFAULTS.get(path))]
            if path in choices:
                picked = next(contact for contact in ranked if contact.contact_id == choices[path])
                chosen = next((value for contact, value in values if contact is picked), None)
                values = [(picked, chosen)] if chosen is not None else []
            else:
                values = _from_the_fuller(path, values)
                chosen = self._pick_value(path, values, priority, conflict_policy, winner)
            set_path(winner, path, chosen if chosen is not None else SCALAR_DEFAULTS.get(path))
            owner = next((contact for contact, value in sorted(values, key=lambda item: self._contact_rank(item[0], priority)) if value == chosen), None)
            if owner is not None and path in owner.field_provenance:
                winner.field_provenance[path] = owner.field_provenance[path]
            elif chosen is None:
                winner.field_provenance.pop(path, None)

        for name in LIST_FIELDS:
            # One item per value: the same email from two sources becomes one email owned by both.
            items = self._dedupe_collection(getattr(contact, name) for contact in ranked)
            setattr(winner, name, collapse(name, items, self.store.default_region))
        winner.tags = list(dict.fromkeys(tag for contact in ranked for tag in contact.tags))
        winner.source_records = self._dedupe_collection(contact.source_records for contact in ranked)
        winner.raw_fields = self._dedupe_collection(contact.raw_fields for contact in ranked)
        winner.tombstones = self._dedupe_collection(contact.tombstones for contact in ranked)
        winner.suppressed = self._dedupe_collection(contact.suppressed for contact in ranked)

        for contact in ranked[1:]:
            winner.conflicts.extend(contact.conflicts)
        winner.conflicts = self._dedupe_collection([winner.conflicts])
        winner.updated_at = datetime.now(UTC)

        winner.link_state = "unlinked"
        event = MergeEvent(winner_id=winner.contact_id, loser_ids=[contact.contact_id for contact in ranked[1:]], snapshots=[contact.model_dump(mode="json") for contact in ranked], merged_at=winner.updated_at, actor=actor, review_id=review_id)
        merged = self.store.apply_merge(winner, ranked[1:], event)
        new_conflicts = [c for c in merged.conflicts if c.status == "open" and not any(c.conflict_id == old.conflict_id for contact in ranked for old in contact.conflicts)]
        if new_conflicts:
            self.reviews.enqueue(review_type="merge", reason="Merged contacts with unresolved field disagreement", related_contact_ids=contact_ids, payload={"winner_contact_id": merged.contact_id, "merge_event_id": event.merge_event_id, "conflict_ids": [conflict.conflict_id for conflict in new_conflicts]})
        return merged

    def disagreements(self, contact_ids: list[str], source_priority: list[str] | None = None) -> list[MergeDisagreement]:
        """The scalar fields these contacts disagree on, each with a suggested value first. A field set on
        only one contact isn't a disagreement (that value is simply kept).

        The suggestion is what most of the contacts say, so one odd contact can't win every field by coming
        from a preferred source. A tie goes to the name most of them share, then to merge priority."""
        priority = source_priority or DEFAULT_PRIORITY
        ranked = sorted((c for c in (self.store.get(cid) for cid in dict.fromkeys(contact_ids)) if c is not None), key=lambda contact: self._contact_rank(contact, priority))
        names = {c.contact_id: name_key(c) for c in ranked}
        sharing = Counter(key for key in names.values() if key)
        result: list[MergeDisagreement] = []
        for path in SCALAR_FIELDS:
            options: dict[str, MergeOption] = {}
            said_by: Counter[str] = Counter()
            namesakes: dict[str, int] = {}
            for contact, value in _from_the_fuller(path, [(c, get_path(c, path)) for c in ranked if get_path(c, path) not in (None, "", {}, SCALAR_DEFAULTS.get(path))]):
                key = _conflict_value(value)
                said_by[key] += 1
                namesakes[key] = max(namesakes.get(key, 0), sharing[names[contact.contact_id]])
                options.setdefault(key, MergeOption(contact_id=contact.contact_id, value=key, source=contact.source_records[0].source if contact.source_records else None))
            if len(options) > 1:
                listed = [options[key] for key in sorted(options, key=lambda k: (-said_by[k], -namesakes[k]))]  # stable: priority order breaks ties
                result.append(MergeDisagreement(field=path, options=listed, default_contact_id=listed[0].contact_id))
        return result

    def unmerge(self, contact_id: str, *, actor: str, force: bool = False) -> list[Contact]:
        """Undo the latest merge involving `contact_id` (winner or loser), restoring every contact
        exactly as it was. Refused if the winner has changed since, unless `force` (which discards
        those changes)."""
        event = next((e for e in self.store.list_merge_events(contact_id) if e.unmerged_at is None), None)
        if event is None:
            raise LookupError(f"No merge to undo for contact {contact_id}")
        later = [e for e in self.store.list_merge_events(event.winner_id) if e.unmerged_at is None and e.merged_at > event.merged_at]
        if later:
            raise MergeError("A later merge into this contact must be undone first")
        winner = self.store.get(event.winner_id)
        if winner is not None and not force and _aware(winner.updated_at) > _aware(event.merged_at):
            raise MergeConflictError("This contact has changed since the merge, and undoing the merge would lose those changes")
        if winner is not None:
            event = event.model_copy(update={"snapshots": [_with_current_records(s, winner) for s in event.snapshots]})
        return self.store.restore_merge(event, actor, datetime.now(UTC))

    def _contact_rank(self, contact: Contact, priority: list[str]) -> tuple[bool, int, float, str]:
        """A stub (nothing but a name and perhaps a company) never wins over one with details: the winner's own remote
        records are the ones Weaver keeps up to date."""
        source = contact.source_records[0].source if contact.source_records else "zzz"
        source_rank = priority.index(source) if source in priority else len(priority)
        return (is_stub(contact), source_rank, -contact.updated_at.timestamp(), contact.contact_id)

    def _pick_value(self, field: str, values: list[tuple[Contact, Any]], priority: list[str], conflict_policy: str, winner: Contact) -> Any:
        if not values:
            return None
        ordered = sorted(values, key=lambda item: self._contact_rank(item[0], priority))
        chosen = ordered[0][1]
        first_with: dict[str, Contact] = {}
        for contact, value in ordered:
            first_with.setdefault(_conflict_value(value), contact)
        distinct = list(first_with)
        if len(distinct) > 1:
            winner.conflicts.append(Conflict(field=field, values=distinct, value_sources=[first_with[value].field_provenance.get(field) for value in distinct], reason="Source values disagree during merge", winner_source=ordered[0][0].source_records[0].source if ordered[0][0].source_records else None))
            if conflict_policy == "preserve":
                return chosen
        return chosen

    def _dedupe_collection(self, collections: Iterable[Iterable]) -> list:
        items = []
        seen = set()
        for collection in collections:
            for item in collection:
                key = repr(item)
                if key in seen:
                    continue
                seen.add(key)
                items.append(deepcopy(item))
        return items
