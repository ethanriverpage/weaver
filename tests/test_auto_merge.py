"""Auto-merge: after an import, possible duplicates whose names match too are merged right away."""

from __future__ import annotations

import pytest

from app.services.bulk_merge import AUTO_ACTOR
from tests.helpers import api_client, microsoft_account


def card(uid: str, fn: str, *phones: str) -> str:
    first, *rest = fn.split()
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{fn}", f"N:{rest[-1] if rest else ''};{first};;;", *[f"TEL:{p}" for p in phones], "END:VCARD"]
    return "\r\n".join(lines) + "\r\n"


@pytest.fixture
def auto(services):
    services.bulk_merge.auto = True
    yield services
    services.bulk_merge.auto = False


def open_merges(services):
    return [r for r in services.store.list_reviews("open") if r.review_type == "merge"]


def test_a_file_import_merges_same_names_and_leaves_the_rest(app, auto):
    client = api_client(app)
    client.post("/contacts/import/apple", json={"raw_payload": card("i1", "Craig Nilsson", "+14045550163") + card("i2", "Janet Tolliver", "+14045550172")})
    report = client.post("/contacts/import/apple", json={"raw_payload": card("o1", "Craig Nilsson", "(404) 555-0163") + card("o2", "Pete Calloway", "404-555-0172")}).json()
    assert report["possible_duplicates"] == 2 and report["auto_merged"] == 1

    [left] = open_merges(auto)
    assert {auto.store.get(c).display_name for c in left.related_contact_ids} == {"Pete Calloway", "Janet Tolliver"}
    [merged] = [r for r in auto.store.list_reviews("resolved") if r.chosen_action == "merge"]
    assert merged.actor == AUTO_ACTOR and merged.resolution_note.startswith("Auto-merged")
    [craig] = [c for c in auto.store.list() if c.display_name == "Craig Nilsson"]
    assert len(craig.phones) == 1


def test_a_different_company_merges_with_a_conflict_review(app, auto):
    client = api_client(app)
    one = card("i1", "Craig Nilsson", "+14045550163").replace("END:VCARD", "ORG:Halden Labs\r\nEND:VCARD")
    two = card("o1", "Craig Nilsson", "(404) 555-0163").replace("END:VCARD", "ORG:Brightwater Life Sciences\r\nEND:VCARD")
    client.post("/contacts/import/apple", json={"raw_payload": one})
    assert client.post("/contacts/import/apple", json={"raw_payload": two}).json()["auto_merged"] == 1
    conflicts = [r for r in auto.store.list_reviews("open") if r.review_type == "conflict"]
    assert len(conflicts) == 1 and set(conflicts[0].payload["values"]) == {"Halden Labs", "Brightwater Life Sciences"}


def test_a_sync_import_merges_before_its_export(app, auto):
    client = api_client(app)
    client.post("/contacts/import/apple", json={"raw_payload": card("i1", "Thomas Finch", "+14705550101")})
    account, fake = microsoft_account(auto, [{"givenName": "Thomas", "surname": "Finch", "displayName": "Thomas Finch", "mobilePhone": "(470) 555-0101"}])
    job = client.post("/admin/sync/jobs", json={"name": "PageTek", "source_system": "microsoft_365", "direction": "import", "config": {"account_id": account.account_id}}).json()
    assert client.post(f"/admin/sync/jobs/{job['job_id']}/run").status_code == 200
    assert open_merges(auto) == [] and [c.display_name for c in auto.store.list()] == ["Thomas Finch"]


def test_off_means_everything_waits(app, services):
    client = api_client(app)
    client.post("/contacts/import/apple", json={"raw_payload": card("i1", "Craig Nilsson", "+14045550163")})
    report = client.post("/contacts/import/apple", json={"raw_payload": card("o1", "Craig Nilsson", "(404) 555-0163")}).json()
    assert report["auto_merged"] == 0 and len(open_merges(services)) == 1
