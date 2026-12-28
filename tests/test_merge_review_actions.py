"""Soft merge and unmerge, applying conflict resolutions, and review actions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.schemas.contact import Conflict
from tests.helpers import api_client, carddav_headers, import_google, import_vcard


def card(uid: str, fn: str, *, email: str, extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    lines = ["BEGIN:VCARD", "VERSION:3.0", "PRODID:-//Apple Inc.//macOS 15.2//EN", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", f"EMAIL:{email}", *extra.strip().splitlines(), "END:VCARD"]
    return "\r\n".join(line for line in lines if line) + "\r\n"


def google_row(name: str, email: str, extra_cols: str = "", extra_vals: str = "") -> str:
    return f"Name,E-mail 1 - Type,E-mail 1 - Value{extra_cols}\n{name},Home,{email}{extra_vals}\n"


def duplicate_pair(services):
    """An Apple contact and a Google row that share an email (so a merge review is open)."""
    apple = import_vcard(services, card("apple-1", "Ada Lovelace", email="ada@example.com", extra="NICKNAME:Countess\nTEL:+1 404 555 0101"))
    [google] = import_google(services, google_row("Ada King", "ADA@example.com", ",Phone 1 - Type,Phone 1 - Value", ",Mobile,+1 404 555 0202"))
    return apple, google


def dump(store, contact_id):
    return store.get(contact_id).model_dump(mode="json")


# ---------------------------------------------------------------------- soft merge / unmerge


def test_merge_then_unmerge_restores_both_contacts_exactly(app, services, store):
    apple, google = duplicate_pair(services)
    before = {cid: dump(store, cid) for cid in (apple.contact_id, google.contact_id)}
    client = api_client(app)

    merged = client.post("/contacts/merge", json={"contact_ids": [apple.contact_id, google.contact_id]}).json()
    assert merged["contact_id"] == apple.contact_id
    assert {p["value"] for p in merged["phones"]} == {"+1 404 555 0101", "+1 404 555 0202"}
    assert merged["nickname"] == "Countess"
    assert [c["contact_id"] for c in client.get("/contacts").json()] == [apple.contact_id]
    assert store.find_contacts_sharing_identifiers([("phone", "+14045550202")]) == {apple.contact_id: [("phone", "+14045550202")]}
    [event] = client.get(f"/contacts/{google.contact_id}/merges").json()
    assert (event["winner_id"], event["loser_ids"], event["actor"]) == (apple.contact_id, [google.contact_id], "admin")

    restored = client.post(f"/contacts/{google.contact_id}/unmerge")
    assert restored.status_code == 200
    assert {cid: dump(store, cid) for cid in before} == before
    assert len(client.get("/contacts").json()) == 2
    assert store.find_contact_id_by_source("google", google.source_records[0].source_record_id) == google.contact_id
    assert client.get(f"/contacts/{apple.contact_id}/merges").json()[0]["unmerged_by"] == "admin"
    assert client.post(f"/contacts/{apple.contact_id}/unmerge").status_code == 404  # nothing left to undo


def test_unmerge_refuses_to_discard_later_changes_unless_forced(app, services, store):
    apple, google = duplicate_pair(services)
    services.merger.merge_contacts([apple.contact_id, google.contact_id])
    import_vcard(services, card("apple-1", "Ada Lovelace", email="ada@example.com", extra="NICKNAME:Enchantress\nTEL:+1 404 555 0101"))
    client = api_client(app)
    assert client.post(f"/contacts/{apple.contact_id}/unmerge").status_code == 409
    assert client.post(f"/contacts/{apple.contact_id}/unmerge?force=true").status_code == 200
    assert store.get(apple.contact_id).nickname == "Countess"


def test_hidden_contacts_cannot_be_merged_again(app, services):
    apple, google = duplicate_pair(services)
    services.merger.merge_contacts([apple.contact_id, google.contact_id])
    response = api_client(app).post("/contacts/merge", json={"contact_ids": [apple.contact_id, google.contact_id]})
    assert response.status_code == 409


def test_merged_contacts_are_hidden_but_listable_on_request(app, services):
    apple, google = duplicate_pair(services)
    services.merger.merge_contacts([apple.contact_id, google.contact_id])
    client = api_client(app)
    assert client.get("/contacts").headers["X-Total-Count"] == "1"
    everything = client.get("/contacts?include_hidden=true")
    assert everything.headers["X-Total-Count"] == "2"
    assert {c["retention_state"] for c in everything.json()} == {"active", "merged"}


# ---------------------------------------------------------------------- conflicts apply


def manual_conflict(app, services, store):
    contact = import_vcard(services, card("c-1", "Grace Hopper", email="grace@example.com"))
    edited = contact.model_dump(mode="json") | {"display_name": "Amazing Grace"}
    api_client(app).post("/contacts", json={"contact": edited})
    import_vcard(services, card("c-1", "Grace B. Hopper", email="grace@example.com"))
    [conflict] = [c for c in store.get(contact.contact_id).conflicts if c.field == "display_name"]
    return contact.contact_id, conflict


def test_choosing_the_source_value_hands_the_field_back_to_the_source(app, services, store):
    contact_id, conflict = manual_conflict(app, services, store)
    assert [p.source if p else None for p in conflict.value_sources] == ["manual", "apple_icloud"]

    response = api_client(app).post(f"/conflicts/{conflict.conflict_id}/resolve", json={"status": "resolved", "chosen_value": "Grace B. Hopper"})
    assert response.status_code == 200
    contact = store.get(contact_id)
    assert contact.display_name == "Grace B. Hopper"
    assert contact.field_provenance["display_name"].source_record_id == "c-1"

    # The source owns it again, so its next change flows in without a conflict.
    import_vcard(services, card("c-1", "Rear Admiral Grace Hopper", email="grace@example.com"))
    contact = store.get(contact_id)
    assert contact.display_name == "Rear Admiral Grace Hopper"
    assert [c.status for c in contact.conflicts] == ["resolved"]


def test_custom_value_becomes_a_manual_edit_and_the_same_disagreement_is_not_reopened(app, services, store):
    contact_id, conflict = manual_conflict(app, services, store)
    api_client(app).post(f"/conflicts/{conflict.conflict_id}/resolve", json={"status": "resolved", "chosen_value": "Grace Brewster Hopper"})
    contact = store.get(contact_id)
    assert (contact.display_name, contact.field_provenance["display_name"].source) == ("Grace Brewster Hopper", "manual")

    ignored = api_client(app).post(f"/conflicts/{conflict.conflict_id}/resolve", json={"status": "ignored"})
    assert ignored.status_code == 200
    import_vcard(services, card("c-1", "Grace B. Hopper", email="grace@example.com", extra="NOTE:touch"))
    # Current value differs from the conflict's recorded pair now, so this is a new disagreement…
    opened = [c for c in store.get(contact_id).conflicts if c.status == "open"]
    assert [c.values for c in opened] == [["Grace Brewster Hopper", "Grace B. Hopper"]]
    # …but importing it again doesn't add a second one.
    import_vcard(services, card("c-1", "Grace B. Hopper", email="grace@example.com", extra="NOTE:touch again"))
    assert len([c for c in store.get(contact_id).conflicts if c.status == "open"]) == 1


def test_invalid_chosen_value_is_rejected(app, services, store):
    contact = import_vcard(services, card("k-1", "Org Thing", email="org@example.com"))
    contact.conflicts.append(Conflict(field="kind", values=["individual", "org"], reason="test"))
    store.upsert(contact)
    conflict_id = store.get(contact.contact_id).conflicts[0].conflict_id
    response = api_client(app).post(f"/conflicts/{conflict_id}/resolve", json={"status": "resolved", "chosen_value": "robot"})
    assert response.status_code == 422
    assert store.get(contact.contact_id).conflicts[0].status == "open"


def test_merge_conflicts_record_value_sources(services):
    apple, google = duplicate_pair(services)
    merged = services.merger.merge_contacts([apple.contact_id, google.contact_id])
    [conflict] = [c for c in merged.conflicts if c.field == "display_name"]
    assert conflict.values == ["Ada Lovelace", "Ada King"]
    assert [p.source for p in conflict.value_sources] == ["apple_icloud", "google"]


# ---------------------------------------------------------------------- review actions


def open_review(store, review_type):
    return next(r for r in store.list_reviews("open") if r.review_type == review_type)


def test_approving_a_merge_review_merges(app, services, store):
    apple, google = duplicate_pair(services)
    review = open_review(store, "merge")
    client = api_client(app)
    resolved = client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "merge"})
    assert resolved.status_code == 200
    assert resolved.json()["payload"]["result"] == {"action": "merged", "winner_contact_id": apple.contact_id}
    assert store.get(google.contact_id).merged_into == apple.contact_id
    assert services.store.list_merge_events(apple.contact_id)[0].review_id == review.review_id
    again = client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "merge"})
    assert again.status_code == 409


def test_keeping_separate_or_ignoring_clears_needs_review(app, services, store):
    _, google = duplicate_pair(services)
    review = open_review(store, "merge")
    api_client(app).post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "ignored"})
    assert store.get(google.contact_id).link_state == "unlinked"
    assert store.count() == 2


def test_a_generic_resolution_only_records_the_decision(app, services, store):
    """The console's Resolve button sends chosen_action="accepted": that must never merge."""
    _, google = duplicate_pair(services)
    review = open_review(store, "merge")
    response = api_client(app).post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "accepted"})
    assert response.status_code == 200 and response.json()["state"] == "resolved"
    assert store.count() == 2 and store.get(google.contact_id).link_state == "needs-review"


def test_approving_a_tombstone_for_the_last_source_hides_the_contact(app, services, store):
    both = card("keep", "Keep Person", email="keep@example.com") + card("gone", "Gone Person", email="gone@example.com")
    services.apple_importer.import_text(both)
    services.apple_importer.import_text(card("keep", "Keep Person", email="keep@example.com"), full_snapshot=True)
    gone_id = store.find_contact_id_by_source("apple_icloud", "gone")
    client = api_client(app)

    result = client.post(f"/admin/reviews/{open_review(store, 'tombstone').review_id}/resolve", json={"state": "resolved", "chosen_action": "delete"}).json()
    assert result["payload"]["result"] == {"action": "contact_deleted", "contact_id": gone_id}
    gone = store.get(gone_id)
    assert gone.retention_state == "deleted" and gone.tombstones[0].weaver_retention_state == "purged"
    assert [c.display_name for c in store.list()] == ["Keep Person"]
    dav = {**carddav_headers(app), "User-Agent": "iOS/18.2 (22C152) dataaccessd/1.0", "Depth": "1"}
    listing = client.request("PROPFIND", "/carddav/addressbooks/default/contacts/", headers=dav).text
    keep_id = store.find_contact_id_by_source("apple_icloud", "keep")
    assert f"{keep_id}.vcf" in listing and f"{gone_id}.vcf" not in listing
    assert client.get(f"/carddav/addressbooks/default/contacts/{gone_id}.vcf", headers=dav).status_code == 404

    assert client.post(f"/contacts/{gone_id}/restore").json()["retention_state"] == "active"
    assert client.post(f"/contacts/{gone_id}/restore").status_code == 409


def test_card_returning_after_an_approved_delete_revives_the_contact(app, services, store):
    services.apple_importer.import_text(card("keep", "Keep Person", email="keep@example.com") + card("gone", "Gone Person", email="gone@example.com"))
    services.apple_importer.import_text(card("keep", "Keep Person", email="keep@example.com"), full_snapshot=True)
    api_client(app).post(f"/admin/reviews/{open_review(store, 'tombstone').review_id}/resolve", json={"state": "resolved", "chosen_action": "delete"})
    gone_id = store.find_contact_id_by_source("apple_icloud", "gone")
    services.apple_importer.import_text(card("gone", "Gone Person", email="gone@example.com", extra="NOTE:back"))
    contact = store.get(gone_id)
    assert contact.retention_state == "active" and contact.tombstones == []


def test_approving_a_tombstone_for_one_of_several_sources_removes_only_its_values(app, services, store):
    apple, google = duplicate_pair(services)
    merged = services.merger.merge_contacts([apple.contact_id, google.contact_id])
    google_key = google.source_records[0].source_record_id
    services.ingest.tombstone_missing("google", set(), label="full.csv", start_index=0)
    api_client(app).post(f"/admin/reviews/{open_review(store, 'tombstone').review_id}/resolve", json={"state": "resolved", "chosen_action": "delete"})

    contact = store.get(merged.contact_id)
    assert contact.retention_state == "active"
    assert [p.value for p in contact.phones] == ["+1 404 555 0101"]
    assert [(r.source, r.source_record_id) for r in contact.source_records] == [("apple_icloud", "apple-1")]
    assert store.find_contact_id_by_source("google", google_key) is None


def test_keeping_a_tombstoned_record(app, services, store):
    services.apple_importer.import_text(card("keep", "Keep Person", email="keep@example.com") + card("gone", "Gone Person", email="gone@example.com"))
    services.apple_importer.import_text(card("keep", "Keep Person", email="keep@example.com"), full_snapshot=True)
    api_client(app).post(f"/admin/reviews/{open_review(store, 'tombstone').review_id}/resolve", json={"state": "resolved", "chosen_action": "keep"})
    gone = store.get(store.find_contact_id_by_source("apple_icloud", "gone"))
    assert gone.retention_state == "active" and gone.tombstones[0].weaver_retention_state == "retained"


def test_conflict_review_apply(app, services, store):
    contact_id, conflict = manual_conflict(app, services, store)
    services.reviews.ensure_conflict_reviews()
    review = next(r for r in store.list_reviews("open") if r.related_conflict_id == conflict.conflict_id)
    client = api_client(app)
    assert client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "apply"}).status_code == 409
    ok = client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "apply", "chosen_value": "Grace B. Hopper"})
    assert ok.status_code == 200 and ok.json()["state"] == "resolved"
    assert store.get(contact_id).display_name == "Grace B. Hopper"


def test_merge_review_follows_contacts_merged_elsewhere(app, services, store):
    apple, google = duplicate_pair(services)
    review = open_review(store, "merge")
    services.merger.merge_contacts([apple.contact_id, google.contact_id])
    response = api_client(app).post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "merge"})
    assert response.status_code == 409 and "already been merged" in response.json()["detail"]


def test_merge_event_timestamps_are_ordered(services):
    apple, google = duplicate_pair(services)
    merged = services.merger.merge_contacts([apple.contact_id, google.contact_id])
    [event] = services.store.list_merge_events(merged.contact_id)
    assert abs(event.merged_at - datetime.now(UTC)) < timedelta(minutes=1)
