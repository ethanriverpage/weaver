from __future__ import annotations

from datetime import UTC, datetime

from app.schemas.contact import (
    Conflict,
    Contact,
    LabeledValue,
    Provenance,
    SourceRecord,
)
from tests.helpers import api_client


def test_merge_workflow_combines_sources_records_conflicts_and_persists_winner(store, app):
    apple = Contact(
        display_name="Ethan Page",
        created_at=datetime(2026, 4, 7, tzinfo=UTC),
        updated_at=datetime(2026, 4, 7, 10, tzinfo=UTC),
    )
    apple.name.first = "Ethan"
    apple.name.last = "Page"
    apple.organization.company = "PageTek"
    apple.source_records.append(
        SourceRecord(
            source="apple_icloud",
            source_record_id="apple-1",
            raw_payload="apple raw",
            imported_at=datetime(2026, 4, 7, 10, tzinfo=UTC),
        )
    )
    apple.emails.append(
        LabeledValue(
            value="ethan@pagetek.example",
            label="work",
            type="email",
            provenance=Provenance(
                source="apple_icloud",
                source_record_id="apple-1",
                source_field="EMAIL",
                imported_at=datetime(2026, 4, 7, 10, tzinfo=UTC),
            ),
        )
    )

    google = Contact(
        display_name="Ethan R. Page",
        created_at=datetime(2026, 4, 7, tzinfo=UTC),
        updated_at=datetime(2026, 4, 7, 11, tzinfo=UTC),
    )
    google.name.first = "Ethan"
    google.name.middle = "River"
    google.name.last = "Page"
    google.organization.company = "GlobalMed"
    google.source_records.append(
        SourceRecord(
            source="google",
            source_record_id="google-1",
            raw_payload="google raw",
            imported_at=datetime(2026, 4, 7, 11, tzinfo=UTC),
        )
    )
    google.phones.append(
        LabeledValue(
            value="+1-555-1212",
            label="mobile",
            type="tel",
            provenance=Provenance(
                source="google",
                source_record_id="google-1",
                source_field="TEL",
                imported_at=datetime(2026, 4, 7, 11, tzinfo=UTC),
            ),
        )
    )

    store.upsert(apple)
    store.upsert(google)
    client = api_client(app)

    merged = client.post(
        "/contacts/merge",
        json={
            "contact_ids": [apple.contact_id, google.contact_id],
            "source_priority": ["apple_icloud", "google"],
            "conflict_policy": "preserve",
        },
    )

    assert merged.status_code == 200
    body = merged.json()
    assert body["contact_id"] == apple.contact_id
    assert body["display_name"] == "Ethan Page"
    assert body["organization"]["company"] == "PageTek"
    assert body["name"]["middle"] == "River"
    assert len(body["source_records"]) == 2
    assert len(body["emails"]) == 1
    assert len(body["phones"]) == 1
    assert any(conflict["field"] == "display_name" for conflict in body["conflicts"])
    assert any(conflict["field"] == "organization.company" for conflict in body["conflicts"])
    loser = client.get(f"/contacts/{google.contact_id}")  # soft merge: kept, hidden, points at the winner
    assert (loser.json()["retention_state"], loser.json()["merged_into"]) == ("merged", apple.contact_id)
    assert [c["contact_id"] for c in client.get("/contacts").json()] == [apple.contact_id]


def test_merge_carries_loser_conflicts_without_violating_uniqueness(store, services):
    now = datetime.now(UTC)
    first = Contact(display_name="Sam Ortiz", created_at=now, updated_at=now)
    second = Contact(display_name="Sam Ortiz", created_at=now, updated_at=now)
    second.conflicts.append(Conflict(field="emails", values=["a@x.example", "b@x.example"], reason="pre-existing"))
    store.upsert(first)
    store.upsert(second)

    merged = services.merger.merge_contacts([first.contact_id, second.contact_id])

    loser_id = ({first.contact_id, second.contact_id} - {merged.contact_id}).pop()
    assert [c.reason for c in merged.conflicts] == ["pre-existing"]
    assert store.get(loser_id).retention_state == "merged"
    assert store.get(loser_id).conflicts == []
    assert store.count() == 1
    assert store.find_contact_id_for_conflict(second.conflicts[0].conflict_id) == merged.contact_id
