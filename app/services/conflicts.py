from __future__ import annotations

from datetime import UTC, datetime

from pydantic import ValidationError

from app.core.storage import ContactStore
from app.schemas.contact import Conflict, Contact, Provenance
from app.services.ingest import MANUAL_SOURCE, SCALAR_FIELDS, parse_scalar, set_path
from app.services.reviews import ReviewQueueService


class ConflictValueError(ValueError):
    """The chosen value can't be applied to the conflict's field."""


class ConflictService:
    def __init__(self, store: ContactStore, reviews: ReviewQueueService) -> None:
        self.store = store
        self.reviews = reviews

    def list_conflicts(self, status: str | None = None) -> list[dict]:
        self.reviews.ensure_conflict_reviews()
        return [{"contact_id": contact_id, "display_name": display_name, "conflict": conflict.model_dump(mode="json")} for contact_id, display_name, conflict in self.store.list_conflicts(status)]

    def resolve_conflict(self, conflict_id: str, status: str, winner_source: str | None, resolved_by: str, resolution_note: str | None, chosen_value: str | None = None) -> Conflict:
        """Resolve (or ignore) a conflict. With `chosen_value` (one of the conflict's values or a
        custom one) the field is set to it. A value that came from a source record hands the field
        back to that record, so its later updates flow in; a custom value becomes a manual edit."""
        contact_id = self.store.find_contact_id_for_conflict(conflict_id)
        contact = self.store.get(contact_id) if contact_id else None
        conflict = next((item for item in contact.conflicts if item.conflict_id == conflict_id), None) if contact else None
        if contact is None or conflict is None:
            raise ValueError(f"Conflict not found: {conflict_id}")
        now = datetime.now(UTC)
        if status == "resolved" and chosen_value is not None:
            self._apply(contact, conflict, chosen_value, now)
        conflict.status = status
        conflict.winner_source = winner_source or conflict.winner_source
        conflict.resolved_by = resolved_by
        conflict.resolution_note = resolution_note or conflict.resolution_note
        conflict.resolved_at = datetime.now(UTC)
        contact.updated_at = conflict.resolved_at
        self.store.upsert(contact)
        for review in self.store.list_reviews("open", related_conflict_id=conflict_id):
            self.reviews.resolve(review.review_id, "resolved", resolved_by, chosen_action=status, resolution_note=resolution_note)
        return conflict

    def _apply(self, contact: Contact, conflict: Conflict, chosen_value: str, now: datetime) -> None:
        path = conflict.field
        if path not in SCALAR_FIELDS:
            raise ConflictValueError(f"Field {path!r} can't be set from a conflict")
        try:
            set_path(contact, path, parse_scalar(path, chosen_value))
            Contact.model_validate(contact.model_dump(mode="python"))
        except (ValueError, ValidationError) as exc:
            raise ConflictValueError(f"{chosen_value!r} is not a valid value for {path}") from exc
        source: Provenance | None = None
        if chosen_value in conflict.values:
            index = conflict.values.index(chosen_value)
            source = conflict.value_sources[index] if index < len(conflict.value_sources) else None
        contact.field_provenance[path] = source or Provenance(source=MANUAL_SOURCE, source_record_id=contact.contact_id, source_field=path, imported_at=now)
        conflict.resolution_note = conflict.resolution_note or f"Applied {chosen_value!r}"

    def automatic_resolution(self, contact: Contact, source_priority: list[str]) -> Contact:
        top = source_priority[0] if source_priority else None
        changed = False
        for conflict in contact.conflicts:
            if conflict.status == "open" and top and conflict.winner_source == top:
                conflict.status = "resolved"
                conflict.resolution_note = "Resolved by source priority override"
                conflict.resolved_by = "sync"
                conflict.resolved_at = datetime.now(UTC)
                changed = True
        if changed:
            self.store.upsert(contact)
        return contact
