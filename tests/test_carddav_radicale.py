"""The generic `carddav` job type against a real CardDAV server (Radicale, run locally).

Radicale is a dev dependency; it starts on a free port with a plain-text htpasswd login and an
empty address book. Skipped where Radicale isn't installed.
"""

from __future__ import annotations

import shutil
import socket
import subprocess
import sys
import time

import httpx
import pytest

from app.schemas.contact import SyncJob
from app.services.editing import MANUAL, ContactPatch, ItemInput, ListEdit
from app.services.sync.icloud import dialect_for
from app.services.sync.job_types import CardDAVJobConfig, ICloudJobConfig
from tests.helpers import api_client

pytest.importorskip("radicale")

USER, PASSWORD = "weaver-test", "app-password-1234"
MKCOL = b"""<?xml version="1.0" encoding="utf-8"?>
<mkcol xmlns="DAV:" xmlns:CR="urn:ietf:params:xml:ns:carddav"><set><prop>
<resourcetype><collection/><CR:addressbook/></resourcetype><displayname>Contacts</displayname>
</prop></set></mkcol>"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def radicale(tmp_path):
    port = _free_port()
    (tmp_path / "users").write_text(f"{USER}:{PASSWORD}\n")
    process = subprocess.Popen(
        [sys.executable, "-m", "radicale", "--server-hosts", f"127.0.0.1:{port}", "--storage-filesystem-folder", str(tmp_path / "collections"), "--auth-type", "htpasswd", "--auth-htpasswd-filename", str(tmp_path / "users"), "--auth-htpasswd-encryption", "plain", "--logging-level", "warning"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}/"
    try:
        for _ in range(100):
            try:
                httpx.get(url, timeout=0.5)
                break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            pytest.fail("Radicale didn't start")
        book = f"{url}{USER}/contacts/"
        created = httpx.request("MKCOL", book, content=MKCOL, auth=(USER, PASSWORD), headers={"Content-Type": "application/xml"})
        assert created.status_code == 201, created.text
        yield {"url": url, "book": book}
    finally:
        process.terminate()
        process.wait(timeout=10)
        shutil.rmtree(tmp_path / "collections", ignore_errors=True)


def put(book: str, uid: str, text: str) -> None:
    response = httpx.put(f"{book}{uid}.vcf", content=text.encode(), auth=(USER, PASSWORD), headers={"Content-Type": "text/vcard; charset=utf-8"})
    assert response.status_code in (201, 204), response.text


def cards(book: str) -> dict[str, str]:
    """uid -> card text, read straight from Radicale."""
    body = b'<?xml version="1.0"?><C:addressbook-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav"><D:prop><C:address-data/></D:prop></C:addressbook-query>'
    response = httpx.request("REPORT", book, content=body, auth=(USER, PASSWORD), headers={"Depth": "1", "Content-Type": "application/xml"})
    assert response.status_code == 207
    from xml.etree import ElementTree as ET

    found = {}
    for data in ET.fromstring(response.content).iter("{urn:ietf:params:xml:ns:carddav}address-data"):
        text = data.text or ""
        uid = next(line[4:] for line in text.splitlines() if line.startswith("UID:"))
        found[uid] = text
    return found


ADA = "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:ada-1\r\nFN:Ada Lovelace\r\nN:Lovelace;Ada;;;\r\nEMAIL;TYPE=INTERNET:ada@engine.example\r\nX-CUSTOM-THING:kept\r\nEND:VCARD\r\n"


def account(app, services) -> str:
    created = api_client(app).post("/admin/accounts", json={"tenant_id": "default", "provider": "carddav", "username": USER, "auth_mode": "basic", "secret_value": PASSWORD})
    assert created.status_code in (200, 201), created.text
    return created.json()["account_id"]


def job(services, account_id: str, server: str, **config) -> SyncJob:
    return services.sync_jobs.create_job(SyncJob(name="Radicale", source_system="carddav", direction="two_way", schedule_minutes=60, config={"account_id": account_id, "server_url": server, "all_contacts": True, "apply": True, "max_change_percent": 100, **config}))


def test_discovery_lists_the_books_and_their_dialect(app, services, radicale):
    account_id = account(app, services)
    found = api_client(app).post("/admin/carddav/discover", json={"account_id": account_id, "server_url": radicale["url"]})
    assert found.status_code == 200, found.text
    [book] = found.json()
    assert book["url"] == radicale["book"] and book["display_name"] == "Contacts" and book["supports_sync"]
    assert book["dialect"] == ("vcard" if "4.0" in book["vcard_versions"] else "apple")
    bad = api_client(app).post("/admin/carddav/discover", json={"account_id": "nope", "server_url": radicale["url"]})
    assert bad.status_code == 422


def test_a_two_way_round_trip_through_radicale(app, services, radicale):
    put(radicale["book"], "ada-1", ADA)
    account_id = account(app, services)
    sync = job(services, account_id, radicale["url"], dialect="apple")
    _, run = services.sync_jobs.run_job(sync.job_id)
    assert run.status == "completed", run.error_summary
    [ada] = [c for c in services.store.list() if c.display_name == "Ada Lovelace"]
    assert [r.source for r in ada.source_records] == ["carddav"]

    # An edit in Weaver goes back to the server, keeping the server's unknown line.
    services.edits.edit(ada.contact_id, ContactPatch(lists=[ListEdit(field="phones", op="add", item=ItemInput(value="+1 404 555 0100", label="mobile"))]), MANUAL, ada.sync_seq)
    # And a contact made in Weaver is created there.
    from tests.helpers import import_vcard

    import_vcard(services, "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:zoe-1\r\nFN:Zoe Ng\r\nN:Ng;Zoe;;;\r\nEND:VCARD\r\n")
    _, run = services.sync_jobs.run_job(sync.job_id)
    assert run.status == "completed", run.error_summary
    remote = cards(radicale["book"])
    assert "555" in remote["ada-1"] and "X-CUSTOM-THING:kept" in remote["ada-1"] and "VERSION:3.0" in remote["ada-1"]
    assert any("FN:Zoe Ng" in text for text in remote.values())

    # An edit on the server comes back in, and a third run is quiet.
    put(radicale["book"], "ada-1", remote["ada-1"].replace("FN:Ada Lovelace", "FN:Ada King").replace("N:Lovelace;Ada;;;", "N:King;Ada;;;"))
    services.sync_jobs.run_job(sync.job_id)
    assert services.store.get(ada.contact_id).display_name == "Ada King"
    _, quiet = services.sync_jobs.run_job(sync.job_id)
    assert quiet.records_changed == 0


def test_the_vcard_4_dialect(app, services, radicale):
    account_id = account(app, services)
    from tests.helpers import import_vcard

    import_vcard(services, "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:zoe-1\r\nFN:Zoe Ng\r\nN:Ng;Zoe;;;\r\nBDAY:--0412\r\nEND:VCARD\r\n")
    sync = job(services, account_id, radicale["url"], dialect="vcard")
    _, run = services.sync_jobs.run_job(sync.job_id)
    assert run.status == "completed", run.error_summary
    [text] = cards(radicale["book"]).values()
    assert "VERSION:4.0" in text and "BDAY:--0412" in text
    assert services.store.get_sync_job(sync.job_id).state["dialect"] == "vcard"


def test_dialect_choice():
    def cfg(server, dialect="auto"):
        return CardDAVJobConfig(account_id="a", server_url=server, dialect=dialect)

    assert dialect_for(cfg("https://contacts.icloud.com/"), ("3.0", "4.0")) == "apple"
    assert dialect_for(cfg("https://carddav.fastmail.com/"), ("3.0", "4.0")) == "vcard"
    assert dialect_for(cfg("https://cloud.example.com/remote.php/dav"), ()) == "apple"  # nothing advertised: 3.0
    assert dialect_for(cfg("https://cloud.example.com/", "vcard"), ()) == "vcard"
    assert dialect_for(ICloudJobConfig(account_id="a"), ("4.0",)) == "apple"  # iCloud jobs are unchanged
