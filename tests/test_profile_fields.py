"""Profile fields (gender, deceased, how we met, food, custom fields, past jobs).

Round trips through every mapping (vCard Apple and generic, Google People, Google CSV), the Graph
notes block, editing, provenance and conflicts, search, the agent view, deceased contacts leaving
dates and keep in touch, the vCard guard for cards that come back without Weaver's lines, and the
one-time backfill from records imported before profile fields existed.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from app.schemas.contact import Contact, CustomField, Event, PastOrganization, Provenance, Suppression
from app.services.dates import upcoming
from app.services.exporters.google_csv import GoogleCSVExporter
from app.services.exporters.microsoft_graph import MicrosoftGraphExporter
from app.services.exporters.vcard import VCardExporter
from app.services.google_people_mapping import parse_person, serialize
from app.services.ingest import list_key, parse_scalar
from app.services.profile_backfill import ProfileBackfill
from app.services.profile_fields import gender_from_vcard, gender_to_vcard, normalize_gender
from app.services.vcard.parser import parse_cards
from tests.helpers import api_client, bearer_headers, import_vcard
from tests.test_carddav import BOOK, card
from tests.test_carddav_writes import Device, edit
from tests.test_dates import _feed

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
PROV = Provenance(source="manual", source_record_id="c", source_field="f", imported_at=NOW)
PROFILE = ("gender", "deceased", "how_we_met", "food_preferences")


def profiled(**changes) -> Contact:
    contact = Contact(
        created_at=NOW, updated_at=NOW, display_name="Juno Vale", gender="nonbinary", deceased=True,
        how_we_met="Climbing gym, spring 2019; via Rowan", food_preferences="Vegetarian, no nuts",
        custom_fields=[CustomField(key="Shirt size", value="M", provenance=PROV), CustomField(key="Team; side", value="Blue, mostly", provenance=PROV)],
        past_organizations=[PastOrganization(company="Acme, Inc.", title="Engineer", department="R&D", start="2015-03", end="2019", provenance=PROV), PastOrganization(company="Initech", start="2012", provenance=PROV)],
        events=[Event(kind="deceased", value="2024-05-01", provenance=PROV)],
    )
    return contact.model_copy(update=changes)


def profile_of(contact: Contact) -> dict:
    return {
        **{path: getattr(contact, path) for path in PROFILE},
        "custom": [(f.key, f.value) for f in contact.custom_fields],
        "past": [(j.company, j.title, j.department, j.start, j.end) for j in contact.past_organizations],
        "events": [(e.kind, e.value, e.label) for e in contact.events],
    }


# ---------------------------------------------------------------------- mappings


@pytest.mark.parametrize("profile", ["apple", "generic"])
def test_vcard_round_trips_every_profile_field(services, profile):
    original = profiled()
    text = VCardExporter(profile).serialize(original)
    assert "X-WEAVER-HOW-WE-MET:Climbing gym\\, spring 2019\\; via Rowan" in text
    assert ("DEATHDATE:20240501" in text) if profile == "generic" else ("X-ABLabel:Deceased" in text)
    back = services.apple_importer.parse_card(parse_cards(text)[0]).fragment
    assert profile_of(back) == profile_of(original)
    # Re-exporting the import replays nothing twice (X-WEAVER-* lines are regenerated, not kept raw).
    assert VCardExporter(profile).serialize(back.model_copy(update={"contact_id": original.contact_id})).count("X-WEAVER-CUSTOM") == 2


def test_gender_in_vcard_keeps_the_words_and_free_text():
    for gender in ("male", "female", "other", "unknown", "nonbinary", "Two-spirit"):
        sex, _, text = gender_to_vcard(gender).partition(";")
        assert gender_from_vcard(sex, text) == gender
    assert normalize_gender(" Male ") == "male" and normalize_gender("") is None
    assert gender_from_vcard("F") == "female" and gender_from_vcard("O", "agender") == "agender"


def test_google_people_round_trip_uses_native_homes():
    out = serialize(profiled())
    assert out["genders"] == [{"value": "nonbinary"}]
    assert out["userDefined"][:3] == [{"key": "How we met", "value": "Climbing gym, spring 2019; via Rowan"}, {"key": "Food preferences", "value": "Vegetarian, no nuts"}, {"key": "Deceased", "value": "yes"}]
    assert out["organizations"][0] == {"name": "Acme, Inc.", "title": "Engineer", "department": "R&D", "startDate": {"year": 2015, "month": 3}, "endDate": {"year": 2019}, "current": False}
    assert {"date": {"year": 2024, "month": 5, "day": 1}, "type": "Deceased"} in out["events"]
    back = parse_person({**out, "resourceName": "people/c1"}, {}).fragment
    assert profile_of(back) == profile_of(profiled())


def test_google_people_current_job_stays_current_and_unspecified_gender_is_none():
    person = {"resourceName": "people/c2", "organizations": [{"name": "Now Co", "current": True, "metadata": {"primary": True}}, {"name": "Then Co", "endDate": {"year": 2020, "month": 6}}, {"name": "Side gig"}], "genders": [{"value": "unspecified"}]}
    c = parse_person(person, {}).fragment
    assert c.organization.company == "Now Co" and [(j.company, j.end) for j in c.past_organizations] == [("Then Co", "2020-06")]
    assert c.gender is None


def test_google_csv_round_trips_through_custom_field_columns(services):
    original = profiled()
    rows = GoogleCSVExporter().serialize_many([original])
    assert "Custom Field 1 - Label" in rows and "Gender" in rows
    back = services.google_importer.import_text(rows)
    contact = services.store.get(back.contact_ids[0])
    assert profile_of(contact) == profile_of(original)


def test_graph_shows_profile_fields_in_its_notes_block():
    notes = MicrosoftGraphExporter().serialize(profiled())["personalNotes"]
    for line in ("Gender: nonbinary", "Deceased: yes", "How we met: Climbing gym", "Food preferences: Vegetarian", "Shirt size: M", "Past job: Acme, Inc. (Engineer, R&D) 2015-03–2019", "Past job: Initech 2012", "Date (deceased): 2024-05-01"):
        assert line in notes, line


# ---------------------------------------------------------------------- editing, provenance, search


def _patch(client, contact_id: str, body: dict, expect: int = 200):
    etag = client.get(f"/contacts/{contact_id}").headers["ETag"]
    response = client.patch(f"/contacts/{contact_id}", json=body, headers={"If-Match": etag})
    assert response.status_code == expect, response.text
    return response.json()


def test_editing_profile_fields_and_ending_a_job(app, services):
    client = api_client(app)
    created = client.post("/contacts/new", json={"name": {"first": "Rowan", "last": "Hale"}, "organization": {"company": "Globex", "title": "Analyst"}, "how_we_met": "Book club", "gender": "Female", "custom_fields": [{"key": "Coffee", "value": "Flat white"}]})
    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["gender"], body["how_we_met"], body["custom_fields"][0]["key"]) == ("female", "Book club", "Coffee")
    cid = body["contact_id"]
    # "Ended this job": the current organization moves into the history, in one edit.
    ended = _patch(client, cid, {"set": {"organization.company": None, "organization.title": None}, "lists": [{"field": "past_organizations", "op": "add", "item": {"company": "Globex", "title": "Analyst", "end": "2026-12"}}]})
    assert ended["organization"].get("company") is None and ended["past_organizations"][0]["company"] == "Globex"
    assert ended["past_organizations"][0]["provenance"]["source"] == "manual"
    updated = _patch(client, cid, {"set": {"food_preferences": "Pescatarian", "deceased": True}, "lists": [{"field": "custom_fields", "op": "update", "index": 0, "current": {"key": "Coffee", "value": "Flat white"}, "item": {"key": "Coffee", "value": "Cortado"}}]})
    assert updated["deceased"] is True and updated["custom_fields"][0]["value"] == "Cortado"
    _patch(client, cid, {"set": {"deceased": "yes"}}, expect=422)
    _patch(client, cid, {"lists": [{"field": "past_organizations", "op": "add", "item": {"company": "X", "start": "spring"}}]}, expect=422)
    _patch(client, cid, {"lists": [{"field": "custom_fields", "op": "add", "item": {"key": "Only a key"}}]}, expect=422)
    _patch(client, cid, {"lists": [{"field": "events", "op": "add", "item": {"kind": "deceased", "value": "2026-12-01"}}]})

    found = {c["contact_id"] for c in client.get("/contacts", params={"q": "cortado"}).json()}
    assert cid in found
    assert cid in {c["contact_id"] for c in client.get("/contacts", params={"q": "globex"}).json()}
    assert cid in {c["contact_id"] for c in client.get("/contacts", params={"q": "book club"}).json()}


def test_a_changed_import_of_a_hand_edited_profile_field_is_a_conflict(app, services):
    text = card("juno-1", "Juno Vale", email="juno@example.com", extra="X-WEAVER-HOW-WE-MET:At a wedding\nX-WEAVER-DECEASED:TRUE")
    juno = import_vcard(services, text)
    assert (juno.how_we_met, juno.deceased, juno.field_provenance["how_we_met"].source) == ("At a wedding", True, "apple_icloud")
    _patch(api_client(app), juno.contact_id, {"set": {"how_we_met": "At Rowan's wedding"}})
    import_vcard(services, text.replace("At a wedding", "At the reception"))
    after = services.store.get(juno.contact_id)
    assert after.how_we_met == "At Rowan's wedding"
    [conflict] = [c for c in after.conflicts if c.status == "open"]
    assert conflict.field == "how_we_met" and conflict.values == ["At Rowan's wedding", "At the reception"]
    assert parse_scalar("deceased", "true") is True and parse_scalar("deceased", "false") is False


def test_agent_view_has_the_profile(app, services):
    contact = services.store.upsert(profiled())
    agent = TestClient(app, headers=bearer_headers(app, ["read"]))
    view = agent.get(f"/api/v1/contacts/{contact.contact_id}").json()
    assert view["how_we_met"].startswith("Climbing gym") and view["food_preferences"] == "Vegetarian, no nuts" and view["deceased"] is True
    assert view["past_jobs"][0] == {"company": "Acme, Inc.", "title": "Engineer", "department": "R&D", "from": "2015-03", "to": "2019"}
    assert view["custom_fields"][0] == {"key": "Shirt size", "value": "M"}


# ---------------------------------------------------------------------- deceased


def test_deceased_contacts_leave_dates_feeds_and_keep_in_touch(app, services):
    client = api_client(app)
    birthday = Event(kind="birthday", value="1980-12-25", provenance=PROV)
    alive = services.store.upsert(Contact(created_at=NOW, updated_at=NOW, display_name="Rowan Hale", events=[birthday]))
    flagged = services.store.upsert(Contact(created_at=NOW, updated_at=NOW, display_name="Iris Moss", deceased=True, events=[birthday]))
    dated = services.store.upsert(Contact(created_at=NOW, updated_at=NOW, display_name="Ezra Lund", events=[birthday, Event(kind="deceased", value="2025-01-02", provenance=PROV)]))
    names = [d.display_name for d in upcoming(services.store.list_bare(), date(2026, 12, 20), 10).dates]
    assert names == ["Rowan Hale"]
    for contact in (alive, flagged, dated):
        assert client.put(f"/contacts/{contact.contact_id}/keep-in-touch", json={"days": 7}).status_code == 200
    overdue = [c["display_name"] for c in client.get("/due", params={"today": "2026-12-20", "days": 10}).json()["overdue_contacts"]]
    assert overdue == ["Rowan Hale"]
    _, path = _feed(app)
    ics = TestClient(app).get(f"/{path}").text
    assert "Rowan Hale" in ics and "Iris Moss" not in ics and "Ezra Lund" not in ics


# ---------------------------------------------------------------------- vCard devices and iCloud


def test_a_device_card_without_weaver_lines_keeps_the_profile(app, services):
    ada = import_vcard(services, card("ada-1", "Ada Lovelace", email="ada@example.com", extra="TITLE:Mathematician"))
    _patch(api_client(app), ada.contact_id, {"set": {"how_we_met": "At the salon", "gender": "female"}, "lists": [{"field": "custom_fields", "op": "add", "item": {"key": "Tea", "value": "Earl Grey"}}]})
    phone = Device(app)
    served, etag, _ = phone.get(ada.contact_id)
    assert "X-WEAVER-HOW-WE-MET:At the salon" in served and "GENDER:F" in served
    # The iPhone saved a title change and, not knowing them, dropped Weaver's lines.
    stripped = "\r\n".join(line for line in served.replace("\r\n ", "").split("\r\n") if not line.startswith(("X-WEAVER-", "GENDER"))) + "\r\n"
    assert phone.put(f"{BOOK}{ada.contact_id}.vcf", edit(stripped, drop="TITLE", add=["TITLE:Countess"]), **{"If-Match": etag}).status_code == 204
    after = services.store.get(ada.contact_id)
    assert after.organization.title == "Countess"
    assert (after.how_we_met, after.gender, [(f.key, f.value) for f in after.custom_fields]) == ("At the salon", "female", [("Tea", "Earl Grey")])
    # A client that keeps the lines can still change them.
    served, etag, _ = phone.get(ada.contact_id)
    assert phone.put(f"{BOOK}{ada.contact_id}.vcf", served.replace("X-WEAVER-HOW-WE-MET:At the salon", "X-WEAVER-HOW-WE-MET:At a lecture"), **{"If-Match": etag}).status_code == 204
    assert services.store.get(ada.contact_id).how_we_met == "At a lecture"


# ---------------------------------------------------------------------- backfill


def _google_person() -> dict:
    return {"resourceName": "people/c9", "etag": "e9", "names": [{"givenName": "Sol", "familyName": "Reyes"}], "genders": [{"value": "male"}], "userDefined": [{"key": "Locker", "value": "42"}, {"key": "How we met", "value": "Hackathon"}], "organizations": [{"name": "Now Co"}, {"name": "Old Co", "current": False}]}


def test_backfill_gives_contacts_what_their_records_say_once(services):
    parsed = parse_person(_google_person(), {})
    item = services.ingest.ingest(parsed)
    contact = services.store.get(item.contact_id)
    # As if imported before profile fields existed: the record says more than the contact holds.
    contact.custom_fields, contact.past_organizations, contact.gender, contact.how_we_met = [], [], None, None
    for path in ("gender", "how_we_met"):
        contact.field_provenance.pop(path, None)
    contact.suppressed.append(Suppression(field="custom_fields", source="google_people", source_record_id="people/c9", value=list_key("custom_fields", CustomField(key="Locker", value="42", provenance=PROV)), at=NOW))
    services.store.upsert(contact)

    backfill = ProfileBackfill(services.store, services.apple_importer, services.google_importer)
    assert backfill.run() == 1
    after = services.store.get(contact.contact_id)
    assert (after.gender, after.how_we_met) == ("male", "Hackathon")
    assert after.field_provenance["how_we_met"].source_record_id == "people/c9"
    assert [f.key for f in after.custom_fields] == []  # "Locker" was removed by hand: it stays removed
    assert [(j.company, j.provenance.source) for j in after.past_organizations] == [("Old Co", "google_people")]
    assert backfill.run() == 0  # recorded as done

    # With the contact whole again, the Google export has nothing to change in those fields.
    desired = serialize(after)
    assert desired["genders"] == [{"value": "male"}] and {"key": "How we met", "value": "Hackathon"} in desired["userDefined"]


def test_backfill_reads_vcard_records_and_keeps_hand_set_values(services):
    juno = import_vcard(services, card("juno-2", "Juno Vale", email="juno2@example.com", extra="GENDER:F\nX-WEAVER-FOOD:Vegan\nX-WEAVER-CUSTOM:Pet;Cat"))
    contact = services.store.get(juno.contact_id)
    contact.custom_fields, contact.food_preferences, contact.gender = [], None, "nonbinary"
    contact.field_provenance.pop("food_preferences", None)
    services.store.upsert(contact)
    assert ProfileBackfill(services.store, services.apple_importer, services.google_importer).run() == 1
    after = services.store.get(juno.contact_id)
    assert (after.food_preferences, after.gender, [(f.key, f.value) for f in after.custom_fields]) == ("Vegan", "nonbinary", [("Pet", "Cat")])
    assert json.loads(json.dumps(after.model_dump(mode="json")))["custom_fields"][0]["provenance"]["source_record_id"] == "juno-2"


# ---------------------------------------------------------------------- the iCloud check


def test_the_icloud_check_writes_one_card_reports_and_deletes_it(app, services, capsys):
    import importlib.util
    from pathlib import Path

    from tests.fake_icloud import FakeICloud

    spec = importlib.util.spec_from_file_location("xprop", Path(__file__).parents[1] / "scripts" / "icloud_xprop_check.py")
    xprop = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(xprop)
    fake = FakeICloud(rewrite_on_put=True)
    services.icloud_sync.transport = fake.transport
    api_client(app).post("/admin/accounts", json={"tenant_id": "default", "provider": "apple", "username": fake.username, "auth_mode": "basic", "secret_value": fake.password})

    def phone_edit() -> None:  # a device that drops what it doesn't know
        [name] = fake.cards
        fake.put(name, "\r\n".join(line for line in fake.cards[name][0].split("\r\n") if not line.startswith(("X-WEAVER-", "GENDER"))))

    assert xprop.check(services) == dict.fromkeys(xprop.PROBES, True)
    assert xprop.check(services, wait=phone_edit) == dict.fromkeys(xprop.PROBES, False)
    assert fake.cards == {} and [w[0] for w in fake.writes] == ["PUT", "DELETE", "PUT", "DELETE"]
    assert fake.password not in capsys.readouterr().out


def test_custom_field_key_suggestions_rank_by_use(app, services):
    for name, keys in (("A One", ["Shirt size", "Coffee"]), ("B Two", ["shirt size"]), ("C Three", ["Locker"])):
        services.store.upsert(Contact(created_at=NOW, updated_at=NOW, display_name=name, custom_fields=[CustomField(key=k, value="x", provenance=PROV) for k in keys]))
    gone = services.store.upsert(Contact(created_at=NOW, updated_at=NOW, display_name="D Four", retention_state="deleted", custom_fields=[CustomField(key="Hidden", value="x", provenance=PROV)]))
    keys = api_client(app).get("/custom-field-keys").json()
    assert keys[0] == "Shirt size" and set(keys) == {"Shirt size", "Coffee", "Locker"} and gone.contact_id
    # The most used spelling wins over row order.
    for name in ("E Five", "F Six"):
        services.store.upsert(Contact(created_at=NOW, updated_at=NOW, display_name=name, custom_fields=[CustomField(key="shirt size", value="x", provenance=PROV)]))
    assert api_client(app).get("/custom-field-keys").json()[0] == "shirt size"
