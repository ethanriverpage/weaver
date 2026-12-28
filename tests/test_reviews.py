from __future__ import annotations

from datetime import UTC, datetime

from app.schemas.contact import (
    Conflict,
    Note,
    Provenance,
)
from tests.helpers import api_client, sample_contact


def test_review_queue_covers_conflicts_merges_and_tombstones(store, app):
    with api_client(app) as client:
        first = sample_contact("Grace Hopper")
        second = sample_contact("Grace M. Hopper")
        provenance = Provenance(source="apple_icloud", source_record_id="apple-1", source_field="FN", imported_at=datetime.now(UTC))
        first.notes.append(Note(value="one", provenance=provenance))
        first.conflicts.append(Conflict(field="display_name", values=["Grace Hopper", "Grace M. Hopper"], reason="name mismatch", winner_source="apple_icloud"))
        store.upsert(first)
        store.upsert(second)
        conflicts = client.get("/conflicts")
        assert conflicts.status_code == 200
        merge = client.post("/contacts/merge", json={"contact_ids": [first.contact_id, second.contact_id]})
        assert merge.status_code == 200
        tombstone = client.post(f"/contacts/{merge.json()['contact_id']}/tombstones", json={"source": "microsoft_365", "source_record_id": "graph-1", "source_deleted_at": datetime.now(UTC).isoformat()})
        assert tombstone.status_code == 200
        reviews = client.get("/admin/reviews")
        payload = reviews.json()
        types = {item["review_type"] for item in payload}
        assert {"conflict", "merge", "tombstone"}.issubset(types)
        open_review = next(item for item in payload if item["state"] == "open")
        resolved = client.post(f"/admin/reviews/{open_review['review_id']}/resolve", json={"state": "resolved", "actor": "jimmy", "chosen_action": "approve"})
        assert resolved.status_code == 200
        assert resolved.json()["state"] == "resolved"
