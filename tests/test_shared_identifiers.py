"""Shared identifiers: an office line on many coworkers' cards isn't evidence they're one person."""

from __future__ import annotations

from tests.helpers import api_client, import_vcard

OFFICE = "404-555-0118"


def card(uid: str, name: str, *phones: str, email: str | None = None) -> str:
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{name}", f"N:{name.split()[-1]};{name.split()[0]};;;"]
    lines += [f"TEL;TYPE=WORK:{p}" for p in phones]
    if email:
        lines.append(f"EMAIL:{email}")
    return "\r\n".join([*lines, "END:VCARD"]) + "\r\n"


def merge_reviews(services):
    return [r for r in services.store.list_reviews("open") if r.review_type == "merge"]


def test_formats_of_one_number_match_and_an_office_line_is_suggested(app, services):
    import_vcard(services, card("a1", "Thomas Finch", "+14045550118"))
    import_vcard(services, card("a2", "Ashley Marsh", "+1 (404) 555-0118"))
    import_vcard(services, card("a3", "Phillip Arden", OFFICE))
    reasons = [r.reason for r in merge_reviews(services)]
    assert len(reasons) == 2 and all("+14045550118" in r for r in reasons)  # three spellings, one number

    listed = api_client(app).get("/admin/shared-identifiers").json()
    assert listed["items"] == []
    [suggestion] = listed["suggestions"]
    assert suggestion["kind"] == "phone" and suggestion["value"] == "+14045550118" and suggestion["contact_count"] == 3
    assert suggestion["names"] == ["Ashley Marsh", "Phillip Arden", "Thomas Finch"]


def test_marking_a_number_shared_closes_reviews_it_alone_caused(app, services):
    import_vcard(services, card("a1", "Thomas Finch", OFFICE))
    import_vcard(services, card("a2", "Ashley Marsh", OFFICE))
    [review] = merge_reviews(services)

    out = api_client(app).post("/admin/shared-identifiers", json={"kind": "phone", "value": "(404) 555-0118", "note": "Main office"})
    assert out.status_code == 200
    body = out.json()
    assert body["identifier"]["value"] == "+14045550118" and body["reviews_closed"] == 1 and body["reviews_updated"] == 0

    closed = services.store.get_review(review.review_id)
    assert closed.state == "resolved" and closed.chosen_action == "keep_separate" and "+14045550118" in closed.resolution_note
    assert all(services.store.get(cid).link_state != "needs-review" for cid in review.related_contact_ids)
    # The number stays on both contacts.
    assert all(any("0118" in p.value for p in services.store.get(cid).phones) for cid in review.related_contact_ids)

    # Later imports don't match on it, and it's no longer suggested.
    import_vcard(services, card("a3", "Phillip Arden", OFFICE))
    assert merge_reviews(services) == []
    assert api_client(app).get("/admin/shared-identifiers").json()["suggestions"] == []


def test_a_real_duplicate_keeps_its_review_but_drops_coworkers(app, services):
    coworker = import_vcard(services, card("a1", "Phillip Arden", OFFICE))
    icloud = import_vcard(services, card("a2", "Thomas Finch", "+14705550101", email="thomas@example.com"))
    outlook = import_vcard(services, card("a3", "Thomas Finch", "+1 (470) 555-0101", OFFICE))
    [review] = [r for r in merge_reviews(services) if outlook.contact_id in r.related_contact_ids]
    assert set(review.related_contact_ids) == {outlook.contact_id, icloud.contact_id, coworker.contact_id}

    body = api_client(app).post("/admin/shared-identifiers", json={"kind": "phone", "value": OFFICE}).json()
    assert body["reviews_updated"] == 1

    updated = services.store.get_review(review.review_id)
    assert updated.state == "open" and updated.related_contact_ids == [outlook.contact_id, icloud.contact_id]
    assert updated.reason == "Possible duplicate: Thomas Finch shares +14705550101 with 1 existing contact(s)"
    assert [c["contact_id"] for c in updated.payload["pruned_candidates"]] == [coworker.contact_id]

    # Merging now merges only the two Thomases.
    resolved = api_client(app).post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "merge"})
    assert resolved.status_code == 200
    assert services.store.get(coworker.contact_id).retention_state == "active"


def test_unmarking_and_bad_values(app, services):
    client = api_client(app)
    assert client.post("/admin/shared-identifiers", json={"kind": "email", "value": "not an email"}).status_code == 422
    assert client.post("/admin/shared-identifiers", json={"kind": "email", "value": "Info@NORTHFIELD.example"}).json()["identifier"]["value"] == "info@northfield.example"
    assert client.delete("/admin/shared-identifiers/email/info@northfield.example").status_code == 204
    assert client.delete("/admin/shared-identifiers/email/info@northfield.example").status_code == 404

    client.post("/admin/shared-identifiers", json={"kind": "phone", "value": OFFICE})
    assert client.delete("/admin/shared-identifiers/phone/+14045550118").status_code == 204
    import_vcard(services, card("a1", "Thomas Finch", OFFICE))
    import_vcard(services, card("a2", "Ashley Marsh", OFFICE))
    assert len(merge_reviews(services)) == 1  # counted again


def test_what_one_persons_duplicates_have_in_common_is_not_suggested(app, services):
    for uid in ("a1", "a2", "a3"):
        import_vcard(services, card(uid, "Thomas Finch", OFFICE, email="thomas@example.com"))
    import_vcard(services, card("a4", "Ashley Marsh", OFFICE))
    client = api_client(app)
    assert client.get("/admin/shared-identifiers").json()["suggestions"] == []  # two people, one of them three times
    import_vcard(services, card("a5", "Phillip Arden", OFFICE))
    [suggestion] = client.get("/admin/shared-identifiers").json()["suggestions"]
    assert suggestion["value"] == "+14045550118" and suggestion["contact_count"] == 5
