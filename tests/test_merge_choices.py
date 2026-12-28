"""Choosing which value wins, field by field, when merging a duplicate review by hand."""

from __future__ import annotations

from tests.helpers import api_client, import_vcard


def card(uid: str, fn: str, org: str, title: str | None = None) -> str:
    first, last = fn.split()
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", "TEL:+14045550163", f"ORG:{org}"]
    if title:
        lines.append(f"TITLE:{title}")
    return "\r\n".join([*lines, "END:VCARD"]) + "\r\n"


def craig(services):
    icloud = import_vcard(services, card("i1", "Craig Nilsson", "Halden Labs", "VP Sales"))
    outlook = import_vcard(services, card("o1", "Craig Nilsson", "Brightwater Life Sciences"))
    [review] = [r for r in services.store.list_reviews("open") if r.review_type == "merge"]
    return icloud, outlook, review


def open_conflicts(services):
    return [r for r in services.store.list_reviews("open") if r.review_type == "conflict" or r.reason.startswith("Merged contacts with unresolved")]


def test_choices_list_only_fields_that_disagree(app, services):
    icloud, outlook, review = craig(services)
    plan = api_client(app).get(f"/admin/reviews/{review.review_id}/merge-choices").json()
    assert set(plan["contact_ids"]) == {icloud.contact_id, outlook.contact_id} and plan["left_out"] == []
    choices = plan["disagreements"]
    assert [c["field"] for c in choices] == ["organization.company"]  # the title is only on one side; names agree
    [company] = choices
    assert {o["value"] for o in company["options"]} == {"Halden Labs", "Brightwater Life Sciences"}
    assert company["default_contact_id"] in {icloud.contact_id, outlook.contact_id}


def test_a_chosen_value_wins_and_opens_no_conflict(app, services):
    icloud, outlook, review = craig(services)
    client = api_client(app)
    out = client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "merge", "field_choices": {"organization.company": outlook.contact_id}})
    assert out.status_code == 200
    client.get("/admin/reviews")  # creates conflict reviews for any open conflicts
    [merged] = services.store.list()
    assert merged.organization.company == "Brightwater Life Sciences" and merged.organization.title == "VP Sales"
    assert not [c for c in merged.conflicts if c.status == "open"] and open_conflicts(services) == []


def test_without_choices_the_conflict_still_opens(app, services):
    _, _, review = craig(services)
    client = api_client(app)
    client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "merge"})
    client.get("/admin/reviews")
    [merged] = services.store.list()
    assert [c.field for c in merged.conflicts if c.status == "open"] == ["organization.company"]
    [review] = [r for r in services.store.list_reviews("open") if r.review_type == "conflict"]
    assert review.reason == "Craig Nilsson: Source values disagree during merge"


def test_bad_choices_are_refused(app, services):
    icloud, _, review = craig(services)
    client = api_client(app)
    assert client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "merge", "field_choices": {"organization.company": "someone-else"}}).status_code == 409
    assert client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "merge", "field_choices": {"emails": icloud.contact_id}}).status_code == 409
    assert services.store.get_review(review.review_id).state == "open"
    assert client.get("/admin/reviews/nope/merge-choices").status_code == 404


def office_line(services):
    """Two cards for Craig and one coworker, newest and from the preferred source, on the same number."""
    first = import_vcard(services, card("c1", "Craig Nilsson", "Brightwater", "VP Sales"))
    second = import_vcard(services, card("c2", "Craig Nilsson", "Brightwater", "VP, Sales"))
    coworker = import_vcard(services, card("r1", "Rowan Ashby", "Tidewater", "Cartographer"))
    [review] = [r for r in services.store.list_reviews("open") if r.review_type == "merge" and len(r.related_contact_ids) == 3]
    return first, second, coworker, review


def test_a_coworker_on_the_same_number_is_left_out_of_the_plan(app, services):
    first, second, coworker, review = office_line(services)
    client = api_client(app)
    plan = client.get(f"/admin/reviews/{review.review_id}/merge-choices").json()
    assert set(plan["contact_ids"]) == {first.contact_id, second.contact_id} and plan["left_out"] == [coworker.contact_id]
    assert [d["field"] for d in plan["disagreements"]] == ["organization.title"]

    # Put back in by hand, the coworker still doesn't win: most of the contacts say otherwise.
    everyone = client.get(f"/admin/reviews/{review.review_id}/merge-choices", params={"contact_id": review.related_contact_ids}).json()
    suggested = {d["field"]: next(o["value"] for o in d["options"] if o["contact_id"] == d["default_contact_id"]) for d in everyone["disagreements"]}
    assert suggested["display_name"] == "Craig Nilsson" and suggested["organization.company"] == "Brightwater" and suggested["organization.title"].startswith("VP")
    assert all(d["options"][0]["contact_id"] == d["default_contact_id"] for d in everyone["disagreements"])


def test_merging_some_of_a_review_leaves_the_others_alone(app, services):
    first, second, coworker, review = office_line(services)
    client = api_client(app)
    url = f"/admin/reviews/{review.review_id}/resolve"
    merge = {"state": "resolved", "chosen_action": "merge"}
    assert client.post(url, json={**merge, "contact_ids": [first.contact_id]}).status_code == 409
    assert client.post(url, json={**merge, "contact_ids": [first.contact_id, "someone-else"]}).status_code == 409
    out = client.post(url, json={**merge, "contact_ids": [first.contact_id, second.contact_id]})
    assert out.status_code == 200 and out.json()["payload"]["result"]["left_out"] == [coworker.contact_id]
    left = services.store.get(coworker.contact_id)
    assert left.retention_state == "active" and left.link_state == "unlinked" and left.organization.company == "Tidewater"
    assert {c.display_name for c in services.store.list()} == {"Craig Nilsson", "Rowan Ashby"}
