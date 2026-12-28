"""The two-way sync engine. Fan-out between connectors, incremental planning, storm protection
and the pending-changes preview.

Two FakeGraph mailboxes stand in for two connectors: the engine is connector-agnostic, so what holds
for two Outlook mailboxes holds for Outlook plus iCloud, Google or a device.
"""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.schemas.contact import SyncJob
from tests.helpers import api_client, import_vcard, microsoft_account, turn_on


def vcard(uid: str, fn: str, *, email: str) -> str:
    first, last = fn.split()[0], fn.split()[-1]
    return "\r\n".join(["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", f"EMAIL;type=INTERNET:{email}", "END:VCARD"]) + "\r\n"


def two_way(services, account, name: str, **config) -> SyncJob:
    return services.sync_jobs.create_job(SyncJob(name=name, source_system="microsoft_365", direction="two_way", config={"account_id": account.account_id, "all_contacts": True, "apply": True, **config}))


def run(services, job: SyncJob) -> dict[str, tuple]:
    _, job_run = services.sync_jobs.run_job(job.job_id)
    assert job_run.status == "completed", job_run.error_summary
    return {r["direction"]: services.store.get_sync_run(r["sync_run_id"]) for r in job_run.metadata["sync_runs"]}


def writes(fake) -> list[tuple[str, str]]:
    return [r for r in fake.requests if r[0] != "GET"]


@pytest.fixture
def two_mailboxes(services):
    a = microsoft_account(services, username="a@pagetek.example")
    b = microsoft_account(services, username="b@pagetek.example")
    return a, b


# ---------------------------------------------------------------------- fan-out


def test_a_change_in_one_connector_reaches_the_other_and_not_back(services, store, two_mailboxes):
    (acct_a, fake_a), (acct_b, fake_b) = two_mailboxes
    job_a, job_b = two_way(services, acct_a, "A"), two_way(services, acct_b, "B")
    fake_a.outlook_create({"displayName": "Rowan Ellis", "givenName": "Rowan", "surname": "Ellis", "emailAddresses": [{"address": "rowan@example.com"}]})

    run(services, job_a)  # imports Rowan from A (and marks the A copy a mirror)
    run(services, job_b)  # fans out: creates Rowan in B
    [in_b] = fake_b.find(displayName="Rowan Ellis")
    assert in_b["emailAddresses"][0]["address"] == "rowan@example.com"
    assert store.count() == 1

    # An edit in A reaches B; neither mailbox is written back by the change it sent.
    [in_a] = fake_a.find(displayName="Rowan Ellis")
    fake_a.outlook_edit(in_a["id"], jobTitle="Cartographer")
    before_a = len(writes(fake_a))
    run(services, job_a)
    assert len(writes(fake_a)) == before_a  # the originating connector isn't written back to
    run(services, job_b)
    assert fake_b.get(in_b["id"])["jobTitle"] == "Cartographer"

    before_a, before_b = len(writes(fake_a)), len(writes(fake_b))
    for _ in range(2):
        run(services, job_a)
        run(services, job_b)
    assert (len(writes(fake_a)), len(writes(fake_b))) == (before_a, before_b)  # quiet: no echo, no ping-pong
    assert len(fake_a.contacts) == len(fake_b.contacts) == store.count() == 1


def test_an_edit_in_weaver_fans_out_to_every_connector(app, services, store, two_mailboxes):
    (acct_a, fake_a), (acct_b, fake_b) = two_mailboxes
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com"))
    job_a, job_b = two_way(services, acct_a, "A"), two_way(services, acct_b, "B")
    run(services, job_a)
    run(services, job_b)

    edited = store.get(ada.contact_id).model_dump(mode="json")
    edited["organization"]["company"] = "Analytical Engines"
    api_client(app).post("/contacts", json={"contact": edited})
    run(services, job_a)
    run(services, job_b)
    assert fake_a.find(displayName="Ada Lovelace")[0]["companyName"] == "Analytical Engines"
    assert fake_b.find(displayName="Ada Lovelace")[0]["companyName"] == "Analytical Engines"


def test_exports_replan_only_what_changed_and_carry_what_waits(app, services, store, two_mailboxes):
    (acct_a, fake_a), _ = two_mailboxes
    for i in range(5):
        import_vcard(services, vcard(f"p{i}", f"Person Number{i}", email=f"p{i}@example.com"))
    job = two_way(services, acct_a, "A", apply=False)

    first = run(services, job)["export"][0]
    assert first.config["full_plan"] and first.config["candidates"] == 5
    second, items = run(services, job)["export"]
    # A dry run writes nothing, so the five creates are carried and planned again.
    assert not second.config["full_plan"] and second.config["candidates"] == 5
    assert sorted(i.action for i in items) == ["create"] * 5

    services.sync_jobs.update_job(job.job_id, config={**job.config, "apply": True})
    run(services, job)
    assert len(fake_a.contacts) == 5
    quiet = run(services, job)["export"][0]
    # Only the records Weaver just wrote (their metadata changed) are looked at, and none needs a write.
    assert quiet.config["candidates"] <= 5 and quiet.records_seen == 0
    settled = run(services, job)["export"][0]
    assert settled.config["candidates"] == 0 and settled.records_seen == 0


def test_three_sides_disagreeing_is_one_conflict_and_resolving_it_reaches_both(app, services, store, two_mailboxes):
    (acct_a, fake_a), (acct_b, fake_b) = two_mailboxes
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com"))
    job_a, job_b = two_way(services, acct_a, "A"), two_way(services, acct_b, "B")
    for _ in range(2):
        run(services, job_a)
        run(services, job_b)
    [id_a], [id_b] = list(fake_a.contacts), list(fake_b.contacts)

    fake_a.outlook_edit(id_a, jobTitle="Analyst")
    fake_b.outlook_edit(id_b, jobTitle="Countess")
    contact = store.get(ada.contact_id)
    contact.organization.title = "Engineer"
    store.upsert(contact)
    for _ in range(2):
        run(services, job_a)
        run(services, job_b)

    [conflict] = [c for c in store.get(ada.contact_id).conflicts if c.status == "open"]
    assert conflict.values == ["Engineer", "Analyst", "Countess"]
    [review] = [r for r in store.list_reviews("open") if r.review_type == "conflict"]
    assert review.payload["values"] == ["Engineer", "Analyst", "Countess"]

    resolved = api_client(app).post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "apply", "chosen_value": "Countess"})
    assert resolved.status_code == 200, resolved.text
    run(services, job_a)
    run(services, job_b)
    assert fake_a.get(id_a)["jobTitle"] == fake_b.get(id_b)["jobTitle"] == store.get(ada.contact_id).organization.title == "Countess"


# ---------------------------------------------------------------------- storm protection


def test_a_run_writes_at_most_max_writes(services, store, two_mailboxes):
    (acct_a, fake_a), _ = two_mailboxes
    for i in range(5):
        import_vcard(services, vcard(f"p{i}", f"Person Number{i}", email=f"p{i}@example.com"))
    job = two_way(services, acct_a, "A", max_writes=2)

    first, items = run(services, job)["export"]
    assert (first.config["planned"], first.config["deferred"], first.records_created) == (2, 3, 2)
    assert len(fake_a.contacts) == 2
    deferred = [i for i in items if i.detail.get("reason") == "write_budget"]
    assert len(deferred) == 3 and all(i.status == "skipped" for i in deferred)
    run(services, job)
    run(services, job)
    assert len(fake_a.contacts) == 5


def _linked_mailbox(services, account, fake, n: int) -> SyncJob:
    for i in range(n):
        import_vcard(services, vcard(f"p{i}", f"Person Number{i}", email=f"p{i}@example.com"))
    job = two_way(services, account, "A")
    run(services, job)
    run(services, job)  # the delta has now seen Weaver's creates
    assert len(fake.contacts) == n
    return job


def test_the_breaker_pauses_an_export_that_would_change_too_much(app, services, store, two_mailboxes):
    (acct_a, fake_a), _ = two_mailboxes
    job = _linked_mailbox(services, acct_a, fake_a, 12)
    for contact in store.list():  # everyone gets a new tag at once
        edited = contact.model_dump(mode="json")
        edited["tags"] = [*edited["tags"], "Imported"]
        api_client(app).post("/contacts", json={"contact": edited})

    before = len(writes(fake_a))
    _, job_run = services.sync_jobs.run_job(job.job_id)
    assert job_run.status == "failed" and "Circuit breaker" in job_run.error_summary
    assert len(writes(fake_a)) == before  # nothing was applied
    paused = store.get_sync_job(job.job_id)
    assert not paused.enabled and paused.next_run_at is None
    [review] = [r for r in store.list_reviews("open") if r.review_type == "sync_failure"]
    assert review.payload["circuit_breaker"] == {"direction": "export", "changes": 12, "linked": 12, "limit": 10}
    assert review.related_sync_run_id == job_run.sync_run_id

    client = api_client(app)
    resolved = client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "allow_once"})
    assert resolved.status_code == 200, resolved.text
    resumed = store.get_sync_job(job.job_id)
    assert resumed.enabled and resumed.next_run_at is not None and resumed.state["allow_mass_change"]
    run(services, job)
    assert all("Imported" in c["categories"] for c in fake_a.contacts.values())
    assert "allow_mass_change" not in store.get_sync_job(job.job_id).state  # once means once


def _imported_mailbox(services, account, fake, n: int, **config) -> SyncJob:
    """`n` contacts that came from Outlook: the first export stamps the Weaver ID on every one."""
    for i in range(n):
        fake.outlook_create({"displayName": f"Person Number{i}", "givenName": "Person", "surname": f"Number{i}", "emailAddresses": [{"address": f"p{i}@example.com"}]})
    return two_way(services, account, "A", **config)


def _trip(services, job: SyncJob) -> dict:
    """Run the job, expect the breaker to pause it, and return what the review says."""
    _, job_run = services.sync_jobs.run_job(job.job_id)
    assert job_run.status == "failed" and "Circuit breaker" in job_run.error_summary
    assert not services.store.get_sync_job(job.job_id).enabled
    [review] = [r for r in services.store.list_reviews("open") if r.review_type == "sync_failure"]
    return review.payload["circuit_breaker"]


def _allow_once(app, store) -> None:
    [review] = [r for r in store.list_reviews("open") if r.review_type == "sync_failure"]
    response = api_client(app).post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "allow_once"})
    assert response.status_code == 200, response.text


def test_a_job_that_is_not_on_is_never_paused_for_what_it_would_write(app, services, store, two_mailboxes):
    (acct_a, fake_a), _ = two_mailboxes
    job = _imported_mailbox(services, acct_a, fake_a, 40, apply=False)
    for _ in range(2):
        _, items = run(services, job)["export"]
        assert sum(i.action == "update" for i in items) == 40
    assert store.get_sync_job(job.job_id).enabled and writes(fake_a) == [] and not store.list_reviews("open")


def test_allow_once_covers_the_writes_left_for_the_next_run(app, services, store, two_mailboxes):
    (acct_a, fake_a), _ = two_mailboxes
    job = _imported_mailbox(services, acct_a, fake_a, 40, max_writes=28)
    _trip(services, job)
    _allow_once(app, store)

    first, _ = run(services, job)["export"]
    second, _ = run(services, job)["export"]  # 12 left: over the limit of 10, but already allowed
    assert (first.records_updated, second.records_updated) == (28, 12)
    assert store.get_sync_job(job.job_id).state["allowed_changes"] == []  # used up


def test_turning_on_does_not_cover_other_changes(app, services, store, two_mailboxes):
    (acct_a, fake_a), _ = two_mailboxes
    job = _imported_mailbox(services, acct_a, fake_a, 40, apply=False, max_writes=1)
    assert turn_on(app, job)["counts"] == {"create": 0, "update": 40, "delete": 0, "delete_here": 0, "needs_review": 0, "blocked": 0, "deferred": 0}
    run(services, job)  # 40 changes, all of them in the preview

    def tag(contacts, name):
        for contact in contacts:
            edited = store.get(contact.contact_id).model_dump(mode="json")
            edited["tags"] = [*edited["tags"], name]
            assert api_client(app).post("/contacts", json={"contact": edited}).status_code < 300

    everyone = store.list()
    tag(everyone[:10], "Few")  # at the limit: fine, and it doesn't widen what was allowed
    run(services, job)
    tag(everyone[10:12], "Few")
    assert _trip(services, job)["changes"] >= 11  # the same records, but not the changes that were allowed


def test_the_breaker_stops_an_import_that_would_delete_too_much(services, store, two_mailboxes):
    (acct_a, fake_a), _ = two_mailboxes
    job = _linked_mailbox(services, acct_a, fake_a, 12)
    link = store.get_sync_job(job.job_id).state["delta_link"]
    for graph_id in list(fake_a.contacts)[:11]:
        fake_a.outlook_delete(graph_id)

    _, job_run = services.sync_jobs.run_job(job.job_id)
    assert job_run.status == "failed" and "Circuit breaker" in job_run.error_summary
    assert not [r for r in store.list_reviews("open") if r.review_type == "tombstone"]
    assert not any(c.tombstones for c in store.list())
    assert store.get_sync_job(job.job_id).state["delta_link"] == link  # the deletions are read again after review


def test_exchange_restamping_contacts_is_not_a_mass_change(services, store, two_mailboxes):
    """Exchange gave hundreds of contacts a new changeKey after Weaver wrote them; the breaker paused the job."""
    (acct_a, fake_a), _ = two_mailboxes
    job = _linked_mailbox(services, acct_a, fake_a, 12)
    before = {c.contact_id: c.updated_at for c in store.list()}
    for graph_id in list(fake_a.contacts):
        fake_a.exchange_restamp(graph_id)
    sent = len(writes(fake_a))
    results = run(services, job)
    assert {i.action for i in results["import"][1]} == {"unchanged"} and len(writes(fake_a)) == sent
    assert {c.contact_id: c.updated_at for c in store.list()} == before
    for contact in store.list():  # the new stamp is known, so the next update isn't refused
        [record] = [r for r in contact.source_records if r.source == "microsoft_365"]
        assert record.change_key == fake_a.contacts[record.source_record_id]["changeKey"]


def test_the_breaker_still_counts_real_edits_and_photos_among_restamped_contacts(services, store, two_mailboxes):
    (acct_a, fake_a), _ = two_mailboxes
    job = _linked_mailbox(services, acct_a, fake_a, 24)
    ids = list(fake_a.contacts)
    for graph_id in ids[:12]:
        fake_a.exchange_restamp(graph_id)
    for graph_id in ids[12:18]:
        fake_a.outlook_edit(graph_id, jobTitle="Changed")
    for graph_id in ids[18:]:
        fake_a.outlook_set_photo(graph_id, b"a new photo")
    assert _trip(services, job)["changes"] == 12


def test_notes_cut_off_by_the_delta_feed_are_read_whole(services, store, two_mailboxes):
    (acct_a, fake_a), _ = two_mailboxes
    notes = "A long story. " * 40
    created = fake_a.outlook_create({"displayName": "Rowan Ellis", "givenName": "Rowan", "surname": "Ellis", "personalNotes": notes})
    job = two_way(services, acct_a, "A")
    run(services, job)
    fake_a.outlook_edit(created["id"], jobTitle="Cartographer")
    run(services, job)
    [rowan] = store.list()
    assert rowan.organization.title == "Cartographer" and [n.value.strip() for n in rowan.notes] == [notes.strip()]
    assert fake_a.contacts[created["id"]]["personalNotes"].strip() == notes.strip()


def test_allow_once_only_answers_a_breaker_review(app, services, store):
    review = services.reviews.enqueue(review_type="sync_failure", reason="failed 5 times", payload={"job_id": "nope"})
    response = api_client(app).post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "allow_once"})
    assert response.status_code == 409


def test_a_small_mailbox_never_trips_the_breaker(services, store, two_mailboxes):
    (acct_a, fake_a), _ = two_mailboxes
    job = _linked_mailbox(services, acct_a, fake_a, 3)
    for graph_id in list(fake_a.contacts):
        fake_a.outlook_edit(graph_id, jobTitle="Changed")
    results = run(services, job)  # 100% of 3 records, but under the absolute minimum
    assert sum(i.action == "updated" for i in results["import"][1]) == 3


# ---------------------------------------------------------------------- preview


def test_pending_preview_shows_what_each_job_would_push(app, services, store, two_mailboxes):
    (acct_a, fake_a), (acct_b, fake_b) = two_mailboxes
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com"))
    job_a = two_way(services, acct_a, "A")
    two_way(services, acct_b, "B", apply=False)
    run(services, job_a)

    edited = store.get(ada.contact_id).model_dump(mode="json")
    edited["organization"]["title"] = "Countess"
    client = api_client(app)
    client.post("/contacts", json={"contact": edited})
    import_vcard(services, vcard("bea", "Bea Lovelace", email="bea@example.com"))
    reviews_before = len(store.list_reviews())

    pending = {p["name"]: p for p in client.get("/admin/sync/pending").json()}
    assert pending["A"]["error"] is None and pending["A"]["counts"] == {"create": 1, "update": 1, "delete": 0, "delete_here": 0, "needs_review": 0, "blocked": 0, "deferred": 0}
    update = next(i for i in pending["A"]["items"] if i["action"] == "update")
    assert update["display_name"] == "Ada Lovelace" and "jobTitle" in update["fields"]
    assert pending["B"]["counts"]["create"] == 2 and pending["B"]["apply"] is False
    assert writes(fake_a) and len(fake_a.contacts) == 1 and not fake_b.contacts  # the preview wrote nothing
    assert len(store.list_reviews()) == reviews_before
    only_b = client.get("/admin/sync/pending", params={"job_id": pending["B"]["job_id"]}).json()
    assert [p["name"] for p in only_b] == ["B"]


# ---------------------------------------------------------------------- no cycles

EDITS = st.lists(
    st.tuples(st.sampled_from(["A", "B", "W"]), st.sampled_from(["jobTitle", "companyName"]), st.sampled_from(["Analyst", "Countess", "Engineer", ""])),
    min_size=1,
    max_size=4,
)
WEAVER_PATH = {"jobTitle": "title", "companyName": "company"}


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(edits=EDITS)
def test_no_change_cycles_between_two_connectors(settings, store, edits):
    """Whatever is edited where, syncing settles: after a few rounds neither mailbox is written to
    again, a disagreement opens one conflict, and without one every side agrees."""
    from app.core.container import build_services

    store.reset()
    services = build_services(settings, store)
    (acct_a, fake_a), (acct_b, fake_b) = microsoft_account(services, username="a@x.example"), microsoft_account(services, username="b@x.example")
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", email="ada@example.com"))
    job_a, job_b = two_way(services, acct_a, "A"), two_way(services, acct_b, "B")
    for _ in range(2):
        run(services, job_a)
        run(services, job_b)
    [id_a], [id_b] = list(fake_a.contacts), list(fake_b.contacts)

    for side, field, value in edits:
        if side == "A":
            fake_a.outlook_edit(id_a, **{field: value or None})
        elif side == "B":
            fake_b.outlook_edit(id_b, **{field: value or None})
        else:
            contact = store.get(ada.contact_id)
            setattr(contact.organization, WEAVER_PATH[field], value or None)
            store.upsert(contact)

    for _ in range(3):
        run(services, job_a)
        run(services, job_b)
    quiet = (len(writes(fake_a)), len(writes(fake_b)))
    for _ in range(2):
        run(services, job_a)
        run(services, job_b)
    assert (len(writes(fake_a)), len(writes(fake_b))) == quiet, "a change kept cycling"
    assert len(fake_a.contacts) == len(fake_b.contacts) == store.count() == 1

    contact = store.get(ada.contact_id)
    open_fields = [c.field for c in contact.conflicts if c.status == "open"]
    assert len(open_fields) == len(set(open_fields)), "the same disagreement opened twice"
    if open_fields:
        return  # a contact with an open conflict isn't pushed until it's decided; quiet is the promise
    for field, path in WEAVER_PATH.items():
        weaver = getattr(contact.organization, path) or None
        assert (fake_a.get(id_a).get(field) or None) == weaver == (fake_b.get(id_b).get(field) or None), field
