"""Pulling iCloud contacts over CardDAV (against FakeICloud, plus Weaver's own server)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.schemas.contact import AccountConfig, SyncJob
from app.services.sync.carddav_client import AuthenticationFailed, CardDAVClient
from tests.fake_icloud import BOOK, PARTITION, FakeICloud
from tests.helpers import api_client, carddav_headers, import_vcard


def card(uid: str, fn: str, *, email: str, extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    lines = ["BEGIN:VCARD", "VERSION:3.0", "PRODID:-//Apple Inc.//iOS 18.2//EN", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", f"item1.EMAIL;type=INTERNET;type=pref:{email}", "item1.X-ABLabel:_$!<Home>!$_", *extra.strip().splitlines(), "END:VCARD"]
    return "\r\n".join(line for line in lines if line) + "\r\n"


@pytest.fixture
def icloud(app, services):
    fake = FakeICloud(page_size=2)
    for i, name in enumerate(["Ada Lovelace", "Grace Hopper", "Alan Turing"]):
        fake.put(f"uid-{i}", card(f"uid-{i}", name, email=f"{name.split()[0].lower()}@example.com"))
    services.icloud_sync.transport = fake.transport
    services.icloud_sync.sleep = lambda _s: None
    created = api_client(app).post("/admin/accounts", json={"tenant_id": "default", "provider": "apple", "username": fake.username, "auth_mode": "basic", "secret_value": fake.password})
    assert created.status_code == 200 and "secret_value" not in created.json()
    job = services.sync_jobs.create_job(SyncJob(name="iCloud", source_system="icloud_carddav", config={"account_id": created.json()["account_id"]}))
    return fake, job


def run(services, job):
    _, job_run = services.sync_jobs.run_job(job.job_id)
    assert job_run.status == "completed", job_run.error_summary
    return services.store.get_sync_run(job_run.sync_run_id)


def test_first_run_discovers_and_imports_everything(services, store, icloud):
    fake, job = icloud
    sync_run, items = run(services, job)
    assert sync_run.config["book_url"] == f"https://{PARTITION}{BOOK}" and sync_run.config["address_books"] == ["card"]
    assert sorted(i.action for i in items) == ["created"] * 3  # across two 507-truncated pages
    ada = store.get(store.find_contact_id_by_source("apple_icloud", "uid-0"))
    [record] = ada.source_records
    assert record.etag == fake.cards["uid-0"][1] and record.metadata["href"].endswith("/card/uid-0.vcf")
    assert store.get_sync_job(job.job_id).state["sync_token"].endswith(f"S={fake.now}")


def test_later_runs_fetch_only_changes(services, store, icloud):
    fake, job = icloud
    run(services, job)
    fake.requests.clear()
    sync_run, items = run(services, job)
    assert items == [] and not any(m == "REPORT" and "multiget" in p for m, _, p in fake.requests)
    assert [m for m, _, _ in fake.requests] == ["REPORT"]  # one sync-collection, no discovery

    fake.put("uid-1", card("uid-1", "Grace Hopper", email="grace@navy.example"))
    fake.put("uid-3", card("uid-3", "Katherine Johnson", email="kj@example.com"))
    fake.delete("uid-2")
    _, items = run(services, job)
    assert sorted(i.action for i in items) == ["created", "tombstoned", "updated"]
    grace = store.get(store.find_contact_id_by_source("apple_icloud", "uid-1"))
    assert [e.value for e in grace.emails] == ["grace@navy.example"]
    [gone] = [i for i in items if i.action == "tombstoned"]
    assert gone.detail["why"] == "deleted in ethan@icloud.example's iCloud contacts"
    assert store.get(gone.contact_id).retention_state == "deleted" and not store.list_reviews("open")


def test_an_expired_token_falls_back_to_a_full_sync(services, store, icloud):
    fake, job = icloud
    run(services, job)
    fake.cards.pop("uid-2")  # vanished without a deletion record
    fake.expire_tokens()
    sync_run, items = run(services, job)
    assert sync_run.config["token_expired"] and [i.action for i in items] == ["tombstoned"]


def test_servers_without_sync_collection_are_compared_by_etag(app, services, store):
    fake = FakeICloud(supports_sync=False)
    fake.put("a", card("a", "Ada Lovelace", email="ada@example.com"))
    services.icloud_sync.transport = fake.transport
    account = services.store.upsert_account(services.auth.protect_account(AccountConfig(tenant_id="default", provider="apple", username=fake.username, auth_mode="basic", secret_value=fake.password)))
    job = services.sync_jobs.create_job(SyncJob(name="etags", source_system="icloud_carddav", config={"account_id": account.account_id}))
    assert [i.action for i in run(services, job)[1]] == ["created"]
    assert run(services, job)[1] == []
    fake.put("a", card("a", "Ada King", email="ada@example.com"))
    fake.put("b", card("b", "Grace Hopper", email="grace@example.com"))
    assert sorted(i.action for i in run(services, job)[1]) == ["created", "updated"]
    fake.delete("b")
    assert [i.action for i in run(services, job)[1]] == ["tombstoned"]


def test_a_card_from_an_earlier_file_import_is_updated_not_duplicated(services, store, icloud):
    fake, job = icloud
    import_vcard(services, card("uid-0", "Ada Lovelace", email="ada@example.com"))
    run(services, job)
    assert store.count() == 3 and not [r for r in store.list_reviews("open") if r.review_type == "merge"]


def test_a_wrong_password_fails_the_job_readably(app, services, store, icloud):
    fake, job = icloud
    fake.password = "rotated"
    _, job_run = services.sync_jobs.run_job(job.job_id)
    assert job_run.status == "failed" and "app-specific password" in job_run.error_summary


def test_the_client_speaks_to_weavers_own_carddav_server(app, services):
    """Interop: the same client against a second, independent server implementation."""
    import_vcard(services, card("w-1", "Ada Lovelace", email="ada@example.com"))
    headers = carddav_headers(app)
    import base64

    user, password = base64.b64decode(headers["Authorization"].split()[1]).decode().split(":", 1)
    transport = TestClient(app)._transport
    with CardDAVClient("http://testserver/carddav/", user, password, transport=transport) as client:
        [book] = [b for b in client.discover() if b.display_name == "Weaver Contacts"]
        changes = client.sync(book.url, None)
        [(href, etag, text)] = client.multiget(book.url, list(changes.changed))
        assert "FN:Ada Lovelace" in text and etag == changes.changed[href]
        assert client.sync(book.url, changes.token).changed == {}
        assert client.etags(book.url) == changes.changed
    with CardDAVClient("http://testserver/carddav/", user, "wrong", transport=transport) as client, pytest.raises(AuthenticationFailed):
        client.discover()
