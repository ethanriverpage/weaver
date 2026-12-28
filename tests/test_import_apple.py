from __future__ import annotations

import base64
import json

from tests.helpers import FIXTURES, api_client, contacts_from, import_vcard, make_png_base64


def test_importer_parses_core_apple_fields_and_preserves_raw_fields(services, store):
    sample = """BEGIN:VCARD
VERSION:3.0
FN:Ethan Page
N:Page;Ethan;;;
item1.EMAIL;TYPE=INTERNET:ethan@example.com
item1.X-ABLabel:Personal Work
item2.X-ABRELATEDNAMES:Michael
item2.X-ABLabel:middle
X-PHONETIC-FIRST-NAME:EE-thun
BDAY:1985-04-03
item3.X-ABDATE:2005-06-07
X-APPLE-OMIT-YEAR:1604
X-ADDRESSING-GRAMMAR:{\"pronouns\": {\"subject\": \"he\"}}
X-CUSTOM-THING:keep-me
END:VCARD
"""
    contact = import_vcard(services, sample)

    assert contact.display_name == "Ethan Page"
    assert contact.name.first == "Ethan"
    assert contact.name.last == "Page"
    assert contact.name.middle == "Michael"
    assert contact.name.phonetic_first == "EE-thun"
    assert contact.emails[0].label == "Personal Work"
    assert contact.emails[0].value == "ethan@example.com"
    assert contact.pronouns == {"subject": "he"}
    assert any(field.name == "X-CUSTOM-THING" for field in contact.raw_fields)
    assert any(event.kind == "custom" and event.omit_year for event in contact.events)


def test_importer_reads_fixture_and_preserves_proprietary_fields(services, store):
    [contact] = contacts_from(services, services.apple_importer.import_file(FIXTURES / "apple" / "avery-halloway.vcf"))

    assert contact.display_name == "Avery Quinn Halloway"
    assert contact.organization.company == "Lantern & Finch Cartography"
    assert contact.organization.title == "Principal Cartographer"
    assert contact.name.middle == "Quinn"  # remapped from the item8.X-ABRELATEDNAMES "middle" hack
    assert contact.name.phonetic_last == "HAL-oh-way"
    assert len(contact.emails) == 3
    assert len(contact.phones) == 3
    assert len(contact.addresses) == 3
    assert {email.label for email in contact.emails} >= {"Field Office", "Old School"}
    assert any(rel.value == "Morgan Halloway" for rel in contact.relationships)
    assert contact.pronouns == {"subject": "they", "object": "them", "possessive": "their"}
    assert any(field.name == "X-ADDRESSING-GRAMMAR" for field in contact.raw_fields)
    assert sum(field.name == "X-SOCIALPROFILE" for field in contact.raw_fields) == 2
    assert any(field.name == "X-ACTIVITY-ALERT" for field in contact.raw_fields)
    assert contact.photos
    assert contact.photos[0].value.startswith("/9j/")  # folded base64 was unfolded into one JPEG payload


def test_api_imports_apple_payload_via_write_endpoint(app):
    client = api_client(app)
    imported = client.post(
        "/contacts/import/apple",
        json={
            "raw_payload": """BEGIN:VCARD
VERSION:3.0
UID:margaret
FN:Margaret Hamilton
N:Hamilton;Margaret;;;
EMAIL:margaret@example.com
X-CUSTOM-THING:moon-shot
END:VCARD
""",
            "source_record_id": "margaret",
        },
    )

    assert imported.status_code == 200
    report = imported.json()
    assert (report["created"], report["label"]) == (1, "margaret")  # legacy `source_record_id` is accepted as the label
    item = report["items"][0]
    assert item["display_name"] == "Margaret Hamilton"

    again = client.post("/contacts/import/apple", json={"raw_payload": json.loads(imported.request.content)["raw_payload"]})
    assert (again.json()["unchanged"], again.json()["created"]) == (1, 0)

    raw = client.get(f"/contacts/{item['contact_id']}/raw")
    assert raw.status_code == 200
    assert raw.json()["source_records"][0]["source_record_id"] == "margaret"
    assert any(field["name"] == "X-CUSTOM-THING" for field in raw.json()["raw_fields"])


# ---------------------------------------------------------------------- parser-backed import

FIXTURE_UID = "6f1a2b3c-4d5e-4f60-8a7b-9c0d1e2f3a4b"


def test_multi_card_file_keeps_each_cards_fields_on_its_own_contact(services):
    """Regression: properties from one card must never bleed into the next (Jane's phone ended up on Rick)."""
    text = """BEGIN:VCARD
VERSION:3.0
UID:jane
FN:Jane Doe
TEL;type=CELL:+1 404 555 0101
EMAIL:jane@example.com
END:VCARD
BEGIN:VCARD
VERSION:3.0
UID:rick
FN:Rick Roe
EMAIL:rick@example.com
END:VCARD
"""
    report = services.apple_importer.import_text(text)
    jane, rick = contacts_from(services, report)

    assert report.created == 2
    assert (jane.display_name, rick.display_name) == ("Jane Doe", "Rick Roe")
    assert [p.value for p in jane.phones] == ["+1 404 555 0101"]
    assert rick.phones == []
    assert [e.value for e in rick.emails] == ["rick@example.com"]
    assert {f.source_record_id for f in rick.raw_fields} == {"rick"}
    assert "Jane" not in rick.source_records[0].raw_payload
    assert rick.source_records[0].raw_payload.startswith("BEGIN:VCARD") and rick.source_records[0].raw_payload.rstrip().endswith("END:VCARD")


def test_fixture_maps_every_apple_field_with_provenance(services):
    [contact] = contacts_from(services, services.apple_importer.import_file(FIXTURES / "apple" / "avery-halloway.vcf"))

    assert contact.nickname == "Aves"
    assert contact.tags == ["Friends", "Work"]
    assert contact.name.prefix == "Dr." and contact.name.suffix == "PhD"
    assert contact.organization.department == "Survey Division"
    assert [a.country_code for a in contact.addresses] == ["us", "us", "gb"]
    assert contact.addresses[0].street == "12 Juniper Row\nApt 3" and contact.addresses[0].is_primary
    assert contact.addresses[2].label == "Studio"
    assert contact.urls[0].label == "homepage"
    assert any(r.label == "spouse" and r.value == "Morgan Halloway" for r in contact.relationships)

    events = {e.kind: e for e in contact.events}
    assert events["birthday"].omit_year
    assert events["anniversary"].label == "anniversary" and events["anniversary"].value == "2014-06-21"
    assert events["alternate_birthday"].calendar == "chinese"

    assert [(s.service, s.username) for s in contact.social_profiles] == [("linkedin", "averyhalloway"), ("mastodon", "@aves@maps.example")]
    assert contact.social_profiles[0].value == "https://www.linkedin.example/in/averyhalloway"
    [skype] = contact.im_handles
    assert (skype.service or "").lower() == "skype" and skype.value == "skype:avery.halloway.example"
    assert "never call before 10am" in contact.notes[0].value and "\n" in contact.notes[0].value

    [photo] = contact.photos
    data = base64.b64decode(photo.value)
    assert data[:2] == b"\xff\xd8" and photo.size_bytes == len(data)
    assert photo.mime_type == "image/jpeg"
    assert [a.kind for a in photo.artifacts] == ["exchange_safe"]

    assert {(f.source, f.source_record_id) for f in contact.raw_fields} == {("apple_icloud", FIXTURE_UID)}
    [record] = contact.source_records
    assert (record.source, record.source_record_id) == ("apple_icloud", FIXTURE_UID)
    assert record.metadata["uid"] == FIXTURE_UID
    assert record.metadata["rev"] == "2026-11-30T18:22:41Z"
    assert record.metadata["prodid"].startswith("-//Apple Inc.")
    assert record.metadata["version"] == "3.0"
    assert record.metadata["import_label"] == "avery-halloway.vcf"
    assert contact.field_provenance["display_name"].source_field == "FN"
    assert contact.field_provenance["name.middle"].source_field == "item8.X-ABRELATEDNAMES"
    assert all(e.provenance.source_record_id == FIXTURE_UID for e in contact.emails)


def test_company_card_uses_org_for_kind_and_display_name(services):
    contact = import_vcard(services, "BEGIN:VCARD\nVERSION:3.0\nUID:acme\nN:;;;;\nORG:Acme Surveying;\nX-ABShowAs:COMPANY\nEND:VCARD\n")
    assert contact.kind == "org"
    assert contact.display_name == "Acme Surveying"
    assert contact.field_provenance["display_name"].source_field == "N"


def test_vcard4_org_kind_without_fn(services):
    contact = import_vcard(services, "BEGIN:VCARD\nVERSION:4.0\nUID:org4\nKIND:org\nORG:Harbor Lights\nEND:VCARD\n")
    assert (contact.kind, contact.display_name) == ("org", "Harbor Lights")
    assert contact.source_records[0].source == "vcard"  # no Apple PRODID or X-AB* properties


def test_uri_photo_is_kept_but_never_fetched(services):
    contact = import_vcard(services, "BEGIN:VCARD\nVERSION:4.0\nUID:uri\nFN:Remote Photo\nPHOTO;VALUE=uri:https://photos.example/remote.jpg\nEND:VCARD\n")
    [photo] = contact.photos
    assert (photo.uri, photo.value, photo.size_bytes, photo.artifacts) == ("https://photos.example/remote.jpg", "", 0, [])


def test_data_uri_photo_is_decoded(services):
    png, size = make_png_base64((64, 64))
    contact = import_vcard(services, f"BEGIN:VCARD\nVERSION:4.0\nUID:datauri\nFN:Inline Photo\nPHOTO:data:image/png;base64,{png}\nEND:VCARD\n")
    [photo] = contact.photos
    assert photo.size_bytes == size and photo.mime_type == "image/png"
    assert [a.kind for a in photo.artifacts] == ["exchange_safe"]


def test_syntax_error_yields_a_failed_report(services, store):
    report = services.apple_importer.import_text("BEGIN:VCARD\nVERSION:3.0\nFN:Broken\n")
    assert (report.failed, report.created) == (1, 0)
    assert "END:VCARD" in report.items[0].error
    assert store.count() == 0


def test_empty_file_yields_a_failed_report(services):
    report = services.apple_importer.import_text("hello, not a vcard")
    assert report.failed == 1 and "BEGIN:VCARD" in report.items[0].error


def test_a_1604_date_without_apples_flag_has_no_year(services):
    """iCloud often sends `BDAY:1604-05-02` without X-APPLE-OMIT-YEAR."""
    from app.schemas.contact import Event
    from tests.helpers import import_vcard

    lines = ["BEGIN:VCARD", "VERSION:3.0", "UID:b1", "FN:Juno Okafor", "N:Okafor;Juno;;;", "BDAY;value=date:1604-05-02", "item1.X-ABDATE:1604-06-03", "item1.X-ABLabel:_$!<Anniversary>!$_", "END:VCARD"]
    juno = import_vcard(services, "\r\n".join(lines) + "\r\n")
    assert [(e.kind, e.value, e.omit_year) for e in juno.events] == [("birthday", "--05-02", True), ("anniversary", "--06-03", True)]

    stored = {**juno.events[0].model_dump(), "value": "1604-05-02", "omit_year": False}  # saved before this rule
    assert Event.model_validate(stored).value == "--05-02"
    assert Event.model_validate({**stored, "value": "1904-05-02"}).value == "1904-05-02"
