"""Interactions v2, the journal, the contact timeline, activity search and last contacted."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from alembic import command
from sqlalchemy import create_engine, select, text

from app.core.storage import ContactStore
from app.db.migrate import alembic_config
from app.db.tables import interaction_contacts_table, interactions_table, merge_events_table
from app.schemas.contact import Conflict
from tests.helpers import api_client, import_vcard


def card(uid: str, fn: str, email: str, extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", f"EMAIL;type=INTERNET:{email}", *extra.strip().splitlines(), "END:VCARD"]
    return "\r\n".join(line for line in lines if line) + "\r\n"


def three(services):
    ada = import_vcard(services, card("ada", "Ada Lovelace", "ada@example.com"))
    zoe = import_vcard(services, card("zoe", "Zoë Adams", "zoe@example.com"))
    ivo = import_vcard(services, card("ivo", "Ivo Brandt", "ivo@example.com"))
    return ada, zoe, ivo


def log(client, contact_id: str, **body):
    response = client.post(f"/contacts/{contact_id}/interactions", json={"summary": "Talked.", **body})
    assert response.status_code == 201, response.text
    return response.json()


# ---------------------------------------------------------------------- interactions


def test_log_edit_list_and_delete_interactions(app, services, store):
    ada, zoe, ivo = three(services)
    client = api_client(app)
    seq = store.get(ada.contact_id).sync_seq

    call = log(client, ada.contact_id, kind="call", summary="Kitchen remodel plans.", occurred_at="2026-11-01T15:00:00Z")
    assert call["source"] == "manual" and call["contact_ids"] == [ada.contact_id] and call["contacts"][0]["display_name"] == "Ada Lovelace"
    hike = client.post("/interactions", json={"kind": "activity", "title": "Hike", "location": "Stone Mountain", "occurred_at": "2026-12-05T14:00:00Z", "ends_at": "2026-12-05T17:00:00Z", "contact_ids": [ada.contact_id, zoe.contact_id]})
    assert hike.status_code == 201, hike.text
    hike = hike.json()
    assert hike["summary"] == "" and [c["contact_id"] for c in hike["contacts"]] == [ada.contact_id, zoe.contact_id]

    # Interactions are Weaver-only: the contact's version (ETag, CardDAV) doesn't move.
    assert store.get(ada.contact_id).sync_seq == seq
    assert store.get(ada.contact_id).last_interaction_at == datetime(2026, 12, 5, 14, tzinfo=UTC)

    assert [i["interaction_id"] for i in client.get("/interactions", params={"contact_id": ada.contact_id}).json()] == [hike["interaction_id"], call["interaction_id"]]
    assert [i["kind"] for i in client.get("/interactions", params={"kind": "call"}).json()] == ["call"]
    assert [i["kind"] for i in client.get("/interactions", params={"since": "2026-12-01T00:00:00Z"}).json()] == ["activity"]
    assert client.get(f"/interactions/{call['interaction_id']}").json()["summary"] == "Kitchen remodel plans."

    # Edit: fields given change, null clears, contact_ids replaces the people.
    edited = client.patch(f"/interactions/{hike['interaction_id']}", json={"summary": "Loop trail.", "location": None, "contact_ids": [zoe.contact_id, ivo.contact_id]})
    assert edited.status_code == 200, edited.text
    assert edited.json()["location"] is None and edited.json()["title"] == "Hike" and edited.json()["contact_ids"] == [zoe.contact_id, ivo.contact_id]
    assert store.get(ada.contact_id).last_interaction_at == datetime(2026, 11, 1, 15, tzinfo=UTC)  # the hike moved off Ada
    assert store.get(ivo.contact_id).last_interaction_at == datetime(2026, 12, 5, 14, tzinfo=UTC)

    assert client.patch(f"/interactions/{hike['interaction_id']}", json={"title": None, "summary": ""}).status_code == 422
    assert client.patch(f"/interactions/{hike['interaction_id']}", json={"ends_at": "2026-12-01T00:00:00Z"}).status_code == 422
    assert client.patch(f"/interactions/{hike['interaction_id']}", json={"contact_ids": []}).status_code == 422
    assert client.patch(f"/interactions/{hike['interaction_id']}", json={"kind": None}).status_code == 422
    assert client.patch("/interactions/missing", json={"summary": "x"}).status_code == 404

    assert client.delete(f"/interactions/{call['interaction_id']}").status_code == 204
    assert store.get(ada.contact_id).last_interaction_at is None
    assert client.get(f"/interactions/{call['interaction_id']}").status_code == 404
    assert client.delete(f"/interactions/{call['interaction_id']}").status_code == 404


def test_an_interaction_needs_text_and_live_people(app, services):
    ada, zoe, _ = three(services)
    client = api_client(app)
    assert client.post(f"/contacts/{ada.contact_id}/interactions", json={"kind": "call"}).status_code == 422
    assert client.post("/interactions", json={"summary": "Nobody."}).status_code == 422
    assert client.post("/interactions", json={"summary": "x", "contact_ids": ["missing"]}).status_code == 422
    assert client.post(f"/contacts/{ada.contact_id}/interactions", json={"summary": "x", "occurred_at": "2026-12-02T00:00:00Z", "ends_at": "2026-12-01T00:00:00Z"}).status_code == 422
    client.delete(f"/contacts/{zoe.contact_id}")
    assert client.post(f"/contacts/{zoe.contact_id}/interactions", json={"summary": "x"}).status_code == 422
    # The same person twice is one link.
    assert log(client, ada.contact_id, contact_ids=[ada.contact_id])["contact_ids"] == [ada.contact_id]


def test_a_deleted_person_stays_on_an_interaction_when_it_is_edited(app, services):
    ada, zoe, _ = three(services)
    client = api_client(app)
    lunch = log(client, ada.contact_id, contact_ids=[zoe.contact_id])
    client.delete(f"/contacts/{zoe.contact_id}")
    edited = client.patch(f"/interactions/{lunch['interaction_id']}", json={"contact_ids": [ada.contact_id, zoe.contact_id]})
    assert edited.status_code == 200 and edited.json()["contacts"][1]["retention_state"] == "deleted"


# ---------------------------------------------------------------------- journal


def test_journal_entries(app, services, store):
    ada, zoe, _ = three(services)
    client = api_client(app)
    seq = store.get(ada.contact_id).sync_seq
    about = client.post("/journal", json={"body": "**Ada** is redoing the *kitchen*.", "occurred_at": "2026-12-01T09:00:00Z", "contact_ids": [ada.contact_id]})
    assert about.status_code == 201, about.text
    general = client.post("/journal", json={"body": "Thinking about the year.", "occurred_at": "2026-12-02T09:00:00Z"}).json()
    both = client.post("/journal", json={"body": "Dinner with both.", "occurred_at": "2026-12-03T09:00:00Z", "contact_ids": [ada.contact_id, zoe.contact_id]}).json()
    assert store.get(ada.contact_id).sync_seq == seq

    page = client.get("/journal").json()
    assert page["total"] == 3 and [e["entry_id"] for e in page["items"]] == [both["entry_id"], general["entry_id"], about.json()["entry_id"]]
    assert [e["entry_id"] for e in client.get("/journal", params={"general": True}).json()["items"]] == [general["entry_id"]]
    assert client.get("/journal", params={"contact_id": zoe.contact_id}).json()["total"] == 1
    assert [e["entry_id"] for e in client.get("/journal", params={"q": "KITCHEN ada"}).json()["items"]] == [about.json()["entry_id"]]
    assert client.get("/journal", params={"q": "zoe"}).json()["total"] == 1  # a linked contact's name, accents folded
    assert client.get("/journal", params={"limit": 1, "offset": 1}).json()["items"][0]["entry_id"] == general["entry_id"]
    assert client.get("/journal", params={"since": "2026-12-02T00:00:00Z", "until": "2026-12-03T00:00:00Z"}).json()["total"] == 1

    edited = client.patch(f"/journal/{general['entry_id']}", json={"body": "Now about Zoë.", "contact_ids": [zoe.contact_id]})
    assert edited.status_code == 200 and edited.json()["contacts"][0]["display_name"] == "Zoë Adams"
    assert edited.json()["updated_at"] > general["updated_at"] and edited.json()["created_at"] == general["created_at"]
    assert client.patch(f"/journal/{general['entry_id']}", json={"body": " "}).status_code == 422
    assert client.patch(f"/journal/{general['entry_id']}", json={"occurred_at": None}).status_code == 422
    assert client.post("/journal", json={"body": "x", "contact_ids": ["missing"]}).status_code == 422
    assert client.delete(f"/journal/{general['entry_id']}").status_code == 204
    assert client.get(f"/journal/{general['entry_id']}").status_code == 404


# ---------------------------------------------------------------------- search and sorting


def test_search_finds_people_by_what_was_said(app, services):
    ada, zoe, ivo = three(services)
    client = api_client(app)

    def found(q: str) -> list[str]:
        return [c["contact_id"] for c in client.get("/contacts", params={"q": q}).json()]

    lunch = log(client, ada.contact_id, summary="Talked about the kitchen remodel.")
    client.post("/journal", json={"body": "Zoë recommended a tiling contractor.", "contact_ids": [zoe.contact_id]})
    assert found("kitchen remodel") == [ada.contact_id]
    assert found("tiling") == [zoe.contact_id]
    assert found("ada remodel") == [ada.contact_id]  # one word from the name, one from an interaction
    client.delete(f"/interactions/{lunch['interaction_id']}")
    assert found("remodel") == []
    assert ivo.contact_id not in found("ada")


def test_contacts_sort_by_last_interaction(app, services):
    ada, zoe, ivo = three(services)
    client = api_client(app)
    log(client, zoe.contact_id, occurred_at="2026-10-01T00:00:00Z")
    log(client, ivo.contact_id, occurred_at="2026-12-01T00:00:00Z")
    listed = client.get("/contacts", params={"sort": "last_interaction"}).json()
    assert [c["contact_id"] for c in listed] == [ivo.contact_id, zoe.contact_id, ada.contact_id]  # never contacted last
    assert listed[0]["last_interaction_at"].startswith("2026-12-01")
    with services.store.engine.connect() as connection:
        assert all("last_interaction_at" not in json.dumps(p) for p in connection.execute(text("SELECT canonical_json FROM contacts")).scalars())


# ---------------------------------------------------------------------- merge and unmerge


def test_merge_carries_interactions_and_entries_and_unmerge_gives_them_back(app, services, store):
    ada, zoe, ivo = three(services)
    client = api_client(app)
    ada_call = log(client, ada.contact_id, summary="Ada's call.", occurred_at="2026-11-01T00:00:00Z")
    zoe_call = log(client, zoe.contact_id, summary="Zoë's call.", occurred_at="2026-12-01T00:00:00Z")
    group = log(client, ada.contact_id, summary="All three.", contact_ids=[zoe.contact_id, ivo.contact_id], occurred_at="2026-10-01T00:00:00Z")
    note = client.post("/journal", json={"body": "About Zoë.", "contact_ids": [zoe.contact_id]}).json()

    merged = client.post("/contacts/merge", json={"contact_ids": [ada.contact_id, zoe.contact_id]}).json()
    winner = merged["contact_id"]
    loser = zoe.contact_id if winner == ada.contact_id else ada.contact_id
    ids = {i["interaction_id"] for i in client.get("/interactions", params={"contact_id": winner}).json()}
    assert ids == {ada_call["interaction_id"], zoe_call["interaction_id"], group["interaction_id"]}
    assert client.get("/interactions", params={"contact_id": loser}).json() == []
    assert client.get(f"/interactions/{group['interaction_id']}").json()["contact_ids"] == sorted([winner, ivo.contact_id])
    assert client.get("/journal", params={"contact_id": winner}).json()["items"][0]["entry_id"] == note["entry_id"]
    assert store.get(winner).last_interaction_at == datetime(2026, 12, 1, tzinfo=UTC)
    assert [c["contact_id"] for c in client.get("/contacts", params={"q": "zoe's call"}).json()] == [winner]

    with store.engine.connect() as connection:
        links = connection.execute(select(merge_events_table.c.links_json)).scalar_one()
    assert set(links) == {ada.contact_id, zoe.contact_id} and note["entry_id"] in links[zoe.contact_id]["journal"]

    later = log(client, winner, summary="After the merge.")
    assert client.post(f"/contacts/{winner}/unmerge", params={"force": True}).status_code == 200

    def own(contact_id: str) -> set[str]:
        return {i["interaction_id"] for i in client.get("/interactions", params={"contact_id": contact_id}).json()}

    assert own(ada.contact_id) == {ada_call["interaction_id"], group["interaction_id"], *([later["interaction_id"]] if winner == ada.contact_id else [])}
    assert own(zoe.contact_id) == {zoe_call["interaction_id"], group["interaction_id"], *([later["interaction_id"]] if winner == zoe.contact_id else [])}
    assert client.get(f"/interactions/{group['interaction_id']}").json()["contact_ids"] == sorted([ada.contact_id, zoe.contact_id, ivo.contact_id])
    assert [e["entry_id"] for e in client.get("/journal", params={"contact_id": zoe.contact_id}).json()["items"]] == [note["entry_id"]]
    assert client.get("/journal", params={"contact_id": ada.contact_id}).json()["total"] == 0
    assert store.get(ada.contact_id).last_interaction_at == (datetime.fromisoformat(later["occurred_at"]) if winner == ada.contact_id else datetime(2026, 11, 1, tzinfo=UTC))
    assert [c["contact_id"] for c in client.get("/contacts", params={"q": "zoe's call"}).json()] == [zoe.contact_id]


def test_an_interaction_deleted_after_a_merge_stays_deleted_on_unmerge(app, services):
    ada, zoe, _ = three(services)
    client = api_client(app)
    call = log(client, zoe.contact_id)
    winner = client.post("/contacts/merge", json={"contact_ids": [ada.contact_id, zoe.contact_id]}).json()["contact_id"]
    client.delete(f"/interactions/{call['interaction_id']}")
    client.post(f"/contacts/{winner}/unmerge", params={"force": True})
    assert client.get("/interactions").json() == []


# ---------------------------------------------------------------------- timeline


def test_timeline_merges_every_kind_of_event_newest_first_with_paging(app, services, store):
    ada, zoe, _ = three(services)
    client = api_client(app)
    import_vcard(services, card("ada", "Ada Lovelace", "ada@example.com", "TITLE:Countess"))  # a second revision
    log(client, ada.contact_id, summary="Old call.", occurred_at="2020-01-01T00:00:00Z")
    client.post("/journal", json={"body": "A note.", "occurred_at": "2021-01-01T00:00:00Z", "contact_ids": [ada.contact_id]})
    contact = store.get(ada.contact_id)
    contact.conflicts.append(Conflict(field="organization.title", values=["a", "b"], reason="test", status="resolved", resolved_at=datetime(2022, 1, 1, tzinfo=UTC)))
    contact.conflicts.append(Conflict(field="nickname", values=["a", "b"], reason="still open"))
    store.upsert(contact)
    winner = client.post("/contacts/merge", json={"contact_ids": [ada.contact_id, zoe.contact_id]}).json()["contact_id"]

    page = client.get(f"/contacts/{winner}/timeline").json()
    types = [item["type"] for item in page["items"]]
    assert {"interaction", "journal", "merge", "revision", "conflict"} <= set(types) and page["next_cursor"] is None
    assert [item["at"] for item in page["items"]] == sorted((item["at"] for item in page["items"]), reverse=True)
    assert types.count("conflict") == 1  # open conflicts aren't history yet
    assert types[-2:] == ["journal", "interaction"]
    revision = next(item for item in page["items"] if item["type"] == "revision")["revision"]
    assert "raw_payload" not in revision and revision["source"] == "vcard"
    merge = next(item for item in page["items"] if item["type"] == "merge")["merge"]
    assert "snapshots" not in merge and merge["loser_names"]

    seen, cursor = [], None
    while True:
        chunk = client.get(f"/contacts/{winner}/timeline", params={"limit": 2, **({"cursor": cursor} if cursor else {})}).json()
        seen += [(item["type"], item["id"]) for item in chunk["items"]]
        cursor = chunk["next_cursor"]
        if not cursor:
            break
    assert seen == [(item["type"], item["id"]) for item in page["items"]]

    assert client.get(f"/contacts/{winner}/timeline", params={"cursor": "nonsense"}).status_code == 422
    assert client.get("/contacts/missing/timeline").status_code == 404


# ---------------------------------------------------------------------- migration


def test_0012_moves_embedded_interactions_keeping_their_ids(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'm19.db'}"
    config = alembic_config(url)
    command.upgrade(config, "0011_m18_ics_feeds")
    engine = create_engine(url)
    now = datetime.now(UTC)
    call = {"interaction_id": "i-call", "kind": "call", "summary": "Kitchen remodel.", "occurred_at": "2026-11-01T15:00:00Z", "logged_at": "2026-11-01T16:00:00Z", "logged_by": "Annie"}
    lunch = {"interaction_id": "i-lunch", "kind": "meeting", "summary": "Lunch.", "occurred_at": "2026-12-01T12:00:00+00:00", "logged_at": "2026-12-01T13:00:00+00:00", "logged_by": "Annie"}
    winner = {"contact_id": "w", "display_name": "Ada", "interactions": [call, lunch], "created_at": now.isoformat(), "updated_at": now.isoformat()}
    loser = {"contact_id": "l", "display_name": "Ada L", "interactions": [lunch], "created_at": now.isoformat(), "updated_at": now.isoformat()}
    with engine.begin() as connection:
        for payload, state, into in ((winner, "active", None), (loser, "merged", "w")):
            connection.execute(text("INSERT INTO contacts (contact_id, display_name, canonical_json, created_at, updated_at, retention_state, merged_into) VALUES (:id, :n, :p, :t, :t, :s, :m)"), {"id": payload["contact_id"], "n": payload["display_name"], "p": json.dumps(payload), "t": now.isoformat(), "s": state, "m": into})
        connection.execute(text("INSERT INTO merge_events (merge_event_id, winner_id, loser_ids_json, snapshots_json, merged_at) VALUES ('m1', 'w', :l, :s, :t)"), {"l": json.dumps(["l"]), "s": json.dumps([{**winner, "interactions": [call]}, loser]), "t": now.isoformat()})

    command.upgrade(config, "0012_m19_interactions_journal")

    with engine.connect() as connection:
        rows = {row.interaction_id: row for row in connection.execute(select(interactions_table))}
        links = set(connection.execute(select(interaction_contacts_table.c.interaction_id, interaction_contacts_table.c.contact_id)).all())
        event_links = connection.execute(select(merge_events_table.c.links_json)).scalar_one()
    assert set(rows) == {"i-call", "i-lunch"} and rows["i-call"].source == "agent" and rows["i-call"].logged_by == "Annie"
    assert links == {("i-call", "w"), ("i-lunch", "w")}  # the merged contact's copy goes to the winner
    assert event_links == {"w": {"interactions": ["i-call"], "journal": []}, "l": {"interactions": ["i-lunch"], "journal": []}}
    command.upgrade(config, "head")  # the store reads today's columns
    store = ContactStore(url)
    ada = store.get("w")
    assert ada.last_interaction_at == datetime(2026, 12, 1, 12, tzinfo=UTC)
    assert [c.contact_id for c in store.list("remodel")] == ["w"]
    with engine.connect() as connection:
        assert all("interactions" not in json.loads(p) for p in connection.execute(text("SELECT canonical_json FROM contacts")).scalars())

    command.downgrade(config, "0011_m18_ics_feeds")
    with engine.connect() as connection:
        restored = json.loads(connection.execute(text("SELECT canonical_json FROM contacts WHERE contact_id = 'w'")).scalar_one())
    assert [i["interaction_id"] for i in restored["interactions"]] == ["i-call", "i-lunch"] and restored["interactions"][0]["summary"] == "Kitchen remodel."
    store.dispose()
    engine.dispose()

