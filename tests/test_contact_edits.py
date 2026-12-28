"""Editing, creating and deleting contacts by hand (PATCH / POST /contacts/new / DELETE)."""

from __future__ import annotations

import pytest

from app.schemas.contact import SyncJob
from tests.fake_icloud import FakeICloud
from tests.helpers import api_client, bearer_headers, google_account, import_vcard, microsoft_account


def card(uid: str, fn: str, *, emails: tuple[str, ...] = (), tel: str | None = None, title: str | None = None, extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    lines = ["BEGIN:VCARD", "VERSION:3.0", "PRODID:-//Apple Inc.//macOS 15.2//EN", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;"]
    lines += [f"EMAIL;type=INTERNET:{email}" for email in emails]
    if tel:
        lines.append(f"TEL;type=CELL:{tel}")
    if title:
        lines.append(f"TITLE:{title}")
    lines += [line for line in extra.strip().splitlines() if line]
    lines.append("END:VCARD")
    return "\r\n".join(lines) + "\r\n"


def etag(client, contact_id: str) -> str:
    response = client.get(f"/contacts/{contact_id}")
    assert response.status_code == 200
    return response.headers["ETag"]


def patch(client, contact_id: str, body: dict, *, expect: int = 200, if_match: str | None = None):
    response = client.patch(f"/contacts/{contact_id}", json=body, headers={"If-Match": if_match or etag(client, contact_id)})
    assert response.status_code == expect, response.text
    return response


def remove(field: str, index: int, current: dict) -> dict:
    return {"field": field, "op": "remove", "index": index, "current": current}


# ---------------------------------------------------------------------- removed values stay removed


def test_a_removed_source_value_does_not_come_back_on_the_next_import(app, services, store):
    """Written before the code: a value you removed by hand is like a mirror base, not a fresh import."""
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com", "old@example.com"), tel="+1 404 555 0100"))
    client = api_client(app)
    patch(client, ada.contact_id, {"lists": [remove("emails", 1, {"value": "old@example.com"})]})
    assert [e.value for e in store.get(ada.contact_id).emails] == ["ada@example.com"]

    # The unchanged record again: nothing comes back.
    services.apple_importer.import_text(card("ada", "Ada Lovelace", emails=("ada@example.com", "old@example.com"), tel="+1 404 555 0100"))
    assert [e.value for e in store.get(ada.contact_id).emails] == ["ada@example.com"]

    # The record changes something else: its other change is taken, the removed email stays removed.
    services.apple_importer.import_text(card("ada", "Ada Lovelace", emails=("ada@example.com", "old@example.com"), tel="+1 404 555 0199"))
    contact = store.get(ada.contact_id)
    assert [e.value for e in contact.emails] == ["ada@example.com"]
    assert [p.value for p in contact.phones] == ["+1 404 555 0199"]

    # The source drops it too, then adds it again later: that's a new value, and it's taken.
    services.apple_importer.import_text(card("ada", "Ada Lovelace", emails=("ada@example.com",), tel="+1 404 555 0199"))
    assert store.get(ada.contact_id).suppressed == []
    services.apple_importer.import_text(card("ada", "Ada Lovelace", emails=("ada@example.com", "old@example.com"), tel="+1 404 555 0199"))
    assert [e.value for e in store.get(ada.contact_id).emails] == ["ada@example.com", "old@example.com"]


def test_a_cleared_or_edited_source_scalar_is_not_overwritten_unless_the_source_changes_it(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",), title="Analyst"))
    client = api_client(app)
    patch(client, ada.contact_id, {"set": {"organization.title": None, "nickname": "Countess"}})
    contact = store.get(ada.contact_id)
    assert contact.organization.title is None and contact.field_provenance["organization.title"].source == "manual"

    # Another field changes at the source: the cleared title stays cleared, and no conflict opens.
    services.apple_importer.import_text(card("ada", "Ada Lovelace", emails=("ada@example.com",), title="Analyst", tel="+1 404 555 0100"))
    contact = store.get(ada.contact_id)
    assert contact.organization.title is None and contact.conflicts == []

    # The source changes the title itself: both sides changed it, so that's a conflict, not an overwrite.
    services.apple_importer.import_text(card("ada", "Ada Lovelace", emails=("ada@example.com",), title="Engineer", tel="+1 404 555 0100"))
    contact = store.get(ada.contact_id)
    assert contact.organization.title is None
    [conflict] = contact.conflicts
    assert conflict.field == "organization.title" and conflict.values == ["", "Engineer"]


def test_an_edited_source_value_becomes_manual_and_the_old_one_is_not_re_added(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",), tel="+1 404 555 0100"))
    client = api_client(app)
    phone = store.get(ada.contact_id).phones[0]
    patch(client, ada.contact_id, {"lists": [{"field": "phones", "op": "update", "index": 0, "current": {"value": phone.value}, "item": {"value": "+1 404 555 0111", "label": "work"}}]})
    [edited] = store.get(ada.contact_id).phones
    assert (edited.value, edited.label, edited.provenance.source) == ("+1 404 555 0111", "work", "manual")

    services.apple_importer.import_text(card("ada", "Ada Lovelace", emails=("ada@example.com", "new@example.com"), tel="+1 404 555 0100"))
    contact = store.get(ada.contact_id)
    assert [p.value for p in contact.phones] == ["+1 404 555 0111"]
    assert [e.value for e in contact.emails] == ["ada@example.com", "new@example.com"]


def test_a_removed_tag_does_not_come_back(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",), extra="CATEGORIES:Family,Work"))
    client = api_client(app)
    patch(client, ada.contact_id, {"tags": ["Work", "Friends"]})
    services.apple_importer.import_text(card("ada", "Ada Lovelace", emails=("ada@example.com",), tel="+1 404 555 0100", extra="CATEGORIES:Family,Work"))
    assert store.get(ada.contact_id).tags == ["Work", "Friends"]


# ---------------------------------------------------------------------- the PATCH itself


def test_patch_sets_scalars_and_list_items_with_manual_provenance(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",)))
    client = api_client(app)
    response = patch(client, ada.contact_id, {
        "set": {"organization.company": "Analytical Engines", "name.middle": "King"},
        "lists": [
            {"field": "emails", "op": "add", "item": {"value": "ada@work.example", "label": "work"}},
            {"field": "events", "op": "add", "item": {"kind": "birthday", "value": "1815-12-10"}},
            {"field": "events", "op": "add", "item": {"kind": "anniversary", "value": "07-08", "omit_year": True}},
            {"field": "addresses", "op": "add", "item": {"street": "1 Engine Way", "city": "London", "country": "UK", "label": "home"}},
            {"field": "notes", "op": "add", "item": {"value": "Met at the Babbage salon."}},
        ],
    })
    assert response.headers["ETag"] != ada.sync_seq
    contact = store.get(ada.contact_id)
    assert contact.organization.company == "Analytical Engines" and contact.name.middle == "King"
    assert contact.display_name == "Ada King Lovelace"  # it was derived from the name, so it follows it
    assert contact.field_provenance["organization.company"].source == "manual"
    work = contact.emails[1]
    assert (work.value, work.type, work.label, work.provenance.source, work.provenance.source_record_id) == ("ada@work.example", "email", "work", "manual", ada.contact_id)
    assert [(e.kind, e.value, e.omit_year) for e in contact.events] == [("birthday", "1815-12-10", False), ("anniversary", "--07-08", True)]
    assert contact.addresses[0].city == "London" and contact.notes[0].value == "Met at the Babbage salon."
    assert "analytical" in store.list("analytical")[0].organization.company.lower()  # search text follows


def test_an_explicit_display_name_is_kept_when_the_name_changes(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",)))
    client = api_client(app)
    patch(client, ada.contact_id, {"set": {"display_name": "Countess Lovelace"}})
    patch(client, ada.contact_id, {"set": {"name.first": "Augusta"}})
    assert store.get(ada.contact_id).display_name == "Countess Lovelace"


def test_a_company_goes_by_its_company_name(app, services, store):
    client = api_client(app)
    made = client.post("/contacts/new", json={"kind": "org", "name": {"first": "Verity"}, "nickname": "V", "organization": {"company": "Verity Cameras"}}).json()
    assert (made["kind"], made["display_name"]) == ("org", "Verity Cameras")
    patch(client, made["contact_id"], {"set": {"nickname": "VC"}})
    assert store.get(made["contact_id"]).display_name == "Verity Cameras"  # not the nickname
    patch(client, made["contact_id"], {"set": {"organization.company": "Verity Inc"}})
    assert store.get(made["contact_id"]).display_name == "Verity Inc"

    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",)))
    patch(client, ada.contact_id, {"set": {"kind": "org", "organization.company": "Lovelace Ltd"}})
    assert store.get(ada.contact_id).display_name == "Lovelace Ltd"
    patch(client, ada.contact_id, {"set": {"kind": "individual"}})
    contact = store.get(ada.contact_id)
    assert (contact.kind, contact.display_name) == ("individual", "Ada Lovelace")
    patch(client, ada.contact_id, {"set": {"display_name": "The Countess"}})
    patch(client, ada.contact_id, {"set": {"kind": "org"}})
    assert store.get(ada.contact_id).display_name == "The Countess"  # a chosen name stays


def test_patch_needs_a_current_etag(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",)))
    client = api_client(app)
    missing = client.patch(f"/contacts/{ada.contact_id}", json={"set": {"nickname": "A"}})
    assert missing.status_code == 428
    stale = etag(client, ada.contact_id)
    patch(client, ada.contact_id, {"set": {"nickname": "A"}}, if_match=stale)
    # The second editor still has the old version: refused, and nothing is overwritten.
    patch(client, ada.contact_id, {"set": {"nickname": "B"}}, if_match=stale, expect=412)
    assert store.get(ada.contact_id).nickname == "A"


def test_a_sync_landing_between_read_and_write_is_a_412(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",)))
    client = api_client(app)
    seen = etag(client, ada.contact_id)
    services.apple_importer.import_text(card("ada", "Ada Lovelace", emails=("ada@example.com",), title="Analyst"))
    response = patch(client, ada.contact_id, {"set": {"nickname": "A"}}, if_match=seen, expect=412)
    assert response.json()["detail"].startswith("The contact changed")
    assert store.get(ada.contact_id).organization.title == "Analyst"


def test_the_store_refuses_a_write_on_a_stale_sequence(services, store):
    from app.core.storage import StaleWrite

    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",)))
    seen = store.get(ada.contact_id)
    store.upsert(seen.model_copy(update={"nickname": "first"}), expected_seq=seen.sync_seq)
    with pytest.raises(StaleWrite):
        store.upsert(seen.model_copy(update={"nickname": "second"}), expected_seq=seen.sync_seq)
    assert store.get(ada.contact_id).nickname == "first"


def test_a_stale_index_or_bad_edit_is_rejected(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com", "two@example.com")))
    client = api_client(app)
    patch(client, ada.contact_id, {"lists": [remove("emails", 0, {"value": "two@example.com"})]}, expect=409)
    patch(client, ada.contact_id, {"lists": [remove("emails", 5, {"value": "two@example.com"})]}, expect=409)
    patch(client, ada.contact_id, {"lists": [{"field": "emails", "op": "add", "item": {"value": "ADA@example.com"}}]}, expect=422)  # already there
    patch(client, ada.contact_id, {"lists": [{"field": "emails", "op": "add", "item": {"value": "  "}}]}, expect=422)
    patch(client, ada.contact_id, {"lists": [{"field": "events", "op": "add", "item": {"kind": "birthday", "value": "1815-02-30"}}]}, expect=422)
    patch(client, ada.contact_id, {"set": {"source_records": []}}, expect=422)
    patch(client, ada.contact_id, {"set": {"kind": "robot"}}, expect=422)
    assert [e.value for e in store.get(ada.contact_id).emails] == ["ada@example.com", "two@example.com"]


def test_a_card_that_repeats_a_value_can_still_be_edited(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com", "ada@example.com")))
    assert len(store.get(ada.contact_id).emails) == 2  # one card's own repetition is kept as written
    client = api_client(app)
    patch(client, ada.contact_id, {"lists": [{"field": "emails", "op": "add", "item": {"value": "new@example.com"}}]})
    assert [e.value for e in store.get(ada.contact_id).emails] == ["ada@example.com", "ada@example.com", "new@example.com"]


def test_editing_a_field_closes_its_open_conflict(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",), title="Analyst"))
    client = api_client(app)
    patch(client, ada.contact_id, {"set": {"organization.title": "Countess"}})
    services.apple_importer.import_text(card("ada", "Ada Lovelace", emails=("ada@example.com",), title="Engineer"))
    services.reviews.ensure_conflict_reviews()
    assert [c.status for c in store.get(ada.contact_id).conflicts] == ["open"]
    patch(client, ada.contact_id, {"set": {"organization.title": "Mathematician"}})
    [conflict] = store.get(ada.contact_id).conflicts
    assert conflict.status == "resolved" and conflict.resolution_note == "Edited in Weaver"
    assert not [r for r in store.list_reviews("open") if r.review_type == "conflict"]


# ---------------------------------------------------------------------- delete and restore


def test_delete_is_soft_listed_in_trash_and_restorable(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",)))
    client = api_client(app)
    deleted = client.delete(f"/contacts/{ada.contact_id}")
    assert deleted.status_code == 200 and deleted.json()["retention_state"] == "deleted"
    assert client.get("/contacts").json() == []
    trash = client.get("/contacts", params={"retention_state": "deleted"})
    assert [c["contact_id"] for c in trash.json()] == [ada.contact_id] and trash.headers["X-Total-Count"] == "1"
    assert client.delete(f"/contacts/{ada.contact_id}").status_code == 409  # already deleted
    assert store.get(ada.contact_id) is not None  # never hard-deleted
    restored = client.post(f"/contacts/{ada.contact_id}/restore")
    assert restored.json()["retention_state"] == "active"
    assert [c["contact_id"] for c in client.get("/contacts").json()] == [ada.contact_id]


def test_delete_with_a_stale_etag_is_refused(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",)))
    client = api_client(app)
    seen = etag(client, ada.contact_id)
    patch(client, ada.contact_id, {"set": {"nickname": "A"}})
    assert client.delete(f"/contacts/{ada.contact_id}", headers={"If-Match": seen}).status_code == 412
    assert store.get(ada.contact_id).retention_state == "active"


# ---------------------------------------------------------------------- create


def test_create_makes_a_manual_contact(app, services, store):
    client = api_client(app)
    response = client.post("/contacts/new", json={"name": {"first": "Grace", "last": "Hopper"}, "organization": {"company": "Navy"}, "emails": [{"value": "grace@example.com", "label": "work"}], "phones": [{"value": "+1 202 555 0100"}], "tags": ["Work"]})
    assert response.status_code == 201, response.text
    assert response.headers["ETag"]
    body = response.json()
    assert body["display_name"] == "Grace Hopper" and body["link_state"] == "unlinked"
    contact = store.get(body["contact_id"])
    assert contact.emails[0].provenance.source == "manual" and contact.phones[0].type == "tel"
    assert contact.field_provenance["name.first"].source == "manual" and contact.tags == ["Work"]
    assert store.list_reviews("open") == []


def test_create_needs_something_to_call_the_contact(app):
    client = api_client(app)
    assert client.post("/contacts/new", json={"phones": [{"value": "+1 202 555 0100"}]}).status_code == 422


def test_create_runs_the_duplicate_checks(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",)))
    client = api_client(app)
    shared = client.post("/contacts/new", json={"name": {"first": "Augusta", "last": "King"}, "emails": [{"value": "ADA@example.com"}]}).json()
    by_name = client.post("/contacts/new", json={"name": {"first": "Ada", "last": "Lovelace"}}).json()
    assert shared["link_state"] == by_name["link_state"] == "needs-review"
    reviews = sorted((r.payload.get("match", "identifier"), r.related_contact_ids) for r in store.list_reviews("open") if r.review_type == "merge")
    assert reviews == [("identifier", [shared["contact_id"], ada.contact_id]), ("name", [by_name["contact_id"], ada.contact_id])]


# ---------------------------------------------------------------------- agent API


def test_agent_patch_needs_write_scope_and_is_attributed(app, services, store):
    ada = import_vcard(services, card("ada", "Ada Lovelace", emails=("ada@example.com",)))
    reader = api_client(app, scopes=("read",))
    compact = reader.get(f"/api/v1/contacts/{ada.contact_id}").json()
    body = {"set": {"organization.title": "Countess"}, "lists": [{"field": "phones", "op": "add", "item": {"value": "+44 20 7946 0000", "label": "home"}}]}
    assert reader.patch(f"/api/v1/contacts/{ada.contact_id}", json=body, headers={"If-Match": compact["etag"]}).status_code == 403
    from fastapi.testclient import TestClient

    writer = TestClient(app, headers=bearer_headers(app, ("read", "write"), label="Annie"))
    assert writer.patch(f"/api/v1/contacts/{ada.contact_id}", json=body).status_code == 428
    response = writer.patch(f"/api/v1/contacts/{ada.contact_id}", json=body, headers={"If-Match": compact["etag"]})
    assert response.status_code == 200, response.text
    assert response.json()["organization"]["title"] == "Countess" and response.json()["etag"] != compact["etag"]
    contact = store.get(ada.contact_id)
    assert (contact.field_provenance["organization.title"].source, contact.field_provenance["organization.title"].source_record_id) == ("agent", "Annie")
    assert (contact.phones[0].provenance.source, contact.phones[0].provenance.source_record_id) == ("agent", "Annie")
    assert writer.patch(f"/api/v1/contacts/{ada.contact_id}", json=body, headers={"If-Match": compact["etag"]}).status_code == 412
    assert "update_contact" in {op["operationId"] for path in writer.get("/api/v1/openapi.json").json()["paths"].values() for op in path.values()}


# ---------------------------------------------------------------------- round trips to each two-way connector


def _run(services, job) -> dict[str, tuple]:
    _, job_run = services.sync_jobs.run_job(job.job_id)
    assert job_run.status == "completed", job_run.error_summary
    return {r["direction"]: services.store.get_sync_run(r["sync_run_id"]) for r in job_run.metadata["sync_runs"]}


def _outlook(app, services):
    account, fake = microsoft_account(services)
    return services.sync_jobs.create_job(SyncJob(name="Outlook", source_system="microsoft_365", direction="two_way", config={"account_id": account.account_id, "all_contacts": True, "apply": True})), "microsoft_365"


def _icloud(app, services):
    fake = FakeICloud()
    services.icloud_sync.transport = fake.transport
    services.icloud_sync.sleep = lambda _s: None
    created = api_client(app).post("/admin/accounts", json={"tenant_id": "default", "provider": "apple", "username": fake.username, "auth_mode": "basic", "secret_value": fake.password})
    return services.sync_jobs.create_job(SyncJob(name="iCloud", source_system="icloud_carddav", direction="two_way", config={"account_id": created.json()["account_id"], "all_contacts": True, "apply": True})), "apple_icloud"


def _google(app, services):
    account, _fake = google_account(services)
    return services.sync_jobs.create_job(SyncJob(name="gmail", source_system="google_people", direction="two_way", config={"account_id": account.account_id, "all_contacts": True, "apply": True})), "google_people"


CONNECTORS = {"outlook": _outlook, "icloud": _icloud, "google": _google}


def _mirror(store, contact_id: str, source: str):
    return next(r for r in store.get(contact_id).source_records if r.source == source and r.metadata.get("mirror"))


@pytest.mark.parametrize("connector", sorted(CONNECTORS))
def test_an_edit_waits_until_each_two_way_connector_is_turned_on(app, services, store, connector):
    grace = import_vcard(services, card("w-grace", "Grace Hopper", emails=("grace@example.com",), tel="+1 202 555 0100"))
    job, source = CONNECTORS[connector](app, services)
    _run(services, job)
    _mirror(store, grace.contact_id, source)
    job.config = {**job.config, "apply": False}
    services.store.upsert_sync_job(job)

    client = api_client(app)
    phone = store.get(grace.contact_id).phones[0]
    patch(client, grace.contact_id, {"lists": [
        {"field": "phones", "op": "update", "index": 0, "current": {"value": phone.value}, "item": {"value": "+1 202 555 0199", "label": "mobile"}},
        {"field": "emails", "op": "add", "item": {"value": "grace@navy.example"}},
    ]})
    _, items = _run(services, job)["export"]
    [update] = [i for i in items if i.action == "update"]
    assert update.status == "planned" and update.contact_id == grace.contact_id
    assert not [i for i in items if i.status == "applied"]


@pytest.mark.parametrize("connector", sorted(CONNECTORS))
def test_deleting_a_contact_deletes_it_from_each_connector_and_restore_brings_it_back(app, services, store, connector):
    grace = import_vcard(services, card("w-grace", "Grace Hopper", emails=("grace@example.com",)))
    job, source = CONNECTORS[connector](app, services)
    _run(services, job)
    record = _mirror(store, grace.contact_id, source)

    client = api_client(app)
    assert client.delete(f"/contacts/{grace.contact_id}").status_code == 200
    _, items = _run(services, job)["export"]
    assert [(i.action, i.status, i.source_record_id) for i in items] == [("delete", "applied", record.source_record_id)]
    assert not store.list_reviews("open")

    client.post(f"/contacts/{grace.contact_id}/restore")
    _, items = _run(services, job)["export"]
    assert [(i.action, i.status) for i in items] == [("create", "applied")]
    assert _mirror(store, grace.contact_id, source)
