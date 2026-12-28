"""Same-name duplicates across sources: an iCloud card with a phone, an Outlook contact with only a name."""

from __future__ import annotations

from tests.helpers import api_client, import_vcard, microsoft_account


def card(uid: str, fn: str, *, org: str | None = None, phone: str | None = None) -> str:
    first, *rest = fn.split()
    lines = ["BEGIN:VCARD", "VERSION:3.0", "PRODID:-//Apple Inc.//iOS 18.2//EN", f"UID:{uid}", f"FN:{fn}", f"N:{rest[-1] if rest else ''};{first};;;"]
    lines += [f"ORG:{org}"] if org else []
    lines += [f"TEL:{phone}"] if phone else []
    return "\r\n".join([*lines, "END:VCARD"]) + "\r\n"


def outlook(app, services, people: list[tuple[str, str, str | None]]):
    """Import Outlook contacts (given, surname, company) through a FakeGraph mailbox, like the live job."""
    account, _ = microsoft_account(services, [{"givenName": g, "surname": s, "displayName": f"{g} {s}", "companyName": c} for g, s, c in people])
    job = api_client(app).post("/admin/sync/jobs", json={"name": "PageTek", "source_system": "microsoft_365", "direction": "import", "config": {"account_id": account.account_id}}).json()
    _, run = services.sync_jobs.run_job(job["job_id"])
    assert run.status == "completed", run.error_summary


def open_merges(services):
    return [r for r in services.store.list_reviews("open") if r.review_type == "merge"]


def test_an_import_flags_the_same_name_from_another_source(app, services):
    import_vcard(services, card("i1", "Adam Sorrel", org="Northfield Logistics", phone="+19195550128"))
    outlook(app, services, [("Adam", "Sorrel", "Northfield Logistics"), ("Addison", "Dale", None)])
    [review] = open_merges(services)
    assert review.payload["match"] == "name" and len(review.related_contact_ids) == 2
    assert "same name" in review.reason and "no shared phone or email" in review.reason


def test_same_source_and_first_names_alone_are_not_flagged(app, services):
    import_vcard(services, card("i1", "Adam Mills", phone="+16785550153"))
    import_vcard(services, card("i2", "Adam Mills", phone="+16785550000"))  # two Adams in iCloud: maybe two people
    import_vcard(services, card("i3", "Mike"))
    outlook(app, services, [("Mike", "", None)])
    assert open_merges(services) == []


def test_bulk_merges_name_pairs_whose_companies_agree_and_leaves_the_rest(app, services):
    import_vcard(services, card("i1", "Adam Sorrel", org="Northfield Logistics", phone="+19195550128"))
    import_vcard(services, card("i2", "Addison Dale", phone="+17705550170"))
    import_vcard(services, card("i3", "Craig Nilsson", org="Halden Labs", phone="+14045550163"))
    outlook(app, services, [("Adam", "Sorrel", "Northfield Logistics"), ("Addison", "Dale", None), ("Craig", "Nilsson", "Brightwater Life Sciences")])
    assert len(open_merges(services)) == 3
    client = api_client(app)
    preview = client.post("/admin/reviews/merge-matching").json()
    assert sorted(r["display_name"] for r in preview["reviews"]) == ["Adam Sorrel", "Addison Dale"]
    client.post("/admin/reviews/merge-matching?dry_run=false")
    [left] = open_merges(services)
    assert {services.store.get(c).organization.company for c in left.related_contact_ids} == {"Halden Labs", "Brightwater Life Sciences"}
    [adam] = [c for c in services.store.list() if c.display_name == "Adam Sorrel"]
    assert {r.source for r in adam.source_records} == {"apple_icloud", "microsoft_365"} and len(adam.phones) == 1


def test_the_scan_finds_existing_pairs_once_and_respects_not_the_same_person(app, services):
    import_vcard(services, card("i1", "Adam Sorrel", org="Northfield Logistics", phone="+19195550128"))
    import_vcard(services, card("i2", "Addison Dale", phone="+17705550170"))
    outlook(app, services, [("Adam", "Sorrel", "Northfield Logistics"), ("Addison", "Dale", None)])
    client = api_client(app)
    for review in open_merges(services):  # as if these were imported before name matching existed
        services.store.upsert_review(review.model_copy(update={"state": "ignored"}))
    assert client.post("/admin/reviews/find-name-duplicates").json() == {"opened": 2}
    assert client.post("/admin/reviews/find-name-duplicates").json() == {"opened": 0}  # already open

    addison = next(r for r in open_merges(services) if "Addison" in r.reason)
    client.post(f"/admin/reviews/{addison.review_id}/resolve", json={"state": "resolved", "chosen_action": "keep_separate"})
    sorrel = next(r for r in open_merges(services))
    client.post(f"/admin/reviews/{sorrel.review_id}/resolve", json={"state": "ignored"})
    assert client.post("/admin/reviews/find-name-duplicates").json() == {"opened": 1}  # Sorrel again, never Addison
    assert all("Addison" not in r.reason for r in open_merges(services))


def test_an_empty_contact_beside_its_only_fuller_namesake_is_flagged_and_merged_into_it(app, services):
    import_vcard(services, card("i1", "Zelda", phone="+16785550101"))
    outlook(app, services, [("zelda", "", None)])
    [review] = open_merges(services)  # flagged by the import, but not merged on its own
    assert review.payload["match"] == "empty" and "no phone, email or other details" in review.reason

    client = api_client(app)
    client.post("/admin/reviews/merge-matching?dry_run=false")
    [zelda] = services.store.list()
    assert zelda.display_name == "Zelda" and len(zelda.phones) == 1 and not zelda.conflicts
    assert {r.source for r in zelda.source_records} == {"apple_icloud", "microsoft_365"}
    assert zelda.source_records[0].source == "apple_icloud"  # the card with the number stays the main one
    assert open_merges(services) == []


def test_the_scan_finds_empty_contacts_already_here_whatever_their_source(app, services):
    import_vcard(services, card("i1", "Zelda", phone="+16785550101"))
    import_vcard(services, card("i2", "Zelda"))
    import_vcard(services, card("i3", "Mike", phone="+16785550102"))
    import_vcard(services, card("i4", "Mike", phone="+16785550103"))
    import_vcard(services, card("i5", "Mike"))  # which Mike? nobody can tell
    for review in open_merges(services):
        services.store.upsert_review(review.model_copy(update={"state": "ignored"}))
    client = api_client(app)
    assert client.post("/admin/reviews/find-name-duplicates").json() == {"opened": 1}
    assert client.post("/admin/reviews/find-name-duplicates").json() == {"opened": 0}
    [review] = open_merges(services)
    assert "Zelda" in review.reason
    client.post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "chosen_action": "keep_separate"})
    assert client.post("/admin/reviews/find-name-duplicates").json() == {"opened": 0}


def test_a_name_and_company_alone_counts_as_empty_unless_the_companies_differ(app, services):
    import_vcard(services, card("i1", "Zelda", org="Hyrule Goods", phone="+16785550101"))
    import_vcard(services, card("i2", "Zelda", org="Hyrule Goods"))
    import_vcard(services, card("i3", "Mike", org="Halden Labs", phone="+16785550102"))
    import_vcard(services, card("i4", "Mike", org="Brightwater"))
    [review] = open_merges(services)
    assert "Zelda" in review.reason
    api_client(app).post("/admin/reviews/merge-matching?dry_run=false")
    assert sorted(c.display_name for c in services.store.list()) == ["Mike", "Mike", "Zelda"]


def test_an_empty_contact_filled_in_since_is_not_merged_in_bulk(app, services):
    import_vcard(services, card("i1", "Zelda", phone="+16785550101"))
    import_vcard(services, card("i2", "Zelda"))
    [review] = open_merges(services)
    import_vcard(services, card("i2", "Zelda", phone="+16785550199"))
    api_client(app).post("/admin/reviews/merge-matching?dry_run=false")
    assert [r.review_id for r in open_merges(services)] == [review.review_id] and len(services.store.list()) == 2


def test_marking_a_number_shared_keeps_name_matches(app, services):
    import_vcard(services, card("i1", "Adam Sorrel", org="Northfield Logistics", phone="+19195550128"))
    outlook(app, services, [("Adam", "Sorrel", "Northfield Logistics")])
    api_client(app).post("/admin/shared-identifiers", json={"kind": "phone", "value": "+19195550128"})
    [review] = open_merges(services)
    assert len(review.related_contact_ids) == 2


def test_merging_an_empty_copy_deletes_it_and_never_drops_the_full_one(app, services):
    """Outlook's empty "Zelda" is left over after the merge: Weaver deletes it, and only it."""
    account, fake = microsoft_account(services, [{"givenName": "Zelda", "displayName": "Zelda", "mobilePhone": "+16785550101"}, {"givenName": "Zelda", "displayName": "Zelda"}])
    client = api_client(app)
    job = client.post("/admin/sync/jobs", json={"name": "PageTek", "source_system": "microsoft_365", "direction": "two_way", "config": {"account_id": account.account_id, "all_contacts": True, "apply": True}}).json()
    services.sync_jobs.run_job(job["job_id"])
    client.post("/admin/reviews/merge-matching?dry_run=false")
    [zelda] = services.store.list()
    services.sync_jobs.run_job(job["job_id"])
    [left] = fake.contacts.values()
    assert left["mobilePhone"] and len(zelda.phones) == 1
    assert not [r for r in services.store.list_reviews("open") if r.review_type == "downstream_delete"]
