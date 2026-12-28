"""iCloud two-way over CardDAV (against FakeICloud, on the two-way sync engine)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.schemas.contact import SyncJob
from tests.fake_icloud import BOOK, PARTITION, FakeICloud
from tests.helpers import api_client, carddav_headers, import_vcard, just_before_writing, microsoft_account


def card(uid: str, fn: str, *, email: str, extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    lines = ["BEGIN:VCARD", "VERSION:3.0", "PRODID:-//Apple Inc.//iOS 18.2//EN", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", f"item1.EMAIL;type=INTERNET;type=pref:{email}", "item1.X-ABLabel:_$!<Home>!$_", *extra.strip().splitlines(), "END:VCARD"]
    return "\r\n".join(line for line in lines if line) + "\r\n"


def weaver_card(uid: str, fn: str, *, email: str, tags: str = "Family") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    return "\r\n".join(["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", f"EMAIL;type=INTERNET:{email}", f"CATEGORIES:{tags}", "END:VCARD"]) + "\r\n"


def setup(app, services, fake: FakeICloud, **config) -> SyncJob:
    services.icloud_sync.transport = fake.transport
    services.icloud_sync.sleep = lambda _s: None
    created = api_client(app).post("/admin/accounts", json={"tenant_id": "default", "provider": "apple", "username": fake.username, "auth_mode": "basic", "secret_value": fake.password})
    return services.sync_jobs.create_job(SyncJob(name="iCloud", source_system="icloud_carddav", direction="two_way", config={"account_id": created.json()["account_id"], "all_contacts": True, "apply": True, **config}))


def run(services, job) -> dict[str, tuple]:
    _, job_run = services.sync_jobs.run_job(job.job_id)
    assert job_run.status == "completed", job_run.error_summary
    return {r["direction"]: services.store.get_sync_run(r["sync_run_id"]) for r in job_run.metadata["sync_runs"]}


@pytest.fixture
def fake():
    icloud = FakeICloud()
    icloud.put("uid-ada", card("uid-ada", "Ada Lovelace", email="ada@example.com", extra="X-CUSTOM-ICLOUD-THING:keep me\nitem2.X-ABRELATEDNAMES:Byron\nitem2.X-ABLabel:_$!<Father>!$_"))
    return icloud


def test_weaver_contacts_are_created_in_icloud_and_steady_state_is_quiet(app, services, store, fake):
    grace = import_vcard(services, weaver_card("w-grace", "Grace Hopper", email="grace@example.com"))
    job = setup(app, services, fake)
    results = run(services, job)
    assert [i.action for i in results["import"][1]] == ["created"]
    assert [(m, n) for m, n in fake.writes] == [("PUT", "w-grace")]  # Ada came from iCloud: nothing to push
    stored, etag, _ = fake.cards["w-grace"]
    assert "FN:Grace Hopper" in stored and "EMAIL" in stored
    [record] = [r for r in store.get(grace.contact_id).source_records if r.source == "apple_icloud" and r.metadata.get("account_id")]
    assert record.etag == etag and record.metadata["mirror"] and record.metadata["href"] == f"https://{PARTITION}{BOOK}w-grace.vcf"
    for _ in range(3):
        results = run(services, job)
        assert results["import"][1] == [] and fake.writes == [("PUT", "w-grace")]
    assert store.count() == 2 and len(fake.cards) == 2


def test_a_weaver_edit_is_put_with_if_match_and_keeps_icloud_only_lines(app, services, store, fake):
    job = setup(app, services, fake)
    run(services, job)
    ada_id = store.find_contact_id_by_source("apple_icloud", "uid-ada")
    edited = store.get(ada_id).model_dump(mode="json")
    edited["organization"]["title"] = "Analyst"
    api_client(app).post("/contacts", json={"contact": edited})
    fake.requests.clear()
    results = run(services, job)
    [update] = [i for i in results["export"][1] if i.action == "update"]
    assert update.status == "applied" and update.detail["fields"] == ["organization"]
    stored = fake.cards["uid-ada"][0]
    assert "TITLE:Analyst" in stored and "UID:uid-ada" in stored
    assert "X-CUSTOM-ICLOUD-THING:keep me" in stored and "Byron" in stored  # iCloud-only lines survive
    assert [m for m, host, _ in fake.requests if host == PARTITION and m == "PUT"] == ["PUT"]


def test_an_icloud_edit_of_a_mirrored_card_is_taken_and_a_clash_is_one_conflict(app, services, store, fake):
    job = setup(app, services, fake)
    grace = import_vcard(services, weaver_card("w-grace", "Grace Hopper", email="grace@example.com"))
    run(services, job)
    run(services, job)
    fake.put("w-grace", fake.cards["w-grace"][0].replace("END:VCARD", "TITLE:Rear Admiral\r\nEND:VCARD"))
    run(services, job)
    assert store.get(grace.contact_id).organization.title == "Rear Admiral"
    assert not [c for c in store.get(grace.contact_id).conflicts if c.status == "open"]

    edited = store.get(grace.contact_id).model_dump(mode="json")
    edited["organization"]["title"] = "Commodore"
    api_client(app).post("/contacts", json={"contact": edited})
    fake.put("w-grace", fake.cards["w-grace"][0].replace("TITLE:Rear Admiral", "TITLE:Admiral"))
    writes_before = list(fake.writes)
    for _ in range(3):
        results = run(services, job)
    assert [r for r in store.list_reviews("open") if r.review_type == "conflict"] and len([r for r in store.list_reviews("open") if r.review_type == "conflict"]) == 1
    assert fake.writes == writes_before and "TITLE:Admiral" in fake.cards["w-grace"][0]  # never blindly overwritten
    assert [i.action for i in results["export"][1]] == ["blocked_by_conflict"]


def test_a_412_merges_the_icloud_change_instead_of_overwriting(app, services, store, fake):
    job = setup(app, services, fake)
    run(services, job)
    ada_id = store.find_contact_id_by_source("apple_icloud", "uid-ada")
    edited = store.get(ada_id).model_dump(mode="json")
    edited["organization"]["company"] = "Analytical Engines"
    api_client(app).post("/contacts", json={"contact": edited})
    # Someone edits on the phone between the plan and the PUT.
    just_before_writing(services, lambda: fake.put("uid-ada", fake.cards["uid-ada"][0].replace("END:VCARD", "NICKNAME:Countess\r\nEND:VCARD")))
    _, items = run(services, job)["export"]
    assert [i.status for i in items if i.action == "update"] == ["conflict"]
    contact = store.get(ada_id)
    assert contact.nickname == "Countess" and contact.organization.company == "Analytical Engines"
    run(services, job)
    stored = fake.cards["uid-ada"][0]
    assert "NICKNAME:Countess" in stored and "ORG:Analytical Engines" in stored


def test_icloud_rewriting_a_card_without_an_etag_does_not_loop(app, services, store):
    fake = FakeICloud(rewrite_on_put=True, etag_on_put=False)
    import_vcard(services, weaver_card("w-grace", "Grace Hopper", email="grace@example.com"))
    job = setup(app, services, fake)
    run(services, job)
    assert "iCloud Web Address Book" in fake.cards["w-grace"][0]
    for _ in range(3):
        results = run(services, job)
        assert results["export"][1] == []
    assert fake.writes == [("PUT", "w-grace")]


def test_untagging_a_contact_asks_before_deleting_its_icloud_copy(app, services, store, fake):
    grace = import_vcard(services, weaver_card("w-grace", "Grace Hopper", email="grace@example.com"))
    job = setup(app, services, fake, all_contacts=False, tag="Family")
    run(services, job)
    edited = store.get(grace.contact_id).model_dump(mode="json")
    edited["tags"] = []
    client = api_client(app)
    client.post("/contacts", json={"contact": edited})
    _, items = run(services, job)["export"]
    assert [i.action for i in items] == ["delete_needs_review"] and "w-grace" in fake.cards
    [review] = [r for r in store.list_reviews("open") if r.review_type == "downstream_delete"]
    assert "iCloud" in review.reason
    client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "delete"})
    run(services, job)
    assert "w-grace" not in fake.cards and fake.writes[-1] == ("DELETE", "w-grace")
    assert store.get(grace.contact_id).retention_state == "active"  # only the iCloud copy is gone


def test_a_change_in_outlook_reaches_icloud(app, services, store, fake):
    account, mailbox = microsoft_account(services)
    outlook = services.sync_jobs.create_job(SyncJob(name="pagetek", source_system="microsoft_365", direction="two_way", config={"account_id": account.account_id, "all_contacts": True, "apply": True}))
    icloud = setup(app, services, fake)
    run(services, icloud)
    run(services, outlook)
    [ada] = mailbox.find(displayName="Ada Lovelace")
    mailbox.outlook_edit(ada["id"], jobTitle="Countess")
    run(services, outlook)
    run(services, icloud)
    assert "TITLE:Countess" in fake.cards["uid-ada"][0]
    before = list(fake.writes)
    run(services, outlook)
    run(services, icloud)
    assert fake.writes == before


def test_the_card_put_to_icloud_is_the_card_weavers_own_server_serves(app, services, store):
    fake = FakeICloud()
    grace = import_vcard(services, weaver_card("w-grace", "Grace Hopper", email="grace@example.com"))
    job = setup(app, services, fake)
    run(services, job)
    served = TestClient(app).get(f"/carddav/addressbooks/default/contacts/{grace.contact_id}.vcf", headers={**carddav_headers(app), "User-Agent": "iOS/18.2 (22C152) dataaccessd/1.0"})
    assert served.status_code == 200
    assert served.text.replace("\r\n ", "") == fake.cards["w-grace"][0].replace("\r\n ", "")


def test_pending_preview_covers_icloud_jobs(app, services, store, fake):
    import_vcard(services, weaver_card("w-grace", "Grace Hopper", email="grace@example.com"))
    setup(app, services, fake, apply=False)
    [pending] = api_client(app).get("/admin/sync/pending").json()
    assert pending["source_system"] == "icloud_carddav" and pending["counts"]["create"] == 1 and pending["error"] is None  # Grace; Ada arrives with the first import
    assert not fake.requests  # the preview never calls iCloud




def test_middle_names_stay_off_the_displayed_name(app, services, store, fake):
    """Apple shows a middle name in N; a related name labelled "middle" is how to keep it without that."""
    beside = card("uid-ada", "Ada Lovelace", email="ada@example.com", extra="item1.X-ABRELATEDNAMES:King\r\nitem1.X-ABLabel:middle\r\n")
    fake.put("uid-ada", beside)
    fake.put("uid-rowan", card("uid-rowan", "Rowan Ellis", email="rowan@example.com").replace("N:Ellis;Rowan;;;", "N:Ellis;Rowan;Quinn;;"))
    job = setup(app, services, fake)
    run(services, job)
    ada, rowan = sorted(store.list(), key=lambda c: c.display_name)
    assert (ada.name.middle, rowan.name.middle) == ("King", "Quinn") and not ada.relationships
    assert fake.cards["uid-ada"][0] == beside  # nothing to say about a card that is already right
    text = fake.cards["uid-rowan"][0]
    assert "N:Ellis;Rowan;;;" in text and "X-ABRELATEDNAMES:Quinn" in text and "X-ABLabel:middle" in text

    client = api_client(app)
    client.patch(f"/contacts/{ada.contact_id}", json={"set": {"nickname": "Countess"}}, headers={"If-Match": client.get(f"/contacts/{ada.contact_id}").headers["etag"]})
    run(services, job)
    assert "N:Lovelace;Ada;;;" in fake.cards["uid-ada"][0] and "X-ABRELATEDNAMES:King" in fake.cards["uid-ada"][0]
    runs = run(services, job)
    assert runs["export"][0].records_updated == 0 and store.get(ada.contact_id).name.middle == "King"
