"""Devices that write over Weaver's CardDAV server (PUT / DELETE).

Edit and create bodies are shaped like what iOS (dataaccessd) and macOS Contacts send: the card
they were served, edited, in the Apple profile, with `If-Match` on updates and `If-None-Match: *`
on creates. The vdirsyncer test at the bottom runs a real client two ways over HTTP.
"""

from __future__ import annotations

import base64
import subprocess
import sys
import uuid
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from app.schemas.contact import SyncJob
from app.services.carddav import DAV
from tests.helpers import api_client, import_vcard, microsoft_account
from tests.test_carddav import BOOK, IOS, MACOS, card, live_server, multiget_body, q, sync_body  # noqa: F401


class Device:
    def __init__(self, app, *, agent: str = IOS, label: str = "Ethan's iPhone", write: bool = True) -> None:
        services = app.state.services
        services.auth.bootstrap_defaults()
        self.issued = services.auth.create_app_password(services.auth.operator_account_id, label, carddav_write=write)
        token = base64.b64encode(f"{self.issued.username}:{self.issued.secret}".encode()).decode()
        self.client = TestClient(app)
        self.headers = {"Authorization": f"Basic {token}", "User-Agent": agent}
        self.source = f"carddav_client:{self.issued.credential_id}"

    def request(self, method: str, path: str, body: bytes | str = b"", **headers):
        content = body.encode() if isinstance(body, str) else body
        return self.client.request(method, path, content=content, headers={**self.headers, **headers})

    def get(self, contact_id: str, book: str = BOOK):
        response = self.request("GET", f"{book}{contact_id}.vcf")
        return response.text, response.headers.get("etag"), response.status_code

    def put(self, path: str, text: str, **headers):
        return self.request("PUT", path, text, **{"Content-Type": "text/vcard; charset=utf-8", **headers})

    def sync(self, token: str = "", book: str = BOOK) -> ET.Element:
        response = self.request("REPORT", book, sync_body(token), Depth="1", **{"Content-Type": "application/xml"})
        assert response.status_code == 207, response.text
        return ET.fromstring(response.content)


def edit(text: str, *, drop: str | None = None, add: list[str] = ()) -> str:
    lines = [line for line in text.replace("\r\n ", "").split("\r\n") if line and not (drop and line.startswith(drop))]
    return "\r\n".join([*lines[:-1], *add, lines[-1]]) + "\r\n"


@pytest.fixture
def ada(services):
    return import_vcard(services, card("ada-1", "Ada Lovelace", email="ada@example.com", extra="TITLE:Mathematician\nNOTE:Met at the salon"))


def test_an_iphone_edit_is_merged_with_device_provenance(app, services, store, ada):
    phone = Device(app)
    text, etag, _ = phone.get(ada.contact_id)
    edited = edit(text, drop="TITLE", add=["TITLE:Countess", "item9.TEL;type=CELL:+1 404 555 0100"])
    response = phone.put(f"{BOOK}{ada.contact_id}.vcf", edited, **{"If-Match": etag})
    assert response.status_code == 204 and "etag" not in {k.lower() for k in response.headers}  # rewritten: no ETag
    contact = store.get(ada.contact_id)
    assert contact.organization.title == "Countess" and [p.value for p in contact.phones] == ["+1 404 555 0100"]
    assert contact.field_provenance["organization.title"].source == phone.source
    assert [e.value for e in contact.emails] == ["ada@example.com"] and [n.value for n in contact.notes] == ["Met at the salon"]
    assert any(r.source == phone.source for r in contact.source_records)
    _, new_etag, _ = phone.get(ada.contact_id)
    assert new_etag != etag


def test_a_mac_edit_changes_only_what_it_changed(app, services, store, ada):
    mac = Device(app, agent=MACOS, label="MacBook")
    text, etag, _ = mac.get(ada.contact_id)
    response = mac.put(f"{BOOK}{ada.contact_id}.vcf", edit(text, drop="NOTE", add=["NOTE:Met at the salon\\nLoves engines"]), **{"If-Match": etag})
    assert response.status_code == 204
    contact = store.get(ada.contact_id)
    assert [n.value for n in contact.notes] == ["Met at the salon\nLoves engines"] and contact.organization.title == "Mathematician"


def test_a_stale_etag_is_412_and_changes_nothing(app, services, store, ada):
    phone = Device(app)
    text, etag, _ = phone.get(ada.contact_id)
    contact = store.get(ada.contact_id)
    contact.nickname = "Ada"
    store.upsert(contact)  # changed in Weaver since the phone read it
    response = phone.put(f"{BOOK}{ada.contact_id}.vcf", edit(text, drop="TITLE", add=["TITLE:Countess"]), **{"If-Match": etag})
    assert response.status_code == 412
    assert store.get(ada.contact_id).organization.title == "Mathematician"


def test_a_new_card_is_created_where_the_device_put_it(app, services, store):
    phone = Device(app)
    name = str(uuid.uuid4()).upper()
    body = card(name, "Grace Hopper", email="grace@example.com")
    response = phone.put(f"{BOOK}{name}.vcf", body, **{"If-None-Match": "*"})
    assert response.status_code == 201, response.text
    contact = store.get(name)
    assert contact is not None and contact.display_name == "Grace Hopper"
    assert contact.source_records[0].source == phone.source
    served, _, status = phone.get(name)
    assert status == 200 and "FN:Grace Hopper" in served
    hrefs = [r.findtext(q(DAV, "href")) for r in phone.sync().findall(q(DAV, "response"))]
    assert f"{BOOK}{name}.vcf" in hrefs
    assert phone.put(f"{BOOK}{name}.vcf", body, **{"If-None-Match": "*"}).status_code == 412  # exists now


def test_a_new_card_sharing_an_email_opens_a_merge_review(app, services, store, ada):
    phone = Device(app)
    name = str(uuid.uuid4())
    assert phone.put(f"{BOOK}{name}.vcf", card(name, "Ada King", email="ada@example.com"), **{"If-None-Match": "*"}).status_code == 201
    [review] = [r for r in store.list_reviews("open") if r.review_type == "merge"]
    assert set(review.related_contact_ids) == {name, ada.contact_id}


def test_a_card_created_in_a_tag_book_carries_the_tag(app, services, store):
    client = api_client(app)
    assert client.put("/admin/address-books/family", json={"book_id": "family", "display_name": "Family", "tag": "Family"}).status_code == 200
    phone = Device(app)
    name = str(uuid.uuid4())
    book = "/carddav/addressbooks/default/family/"
    assert phone.put(f"{book}{name}.vcf", card(name, "Bea Quill", email="bea@example.com")).status_code == 201
    assert store.get(name).tags == ["Family"]
    assert phone.get(name, book)[2] == 200


def test_read_only_is_the_default_and_privileges_say_so(app, services, store, ada):
    reader = Device(app, write=False)
    text, etag, _ = reader.get(ada.contact_id)
    assert reader.put(f"{BOOK}{ada.contact_id}.vcf", text, **{"If-Match": etag}).status_code == 403
    assert reader.request("DELETE", f"{BOOK}{ada.contact_id}.vcf").status_code == 403
    writer = Device(app, label="writer")
    body = b'<?xml version="1.0"?><A:propfind xmlns:A="DAV:"><A:prop><A:current-user-privilege-set/></A:prop></A:propfind>'
    privileges = {}
    for name, device in (("reader", reader), ("writer", writer)):
        root = ET.fromstring(device.request("PROPFIND", BOOK, body, Depth="0").content)
        privileges[name] = {p[0].tag.split("}")[1] for p in root.iter(q(DAV, "privilege"))}
    assert privileges["reader"] == {"read", "read-current-user-privilege-set"}
    assert {"write", "write-content", "bind", "unbind"} <= privileges["writer"]

    # Allowed later from the console (PATCH), and the profile pin is left alone.
    client = api_client(app)
    patched = client.patch(f"/admin/app-passwords/{reader.issued.credential_id}", json={"carddav_write": True})
    assert patched.status_code == 200 and patched.json()["carddav_write"] is True
    assert reader.put(f"{BOOK}{ada.contact_id}.vcf", text, **{"If-Match": etag}).status_code == 204


def test_a_device_delete_deletes_the_contact_everywhere(app, services, store, ada):
    phone, mac = Device(app), Device(app, agent=MACOS, label="MacBook")
    token = phone.sync().findtext(q(DAV, "sync-token"))
    _, etag, _ = phone.get(ada.contact_id)
    assert phone.request("DELETE", f"{BOOK}{ada.contact_id}.vcf", **{"If-Match": etag}).status_code == 204
    assert phone.get(ada.contact_id)[2] == 404 and mac.get(ada.contact_id)[2] == 404
    [gone] = [r for r in phone.sync(token).findall(q(DAV, "response"))]
    assert "404" in gone.findtext(q(DAV, "status"))
    assert store.get(ada.contact_id).retention_state == "deleted" and not store.list_reviews("open")
    [deletion] = api_client(app).get("/history/deletions").json()
    assert (deletion["origin"], deletion["actor"]) == ("device", "Ethan's iPhone")


def test_restoring_a_device_delete_brings_the_card_back(app, services, store, ada):
    phone = Device(app)
    phone.request("DELETE", f"{BOOK}{ada.contact_id}.vcf")
    api_client(app).post(f"/contacts/{ada.contact_id}/restore")
    assert phone.get(ada.contact_id)[2] == 200


def test_a_device_edit_fans_out_to_outlook(app, services, store, ada):
    account, mailbox = microsoft_account(services)
    job = services.sync_jobs.create_job(SyncJob(name="pagetek", source_system="microsoft_365", direction="two_way", config={"account_id": account.account_id, "all_contacts": True, "apply": True}))
    services.sync_jobs.run_job(job.job_id)
    phone = Device(app)
    text, etag, _ = phone.get(ada.contact_id)
    phone.put(f"{BOOK}{ada.contact_id}.vcf", edit(text, drop="TITLE", add=["TITLE:Countess"]), **{"If-Match": etag})
    services.sync_jobs.run_job(job.job_id)
    assert mailbox.find(displayName="Ada Lovelace")[0]["jobTitle"] == "Countess"


def test_bad_bodies_are_refused(app, services, store, ada):
    phone = Device(app)
    path = f"{BOOK}{ada.contact_id}.vcf"
    assert phone.put(path, "not a card").status_code == 400
    assert phone.put(path, card("a", "A B", email="a@x.example") + card("b", "C D", email="b@x.example")).status_code == 400
    assert phone.request("PUT", path, "x", **{"Content-Type": "application/json"}).status_code == 415
    assert phone.put(f"{BOOK}../evil.vcf", card("e", "E F", email="e@x.example")).status_code in (404, 405)
    assert phone.request("MKCOL", "/carddav/addressbooks/default/new/").status_code == 403


# ---------------------------------------------------------------------- a real client, both ways


def test_vdirsyncer_two_way(app, services, live_server, tmp_path, ada):  # noqa: F811
    services.auth.bootstrap_defaults()
    issued = services.auth.create_app_password(services.auth.operator_account_id, "vdirsyncer", carddav_write=True)
    local = tmp_path / "contacts"
    (local / "contacts").mkdir(parents=True)
    config = tmp_path / "config"
    config.write_text(f"""[general]
status_path = "{tmp_path / 'status'}"

[pair weaver]
a = "weaver_remote"
b = "weaver_local"
collections = ["from a"]
conflict_resolution = "a wins"

[storage weaver_remote]
type = "carddav"
url = "{live_server}/"
username = "{issued.username}"
password = "{issued.secret}"

[storage weaver_local]
type = "filesystem"
path = "{local}"
fileext = ".vcf"
""")

    def run(*args: str) -> subprocess.CompletedProcess:
        result = subprocess.run([sys.executable, "-m", "vdirsyncer", "-c", str(config), *args], capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, result.stderr
        return result

    run("discover", "weaver")
    run("sync", "weaver")
    [local_ada] = list(Path(local, "contacts").glob("*.vcf"))

    # An edit made on the client reaches Weaver.
    local_ada.write_text(local_ada.read_text().replace("TITLE:Mathematician", "TITLE:Countess"))
    # A card created on the client becomes a contact.
    new_uid = str(uuid.uuid4())
    (local / "contacts" / f"{new_uid}.vcf").write_text("BEGIN:VCARD\r\nVERSION:4.0\r\nUID:" + new_uid + "\r\nFN:Grace Hopper\r\nN:Hopper;Grace;;;\r\nEMAIL:grace@example.com\r\nEND:VCARD\r\n")
    run("sync", "weaver")
    store = services.store
    assert store.get(ada.contact_id).organization.title == "Countess"
    assert [c.display_name for c in store.list() if c.display_name == "Grace Hopper"] == ["Grace Hopper"]

    # A delete on the client deletes it in Weaver, and the next sync is quiet.
    run("sync", "weaver")  # no ETag came back from the PUTs (Weaver rewrites cards), so vdirsyncer reads them back
    local_ada.unlink()
    run("sync", "weaver")
    assert store.get(ada.contact_id).retention_state == "deleted" and not store.list_reviews("open")
    quiet = run("sync", "weaver")
    assert "Copying" not in quiet.stdout + quiet.stderr and "Deleting" not in quiet.stdout + quiet.stderr
    assert len(list(Path(local, "contacts").glob("*.vcf"))) == 1
