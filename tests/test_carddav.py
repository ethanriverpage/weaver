"""Read-only CardDAV server.

Request bodies are written in the shape iOS (dataaccessd) and macOS Contacts send during account
setup and sync (discovery PROPFINDs, sync-collection, addressbook-multiget). They are modelled on
those clients' published request patterns, not recorded from a device; the vdirsyncer test at the
bottom drives the server with a real CardDAV client over HTTP.
"""

from __future__ import annotations

import base64
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
import uvicorn
from fastapi.testclient import TestClient

from app.services.carddav import CARD, CS, DAV
from tests.helpers import api_client, carddav_headers, import_vcard

IOS = "iOS/18.2 (22C152) dataaccessd/1.0"
MACOS = "Mac+OS+X/15.2 (24C101) AddressBookCore/2681.300.31"
DAVX5 = "DAVx5/4.4.2-ose (2024/09/01; dav4jvm; okhttp/4.12.0) Android/14"
BOOK = "/carddav/addressbooks/default/contacts/"

IOS_DISCOVERY = b"""<?xml version="1.0" encoding="UTF-8"?>
<A:propfind xmlns:A="DAV:"><A:prop><A:current-user-principal/><A:principal-URL/><A:resourcetype/></A:prop></A:propfind>"""
IOS_PRINCIPAL = b"""<?xml version="1.0" encoding="UTF-8"?>
<A:propfind xmlns:A="DAV:" xmlns:B="urn:ietf:params:xml:ns:carddav">
<A:prop><B:addressbook-home-set/><A:displayname/><A:principal-collection-set/><A:resource-id/><A:supported-report-set/></A:prop></A:propfind>"""
IOS_HOME = b"""<?xml version="1.0" encoding="UTF-8"?>
<A:propfind xmlns:A="DAV:" xmlns:B="urn:ietf:params:xml:ns:carddav" xmlns:C="http://calendarserver.org/ns/">
<A:prop><A:add-member/><C:getctag/><A:current-user-privilege-set/><A:displayname/><B:max-image-size/><B:max-resource-size/>
<A:owner/><A:quota-available-bytes/><A:quota-used-bytes/><A:resource-id/><A:resourcetype/><A:supported-report-set/><A:sync-token/></A:prop></A:propfind>"""


def sync_body(token: str = "", limit: int | None = None) -> bytes:
    limit_xml = f"<A:limit><A:nresults>{limit}</A:nresults></A:limit>" if limit else ""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<A:sync-collection xmlns:A="DAV:"><A:sync-token>{token}</A:sync-token><A:sync-level>1</A:sync-level>{limit_xml}<A:prop><A:getetag/></A:prop></A:sync-collection>""".encode()


def multiget_body(*hrefs: str, version: str | None = None) -> bytes:
    attr = f' version="{version}"' if version else ""
    refs = "".join(f"<A:href>{h}</A:href>" for h in hrefs)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<B:addressbook-multiget xmlns:A="DAV:" xmlns:B="urn:ietf:params:xml:ns:carddav"><A:prop><A:getetag/><B:address-data{attr}/></A:prop>{refs}</B:addressbook-multiget>""".encode()


def card(uid: str, fn: str, *, email: str, extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    lines = ["BEGIN:VCARD", "VERSION:3.0", "PRODID:-//Apple Inc.//macOS 15.2//EN", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", f"item1.EMAIL;type=INTERNET:{email}", "item1.X-ABLabel:_$!<Home>!$_", *extra.strip().splitlines(), "END:VCARD"]
    return "\r\n".join(line for line in lines if line) + "\r\n"


class Dav:
    """A device: Basic auth with its own app password and a client User-Agent."""

    def __init__(self, app, agent: str = IOS, label: str = "test device") -> None:
        self.client = TestClient(app)
        self.headers = {**carddav_headers(app, label), "User-Agent": agent}

    def request(self, method: str, path: str, body: bytes = b"", *, follow_redirects: bool = True, **headers):
        return self.client.request(method, path, content=body, headers={**self.headers, **headers}, follow_redirects=follow_redirects)

    def propfind(self, path: str, body: bytes = b"", depth: str = "0") -> ET.Element:
        response = self.request("PROPFIND", path, body, Depth=depth, **{"Content-Type": "application/xml"})
        assert response.status_code == 207, response.text
        return ET.fromstring(response.content)

    def report(self, path: str, body: bytes) -> ET.Element:
        response = self.request("REPORT", path, body, Depth="1", **{"Content-Type": "application/xml"})
        assert response.status_code == 207, response.text
        return ET.fromstring(response.content)


def q(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


def responses(multistatus: ET.Element) -> dict[str, ET.Element]:
    return {r.findtext(q(DAV, "href")): r for r in multistatus.findall(q(DAV, "response"))}


def found(response: ET.Element) -> ET.Element:
    """The response's 200 propstat <prop>."""
    for propstat in response.findall(q(DAV, "propstat")):
        if "200" in propstat.findtext(q(DAV, "status")):
            return propstat.find(q(DAV, "prop"))
    raise AssertionError("no 200 propstat")


def missing(response: ET.Element) -> set[str]:
    return {p.tag for ps in response.findall(q(DAV, "propstat")) if "404" in ps.findtext(q(DAV, "status")) for p in ps.find(q(DAV, "prop"))}


def token_of(multistatus: ET.Element) -> str:
    return multistatus.findtext(q(DAV, "sync-token"))


@pytest.fixture
def people(services):
    ada = import_vcard(services, card("ada", "Ada Lovelace", email="ada@example.com", extra="CATEGORIES:Work\nX-PHONETIC-FIRST-NAME:AY-duh\nBDAY;X-APPLE-OMIT-YEAR=1604:1604-12-10"))
    grace = import_vcard(services, card("grace", "Grace Hopper", email="grace@example.com"))
    return ada, grace


# ---------------------------------------------------------------------- discovery


def test_discovery_walk_like_ios(app, people):
    anonymous = TestClient(app).request("PROPFIND", "/.well-known/carddav")
    assert anonymous.status_code == 401 and anonymous.headers["www-authenticate"].startswith("Basic ")
    dav = Dav(app)
    well_known = dav.request("PROPFIND", "/.well-known/carddav", follow_redirects=False)
    assert (well_known.status_code, well_known.headers["location"]) == (301, "/carddav/")

    root = responses(dav.propfind("/carddav/", IOS_DISCOVERY))["/carddav/"]
    principal = found(root).find(f"{q(DAV, 'current-user-principal')}/{q(DAV, 'href')}").text
    assert principal == "/carddav/principals/admin/"

    p = responses(dav.propfind(principal, IOS_PRINCIPAL))[principal]
    assert found(p).find(f"{q(CARD, 'addressbook-home-set')}/{q(DAV, 'href')}").text == "/carddav/addressbooks/default/"
    assert q(DAV, "resource-id") in missing(p)  # unknown properties are listed as 404, not errors

    home = responses(dav.propfind("/carddav/addressbooks/default/", IOS_HOME, depth="1"))
    book = found(home[BOOK])
    assert book.find(q(DAV, "resourcetype")).find(q(CARD, "addressbook")) is not None
    assert book.findtext(q(DAV, "displayname")) == "Weaver Contacts"
    assert book.findtext(q(DAV, "sync-token")).startswith("urn:x-weaver:sync:")
    assert book.findtext(q(CS, "getctag")).isdigit()
    privileges = {p[0].tag for p in book.find(q(DAV, "current-user-privilege-set"))}
    assert privileges == {q(DAV, "read"), q(DAV, "read-current-user-privilege-set")}  # read-only: no write
    reports = {r[0][0].tag for r in book.find(q(DAV, "supported-report-set"))}
    assert reports == {q(CARD, "addressbook-multiget"), q(CARD, "addressbook-query"), q(DAV, "sync-collection")}
    assert {q(DAV, "add-member"), q(DAV, "quota-used-bytes")} <= missing(home[BOOK])


def test_options_and_read_only_writes(app, people):
    dav = Dav(app)
    options = dav.request("OPTIONS", BOOK)
    assert options.headers["dav"] == "1, 3, addressbook" and "PROPFIND" in options.headers["allow"]
    for method in ("PUT", "DELETE", "MKCOL", "PROPPATCH"):
        response = dav.request(method, f"{BOOK}{people[0].contact_id}.vcf", b"BEGIN:VCARD\r\nEND:VCARD\r\n")
        assert response.status_code == 403, method
        assert b"need-privileges" in response.content


def test_unknown_paths_and_other_principals_are_404(app, people):
    dav = Dav(app)
    for path in ("/carddav/principals/someone-else/", "/carddav/addressbooks/other-tenant/", f"{BOOK}nope.vcf", "/carddav/addressbooks/default/nope/"):
        assert dav.request("PROPFIND", path, Depth="0").status_code == 404, path


def test_hostile_xml_is_refused(app, people):
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><A:propfind xmlns:A="DAV:"><A:prop>&b;</A:prop></A:propfind>'
    assert Dav(app).request("PROPFIND", BOOK, bomb, Depth="0").status_code == 400
    assert Dav(app).request("REPORT", BOOK, b"<not-xml").status_code == 400


# ---------------------------------------------------------------------- cards and profiles


def test_listing_etags_match_get_and_if_none_match(app, people):
    ada, _ = people
    dav = Dav(app)
    listing = responses(dav.propfind(BOOK, depth="1"))
    href = f"{BOOK}{ada.contact_id}.vcf"
    etag = found(listing[href]).findtext(q(DAV, "getetag"))
    assert len(listing) == 3  # the book and two cards

    got = dav.request("GET", href)
    assert got.status_code == 200 and got.headers["etag"] == etag
    assert got.headers["content-type"] == "text/vcard; charset=utf-8"
    assert "VERSION:3.0" in got.text and "X-PHONETIC-FIRST-NAME:AY-duh" in got.text
    assert "BDAY;X-APPLE-OMIT-YEAR=1604:1604-12-10" in got.text
    assert dav.request("GET", href, **{"If-None-Match": etag}).status_code == 304
    head = dav.request("HEAD", href)
    assert head.status_code == 200 and head.content == b"" and head.headers["etag"] == etag
    assert dav.request("GET", BOOK).status_code == 405


def test_profiles_follow_the_device(app, people):
    ada, _ = people
    href = f"{BOOK}{ada.contact_id}.vcf"
    assert "VERSION:3.0" in Dav(app, MACOS).request("GET", href).text
    generic = Dav(app, DAVX5).request("GET", href)
    assert "VERSION:4.0" in generic.text and "BDAY:--1210" in generic.text
    assert generic.headers["etag"] != Dav(app, IOS).request("GET", href).headers["etag"]  # strong, per body

    # Pin a device to a profile on its app password.
    admin = api_client(app)
    issued = admin.post("/admin/app-passwords", json={"label": "Thunderbird on the Mac", "carddav_profile": "generic"}).json()
    pinned = {"Authorization": "Basic " + base64.b64encode(f"admin:{issued['secret']}".encode()).decode(), "User-Agent": MACOS}
    assert "VERSION:4.0" in TestClient(app).get(href, headers=pinned).text
    assert admin.patch(f"/admin/app-passwords/{issued['credential_id']}", json={"carddav_profile": None}).json()["carddav_profile"] is None
    assert "VERSION:3.0" in TestClient(app).get(href, headers=pinned).text


# ---------------------------------------------------------------------- reports


def test_multiget_returns_address_data(app, people):
    ada, grace = people
    dav = Dav(app)
    hrefs = [f"{BOOK}{ada.contact_id}.vcf", f"{BOOK}{grace.contact_id}.vcf", f"{BOOK}missing.vcf"]
    result = responses(dav.report(BOOK, multiget_body(*hrefs)))
    assert "FN:Ada Lovelace" in found(result[hrefs[0]]).findtext(q(CARD, "address-data"))
    assert found(result[hrefs[1]]).findtext(q(DAV, "getetag")).startswith('"')
    assert "404" in result[hrefs[2]].findtext(q(DAV, "status"))
    v4 = responses(dav.report(BOOK, multiget_body(hrefs[0], version="4.0")))
    assert "VERSION:4.0" in found(v4[hrefs[0]]).findtext(q(CARD, "address-data"))


def query_body(filter_xml: str, limit: int | None = None) -> bytes:
    limit_xml = f"<B:limit><B:nresults>{limit}</B:nresults></B:limit>" if limit else ""
    return f"""<B:addressbook-query xmlns:A="DAV:" xmlns:B="urn:ietf:params:xml:ns:carddav"><A:prop><A:getetag/></A:prop><B:filter{filter_xml}{limit_xml}</B:addressbook-query>""".encode()


@pytest.mark.parametrize(
    ("filter_xml", "expected"),
    [
        ('><B:prop-filter name="FN"><B:text-match>LOVE</B:text-match></B:prop-filter></B:filter>', {"ada"}),
        ('><B:prop-filter name="EMAIL"><B:text-match match-type="equals">grace@example.com</B:text-match></B:prop-filter></B:filter>', {"grace"}),
        ('><B:prop-filter name="FN"><B:text-match match-type="starts-with" negate-condition="yes">Ada</B:text-match></B:prop-filter></B:filter>', {"grace"}),
        ('><B:prop-filter name="CATEGORIES"><B:is-not-defined/></B:prop-filter></B:filter>', {"grace"}),
        (' test="allof"><B:prop-filter name="FN"><B:text-match>a</B:text-match></B:prop-filter><B:prop-filter name="CATEGORIES"/></B:filter>', {"ada"}),
        ('><B:prop-filter name="FN"><B:text-match>e</B:text-match></B:prop-filter><B:prop-filter name="NOPE"/></B:filter>', {"ada", "grace"}),
    ],
)
def test_addressbook_query_filters(app, people, filter_xml, expected):
    ids = {people[0].contact_id: "ada", people[1].contact_id: "grace"}
    result = Dav(app).report(BOOK, query_body(filter_xml))
    assert {ids[h.rsplit("/", 1)[1].removesuffix(".vcf")] for h in responses(result)} == expected


def test_addressbook_query_limit(app, people):
    result = responses(Dav(app).report(BOOK, query_body('><B:prop-filter name="FN"/></B:filter>', limit=1)))
    assert len(result) == 2 and "507" in result[BOOK].findtext(q(DAV, "status"))


# ---------------------------------------------------------------------- sync-collection


def test_sync_collection_reports_changes_and_deletions(app, services, store, people):
    ada, grace = people
    dav = Dav(app)
    initial = dav.report(BOOK, sync_body())
    assert set(responses(initial)) == {f"{BOOK}{ada.contact_id}.vcf", f"{BOOK}{grace.contact_id}.vcf"}
    token = token_of(initial)
    unchanged = dav.report(BOOK, sync_body(token))
    assert responses(unchanged) == {} and token_of(unchanged) == token

    # An edit made in the console shows up in the next sync, and only that contact.
    edited = store.get(grace.contact_id).model_dump(mode="json") | {"display_name": "Rear Admiral Grace Hopper"}
    api_client(app).post("/contacts", json={"contact": edited})
    after_edit = dav.report(BOOK, sync_body(token))
    [href] = responses(after_edit)
    assert href == f"{BOOK}{grace.contact_id}.vcf"
    fresh = dav.report(BOOK, multiget_body(href))
    assert "FN:Rear Admiral Grace Hopper" in found(responses(fresh)[href]).findtext(q(CARD, "address-data"))

    # A merge makes the loser a deletion.
    token = token_of(after_edit)
    other = import_vcard(services, card("ada-2", "Ada King", email="ada@example.com"))
    merged = services.merger.merge_contacts([ada.contact_id, other.contact_id])
    loser = other.contact_id if merged.contact_id == ada.contact_id else ada.contact_id
    after_merge = responses(dav.report(BOOK, sync_body(token)))
    assert "404" in after_merge[f"{BOOK}{loser}.vcf"].findtext(q(DAV, "status"))
    assert found(after_merge[f"{BOOK}{merged.contact_id}.vcf"]) is not None


def test_sync_collection_paging_and_bad_tokens(app, services, people):
    dav = Dav(app)
    for i in range(3):
        import_vcard(services, card(f"bulk-{i}", f"Bulk Person{i}", email=f"bulk{i}@example.com"))
    page = dav.report(BOOK, sync_body(limit=2))
    entries = responses(page)
    assert len(entries) == 3 and "507" in entries[BOOK].findtext(q(DAV, "status"))
    rest = responses(dav.report(BOOK, sync_body(token_of(page))))
    assert len(rest) == 3  # the other three contacts

    old_token = token_of(page)
    services.store.delete_contact(people[1].contact_id)  # a hard delete can't be reported, so old tokens expire
    for bad in ("garbage", "urn:x-weaver:sync:999999", old_token):
        response = dav.request("REPORT", BOOK, sync_body(bad))
        assert response.status_code == 403 and b"valid-sync-token" in response.content


# ---------------------------------------------------------------------- tag-filtered books


def test_tag_filtered_address_books(app, store, people):
    ada, grace = people
    admin = api_client(app)
    assert admin.put("/admin/address-books/work", json={"book_id": "work", "display_name": "Work", "tag": "work"}).status_code == 200
    assert admin.put("/admin/address-books/contacts", json={"book_id": "contacts", "display_name": "x", "tag": "x"}).status_code == 409
    assert admin.put("/admin/address-books/untagged", json={"book_id": "untagged", "display_name": "x"}).status_code == 422
    assert [b["book_id"] for b in admin.get("/admin/address-books").json()] == ["contacts", "work"]

    dav = Dav(app)
    work = "/carddav/addressbooks/default/work/"
    assert work in responses(dav.propfind("/carddav/addressbooks/default/", IOS_HOME, depth="1"))
    initial = dav.report(work, sync_body())
    assert set(responses(initial)) == {f"{work}{ada.contact_id}.vcf"}  # tag match is case-insensitive
    assert dav.request("GET", f"{work}{grace.contact_id}.vcf").status_code == 404

    # Losing the tag is a deletion in that book; gaining it is an addition.
    a, g = store.get(ada.contact_id), store.get(grace.contact_id)
    a.tags, g.tags = [], ["WORK"]
    store.upsert(a)
    store.upsert(g)
    changes = responses(dav.report(work, sync_body(token_of(initial))))
    assert "404" in changes[f"{work}{ada.contact_id}.vcf"].findtext(q(DAV, "status"))
    assert found(changes[f"{work}{grace.contact_id}.vcf"]) is not None

    assert admin.delete("/admin/address-books/work").status_code == 204
    assert dav.request("PROPFIND", work, Depth="0").status_code == 404


def test_change_counter_increases_with_every_write(store, people):
    ada, _ = people
    before = store.current_seq()
    store.upsert(store.get(ada.contact_id))
    assert store.current_seq() == before + 1 == store.get(ada.contact_id).sync_seq


# ---------------------------------------------------------------------- a real client: vdirsyncer


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_server(app):
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


def test_vdirsyncer_discovers_and_syncs_every_contact(app, services, people, live_server, tmp_path):
    services.auth.bootstrap_defaults()
    issued = services.auth.create_app_password(services.auth.operator_account_id, "vdirsyncer")
    local = tmp_path / "contacts"
    (local / "contacts").mkdir(parents=True)  # discover would otherwise ask before creating it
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
read_only = true

[storage weaver_local]
type = "filesystem"
path = "{local}"
fileext = ".vcf"
""")

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "vdirsyncer", "-c", str(config), *args], capture_output=True, text=True, timeout=120)

    discovered = run("discover", "weaver")
    assert discovered.returncode == 0, discovered.stderr
    synced = run("sync", "weaver")
    assert synced.returncode == 0, synced.stderr
    cards = sorted(Path(local, "contacts").glob("*.vcf"))
    assert len(cards) == 2
    assert {"FN:Ada Lovelace", "FN:Grace Hopper"} <= {line for c in cards for line in c.read_text().splitlines()}

    # A change in Weaver reaches the client on the next sync.
    contact = services.store.get(people[1].contact_id)
    contact.display_name = "Grace Brewster Hopper"
    services.store.upsert(contact)
    again = run("sync", "weaver")
    assert again.returncode == 0, again.stderr
    assert any("FN:Grace Brewster Hopper" in c.read_text() for c in Path(local, "contacts").glob("*.vcf"))
