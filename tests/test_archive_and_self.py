"""Archive and the self contact."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from tests.helpers import api_client, carddav_headers, import_vcard


def vcard(uid: str, fn: str, extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", *extra.splitlines(), "END:VCARD"]
    return "\r\n".join(line for line in lines if line) + "\r\n"


def names(response) -> list[str]:
    assert response.status_code == 200, response.text
    return [c["display_name"] for c in response.json()]


def test_archived_contacts_leave_the_crm_views_but_still_sync(app, services):
    client = api_client(app)
    today = datetime.now(UTC).date()
    soon = (today + timedelta(days=3)).strftime("%m%d")
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", f"BDAY:1815{soon}"))
    import_vcard(services, vcard("zoe", "Zoe Ng", f"BDAY:1990{soon}"))
    client.put(f"/contacts/{ada.contact_id}/keep-in-touch", json={"days": 7})
    client.post("/reminders", json={"message": "Call Ada", "due_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(), "contact_id": ada.contact_id})
    before = services.store.get(ada.contact_id).sync_seq
    due = client.get("/due", params={"until": datetime.now(UTC).isoformat(), "today": today.isoformat(), "days": 7}).json()
    assert [r["message"] for r in due["reminders"]] == ["Call Ada"] and [c["display_name"] for c in due["overdue_contacts"]] == ["Ada Lovelace"]

    archived = client.post(f"/contacts/{ada.contact_id}/archive")
    assert archived.status_code == 200 and archived.json()["archived_at"]
    assert services.store.get(ada.contact_id).sync_seq == before  # nothing new for devices
    assert names(client.get("/contacts")) == ["Zoe Ng"]
    assert names(client.get("/contacts", params={"archived": "only"})) == ["Ada Lovelace"]
    assert names(client.get("/contacts", params={"archived": "include"})) == ["Ada Lovelace", "Zoe Ng"]
    assert client.get("/contacts", params={"q": "ada"}).headers["X-Total-Count"] == "0"
    due = client.get("/due", params={"until": datetime.now(UTC).isoformat(), "today": today.isoformat(), "days": 7}).json()
    assert due["reminders"] == [] and due["overdue_contacts"] == [] and [d["display_name"] for d in due["dates"]] == ["Zoe Ng"]
    assert [r["message"] for r in client.get("/reminders").json()] == []
    # Still served: the phone keeps the card.
    listing = TestClient(app).request("PROPFIND", "/carddav/addressbooks/default/contacts/", headers={**carddav_headers(app), "Depth": "1"})
    assert listing.status_code == 207 and ada.contact_id in listing.text
    assert client.get(f"/api/v1/contacts/{ada.contact_id}").json()["archived"] is True

    assert client.post(f"/contacts/{ada.contact_id}/unarchive").json()["archived_at"] is None
    assert names(client.get("/contacts")) == ["Ada Lovelace", "Zoe Ng"]
    assert client.post("/contacts/nope/archive").status_code == 404


def test_the_self_contact(app, services):
    client = api_client(app)
    me = import_vcard(services, vcard("me", "Ethan Page", "EMAIL:ethan@pagetek.example"))
    # A card for someone else that carries my address (a shared family card, say).
    other = import_vcard(services, vcard("dad", "Robert Page", "EMAIL:ethan@pagetek.example"))
    assert client.get("/self-contact").json() == {"contact_id": None, "display_name": None}
    assert client.get("/api/v1/contacts/me").status_code == 404
    assert services.store.find_contacts_sharing_identifiers([("email", "ethan@pagetek.example")], exclude_contact_id=other.contact_id) == {me.contact_id: [("email", "ethan@pagetek.example")]}

    assert client.put("/admin/self-contact", json={"contact_id": "nope"}).status_code == 422
    assert client.put("/admin/self-contact", json={"contact_id": me.contact_id}).json() == {"contact_id": me.contact_id}
    assert client.get("/self-contact").json() == {"contact_id": me.contact_id, "display_name": "Ethan Page"}
    mine = client.get("/api/v1/contacts/me").json()
    assert mine["contact_id"] == me.contact_id and mine["is_you"] is True
    # My own address no longer links anyone (duplicate suggestions, calendar matching).
    assert services.store.find_contacts_sharing_identifiers([("email", "ethan@pagetek.example")]) == {}
    assert client.post("/api/v1/contacts/me/interactions", json={"summary": "Note to self."}).status_code in (200, 201)

    # The anchor is in the graph as soon as anyone is.
    zoe = import_vcard(services, vcard("zoe", "Zoe Ng"))
    ivy = import_vcard(services, vcard("ivy", "Ivy Chen"))
    client.post("/interactions", json={"summary": "Lunch.", "contact_ids": [zoe.contact_id, ivy.contact_id]})
    graph = client.get("/graph").json()
    assert graph["nodes"][0]["id"] == me.contact_id and graph["nodes"][0]["is_self"]
    # A tag's graph has me in the middle too, without the tag, but only when somebody has it.
    client.patch(f"/contacts/{zoe.contact_id}", json={"tags": ["Climbing"]}, headers={"If-Match": client.get(f"/contacts/{zoe.contact_id}").headers["etag"]})
    climbing = client.get("/graph", params={"tag": "climbing"}).json()
    assert [n["id"] for n in climbing["nodes"]] == [me.contact_id, zoe.contact_id] and climbing["nodes"][0]["is_self"]
    assert client.get("/graph", params={"tag": "nobody"}).json()["nodes"] == []
    assert client.put("/admin/self-contact", json={"contact_id": None}).json() == {"contact_id": None}
    assert all(not n["is_self"] for n in client.get("/graph").json()["nodes"])


def test_searching_your_own_name_finds_you_not_everyone_who_names_you(app, services):
    client = api_client(app)
    me = import_vcard(services, vcard("me", "Ethan River Page"))
    related = "item1.X-ABRELATEDNAMES:Ethan River Page\nitem1.X-ABLabel:friend\nitem2.X-ABRELATEDNAMES:Ethan River Page\nitem2.X-ABLabel:camp"
    import_vcard(services, vcard("ada", "Ada Lovelace", related))
    import_vcard(services, vcard("zoe", "Zoe Ng", related + "\nitem3.X-ABRELATEDNAMES:Ada Lovelace\nitem3.X-ABLabel:sister"))

    def found(q: str) -> list[str]:
        response = client.get("/contacts", params={"q": q})
        assert response.headers["X-Total-Count"] == str(len(response.json()))
        return names(response)

    assert found("Ethan Page") == ["Ethan River Page", "Ada Lovelace", "Zoe Ng"]  # you aren't set yet: name matches still come first
    client.put("/admin/self-contact", json={"contact_id": me.contact_id})
    assert found("Ethan Page") == found("ethan") == found("Ethan River Page") == ["Ethan River Page"]
    assert found("lovelace") == ["Ada Lovelace", "Zoe Ng"]  # other related people still count
    # Someone else with your exact name is still found.
    import_vcard(services, vcard("other", "Ethan River Page", "EMAIL:other@example.com"))
    assert found("ethan page") == ["Ethan River Page", "Ethan River Page"]


def test_the_self_contact_follows_a_merge(app, services):
    client = api_client(app)
    me = import_vcard(services, vcard("me", "Ethan Page", "EMAIL:ethan@pagetek.example"))
    again = import_vcard(services, vcard("me2", "Ethan Page", "EMAIL:ethan@home.example"))
    client.put("/admin/self-contact", json={"contact_id": me.contact_id})
    merged = client.post("/contacts/merge", json={"contact_ids": [again.contact_id, me.contact_id]}).json()
    assert client.get("/self-contact").json()["contact_id"] == merged["contact_id"]
