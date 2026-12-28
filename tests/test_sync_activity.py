"""Turning connections on, deletions that just happen, and undoing what a sync did."""

from __future__ import annotations

import pytest

from app.schemas.contact import SyncJob
from tests.fake_icloud import FakeICloud
from tests.helpers import api_client, import_vcard, microsoft_account, turn_on
from tests.test_graph_sync import vcard
from tests.test_icloud_sync import card
from tests.test_icloud_two_way import setup as icloud_job


def outlook(services, contacts=(), *, on=True, **config):
    account, fake = microsoft_account(services, list(contacts))
    job = services.sync_jobs.create_job(SyncJob(name="Outlook", source_system="microsoft_365", direction="two_way", config={"account_id": account.account_id, "all_contacts": True, "apply": on, **config}))
    return job, fake


def person(first: str, last: str, **extra) -> dict:
    return {"displayName": f"{first} {last}", "givenName": first, "surname": last, "emailAddresses": [{"address": f"{first}.{last}@example.com".lower()}], **extra}


def run(services, *jobs) -> dict[str, tuple]:
    out = {}
    for job in jobs:
        _, job_run = services.sync_jobs.run_job(job.job_id)
        assert job_run.status == "completed", job_run.error_summary
        out |= {r["direction"]: services.store.get_sync_run(r["sync_run_id"]) for r in job_run.metadata["sync_runs"]}
    return out


@pytest.fixture
def both(app, services):
    """Ada in Weaver, iCloud and Outlook, with both connections on."""
    icloud = FakeICloud()
    icloud.put("uid-ada", card("uid-ada", "Ada Lovelace", email="ada@example.com"))
    apple = icloud_job(app, services, icloud)
    graph_job, graph = outlook(services)
    run(services, apple, graph_job, graph_job)  # the last one reads back what Weaver wrote
    [ada] = services.store.list()
    assert len(graph.contacts) == 1
    return apple, icloud, graph_job, graph, ada


# ---------------------------------------------------------------------- deletes just happen


def test_a_contact_deleted_on_the_phone_is_deleted_everywhere(services, store, both):
    apple, icloud, graph_job, graph, ada = both
    icloud.delete("uid-ada")
    run(services, apple, graph_job)
    assert not graph.contacts and store.get(ada.contact_id).retention_state == "deleted"
    assert not store.list_reviews("open")


def test_a_contact_deleted_in_outlook_is_deleted_everywhere(services, store, both):
    apple, icloud, graph_job, graph, ada = both
    graph.outlook_delete(next(iter(graph.contacts)))
    run(services, graph_job, apple)
    assert "uid-ada" not in icloud.cards and store.get(ada.contact_id).retention_state == "deleted"


def test_a_contact_deleted_in_weaver_is_deleted_where_it_came_from(app, services, store, both):
    apple, icloud, graph_job, graph, ada = both
    api_client(app).delete(f"/contacts/{ada.contact_id}")
    run(services, apple, graph_job)
    assert not icloud.cards and not graph.contacts


def test_an_edit_at_the_source_does_not_bring_back_a_deleted_contact(app, services, store):
    job, graph = outlook(services, [person("Rowan", "Ellis")])
    run(services, job)
    [rowan] = store.list()
    api_client(app).delete(f"/contacts/{rowan.contact_id}")
    graph.outlook_edit(next(iter(graph.contacts)), jobTitle="Cartographer")
    run(services, job)
    assert store.get(rowan.contact_id).retention_state == "deleted" and not graph.contacts
    assert store.get(rowan.contact_id).organization.title == "Cartographer"  # the edit is in its history


def test_a_contact_put_back_in_icloud_is_a_contact_again(services, store, both):
    apple, icloud, graph_job, graph, _ = both
    icloud.delete("uid-ada")
    run(services, apple, graph_job)
    icloud.put("uid-ada", card("uid-ada", "Ada Lovelace", email="ada@example.com"))
    run(services, apple, graph_job)
    assert [c.display_name for c in store.list()] == ["Ada Lovelace"] and len(graph.contacts) == 1


def test_deleting_one_of_two_copies_keeps_the_contact(app, services, store):
    job, graph = outlook(services, [person("Rowan", "Ellis"), person("Rowan", "Ellis", jobTitle="Cartographer")], on=False)
    run(services, job)
    client = api_client(app)
    [review] = [r for r in store.list_reviews("open") if r.review_type == "merge"]
    client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "merge"})
    services.sync_jobs.update_job(job.job_id, config={**job.config, "apply": True})
    graph.outlook_delete(next(iter(graph.contacts)))
    run(services, job)
    [rowan] = store.list()
    assert len(graph.contacts) == 1 and len(rowan.source_records) == 1


def test_undoing_a_merge_recreates_the_copy_that_was_deleted(app, services, store):
    job, graph = outlook(services, [person("Rowan", "Ellis"), person("Rowan", "Ellis", jobTitle="Cartographer")])
    run(services, job)
    client = api_client(app)
    [review] = [r for r in store.list_reviews("open") if r.review_type == "merge"]
    winner = client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "merge"}).json()["payload"]["result"]["winner_contact_id"]
    run(services, job)
    assert len(graph.contacts) == 1  # the leftover copy went without asking
    assert client.post(f"/contacts/{winner}/unmerge").status_code == 200
    run(services, job)
    run(services, job)
    assert store.count() == 2 and len(graph.contacts) == 2
    assert not [r for r in store.list_reviews("open") if r.review_type in ("conflict", "downstream_delete")]


def test_an_emptied_mailbox_still_stops_the_sync(app, services, store):
    job, graph = outlook(services, [person("Person", f"Number{i}") for i in range(20)], on=False)
    turn_on(app, job)
    run(services, job)
    for record_id in list(graph.contacts):
        graph.outlook_delete(record_id)
    services.sync_jobs.run_job(job.job_id)
    assert store.count() == 20 and not services.store.get_sync_job(job.job_id).enabled
    [review] = [r for r in store.list_reviews("open") if r.review_type == "sync_failure"]
    assert review.payload["circuit_breaker"]["changes"] == 20


# ---------------------------------------------------------------------- on and paused


def test_turning_a_connection_on_does_what_the_preview_said(app, services, store):
    """More than the 25% limit: seeing the preview is the approval."""
    job, graph = outlook(services, [person("Person", f"Number{i}") for i in range(20)], on=False)
    run(services, job)
    client = api_client(app)
    contacts = store.list()
    for contact in contacts[:12]:
        client.delete(f"/contacts/{contact.contact_id}")
    [listed] = client.get("/admin/sync/jobs").json()["jobs"]
    assert (listed["mode"], listed["needs_preview"]) == ("not_on", True)
    run(services, job)
    assert len(graph.contacts) == 20 and not store.list_reviews("open")  # not on: nothing goes, nothing asks

    preview = turn_on(app, job)
    assert preview["counts"]["delete"] == 12 and len(graph.contacts) == 20
    run(services, job)
    assert len(graph.contacts) == 8


def test_turning_on_is_refused_when_the_preview_is_out_of_date(app, services, store):
    job, graph = outlook(services, [person("Rowan", "Ellis"), person("Avery", "Halloway")], on=False)
    client = api_client(app)
    preview = client.post(f"/admin/sync/jobs/{job.job_id}/preview").json()  # the first look reads the mailbox
    assert store.count() == 2 and preview["error"] is None and preview["counts"]["delete"] == 0
    client.delete(f"/contacts/{store.list()[0].contact_id}")
    for key in (preview["plan_key"], None):
        refused = client.post(f"/admin/sync/jobs/{job.job_id}/turn-on", json={"plan_key": key})
        assert refused.status_code == 409 and "Look at the new preview" in refused.json()["detail"]
    assert client.get("/admin/sync/jobs").json()["jobs"][0]["mode"] == "not_on"
    assert client.post("/admin/sync/jobs/nope/turn-on", json={}).status_code == 404


def test_a_deletion_that_was_waiting_happens_when_the_connection_is_turned_on(app, services, store):
    job, graph = outlook(services, [person("Rowan", "Ellis"), person("Avery", "Halloway")], on=False)
    run(services, job)
    graph.outlook_delete(next(iter(graph.contacts)))
    run(services, job)
    [review] = [r for r in store.list_reviews("open") if r.review_type == "tombstone"]
    assert store.count() == 2

    preview = turn_on(app, job)
    assert preview["counts"]["delete_here"] == 1
    assert [i["display_name"] for i in preview["items"] if i["action"] == "delete_here"] == ["Rowan Ellis"]
    run(services, job)
    assert [c.display_name for c in store.list()] == ["Avery Halloway"]
    assert store.get_review(review.review_id).state == "resolved"


def merged_pair(app, services, store):
    job, graph = outlook(services, [person("Rowan", "Ellis"), person("Rowan", "Ellis", jobTitle="Cartographer")], on=False)
    run(services, job)
    [review] = [r for r in store.list_reviews("open") if r.review_type == "merge"]
    api_client(app).post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "merge"})
    return job, graph


def test_the_preview_covers_contacts_an_earlier_run_already_looked_at(app, services, store):
    job, graph = merged_pair(app, services, store)
    run(services, job)
    state = services.sync_jobs.store.get_sync_job(job.job_id).state
    assert services.sync_jobs.store.update_sync_job_state(job.job_id, {**state, "carry": []}, enabled=True, next_run_at=None, now=services.sync_jobs.clock())
    assert turn_on(app, job)["counts"]["delete"] == 1
    run(services, job)
    assert len(graph.contacts) == 1


def test_a_waiting_deletion_of_a_spare_copy_is_not_shown_as_deleting_the_contact(app, services, store):
    job, graph = merged_pair(app, services, store)
    graph.outlook_delete(next(iter(graph.contacts)))
    run(services, job)
    assert turn_on(app, job)["counts"]["delete_here"] == 0
    run(services, job)
    assert store.count() == 1 and len(graph.contacts) == 1


def test_an_old_question_about_the_only_copy_left_is_closed(app, services, store):
    job, graph = outlook(services, [person("Rowan", "Ellis")])
    run(services, job)
    [rowan] = store.list()
    [record] = rowan.source_records
    review = services.reviews.enqueue(review_type="downstream_delete", reason="Rowan Ellis was merged: delete it from Outlook too?", related_contact_ids=[rowan.contact_id], payload={"source": "microsoft_365", "record_id": record.source_record_id, "account_id": job.config["account_id"], "contact_id": rowan.contact_id})
    client = api_client(app)
    client.patch(f"/contacts/{rowan.contact_id}", json={"set": {"nickname": "Ro"}}, headers={"If-Match": client.get(f"/contacts/{rowan.contact_id}").headers["etag"]})
    run(services, job)
    assert store.get_review(review.review_id).chosen_action == "not_needed" and len(graph.contacts) == 1
    client.delete(f"/contacts/{rowan.contact_id}")  # and it doesn't count as "keep" later
    run(services, job)
    assert not graph.contacts


def test_pausing_and_resuming_needs_no_preview(app, services):
    job, _ = outlook(services)
    client = api_client(app)
    assert client.patch(f"/admin/sync/jobs/{job.job_id}", json={"enabled": False}).json()["mode"] == "paused"
    resumed = client.post(f"/admin/sync/jobs/{job.job_id}/turn-on", json={}).json()
    assert resumed["mode"] == "on" and resumed["next_run_at"]


# ---------------------------------------------------------------------- activity and undo


def activity(client) -> list[dict]:
    return client.get("/admin/sync/activity").json()


def undo(client, entry, **body) -> dict:
    response = client.post(f"/admin/sync/activity/{entry['sync_run_id']}/undo", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_the_activity_list_says_what_each_sync_changed(app, services, both):
    apple, icloud, graph_job, graph, ada = both
    client = api_client(app)
    run(services, apple, graph_job)  # nothing to do, so nothing to list
    out, into = activity(client)
    assert (out["source"], out["direction"], out["added"]) == ("microsoft_365", "out", 1)
    assert (into["source"], into["direction"], into["added"]) == ("apple_icloud", "in", 1) or into["source"] == "icloud_carddav"

    icloud.put("uid-ada", card("uid-ada", "Ada Lovelace", email="ada@newer.example"))
    run(services, apple, graph_job)
    out, into = activity(client)[:2]
    [change] = client.get(f"/admin/sync/activity/{into['sync_run_id']}").json()["items"]
    assert (change["action"], change["display_name"], change["can_undo"]) == ("updated", "Ada Lovelace", True)
    assert {c["field"] for c in change["changes"]} == {"emails"}
    [sent] = client.get(f"/admin/sync/activity/{out['sync_run_id']}").json()["items"]
    assert sent["action"] == "updated" and "emailAddresses" in sent["fields"] and not sent["can_undo"]
    assert client.get("/admin/sync/activity/nope").status_code == 404


def test_undoing_a_deletion_puts_the_contact_back_everywhere(app, services, store, both):
    apple, icloud, graph_job, graph, ada = both
    client = api_client(app)
    icloud.delete("uid-ada")
    run(services, apple, graph_job)
    entry = next(a for a in activity(client) if a["direction"] == "in" and a["deleted"])
    assert undo(client, entry) == {"undone": 1, "skipped": 0}
    assert undo(client, entry) == {"undone": 0, "skipped": 1}  # once is enough
    run(services, apple, graph_job)
    assert store.get(ada.contact_id).retention_state == "active"
    assert len(icloud.cards) == 1 and len(graph.contacts) == 1


def test_undoing_an_update_puts_the_old_values_back_everywhere(app, services, store, both):
    apple, icloud, graph_job, graph, ada = both
    client = api_client(app)
    graph.outlook_edit(next(iter(graph.contacts)), jobTitle="Wrong")
    run(services, graph_job, apple)
    assert "TITLE:Wrong" in icloud.cards["uid-ada"][0]
    entry = next(a for a in activity(client) if a["direction"] == "in" and a["updated"])
    assert undo(client, entry)["undone"] == 1
    run(services, graph_job, apple)
    assert not store.get(ada.contact_id).organization.title
    assert "TITLE:Wrong" not in icloud.cards["uid-ada"][0]
    assert not next(iter(graph.contacts.values())).get("jobTitle")


def test_undoing_an_addition_removes_it_and_a_later_change_is_left_alone(app, services, store):
    job, graph = outlook(services, [person("Rowan", "Ellis"), person("Avery", "Halloway")])
    run(services, job)
    client = api_client(app)
    rowan = next(c for c in store.list() if c.display_name == "Rowan Ellis")
    etag = client.get(f"/contacts/{rowan.contact_id}").headers["ETag"]
    assert client.patch(f"/contacts/{rowan.contact_id}", json={"set": {"nickname": "Ro"}}, headers={"If-Match": etag}).status_code == 200
    entry = next(a for a in activity(client) if a["added"])
    assert undo(client, entry) == {"undone": 1, "skipped": 1}
    run(services, job)
    assert [c.display_name for c in store.list()] == ["Rowan Ellis"] and len(graph.contacts) == 1


def test_undo_can_pick_one_change(app, services, store):
    job, _ = outlook(services, [person("Rowan", "Ellis"), person("Avery", "Halloway")])
    run(services, job)
    client = api_client(app)
    entry = next(a for a in activity(client) if a["direction"] == "in")
    items = client.get(f"/admin/sync/activity/{entry['sync_run_id']}").json()["items"]
    pick = next(i for i in items if i["display_name"] == "Avery Halloway")
    assert undo(client, entry, item_ids=[pick["item_id"]])["undone"] == 1
    assert [c.display_name for c in store.list()] == ["Rowan Ellis"]
    after = {i["display_name"]: i for i in client.get(f"/admin/sync/activity/{entry['sync_run_id']}").json()["items"]}
    assert after["Avery Halloway"]["undone_at"] and after["Rowan Ellis"]["can_undo"]


def test_a_vcard_import_is_not_a_sync(app, services):
    import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com"))
    assert activity(api_client(app)) == []
