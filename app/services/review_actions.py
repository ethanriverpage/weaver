"""Resolving a review acts on it.

Only explicit verbs act; any other `chosen_action` (the console's generic "accepted", say) just
records the decision, so a stray click can never merge or delete anything:

| review    | resolved + action                  | ignored                    |
|-----------|------------------------------------|----------------------------|
| merge     | `merge`: merge the related contacts (or only `contact_ids`); `keep_separate`: clear needs-review | clear needs-review |
| tombstone | `delete`: remove the record (the contact is hidden if it was its last source); `keep`: retain | retain |
| conflict  | `apply` + `chosen_value`: set the field | ignore the conflict |
| downstream_delete | `delete`: the next sync deletes the remote copy; anything else keeps it | keep it |
| sync_failure | `allow_once` (circuit breaker only): resume the paused job and let its next run through | the job stays paused |

Downstream: a hidden contact disappears from CardDAV immediately, and the next syncs delete its remote
copies. Tombstone reviews come from file imports and from jobs that aren't turned on;
`downstream_delete` reviews from contacts that left a job's scope but still exist.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from app.core.names import likely_same_person
from app.core.storage import ContactStore
from app.schemas.contact import Contact, MergePlan, ReviewQueueItem
from app.services.conflicts import ConflictService
from app.services.ingest import detach_record
from app.services.reviews import ReviewQueueService
from app.services.sync.merge import ContactMerger


class ReviewActionError(ValueError):
    """The review can't be resolved that way (already resolved, nothing left to merge, …)."""


TOMBSTONE_ACTIONS = {"delete", "keep"}
CONFLICT_ACTIONS = {"apply"}


class ReviewActionService:
    def __init__(self, store: ContactStore, reviews: ReviewQueueService, merger: ContactMerger, conflicts: ConflictService, *, allow_job_once: Callable[[str], object] | None = None) -> None:
        self.store = store
        self.reviews = reviews
        self.merger = merger
        self.conflicts = conflicts
        self.allow_job_once = allow_job_once

    def resolve(self, review_id: str, state: str, actor: str, chosen_action: str | None = None, resolution_note: str | None = None, chosen_value: str | None = None, field_choices: dict[str, str] | None = None, contact_ids: list[str] | None = None) -> ReviewQueueItem:
        review = self.store.get_review(review_id)
        if review is None:
            raise LookupError(f"Review not found: {review_id}")
        if review.state != "open":
            raise ReviewActionError(f"Review {review_id} is already {review.state}")
        action = chosen_action if state == "resolved" else None
        result: dict = {}
        if review.review_type == "merge":
            result = self._merge(review, action, actor, field_choices, contact_ids)
        elif review.review_type == "tombstone":
            result = self._tombstone(review, action)
        elif review.review_type == "conflict" and review.related_conflict_id:
            if action == "apply" and chosen_value is None:
                raise ReviewActionError("apply needs a chosen_value")
            if action == "apply" or state == "ignored":
                self.conflicts.resolve_conflict(review.related_conflict_id, "resolved" if action == "apply" else "ignored", None, actor, resolution_note, chosen_value if action == "apply" else None)
                result = {"conflict_id": review.related_conflict_id}
        elif review.review_type == "sync_failure" and action == "allow_once":
            if not review.payload.get("circuit_breaker") or self.allow_job_once is None:
                raise ReviewActionError("allow_once only applies to a job paused by the circuit breaker")
            try:
                self.allow_job_once(review.payload["job_id"])
            except (LookupError, RuntimeError) as exc:  # unknown job, or it's running right now
                raise ReviewActionError(str(exc)) from exc
            result = {"action": "resumed", "job_id": review.payload["job_id"]}
        resolved = self.reviews.resolve(review_id, state, actor, chosen_action=chosen_action, resolution_note=resolution_note)
        if result:
            resolved.payload = {**resolved.payload, "result": result}
            resolved = self.store.upsert_review(resolved)
        return resolved

    # ------------------------------------------------------------------ actions

    def merge_plan(self, review_id: str, contact_ids: list[str] | None = None) -> MergePlan:
        """For a duplicate review: who to merge (those that look like one person, unless `contact_ids` says) and
        the fields they disagree on, to choose before merging."""
        review = self.store.get_review(review_id)
        if review is None or review.review_type != "merge":
            raise LookupError(f"Duplicate review not found: {review_id}")
        contacts = self._active_contacts(review.related_contact_ids)
        chosen = self._chosen(contacts, contact_ids) if contact_ids else likely_same_person(contacts)
        merging = [c.contact_id for c in chosen]
        return MergePlan(contact_ids=merging, left_out=[c.contact_id for c in contacts if c.contact_id not in merging], disagreements=self.merger.disagreements(merging))

    @staticmethod
    def _chosen(contacts: list[Contact], contact_ids: list[str]) -> list[Contact]:
        if unknown := sorted(set(contact_ids) - {c.contact_id for c in contacts}):
            raise ReviewActionError(f"Not active contacts of this review: {', '.join(unknown)}")
        return [c for c in contacts if c.contact_id in contact_ids]

    def _merge(self, review: ReviewQueueItem, action: str | None, actor: str, field_choices: dict[str, str] | None = None, contact_ids: list[str] | None = None) -> dict:
        contacts = self._active_contacts(review.related_contact_ids)
        if action == "merge":
            if len(contacts) < 2:
                raise ReviewActionError("These contacts have already been merged or removed; nothing left to merge")
            chosen = self._chosen(contacts, contact_ids) if contact_ids is not None else contacts
            if len(chosen) < 2:
                raise ReviewActionError("Choose at least two contacts to merge")
            merged = self.merger.merge_contacts([c.contact_id for c in chosen], actor=actor, review_id=review.review_id, choices=field_choices)
            left_out = [c for c in contacts if c.contact_id not in {x.contact_id for x in chosen}]
            self._keep_separate(left_out)
            return {"action": "merged", "winner_contact_id": merged.contact_id, **({"left_out": [c.contact_id for c in left_out]} if left_out else {})}
        if action not in (None, "keep_separate"):
            return {}  # a plain resolution: record the decision only
        self._keep_separate(contacts)
        return {"action": "kept_separate"}

    def _keep_separate(self, contacts: list[Contact]) -> None:
        now = datetime.now(UTC)
        for contact in contacts:
            if contact.link_state == "needs-review":
                contact.link_state = "unlinked"
                contact.updated_at = now
                self.store.upsert(contact)

    def _tombstone(self, review: ReviewQueueItem, action: str | None) -> dict:
        source, record_id = review.payload.get("source"), review.payload.get("source_record_id")
        contacts = self._active_contacts(review.related_contact_ids[:1], include_deleted=True)
        if not contacts or not source or not record_id:
            return {}
        contact = contacts[0]
        tombstone = next((t for t in contact.tombstones if t.source == source and t.source_record_id == record_id), None)
        if action == "delete" and review.payload.get("device_delete"):
            # Deleted on a device, before that deleted the contact itself.
            if tombstone:
                tombstone.weaver_retention_state = "purged"
            contact.retention_state = "deleted"
            outcome = {"action": "contact_deleted", "contact_id": contact.contact_id}
        elif action == "delete":
            if tombstone:
                tombstone.weaver_retention_state = "purged"
            others = [r for r in contact.source_records if (r.source, r.source_record_id) != (source, record_id)]
            if others:
                detach_record(contact, source, record_id)
                outcome = {"action": "record_removed", "contact_id": contact.contact_id}
            else:
                contact.retention_state = "deleted"
                outcome = {"action": "contact_deleted", "contact_id": contact.contact_id}
        elif action in TOMBSTONE_ACTIONS or action is None:
            if tombstone:
                tombstone.weaver_retention_state = "retained"
            outcome = {"action": "kept", "contact_id": contact.contact_id}
        else:
            return {}
        contact.updated_at = datetime.now(UTC)
        self.store.upsert(contact)
        return outcome

    def _active_contacts(self, contact_ids: list[str], *, include_deleted: bool = False) -> list[Contact]:
        """The contacts behind these ids now, following merges; hidden ones are dropped."""
        found: dict[str, Contact] = {}
        for contact_id in contact_ids:
            contact = self.store.get(contact_id)
            seen = set()
            while contact is not None and contact.retention_state == "merged" and contact.merged_into and contact.contact_id not in seen:
                seen.add(contact.contact_id)
                contact = self.store.get(contact.merged_into)
            if contact is not None and (contact.retention_state == "active" or (include_deleted and contact.retention_state == "deleted")):
                found.setdefault(contact.contact_id, contact)
        return list(found.values())
