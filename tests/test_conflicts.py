from __future__ import annotations

from datetime import UTC, datetime

from app.schemas.contact import (
    Conflict,
    Contact,
    Photo,
    Provenance,
)
from app.services.media import MediaService
from tests.helpers import api_client, make_png_base64


def test_conflict_resolution_api_updates_status_and_winner(store, app):
    contact = Contact(display_name="Conflict Person", created_at=datetime.now(UTC), updated_at=datetime.now(UTC))
    contact.conflicts.append(Conflict(field="display_name", values=["Conflict Person", "Other"], reason="test", winner_source="apple_icloud"))
    saved = store.upsert(contact)
    conflict_id = saved.conflicts[0].conflict_id
    client = api_client(app)
    response = client.post(f"/conflicts/{conflict_id}/resolve", json={"status": "resolved", "winner_source": "microsoft_365", "resolved_by": "jimmy", "resolution_note": "manual review"})
    assert response.status_code == 200
    assert response.json()["status"] == "resolved"
    assert response.json()["winner_source"] == "microsoft_365"


def test_phase2_end_to_end_api_flow_for_google_import_conflicts_export_and_media(store, app):
    csv_payload = "Name,Given Name,Family Name,E-mail 1 - Type,E-mail 1 - Value\nGrace Hopper,Grace,Hopper,Work,grace@example.com\n"
    client = api_client(app)
    imported = client.post("/contacts/import/google", json={"csv_payload": csv_payload, "source_record_id": "google-inline"})
    assert imported.status_code == 200
    contact_id = imported.json()["items"][0]["contact_id"]
    contact = store.get(contact_id)
    contact.conflicts.append(Conflict(field="emails", values=["grace@example.com", "g.hopper@example.com"], reason="source mismatch", winner_source="google"))
    encoded, size_bytes = make_png_base64(size=(600, 600), color=(0, 0, 255))
    contact.photos.append(MediaService().make_exchange_safe(Photo(value=encoded, size_bytes=size_bytes, provenance=Provenance(source="google", source_record_id="google-inline:1", source_field="Photo", imported_at=datetime.now(UTC)))))
    store.upsert(contact)
    conflicts = client.get("/conflicts")
    assert conflicts.status_code == 200
    conflict_id = conflicts.json()[0]["conflict"]["conflict_id"]
    resolved = client.post(f"/conflicts/{conflict_id}/resolve", json={"status": "ignored", "resolved_by": "jimmy"})
    assert resolved.status_code == 200
    export = client.get(f"/contacts/{contact_id}/export/google")
    assert export.status_code == 200
    media_payload = client.get(f"/contacts/{contact_id}/media")
    assert media_payload.status_code == 200
    assert media_payload.json()["photos"][0]["artifacts"][0]["kind"] == "exchange_safe"
