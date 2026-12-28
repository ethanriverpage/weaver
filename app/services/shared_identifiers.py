"""Shared identifiers: phone numbers and emails many people have, such as an office line or info@.

Duplicate detection treats a shared email or phone as a sign that two contacts are the same person.
An office line on every coworker's card breaks that, so a value can be marked *shared*: it stays on
the contacts, but new imports aren't matched on it, and open duplicate reviews drop any contact
they matched only by it. A review left with nobody to merge is resolved as not the same person.
Unmarking a value affects later imports only; reviews already changed stay as they are.
"""

from __future__ import annotations

from app.core.identifiers import normalize_email, normalize_phone
from app.core.storage import ContactStore
from app.schemas.contact import ReviewQueueItem, SharedIdentifier, SharedIdentifierList, SharedIdentifierResult
from app.services.review_actions import ReviewActionService


class SharedIdentifierError(ValueError):
    pass


class SharedIdentifierService:
    def __init__(self, store: ContactStore, review_actions: ReviewActionService) -> None:
        self.store = store
        self.review_actions = review_actions

    def normalize(self, kind: str, value: str) -> str:
        normalized = normalize_phone(value, self.store.default_region) if kind == "phone" else normalize_email(value)
        if not normalized:
            raise SharedIdentifierError(f"{value!r} isn't a {kind}")
        return normalized

    def overview(self) -> SharedIdentifierList:
        return SharedIdentifierList(items=self.store.list_shared_identifiers(), suggestions=self.store.common_identifiers())

    def mark(self, kind: str, value: str, note: str | None, actor: str) -> SharedIdentifierResult:
        item = self.store.upsert_shared_identifier(SharedIdentifier(kind=kind, value=self.normalize(kind, value), note=note))
        updated = closed = 0
        shared = self.store.shared_identifier_keys()
        for review in self.store.list_reviews("open"):
            if review.review_type == "merge":
                outcome = self._prune(review, shared, actor)
                updated += outcome == "updated"
                closed += outcome == "closed"
        return SharedIdentifierResult(identifier=item, reviews_updated=updated, reviews_closed=closed)

    def unmark(self, kind: str, value: str) -> bool:
        return self.store.delete_shared_identifier(kind, self.normalize(kind, value))

    def _prune(self, review: ReviewQueueItem, shared: set[tuple[str, str]], actor: str) -> str | None:
        candidates = review.payload.get("candidates")
        new_contact_id = review.payload.get("new_contact_id")
        if not candidates or not new_contact_id:
            return None
        kept = []
        for candidate in candidates:
            evidence = [s for s in candidate.get("shared", []) if (s.get("kind"), s.get("value")) not in shared]
            if evidence or candidate.get("name_match"):
                kept.append({**candidate, "shared": evidence})
        if len(kept) == len(candidates) and all(len(k["shared"]) == len(c.get("shared", [])) for k, c in zip(kept, candidates, strict=True)):
            return None
        dropped = [s["value"] for c in candidates for s in c.get("shared", []) if (s.get("kind"), s.get("value")) in shared]
        note = f"Matched only by shared {', '.join(sorted(set(dropped)))}"
        if not kept:
            review.payload = {**review.payload, "candidates": [], "pruned_candidates": candidates}
            self.store.upsert_review(review)
            self.review_actions.resolve(review.review_id, "resolved", actor, chosen_action="keep_separate", resolution_note=note)
            return "closed"
        contact = self.store.get(new_contact_id)
        values = sorted({s["value"] for c in kept for s in c["shared"]})
        review.payload = {**review.payload, "candidates": kept, "pruned_candidates": [c for c in candidates if c["contact_id"] not in {k["contact_id"] for k in kept}]}
        review.related_contact_ids = [new_contact_id, *[c["contact_id"] for c in kept]]
        review.reason = f"Possible duplicate: {(contact.display_name if contact else None) or 'new contact'} shares {', '.join(values)} with {len(kept)} existing contact(s)"
        review.resolution_note = note
        self.store.upsert_review(review)
        return "updated"
