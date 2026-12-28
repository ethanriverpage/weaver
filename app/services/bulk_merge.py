"""Merge, in one go, the open duplicate reviews whose contacts plainly have the same name.

A duplicate review already means the contacts share an email or phone (shared ones excepted). This
merges only the reviews where, on top of that, every contact has the same first and last name,
compared without case, accents, punctuation, middle names or suffixes ("Francis Lund, Jr" is
"Francis Lund"). A one-word name only matches the same one-word name ("Nell" and "Nell", not
"Joe" and "Joe Barlowe"); a contact with no name never qualifies.
Each merge is an ordinary review merge, so *Undo merge* on that review reverses it.

The same rule runs on its own after every import (file uploads and each sync job's import, before
its export) unless WEAVER_AUTO_MERGE=false, with the actor `weaver (auto-merge)`. Everything else
still waits for a person.

Reviews opened on name alone (same first and last name, different sources, no shared phone or
email; payload match="name") are merged only as a pair whose companies don't disagree (the same
company, or one blank). Two different companies wait for you, with the merge choices to pick from.

Reviews of a stub (nothing but a name and perhaps a company) beside its one fuller namesake, whose
company doesn't differ (payload match="empty"), are merged from the Reviews page, never by auto-merge: someone may be about to fill that contact in.
"""

from __future__ import annotations

import logging

from app.core.change_context import changing
from app.core.names import companies_agree, full_name_key, name_key
from app.core.storage import ContactStore
from app.schemas.contact import BulkMergeCandidate, BulkMergeResult, Contact, ReviewQueueItem
from app.services.ingest import fuller_namesake, is_stub, open_empty_review, open_name_review
from app.services.review_actions import ReviewActionError, ReviewActionService

logger = logging.getLogger("weaver")

AUTO_ACTOR = "weaver (auto-merge)"


class BulkMergeService:
    def __init__(self, store: ContactStore, review_actions: ReviewActionService, *, auto: bool = True) -> None:
        self.store = store
        self.review_actions = review_actions
        self.auto = auto
        self._cache: dict[str, Contact] = {}

    def auto_merge(self) -> int:
        """After an import: merge what qualifies, if auto-merge is on. Never raises."""
        if not self.auto:
            return 0
        try:
            with changing(origin="system", actor=AUTO_ACTOR, source=None, sync_run_id=None):
                result = self.run(AUTO_ACTOR, dry_run=False, limit=100_000, note="Auto-merged: same name and a shared email or phone", empties=False)
            self.review_actions.reviews.ensure_conflict_reviews()
        except Exception:
            logger.exception("auto_merge_failed")
            return 0
        if result.merged:
            logger.info("auto_merged count=%s left_for_review=%s", result.merged, result.left_for_review)
        return result.merged

    def _active(self, contact_ids: list[str]) -> list[Contact]:
        """Like ReviewActionService._active_contacts (following merges), from the run's cache."""
        found: dict[str, Contact] = {}
        for contact_id in contact_ids:
            contact, seen = self._get(contact_id), set()
            while contact is not None and contact.retention_state == "merged" and contact.merged_into and contact.contact_id not in seen:
                seen.add(contact.contact_id)
                contact = self._get(contact.merged_into)
            if contact is not None and contact.retention_state == "active":
                found.setdefault(contact.contact_id, contact)
        return list(found.values())

    def _get(self, contact_id: str) -> Contact | None:
        if contact_id not in self._cache:
            self._cache.update(self.store.get_many([contact_id], children=False))
        return self._cache.get(contact_id)

    def _load(self, reviews: list[ReviewQueueItem]) -> None:
        self._cache = self.store.get_many([cid for r in reviews for cid in r.related_contact_ids], children=False)

    def _forget(self, contact_ids: list[str]) -> None:
        for contact_id in contact_ids:
            self._cache.pop(contact_id, None)

    def _candidate(self, review: ReviewQueueItem, *, empties: bool = True) -> BulkMergeCandidate | None:
        contacts = self._active(review.related_contact_ids)
        keys = {name_key(c) for c in contacts}
        if len(contacts) < 2 or None in keys or len(keys) != 1:
            return None
        if review.payload.get("match") == "name" and (len(contacts) != 2 or not companies_agree(contacts)):
            return None  # matched on name alone: only a pair whose companies don't disagree
        if review.payload.get("match") == "empty" and not (empties and len(contacts) == 2 and companies_agree(contacts) and any((full := self.store.get(c.contact_id)) and is_stub(full) for c in contacts)):
            return None  # filled in since: two people may share a first name
        return BulkMergeCandidate(review_id=review.review_id, display_name=contacts[0].display_name or "", contact_count=len(contacts))

    def run(self, actor: str, *, dry_run: bool, limit: int = 100, note: str = "Bulk merge: same name and a shared email or phone", empties: bool = True) -> BulkMergeResult:
        open_merges = [r for r in self.store.list_reviews("open") if r.review_type == "merge"]
        self._load(open_merges)
        merged: list[BulkMergeCandidate] = []
        eligible = 0
        for review in open_merges:
            candidate = self._candidate(review, empties=empties)
            if candidate is None:
                continue
            eligible += 1
            if dry_run or len(merged) >= limit:
                if dry_run:
                    merged.append(candidate)
                continue
            members = [c.contact_id for c in self._active(review.related_contact_ids)]
            try:
                self.review_actions.resolve(review.review_id, "resolved", actor, chosen_action="merge", resolution_note=note)
            except ReviewActionError:
                continue
            finally:
                self._forget([*review.related_contact_ids, *members])  # merged now: read them again
            merged.append(candidate)
        if dry_run:
            return BulkMergeResult(dry_run=True, reviews=merged, merged=0, remaining=0, left_for_review=len(open_merges) - eligible)
        settled = self._settle(actor)
        still_open = [r for r in self.store.list_reviews("open") if r.review_type == "merge"]
        self._load(still_open)
        remaining = sum(1 for r in still_open if self._candidate(r, empties=empties) is not None)
        return BulkMergeResult(dry_run=False, reviews=merged, merged=len(merged), remaining=remaining, settled=settled, left_for_review=len(still_open) - remaining)

    def find_name_duplicates(self) -> int:
        """Open a duplicate review for each group of active contacts with the same first and last name
        from different sources (iCloud and Outlook, say) that no open duplicate review covers yet, and for
        each stub (a name and at most a company) beside its one fuller namesake, whatever their sources.
        Pairs you already called "not the same person" stay apart. Returns how many were opened."""
        everyone = self.store.list_bare()
        contacts = [c for c in everyone if full_name_key(c) is not None]
        sources = self.store.sources_of(c.contact_id for c in contacts)
        reviews = [r for r in self.store.list_reviews() if r.review_type == "merge"]
        pending = {cid for r in reviews if r.state == "open" for cid in r.related_contact_ids}
        apart = {frozenset((a, b)) for r in reviews if r.chosen_action == "keep_separate" for a in r.related_contact_ids for b in r.related_contact_ids if a != b}
        groups: dict[tuple[str, str], list[Contact]] = {}
        for contact in contacts:
            if contact.contact_id not in pending:
                groups.setdefault(full_name_key(contact), []).append(contact)  # type: ignore[arg-type]
        opened = 0
        for members in groups.values():
            if len(members) < 2:
                continue
            newest = max(members, key=lambda c: (c.created_at, c.contact_id))
            mine = sources.get(newest.contact_id, set())
            matches = [c for c in members if c is not newest and sources.get(c.contact_id) and not (mine & sources[c.contact_id]) and frozenset((c.contact_id, newest.contact_id)) not in apart]
            if not mine or not matches:
                continue
            open_name_review(self.review_actions.reviews, newest, matches, None, None)
            newest.link_state = "needs-review"
            full = self.store.get(newest.contact_id)
            if full is not None:
                full.link_state = "needs-review"
                self.store.upsert(full)
            opened += 1
            pending.update((newest.contact_id, *(c.contact_id for c in matches)))

        namesakes: dict[tuple[str, str], list[Contact]] = {}
        for contact in everyone:
            if (key := name_key(contact)) is not None:
                namesakes.setdefault(key, []).append(contact)
        for members in namesakes.values():
            if len(members) != 2 or any(c.contact_id in pending for c in members) or frozenset(c.contact_id for c in members) in apart:
                continue
            full = self.store.get(members[0].contact_id)
            other = fuller_namesake(self.store, full, members[1:]) if full else None
            if full is None or other is None:
                continue
            empty, fuller = (full, other) if is_stub(full) else (other, full)
            open_empty_review(self.review_actions.reviews, empty, fuller, None, None)
            empty.link_state = "needs-review"
            self.store.upsert(empty)
            opened += 1
        return opened

    def _settle(self, actor: str) -> int:
        """Close open duplicate reviews that these merges left with fewer than two contacts (the same
        person imported three times has two reviews; merging one leaves the other with nothing to do)."""
        settled = 0
        open_merges = [r for r in self.store.list_reviews("open") if r.review_type == "merge"]
        self._load(open_merges)
        for review in open_merges:
            if len(self._active(review.related_contact_ids)) < 2:
                self.review_actions.reviews.resolve(review.review_id, "resolved", actor, chosen_action="already_merged", resolution_note="Bulk merge: its contacts were merged by another review")
                settled += 1
        return settled
