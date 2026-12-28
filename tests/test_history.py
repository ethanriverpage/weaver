"""Contact history: every change is kept, says who made it, and can be put back everywhere."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.db.tables import contact_version_photos_table, contact_versions_table
from app.schemas.contact import Photo, SyncJob
from tests.fake_icloud import FakeICloud
from tests.helpers import api_client, import_vcard, make_png_base64, microsoft_account
from tests.test_carddav_writes import BOOK, Device
from tests.test_icloud_two_way import setup as icloud_job


def vcard(uid: str, fn: str, *, email: str, extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    return "\r\n".join(line for line in ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", f"EMAIL;type=INTERNET:{email}", *extra.splitlines(), "END:VCARD"] if line) + "\r\n"


def outlook(services, **config):
    account, fake = microsoft_account(services)
    job = services.sync_jobs.create_job(SyncJob(name="Outlook", source_system="microsoft_365", direction="two_way", config={"account_id": account.account_id, "all_contacts": True, "apply": True, **config}))
    return job, fake


def run(services, job):
    _, job_run = services.sync_jobs.run_job(job.job_id)
    assert job_run.status == "completed", job_run.error_summary
    return {r["direction"]: services.store.get_sync_run(r["sync_run_id"]) for r in job_run.metadata["sync_runs"]}


def history(client: TestClient, contact_id: str) -> list[dict]:
    response = client.get(f"/contacts/{contact_id}/history")
    assert response.status_code == 200, response.text
    return response.json()


def edit(client: TestClient, contact_id: str, **patch) -> dict:
    etag = client.get(f"/contacts/{contact_id}").headers["ETag"]
    response = client.patch(f"/contacts/{contact_id}", json=patch, headers={"If-Match": etag})
    assert response.status_code == 200, response.text
    return response.json()


def test_an_edit_is_recorded_and_an_earlier_version_put_back(app, services, store):
    client = api_client(app)
    ada = import_vcard(services, vcard("w-ada", "Ada Lovelace", email="ada@example.com", extra="TEL:+14045550142\nCATEGORIES:Work"))
    before = client.get(f"/contacts/{ada.contact_id}").json()
    edit(client, ada.contact_id, set={"organization.title": "Analyst"}, tags=["Friends"], lists=[{"field": "phones", "op": "remove", "index": 0, "current": {"value": "+14045550142"}}, {"field": "emails", "op": "add", "item": {"value": "ada@work.example", "label": "work"}}])

    changed, created = history(client, ada.contact_id)
    assert (created["action"], created["changes"], created["current"]) == ("created", [], False)
    assert (changed["action"], changed["origin"], changed["actor"], changed["current"]) == ("updated", "agent", "test", True)
    assert {(c["field"], c["before"], c["after"]) for c in changed["changes"]} == {
        ("organization.title", None, "Analyst"),
        ("phones", "+14045550142", None),
        ("emails", None, "ada@work.example (work)"),
        ("tags", None, "Friends"),
        ("tags", "Work", None),
    }

    restored = client.post(f"/contacts/{ada.contact_id}/history/{created['version_id']}/restore")
    assert restored.status_code == 200, restored.text
    after = restored.json()
    assert after["organization"]["title"] is None and after["tags"] == ["Work"]
    assert [p["value"] for p in after["phones"]] == [p["value"] for p in before["phones"]]
    assert [e["value"] for e in after["emails"]] == ["ada@example.com"]
    assert [v["action"] for v in history(client, ada.contact_id)] == ["reverted", "updated", "created"]
    # Restoring is a change like any other: it can be put back too.
    client.post(f"/contacts/{ada.contact_id}/history/{changed['version_id']}/restore")
    assert store.get(ada.contact_id).organization.title == "Analyst"


def test_a_write_that_changes_nothing_records_nothing(app, services, store):
    ada = import_vcard(services, vcard("w-ada", "Ada Lovelace", email="ada@example.com"))
    contact = store.get(ada.contact_id)
    contact.emails[0].provenance.imported_at = contact.updated_at = contact.updated_at.replace(year=2030)
    store.upsert(contact)
    assert [v["action"] for v in history(api_client(app), ada.contact_id)] == ["created"]


def test_a_contact_from_before_history_keeps_how_it_was(app, services, store):
    ada = import_vcard(services, vcard("w-ada", "Ada Lovelace", email="ada@example.com"))
    with store.engine.begin() as connection:
        connection.execute(delete(contact_versions_table))
    client = api_client(app)
    assert history(client, ada.contact_id) == []
    edit(client, ada.contact_id, set={"name.first": "Augusta"})
    changed, baseline = history(client, ada.contact_id)
    assert baseline["action"] == "baseline" and changed["action"] == "updated"
    client.post(f"/contacts/{ada.contact_id}/history/{baseline['version_id']}/restore")
    assert store.get(ada.contact_id).name.first == "Ada"


def test_photos_are_kept_once_and_restored(app, services, store):
    ada = import_vcard(services, vcard("w-ada", "Ada Lovelace", email="ada@example.com"))
    value, size = make_png_base64((40, 40))
    ada.photos = [Photo(value=value, size_bytes=size, mime_type="image/png")]
    store.upsert(ada)
    client = api_client(app)
    edit(client, ada.contact_id, set={"nickname": "Countess"})
    contact = store.get(ada.contact_id)
    contact.photos = []
    store.upsert(contact)
    gone, _, added, _ = history(client, ada.contact_id)
    assert added["changes"] == [{"field": "photos", "before": None, "after": "a photo"}]
    assert gone["changes"] == [{"field": "photos", "before": "a photo", "after": None}]
    with store.engine.connect() as connection:
        assert len(connection.execute(select(contact_version_photos_table)).all()) == 1
    client.post(f"/contacts/{ada.contact_id}/history/{added['version_id']}/restore")
    [photo] = store.get(ada.contact_id).photos
    assert photo.value == value


def test_who_changed_it_a_sync_a_device_or_you(app, services, store):
    job, fake = outlook(services)
    fake.outlook_create({"displayName": "Rowan Ellis", "givenName": "Rowan", "surname": "Ellis", "emailAddresses": [{"address": "rowan@example.com"}]})
    results = run(services, job)
    [rowan] = store.list()
    client = api_client(app)
    [created] = history(client, rowan.contact_id)
    assert (created["action"], created["origin"], created["source"], created["sync_run_id"]) == ("created", "sync", "microsoft_365", results["import"][0].sync_run_id)

    console = TestClient(app)
    session = console.post("/auth/login", json={"username": "admin", "password": "test-admin-password"}).json()
    assert console.delete(f"/contacts/{rowan.contact_id}", headers={"X-CSRF-Token": session["csrf_token"]}).status_code == 200
    deleted = history(client, rowan.contact_id)[0]
    assert (deleted["action"], deleted["origin"], deleted["actor"]) == ("deleted", "you", "admin")
    [entry] = client.get("/history/deletions").json()
    assert (entry["contact_id"], entry["origin"]) == (rowan.contact_id, "you")


def test_a_merge_and_its_undo_are_in_both_histories(app, services, store):
    client = api_client(app)
    a = import_vcard(services, vcard("w-a", "Ada Lovelace", email="ada@example.com"))
    b = import_vcard(services, vcard("w-b", "Augusta King", email="king@example.com"))
    winner = client.post("/contacts/merge", json={"contact_ids": [a.contact_id, b.contact_id]}).json()["contact_id"]
    loser = ({a.contact_id, b.contact_id} - {winner}).pop()
    assert (history(client, winner)[0]["action"], history(client, loser)[0]["action"]) == ("merged", "merged_into")
    first = history(client, loser)[-1]["version_id"]
    assert client.post(f"/contacts/{loser}/history/{first}/restore").status_code == 409
    assert client.post(f"/contacts/{winner}/unmerge").status_code == 200
    assert history(client, winner)[0]["action"] == history(client, loser)[0]["action"] == "unmerged"


def test_restoring_unknown_versions_is_404(app, services):
    client = api_client(app)
    a = import_vcard(services, vcard("w-a", "Ada Lovelace", email="ada@example.com"))
    b = import_vcard(services, vcard("w-b", "Grace Hopper", email="grace@example.com"))
    other = history(client, b.contact_id)[0]["version_id"]
    assert client.post(f"/contacts/{a.contact_id}/history/{other}/restore").status_code == 404
    assert client.get("/contacts/nobody/history").status_code == 404


# ---------------------------------------------------------------------- restoring everywhere


def test_a_contact_deleted_everywhere_comes_back_everywhere(app, services, store):
    client = api_client(app)
    ada = import_vcard(services, vcard("w-ada", "Ada Lovelace", email="ada@example.com"))
    outlook_job, graph = outlook(services)
    icloud = FakeICloud()
    apple_job = icloud_job(app, services, icloud)
    for job in (outlook_job, apple_job):
        run(services, job)
    assert len(graph.contacts) == len(icloud.cards) == 1
    client.delete(f"/contacts/{ada.contact_id}")
    for job in (outlook_job, apple_job):
        run(services, job)
    assert not graph.contacts and not icloud.cards

    assert client.post(f"/contacts/{ada.contact_id}/restore").status_code == 200
    for _ in range(2):
        for job in (outlook_job, apple_job):
            run(services, job)
    assert [c["displayName"] for c in graph.contacts.values()] == ["Ada Lovelace"]
    assert len(icloud.cards) == 1 and store.count() == 1


def test_a_contact_deleted_in_outlook_goes_back_there_when_restored(app, services, store):
    client = api_client(app)
    job, graph = outlook(services)
    created = graph.outlook_create({"displayName": "Rowan Ellis", "givenName": "Rowan", "surname": "Ellis", "jobTitle": "Cartographer", "emailAddresses": [{"address": "rowan@example.com"}]})
    run(services, job)
    [rowan] = store.list()
    graph.outlook_delete(created["id"])
    run(services, job)
    assert store.get(rowan.contact_id).retention_state == "deleted"

    client.post(f"/contacts/{rowan.contact_id}/restore")
    run(services, job)
    [back] = graph.contacts.values()
    assert back["displayName"] == "Rowan Ellis" and back["jobTitle"] == "Cartographer"
    run(services, job)
    assert store.count() == 1 and len(graph.contacts) == 1


def test_a_remote_copy_changed_since_the_last_read_is_saved_before_it_is_deleted(app, services, store):
    client = api_client(app)
    job, graph = outlook(services)
    ada = import_vcard(services, vcard("w-ada", "Ada Lovelace", email="ada@example.com"))
    run(services, job)
    [copy] = graph.contacts.values()
    client.delete(f"/contacts/{ada.contact_id}")

    # The edit lands between this run's import and its delete.
    connector_delete = services.microsoft_sync.engine._save_before_delete
    edits = iter([lambda: graph.outlook_edit(copy["id"], jobTitle="Analyst")])

    def edited_just_before(connector, record):
        next(edits, lambda: None)()
        return connector_delete(connector, record)

    services.microsoft_sync.engine._save_before_delete = edited_just_before
    [item] = run(services, job)["export"][1]
    assert (item.action, item.status) == ("delete", "conflict") and copy["id"] in graph.contacts
    assert store.get(ada.contact_id).organization.title == "Analyst"  # saved, still deleted
    assert store.get(ada.contact_id).retention_state == "deleted"
    run(services, job)
    assert not graph.contacts
    client.post(f"/contacts/{ada.contact_id}/restore")
    assert store.get(ada.contact_id).organization.title == "Analyst"


def test_a_device_edit_names_the_device(app, services, store):
    ada = import_vcard(services, vcard("w-ada", "Ada Lovelace", email="ada@example.com"))
    phone = Device(app, label="Test phone")
    href = f"{BOOK}{ada.contact_id}.vcf"
    card = phone.request("GET", href)
    saved = phone.request("PUT", href, card.text.replace("END:VCARD", "NICKNAME:Countess\r\nEND:VCARD"), **{"If-Match": card.headers["ETag"], "Content-Type": "text/vcard"})
    assert saved.status_code in (200, 201, 204), saved.text
    latest = history(api_client(app), ada.contact_id)[0]
    assert (latest["origin"], latest["actor"]) == ("device", "Test phone")
    assert {"field": "nickname", "before": None, "after": "Countess"} in latest["changes"]
