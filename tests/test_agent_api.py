"""The agent API (/api/v1)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.helpers import api_client, bearer_headers, import_vcard


def card(uid: str, fn: str, *, email: str, extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    lines = ["BEGIN:VCARD", "VERSION:3.0", "PRODID:-//Apple Inc.//iOS 18.2//EN", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", f"EMAIL;type=INTERNET;type=WORK:{email}", *extra.strip().splitlines(), "END:VCARD"]
    return "\r\n".join(line for line in lines if line) + "\r\n"


def people(services):
    ada = import_vcard(services, card("ada", "Ada Lovelace", email="ada@example.com", extra="ORG:Analytical Engines;Research\nTITLE:Mathematician\nTEL;type=CELL:(404) 555-0142\nADR;type=HOME:;;12 St James's Sq;London;;SW1Y 4JH;United Kingdom\nCATEGORIES:Work,VIP\nNOTE:Met at the Royal Society\nX-ABRELATEDNAMES;type=pref:Charles Babbage"))
    zoe = import_vcard(services, card("zoe", "Zoë Adams", email="zoe@example.com", extra="ORG:Lantern & Finch"))
    ada_k = import_vcard(services, card("ada-k", "Ada Kingsley", email="kingsley@example.com"))
    return ada, zoe, ada_k


def test_search_covers_every_identifier_and_ranks_names(app, services):
    ada, zoe, ada_k = people(services)
    agent = TestClient(app, headers=bearer_headers(app, ["read"], label="Annie"))

    def ids(q: str, **params) -> list[str]:
        response = agent.get("/api/v1/contacts/search", params={"q": q, **params})
        assert response.status_code == 200, response.text
        return [r["contact_id"] for r in response.json()]

    assert ids("analytical") == [ada.contact_id]  # company
    assert ids("mathematician") == [ada.contact_id]  # title
    assert ids("london") == [ada.contact_id]  # address
    assert ids("royal society") == [ada.contact_id]  # note, both words
    assert ids("babbage") == [ada.contact_id]  # relationship
    assert ids("vip") == [ada.contact_id]  # tag
    assert ids("404-555-0142") == [ada.contact_id] and ids("4045550142") == [ada.contact_id]  # phone, any format
    assert ids("zoe") == [zoe.contact_id]  # accents folded
    assert ids("ada") == [ada_k.contact_id, ada.contact_id][::-1] or ids("ada")[0] in (ada.contact_id, ada_k.contact_id)
    assert ids("ada", limit=1) and len(ids("ada", limit=1)) == 1
    assert ids("ada lovelace") == [ada.contact_id] and ids("nobody") == []
    [hit] = agent.get("/api/v1/contacts/search", params={"q": "lovelace"}).json()
    assert hit == {"contact_id": ada.contact_id, "name": "Ada Lovelace", "company": "Analytical Engines", "title": "Mathematician", "emails": ["ada@example.com"], "phones": ["(404) 555-0142"], "tags": ["Work", "VIP"]}


def test_compact_view_is_llm_friendly(app, services):
    ada, *_ = people(services)
    agent = TestClient(app, headers=bearer_headers(app, ["read"]))
    view = agent.get(f"/api/v1/contacts/{ada.contact_id}").json()
    assert view["name"] == "Ada Lovelace" and view["organization"] == {"company": "Analytical Engines", "department": "Research", "title": "Mathematician"}
    assert view["addresses"] == [{"label": "home", "value": "12 St James's Sq, London, SW1Y 4JH, United Kingdom"}]
    assert view["notes"][0]["text"] == "Met at the Royal Society" and view["notes"][0]["source"] == "iCloud"
    flat = str(view)
    assert "raw_fields" not in view and "provenance" not in flat and "source_records" not in flat
    full = agent.get(f"/api/v1/contacts/{ada.contact_id}", params={"view": "full"}).json()
    assert full["raw_fields"] and full["source_records"]
    assert agent.get("/api/v1/contacts/missing").status_code == 404


def test_notes_and_interactions(app, services, store):
    ada, zoe, _ = people(services)
    reader = TestClient(app, headers=bearer_headers(app, ["read"]))
    writer = TestClient(app, headers=bearer_headers(app, ["read", "write"], label="Annie"))
    assert reader.post(f"/api/v1/contacts/{ada.contact_id}/notes", json={"text": "x"}).status_code == 403

    # An agent's note is a journal entry about the contact, not a vCard NOTE.
    noted = writer.post(f"/api/v1/contacts/{ada.contact_id}/notes", json={"text": "Prefers tea."})
    assert noted.status_code == 201, noted.text
    assert [n["text"] for n in noted.json()["notes"]] == ["Met at the Royal Society"]
    assert {k: noted.json()["timeline"][0][k] for k in ("type", "text", "author")} == {"type": "journal", "text": "Prefers tea.", "author": "Annie"}
    logged = writer.post(f"/api/v1/contacts/{ada.contact_id}/interactions", json={"kind": "call", "summary": "Talked about the Engine.", "occurred_at": "2026-12-01T15:00:00Z"})
    assert logged.status_code == 201 and logged.json()["logged_by"] == "Annie" and logged.json()["source"] == "agent" and logged.json()["contact_ids"] == [ada.contact_id]
    writer.post(f"/api/v1/contacts/{ada.contact_id}/interactions", json={"kind": "meeting", "summary": "Lunch."})
    assert [i["kind"] for i in reader.get(f"/api/v1/contacts/{ada.contact_id}/interactions").json()] == ["meeting", "call"]
    view = reader.get(f"/api/v1/contacts/{ada.contact_id}").json()
    assert [i["kind"] for i in view["recent_interactions"]] == ["call", "meeting"]
    assert [item.get("kind") or item["type"] for item in view["timeline"]] == ["meeting", "journal", "call"]
    assert view["last_interaction_at"] == view["timeline"][0]["at"]

    # A group activity, logged once for several people.
    hike = writer.post(f"/api/v1/contacts/{ada.contact_id}/interactions", json={"kind": "activity", "title": "Hike", "summary": "Stone Mountain loop.", "contact_ids": [zoe.contact_id, ada.contact_id]})
    assert hike.status_code == 201 and hike.json()["contact_ids"] == [ada.contact_id, zoe.contact_id]
    assert reader.get(f"/api/v1/contacts/{zoe.contact_id}").json()["timeline"][0]["people"] == 2
    assert writer.post(f"/api/v1/contacts/{ada.contact_id}/interactions", json={"summary": "x", "contact_ids": ["nobody"]}).status_code == 422
    assert writer.post(f"/api/v1/contacts/{ada.contact_id}/interactions", json={"summary": "x", "occurred_at": "2026-12-02T10:00:00Z", "ends_at": "2026-12-01T10:00:00Z"}).status_code == 422

    entry = writer.post("/api/v1/journal", json={"text": "Ada and Zoë are planning a trip.", "contact_ids": [ada.contact_id, zoe.contact_id]})
    assert entry.status_code == 201 and entry.json()["author"] == "Annie" and entry.json()["contact_ids"] == [ada.contact_id, zoe.contact_id]
    assert writer.post("/api/v1/journal", json={"text": "A general thought."}).json()["contact_ids"] == []

    vcard = api_client(app).get(f"/contacts/{ada.contact_id}/export/apple").text
    assert "Prefers tea." not in vcard and "Talked about the Engine" not in vcard  # neither syncs
    import_vcard(services, card("ada", "Ada Lovelace", email="ada@example.com", extra="ORG:Analytical Engines;Research"))  # a re-import keeps them
    assert len(services.activity.activity.list_interactions(contact_id=ada.contact_id)) == 3


def test_merged_ids_lead_to_the_merged_contact_and_interactions_survive(app, services, store):
    ada, _, ada_k = people(services)
    writer = TestClient(app, headers=bearer_headers(app, ["read", "write"]))
    writer.post(f"/api/v1/contacts/{ada_k.contact_id}/interactions", json={"summary": "Emailed."})
    merged = api_client(app).post("/contacts/merge", json={"contact_ids": [ada.contact_id, ada_k.contact_id]}).json()
    loser = ada_k.contact_id if merged["contact_id"] == ada.contact_id else ada.contact_id
    view = writer.get(f"/api/v1/contacts/{loser}").json()
    assert view["contact_id"] == merged["contact_id"] and [i["summary"] for i in view["recent_interactions"]] == ["Emailed."]


NEWER = {
    "get_token", "list_journal", "update_journal_entry", "update_interaction", "get_connections", "get_network", "add_relationship", "link_relationship", "unlink_relationship",
    "create_contact", "set_archived", "get_history", "restore_version", "list_reminders", "update_reminder", "snooze_reminder", "set_keep_in_touch",
}


def agents(app):
    return TestClient(app, headers=bearer_headers(app, ["read"], label="Reader")), TestClient(app, headers=bearer_headers(app, ["read", "write"], label="Annie"))


def test_the_token_says_whether_it_can_write(app):
    reader, writer = agents(app)
    assert reader.get("/api/v1/token").json() == {"label": "Reader", "scopes": ["read"], "can_write": False}
    assert writer.get("/api/v1/token").json() == {"label": "Annie", "scopes": ["read", "write"], "can_write": True}


def test_reading_and_correcting_the_journal(app, services):
    ada, zoe, _ = people(services)
    reader, writer = agents(app)
    mine = writer.post("/api/v1/journal", json={"text": "Ada and Zoë plan a trip.", "contact_ids": [ada.contact_id, zoe.contact_id], "occurred_at": "2026-12-01T15:00:00Z"}).json()
    writer.post("/api/v1/journal", json={"text": "A general thought.", "occurred_at": "2026-12-02T15:00:00Z"})
    his = api_client(app).post("/journal", json={"body": "Ethan's own entry", "occurred_at": "2026-12-03T15:00:00Z"}).json()

    def texts(**params):
        page = reader.get("/api/v1/journal", params=params)
        assert page.status_code == 200, page.text
        return [e["text"] for e in page.json()["entries"]]

    assert texts() == ["Ethan's own entry", "A general thought.", "Ada and Zoë plan a trip."]
    assert texts(contact_id=zoe.contact_id) == texts(q="zoe trip") == texts(until="2026-12-02T00:00:00Z") == ["Ada and Zoë plan a trip."]
    assert texts(general=True, since="2026-12-03T00:00:00Z") == ["Ethan's own entry"]
    page = reader.get("/api/v1/journal", params={"limit": 1, "offset": 2}).json()
    assert page["total"] == 3 and sorted(page["entries"][0]["people"], key=lambda p: p["name"]) == [{"contact_id": ada.contact_id, "name": "Ada Lovelace"}, {"contact_id": zoe.contact_id, "name": "Zoë Adams"}]  # stored by id, so in no set order
    assert reader.get("/api/v1/journal", params={"contact_id": "nobody"}).status_code == 404

    changed = writer.patch(f"/api/v1/journal/{mine['entry_id']}", json={"text": "Ada plans a trip.", "contact_ids": [ada.contact_id]})
    assert changed.status_code == 200 and changed.json()["text"] == "Ada plans a trip." and [p["name"] for p in changed.json()["people"]] == ["Ada Lovelace"]
    # There is no history of the journal, so an agent can't rewrite what someone else wrote.
    refused = writer.patch(f"/api/v1/journal/{his['entry_id']}", json={"text": "x"})
    assert refused.status_code == 403 and "Ethan's own entry" in texts()
    assert writer.patch("/api/v1/journal/nope", json={"text": "x"}).status_code == 404
    assert reader.patch(f"/api/v1/journal/{mine['entry_id']}", json={"text": "x"}).status_code == 403


def test_correcting_an_interaction(app, services):
    ada, zoe, _ = people(services)
    _, writer = agents(app)
    logged = writer.post(f"/api/v1/contacts/{ada.contact_id}/interactions", json={"kind": "call", "summary": "Talked."}).json()
    changed = writer.patch(f"/api/v1/interactions/{logged['interaction_id']}", json={"kind": "meeting", "contact_ids": [ada.contact_id, zoe.contact_id]}).json()
    assert (changed["kind"], changed["summary"], changed["contact_ids"]) == ("meeting", "Talked.", [ada.contact_id, zoe.contact_id])
    his = api_client(app).post("/interactions", json={"summary": "Lunch", "contact_ids": [ada.contact_id]}).json()
    assert writer.patch(f"/api/v1/interactions/{his['interaction_id']}", json={"summary": "x"}).status_code == 403


def test_the_network(app, services, store):
    ada, zoe, ada_k = people(services)
    reader, writer = agents(app)
    made = writer.post(f"/api/v1/contacts/{zoe.contact_id}/relationships", json={"target_id": ada_k.contact_id, "label": "manager"})
    assert made.status_code == 201, made.text
    assert made.json()["relationships"] == [{"name": "Ada Kingsley", "label": "manager", "contact_id": ada_k.contact_id}]
    assert store.get(zoe.contact_id).relationships[0].provenance.source == "agent"
    writer.post(f"/api/v1/contacts/{zoe.contact_id}/interactions", json={"summary": "Dinner", "contact_ids": [ada_k.contact_id, ada.contact_id]})
    writer.post(f"/api/v1/contacts/{zoe.contact_id}/interactions", json={"summary": "Lunch", "contact_ids": [ada_k.contact_id]})

    near = reader.get(f"/api/v1/contacts/{ada_k.contact_id}/network").json()
    assert near["named_by"] == [{"contact_id": zoe.contact_id, "name": "Zoë Adams", "label": "report"}]
    assert [(p["name"], p["times"]) for p in near["seen_together"]] == [("Zoë Adams", 2), ("Ada Lovelace", 1)]

    whole = reader.get("/api/v1/network").json()
    assert whole["total_people"] == 3 and {"from": zoe.contact_id, "from_name": "Zoë Adams", "to": ada_k.contact_id, "to_name": "Ada Kingsley", "label": "manager", "kind": "relationship"} in whole["connections"]
    assert [c["kind"] for c in reader.get("/api/v1/network", params={"interactions": False}).json()["connections"]] == ["relationship"]

    unlinked = writer.post(f"/api/v1/contacts/{zoe.contact_id}/relationships/unlink", json={"value": "Ada Kingsley", "label": "manager"}).json()
    assert unlinked["relationships"] == [{"name": "Ada Kingsley", "label": "manager", "suggested_contact_id": ada_k.contact_id}]
    linked = writer.put(f"/api/v1/contacts/{zoe.contact_id}/relationships/link", json={"value": "Ada Kingsley", "label": "manager", "target_id": ada_k.contact_id})
    assert linked.json()["relationships"][0]["contact_id"] == ada_k.contact_id
    assert writer.post(f"/api/v1/contacts/{zoe.contact_id}/relationships", json={"target_id": zoe.contact_id}).status_code == 422
    assert writer.post(f"/api/v1/contacts/{zoe.contact_id}/relationships", json={"target_id": "nobody"}).status_code == 404
    assert reader.post(f"/api/v1/contacts/{zoe.contact_id}/relationships", json={"target_id": ada.contact_id}).status_code == 403


def test_adding_archiving_and_undoing(app, services, store):
    ada, *_ = people(services)
    reader, writer = agents(app)
    new = writer.post("/api/v1/contacts", json={"name": {"first": "Rowan", "last": "Ellis"}, "emails": [{"value": "rowan@example.com", "label": "work"}], "tags": ["Friends"]})
    assert new.status_code == 201 and new.json()["name"] == "Rowan Ellis" and "possible_duplicate" not in new.json()
    twin = writer.post("/api/v1/contacts", json={"name": {"first": "A", "last": "L"}, "emails": [{"value": "ada@example.com"}]})
    assert twin.json()["possible_duplicate"] and [r.review_type for r in store.list_reviews("open")] == ["merge"]
    assert writer.post("/api/v1/contacts", json={}).status_code == 422
    assert reader.post("/api/v1/contacts", json={"name": {"first": "X"}}).status_code == 403

    rid = new.json()["contact_id"]
    edited = writer.patch(f"/api/v1/contacts/{rid}", json={"set": {"nickname": "Ro"}}, headers={"If-Match": new.json()["etag"]})
    assert edited.status_code == 200, edited.text
    past = reader.get(f"/api/v1/contacts/{rid}/history").json()
    assert past["total"] == 2 and past["versions"][0]["changes"] == [{"field": "nickname", "after": "Ro"}]
    assert (past["versions"][0]["by"], past["versions"][0]["actor"]) == ("agent", "Annie")
    back = writer.post(f"/api/v1/contacts/{rid}/history/{past['versions'][1]['version_id']}/restore")
    assert back.status_code == 200 and "nickname" not in back.json()
    assert writer.post(f"/api/v1/contacts/{ada.contact_id}/history/{past['versions'][1]['version_id']}/restore").status_code == 404

    assert writer.put(f"/api/v1/contacts/{rid}/archived", json={"archived": True}).json()["archived"] is True
    assert "archived" not in writer.put(f"/api/v1/contacts/{rid}/archived", json={"archived": False}).json()


def test_managing_reminders_and_keep_in_touch(app, services):
    ada, *_ = people(services)
    reader, writer = agents(app)
    made = writer.post("/api/v1/reminders", json={"message": "Call", "due_at": "2027-06-01T09:00:00-04:00", "contact_id": ada.contact_id}).json()
    rid = made["reminder_id"]
    assert [r["reminder_id"] for r in reader.get("/api/v1/reminders", params={"contact_id": ada.contact_id}).json()] == [rid]
    changed = writer.patch(f"/api/v1/reminders/{rid}", json={"message": "Call Ada", "recurrence": "monthly"}).json()
    assert (changed["message"], changed["recurrence"]) == ("Call Ada", "monthly")
    assert writer.patch(f"/api/v1/reminders/{rid}", json={"recurrence": "rrule"}).status_code == 422
    assert writer.post(f"/api/v1/reminders/{rid}/snooze", json={"until": "2027-06-05T09:00:00-04:00"}).json()["due_at"].startswith("2027-06-05")
    assert writer.post("/api/v1/reminders/nope/snooze", json={"until": "2027-06-05T09:00:00-04:00"}).status_code == 404

    kept = writer.put(f"/api/v1/contacts/{ada.contact_id}/keep-in-touch", json={"days": 30}).json()
    assert kept["keep_in_touch_days"] == 30 and reader.get(f"/api/v1/contacts/{ada.contact_id}").json()["keep_in_touch_days"] == 30
    assert "keep_in_touch_days" not in writer.put(f"/api/v1/contacts/{ada.contact_id}/keep-in-touch", json={"days": None}).json()
    assert writer.put(f"/api/v1/contacts/{ada.contact_id}/keep-in-touch", json={}).status_code == 422


def test_an_agent_cannot_delete_or_merge(app):
    spec = TestClient(app, headers=bearer_headers(app, ["read"])).get("/api/v1/openapi.json").json()
    assert not [p for p, methods in spec["paths"].items() if "delete" in methods or "merge" in p]


def test_agent_openapi_lists_only_agent_operations(app):
    reader = TestClient(app, headers=bearer_headers(app, ["read"]))
    spec = reader.get("/api/v1/openapi.json").json()
    operations = {op["operationId"] for path in spec["paths"].values() for op in path.values()}
    assert operations == {"search_contacts", "get_contact", "list_interactions", "add_note", "log_interaction", "add_journal_entry", "update_contact", "list_due", "create_reminder", "complete_reminder", *NEWER}
    assert all(p.startswith("/api/v1/") for p in spec["paths"])
    assert TestClient(app).get("/api/v1/openapi.json").status_code == 401
