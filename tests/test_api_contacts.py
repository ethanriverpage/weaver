from __future__ import annotations

from datetime import UTC, datetime

import app.api.contacts as contacts_api
from app.schemas.contact import (
    Contact,
)
from tests.helpers import api_client, import_vcard


def test_api_lists_fetches_and_exposes_raw_payloads_and_media(services, store, app):
    contact = import_vcard(
        services,
        """BEGIN:VCARD
VERSION:3.0
UID:ada
FN:Ada Lovelace
N:Lovelace;Ada;;;
EMAIL:ada@example.com
PHOTO;ENCODING=b:/9j/4AAQ
X-CUSTOM-THING:keep-me
END:VCARD
"""
    )

    client = api_client(app)
    listing = client.get("/contacts")
    assert listing.status_code == 200
    assert any(item["contact_id"] == contact.contact_id for item in listing.json())

    fetched = client.get(f"/contacts/{contact.contact_id}")
    assert fetched.status_code == 200
    assert fetched.json()["display_name"] == "Ada Lovelace"

    raw = client.get(f"/contacts/{contact.contact_id}/raw")
    assert raw.status_code == 200
    assert raw.json()["source_records"][0]["source_record_id"] == "ada"
    assert any(field["name"] == "X-CUSTOM-THING" for field in raw.json()["raw_fields"])
    assert raw.json()["photos"][0]["size_bytes"] > 0


def test_api_accepts_canonical_writes(app):
    client = api_client(app)
    payload = {
        "contact": Contact(
            display_name="Katherine Johnson",
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        ).model_dump(mode="json")
    }

    created = client.post("/contacts", json=payload)
    assert created.status_code == 200
    created_id = created.json()["contact_id"]

    fetched = client.get(f"/contacts/{created_id}")
    assert fetched.status_code == 200
    assert fetched.json()["display_name"] == "Katherine Johnson"


def test_tombstone_write_flow_marks_contact_without_hard_delete(services, store, app):
    contact = import_vcard(
        services,
        """BEGIN:VCARD
VERSION:3.0
FN:Delete Me Maybe
N:Maybe;Delete;;;
EMAIL:delete@example.com
END:VCARD
"""
    )
    client = api_client(app)

    tombstoned = client.post(
        f"/contacts/{contact.contact_id}/tombstones",
        json={
            "source": "apple_icloud",
            "source_record_id": "delete-me",
            "source_deleted_at": datetime.now(UTC).isoformat(),
            "source_deleted_by_sync_run": "sync-001",
            "weaver_retention_state": "tombstoned",
        },
    )

    assert tombstoned.status_code == 200
    fetched = client.get(f"/contacts/{contact.contact_id}")
    assert fetched.status_code == 200
    assert fetched.json()["tombstones"][0]["source_deleted_by_sync_run"] == "sync-001"


# ---------------------------------------------------------------------- file upload

UPLOAD_VCF = "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:upload-1\r\nFN:Upload Person\r\nEMAIL:upload@example.com\r\nEND:VCARD\r\n"


def test_upload_vcf_file(app):
    client = api_client(app)
    response = client.post("/contacts/import/file", files={"file": ("export.vcf", UPLOAD_VCF.encode(), "text/vcard")})
    assert response.status_code == 200
    assert (response.json()["created"], response.json()["label"]) == (1, "export.vcf")
    again = client.post("/contacts/import/file", files={"file": ("export.vcf", UPLOAD_VCF.encode(), "text/vcard")}, data={"full_snapshot": "true"})
    assert (again.json()["unchanged"], again.json()["tombstoned"]) == (1, 0)


def test_upload_google_csv_file_with_bom(app, store):
    csv_text = "﻿Name,Given Name,Family Name,E-mail 1 - Type,E-mail 1 - Value\nCsv Person,Csv,Person,Home,csv@example.com\n"
    response = api_client(app).post("/contacts/import/file", files={"file": ("contacts.csv", csv_text.encode("utf-8"), "text/csv")})
    assert response.status_code == 200 and response.json()["created"] == 1
    assert store.list("csv@example.com")[0].display_name == "Csv Person"


def test_upload_cp1252_file_is_decoded(app, store):
    text = UPLOAD_VCF.replace("Upload Person", "Zoë Müller")
    response = api_client(app).post("/contacts/import/file", files={"file": ("legacy.vcf", text.encode("cp1252"), "text/vcard")})
    assert response.status_code == 200
    assert response.json()["items"][0]["display_name"] == "Zoë Müller"


def test_upload_too_large_is_rejected(app, store, monkeypatch):
    monkeypatch.setattr(contacts_api, "MAX_UPLOAD_BYTES", 64)
    response = api_client(app).post("/contacts/import/file", files={"file": ("big.vcf", UPLOAD_VCF.encode(), "text/vcard")})
    assert response.status_code == 413
    assert store.count() == 0
