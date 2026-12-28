"""Linked relationships, reciprocal display, merges, and the network graph."""

from __future__ import annotations

import base64
import io

from fastapi.testclient import TestClient
from PIL import Image

from app.services.relationships import inverse_label
from tests.helpers import api_client, import_vcard


def vcard(uid: str, fn: str, *, related: list[tuple[str, str]] = (), extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    lines = ["BEGIN:VCARD", "VERSION:3.0", "PRODID:-//Apple Inc.//iOS 18.2//EN", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;"]
    for i, (name, label) in enumerate(related, start=1):
        lines += [f"item{i}.X-ABRELATEDNAMES:{name}", f"item{i}.X-ABLabel:_$!<{label.capitalize()}>!$_"]
    lines += [*extra.strip().splitlines(), "END:VCARD"]
    return "\r\n".join(line for line in lines if line) + "\r\n"


def rels(client, contact_id: str) -> dict:
    response = client.get(f"/contacts/{contact_id}/relationships")
    assert response.status_code == 200, response.text
    return response.json()


def link(client, contact_id: str, value: str, label: str | None, target_id: str, expect: int = 200) -> dict:
    response = client.put(f"/contacts/{contact_id}/relationships/link", json={"value": value, "label": label, "target_id": target_id})
    assert response.status_code == expect, response.text
    return response.json()


def test_a_name_that_matches_one_contact_is_suggested_never_linked_automatically(app, services):
    client = api_client(app)
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", related=[("William King", "spouse"), ("Byron", "father"), ("Grace Hopper", "friend")]))
    william = import_vcard(services, vcard("wk", "William King"))
    import_vcard(services, vcard("gh1", "Grace Hopper"))
    import_vcard(services, vcard("gh2", "Grace Hopper", extra="EMAIL:grace2@example.com"))
    view = rels(client, ada.contact_id)
    by_value = {r["value"]: r for r in view["relationships"]}
    assert by_value["William King"]["suggestion"]["contact_id"] == william.contact_id and by_value["William King"]["linked"] is None
    assert by_value["Grace Hopper"]["suggestion"] is None  # two of them: ambiguous
    assert by_value["Byron"]["suggestion"] is None

    linked = link(client, ada.contact_id, "William King", "spouse", william.contact_id)
    assert next(r for r in linked["relationships"] if r["value"] == "William King")["linked"]["contact_id"] == william.contact_id
    # William's page shows Ada without anything written to his card.
    back = rels(client, william.contact_id)
    assert back["relationships"] == [] and back["reciprocal"] == [{"contact": {"contact_id": ada.contact_id, "display_name": "Ada Lovelace", "deceased": False}, "label": "spouse", "their_label": "spouse"}]
    assert services.store.get(william.contact_id).relationships == []


def test_links_are_weaver_only_and_survive_a_reimport(app, services):
    client = api_client(app)
    text = vcard("ada", "Ada Lovelace", related=[("William King", "spouse")])
    ada = import_vcard(services, text)
    william = import_vcard(services, vcard("wk", "William King"))
    before = client.get(f"/contacts/{ada.contact_id}/export/apple").text
    link(client, ada.contact_id, "William King", "spouse", william.contact_id)
    assert client.get(f"/contacts/{ada.contact_id}/export/apple").text == before  # nothing new syncs out
    assert services.store.get(ada.contact_id).sync_seq == ada.sync_seq  # no change for devices to fetch
    import_vcard(services, text.replace("END:VCARD", "NOTE:Re-imported\r\nEND:VCARD"))
    assert rels(client, ada.contact_id)["relationships"][0]["linked"]["contact_id"] == william.contact_id
    # The card no longer has the relationship: the link stops showing (on both sides).
    import_vcard(services, vcard("ada", "Ada Lovelace"))
    assert rels(client, ada.contact_id)["relationships"] == [] and rels(client, william.contact_id)["reciprocal"] == []


def test_adding_from_a_picker_unlinking_and_refusals(app, services):
    client = api_client(app)
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", related=[("Charles", "friend")]))
    mary = import_vcard(services, vcard("ms", "Mary Somerville"))
    added = client.post(f"/contacts/{ada.contact_id}/relationships", json={"target_id": mary.contact_id, "label": "mentor"})
    assert added.status_code == 201, added.text
    entry = next(r for r in added.json()["relationships"] if r["value"] == "Mary Somerville")
    assert entry["label"] == "mentor" and entry["linked"]["contact_id"] == mary.contact_id
    card = services.store.get(ada.contact_id)
    assert [(r.value, r.label, r.provenance.source) for r in card.relationships][-1] == ("Mary Somerville", "mentor", "manual")
    assert rels(client, mary.contact_id)["reciprocal"][0]["label"] == "mentee"

    assert client.post(f"/contacts/{ada.contact_id}/relationships", json={"target_id": ada.contact_id}).status_code == 422
    link(client, ada.contact_id, "Nobody", None, mary.contact_id, expect=422)
    link(client, ada.contact_id, "Charles", "friend", ada.contact_id, expect=422)
    assert client.get("/contacts/nope/relationships").status_code == 404
    unlinked = client.post(f"/contacts/{ada.contact_id}/relationships/unlink", json={"value": "Mary Somerville", "label": "mentor"}).json()
    assert next(r for r in unlinked["relationships"] if r["value"] == "Mary Somerville")["linked"] is None
    assert rels(client, mary.contact_id)["reciprocal"] == []


def test_inverse_labels():
    assert [inverse_label(x) for x in ("parent", "Mother", "child", "manager", "spouse", "godparent", None)] == ["child", "child", "parent", "report", "spouse", "godparent of", "related to"]


def test_merge_and_unmerge_move_links_and_give_them_back(app, services):
    client = api_client(app)
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", related=[("William King", "spouse")]))
    william = import_vcard(services, vcard("wk", "William King", related=[("Ada Lovelace", "spouse")], extra="EMAIL:will@example.com"))
    dupe = import_vcard(services, vcard("wk2", "William King", related=[("Ada King", "spouse")], extra="EMAIL:wk@example.com"))
    link(client, ada.contact_id, "William King", "spouse", william.contact_id)
    link(client, dupe.contact_id, "Ada King", "spouse", ada.contact_id)
    merged = client.post("/contacts/merge", json={"contact_ids": [dupe.contact_id, william.contact_id]}).json()
    winner = merged["contact_id"]
    loser = william.contact_id if winner == dupe.contact_id else dupe.contact_id
    assert rels(client, ada.contact_id)["relationships"][0]["linked"]["contact_id"] == winner
    assert {r["contact"]["contact_id"] for r in rels(client, ada.contact_id)["reciprocal"]} == {winner}

    assert client.post(f"/contacts/{winner}/unmerge", params={"force": True}).status_code == 200
    assert rels(client, ada.contact_id)["relationships"][0]["linked"]["contact_id"] == william.contact_id
    assert [r["contact"]["contact_id"] for r in rels(client, ada.contact_id)["reciprocal"]] == [dupe.contact_id]
    assert loser  # both contacts are separate again


def test_the_graph_joins_links_and_shared_interactions(app, services):
    client = api_client(app)
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", related=[("William King", "spouse")], extra="CATEGORIES:Family"))
    william = import_vcard(services, vcard("wk", "William King", extra="CATEGORIES:Family"))
    mary = import_vcard(services, vcard("ms", "Mary Somerville"))
    import_vcard(services, vcard("lonely", "Lonely Person"))
    link(client, ada.contact_id, "William King", "spouse", william.contact_id)
    for _ in range(2):
        assert client.post("/interactions", json={"summary": "Salon.", "contact_ids": [ada.contact_id, mary.contact_id]}).status_code == 201

    graph = client.get("/graph").json()
    assert {n["name"] for n in graph["nodes"]} == {"Ada Lovelace", "William King", "Mary Somerville"}  # no edge, no node
    edges = {(e["kind"], frozenset((e["source"], e["target"])), e.get("label"), e["weight"]) for e in graph["edges"]}
    assert edges == {("relationship", frozenset((ada.contact_id, william.contact_id)), "spouse", 1), ("interaction", frozenset((ada.contact_id, mary.contact_id)), None, 2)}
    assert graph["nodes"][0]["name"] == "Ada Lovelace" and graph["nodes"][0]["degree"] == 3

    family = client.get("/graph", params={"tag": "family"}).json()
    assert {n["name"] for n in family["nodes"]} == {"Ada Lovelace", "William King"} and [e["kind"] for e in family["edges"]] == ["relationship"]
    capped = client.get("/graph", params={"limit": 1}).json()
    assert [n["name"] for n in capped["nodes"]] == ["Ada Lovelace"] and capped["edges"] == [] and capped["truncated"] and capped["total_nodes"] == 3
    assert client.get("/graph", params={"interactions": False}).json()["edges"][0]["kind"] == "relationship"


def test_a_contacts_photo_is_served_as_a_small_image(app, services):
    client = api_client(app)
    picture = io.BytesIO()
    Image.new("RGB", (600, 400), "teal").save(picture, format="PNG")
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", related=[("William King", "spouse")], extra=f"PHOTO;ENCODING=b;TYPE=PNG:{base64.b64encode(picture.getvalue()).decode()}"))
    william = import_vcard(services, vcard("wk", "William King"))
    link(client, ada.contact_id, "William King", "spouse", william.contact_id)
    assert {n["name"]: n["has_photo"] for n in client.get("/graph").json()["nodes"]} == {"Ada Lovelace": True, "William King": False}

    got = client.get(f"/contacts/{ada.contact_id}/photo")
    assert got.status_code == 200 and got.headers["content-type"] == "image/jpeg" and got.headers["x-content-type-options"] == "nosniff"
    assert Image.open(io.BytesIO(got.content)).size == (240, 160)
    assert client.get(f"/contacts/{ada.contact_id}/photo", headers={"If-None-Match": got.headers["etag"]}).status_code == 304
    assert client.get(f"/contacts/{william.contact_id}/photo").status_code == 404
    assert TestClient(app).get(f"/contacts/{ada.contact_id}/photo").status_code == 401
