from __future__ import annotations

import json
from datetime import UTC, datetime

from app.core.storage import ContactStore
from app.schemas.contact import (
    SyncRun,
)
from app.services.exporters.service import ExportService
from tests.helpers import FIXTURES, import_graph


def test_microsoft_import_export_mapping_round_trip(services, store):
    payload = {
        "id": "graph-1",
        "displayName": "Ethan Page",
        "givenName": "Ethan",
        "middleName": "River",
        "surname": "Page",
        "companyName": "PageTek",
        "department": "Engineering",
        "jobTitle": "Founder",
        "emailAddresses": [{"address": "ethan@example.com", "name": "Work"}],
        "businessPhones": ["+1-555-1111"],
        "mobilePhone": "+1-555-2222",
        "personalNotes": "hello",
        "@odata.etag": 'W/"abc"',
        "changeKey": "ck1",
    }
    contact = import_graph(services, [payload], cursor="delta-1")[0]
    exported = ExportService().export_contact(contact, "microsoft")
    assert contact.source_records[0].etag == 'W/"abc"'
    assert contact.source_records[0].change_key == "ck1"
    assert contact.source_records[0].sync_cursor == "delta-1"
    assert exported["displayName"] == "Ethan Page"
    assert exported["mobilePhone"] == "+1-555-2222"
    assert exported["emailAddresses"][0]["address"] == "ethan@example.com"


def test_sync_runs_persist_across_store_instances(tmp_database_url):
    db_url = tmp_database_url
    local_store = ContactStore(database_url=db_url)
    run_payload = {"sync_run_id": "sync-1", "source_system": "microsoft_365", "direction": "import", "started_at": datetime.now(UTC), "status": "completed", "cursor": "c1", "delta_token": "d1", "records_seen": 1, "records_created": 1, "config": {"tenant_id": "tenant"}}
    local_store.upsert_sync_run(SyncRun(**run_payload), [])
    loaded = ContactStore(database_url=db_url).list_sync_runs()
    assert loaded[0].sync_run_id == "sync-1"
    assert loaded[0].delta_token == "d1"


def test_graph_fixture_page_imports_core_fields(services, store):
    page = json.loads((FIXTURES / "microsoft" / "contacts.json").read_text())
    contacts = import_graph(services, page["value"])

    assert [contact.display_name for contact in contacts] == ["Avery Halloway", "Rowan Ellis"]
    avery = contacts[0]
    assert avery.organization.company == "Lantern & Finch Cartography"
    assert avery.source_records[0].change_key == page["value"][0]["changeKey"]
    assert [(phone.label, phone.value) for phone in avery.phones] == [("mobile", "+1 404 555 0142"), ("work", "+1 404 555 0199"), ("home", "+1 404 555 0110")]
    assert any(field.name == "SPOUSENAME" for field in avery.raw_fields)


# ---------------------------------------------------------------------- full Graph mapping


def test_graph_fixture_maps_every_field(services):
    page = json.loads((FIXTURES / "microsoft" / "contacts.json").read_text())
    avery, rowan = import_graph(services, page["value"])

    assert (avery.name.prefix, avery.name.first, avery.name.middle, avery.name.last, avery.name.suffix) == ("Dr.", "Avery", "Q.", "Halloway", "PhD")
    assert (avery.name.phonetic_first, avery.name.phonetic_last, avery.nickname) == ("AY-vuh-ree", "HAL-oh-way", "Aves")
    assert avery.field_provenance["name.suffix"].source_field == "generation"
    assert [(e.value, e.label, e.is_primary) for e in avery.emails] == [("avery@lanternfinch.example", None, True), ("avery.halloway@mail.example", None, False)]
    assert [(a.label, a.street, a.city, a.region, a.postal_code, a.country) for a in avery.addresses] == [
        ("home", "12 Juniper Row, Apt 3", "Decatur", "GA", "30030", "United States"),
        ("work", "200 Meridian Plaza, Suite 400", "Atlanta", "GA", "30303", "United States"),
    ]
    [birthday] = avery.events
    assert (birthday.kind, birthday.value, birthday.omit_year) == ("birthday", "1990-11-02", False)
    assert [(r.label, r.value) for r in avery.relationships] == [("spouse", "Morgan Halloway"), ("child", "Juniper"), ("child", "Wren"), ("manager", "Jordan Pike"), ("assistant", "Sam Ortiz")]
    assert [(i.service, i.value) for i in avery.im_handles] == [("sip", "sip:avery@lanternfinch.example")]
    assert [(u.label, u.value) for u in avery.urls] == [("work", "https://lanternfinch.example/avery")]
    assert avery.tags == ["Work"]
    assert avery.notes[0].value == "Prefers Signal over SMS."
    assert set(avery.source_records[0].metadata["raw_only"]) == {"officeLocation", "profession", "fileAs", "initials"}
    assert any(f.name == "OFFICELOCATION" for f in avery.raw_fields)

    assert (rowan.addresses, rowan.relationships, rowan.im_handles, rowan.tags, rowan.events) == ([], [], [], [], [])
    assert [(p.label, p.value, p.is_primary) for p in rowan.phones] == [("work", "+1 404 555 0177", True)]
    assert not any(f.name in {"HOMEPHONES", "CHILDREN"} for f in rowan.raw_fields)  # empty values aren't raw noise


def test_graph_birthday_without_year(services):
    [contact] = import_graph(services, [{"id": "noyear", "displayName": "No Year", "birthday": "1604-03-15T11:59:00Z"}])
    [event] = contact.events
    assert (event.value, event.omit_year) == ("--03-15", True)


def test_graph_reimport_is_idempotent_and_replaces_owned_phones(services, store):
    payload = {"id": "g-1", "displayName": "Graph Person", "mobilePhone": "+1 404 555 0001", "homePhones": ["+1 404 555 0002"], "categories": ["Work"]}
    import_graph(services, [payload])
    assert services.graph_importer.import_contacts([payload]).unchanged == 1

    changed = payload | {"mobilePhone": "+1 404 555 0003", "homePhones": []}
    [contact] = import_graph(services, [changed])
    assert [p.value for p in contact.phones] == ["+1 404 555 0003"]
    assert store.count() == 1


def test_graph_work_phones_export_back_to_business_phones(services):
    [contact] = import_graph(services, [{"id": "g-2", "displayName": "Round Trip", "businessPhones": ["+1 404 555 0199"], "mobilePhone": "+1 404 555 0142"}])
    exported = ExportService().export_contact(contact, "microsoft")
    assert exported["businessPhones"] == ["+1 404 555 0199"]
    assert exported["mobilePhone"] == "+1 404 555 0142"
