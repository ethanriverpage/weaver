from __future__ import annotations

from datetime import UTC, datetime

from app.core.storage import ContactStore
from app.schemas.contact import ReviewQueueItem


class ReviewQueueService:
    def __init__(self, store: ContactStore) -> None:
        self.store = store

    def enqueue(self, *, review_type: str, reason: str, related_contact_ids: list[str] | None = None, related_conflict_id: str | None = None, related_sync_run_id: str | None = None, payload: dict | None = None) -> ReviewQueueItem:
        item = ReviewQueueItem(
            review_type=review_type,
            reason=reason,
            related_contact_ids=related_contact_ids or [],
            related_conflict_id=related_conflict_id,
            related_sync_run_id=related_sync_run_id,
            payload=payload or {},
        )
        return self.store.upsert_review(item)

    def ensure_conflict_reviews(self) -> list[ReviewQueueItem]:
        queued: list[ReviewQueueItem] = []
        pending = self.store.list_open_conflicts_without_review()
        names = {cid: c.display_name for cid, c in self.store.get_many([cid for cid, _ in pending], children=False).items()} if pending else {}
        for contact_id, conflict in pending:
            queued.append(
                self.enqueue(
                    review_type="conflict",
                    reason=f"{names.get(contact_id) or 'A contact'}: {conflict.reason}",
                    related_contact_ids=[contact_id],
                    related_conflict_id=conflict.conflict_id,
                    payload={"field": conflict.field, "values": conflict.values},
                )
            )
        return queued

    def resolve(self, review_id: str, state: str, actor: str, chosen_action: str | None = None, resolution_note: str | None = None) -> ReviewQueueItem:
        review = self.store.get_review(review_id)
        if not review:
            raise ValueError(f"Review not found: {review_id}")
        review.state = state
        review.actor = actor
        review.chosen_action = chosen_action
        review.resolution_note = resolution_note
        review.updated_at = datetime.now(UTC)
        review.resolved_at = review.updated_at if state == "resolved" else None
        return self.store.upsert_review(review)
