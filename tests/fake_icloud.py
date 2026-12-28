"""A fake iCloud contacts server (CardDAV), served as an httpx transport.

Modelled on iCloud's observable layout: discovery on contacts.icloud.com, the principal at
/<dsid>/principal/, the address book home on a partition host (pNN-contacts.icloud.com), one
address book named "card", relative hrefs, opaque sync tokens, 507 truncation, and 403
valid-sync-token once a token is expired. It is a test double written from the protocol, not a
recording of iCloud.

Writes: `PUT` with `If-None-Match: *` / `If-Match` and `DELETE` with `If-Match` on the
partition host, answering 412 on a mismatch. `rewrite_on_put` stores the card the way iCloud does
(its own PRODID and a REV line), and `etag_on_put=False` leaves the ETag out of the PUT response,
as a server that rewrote the body may.
"""

from __future__ import annotations

import base64
import hashlib
from itertools import count
from xml.etree import ElementTree as ET

import httpx
from defusedxml.ElementTree import fromstring

DAV, CARD, CS = "DAV:", "urn:ietf:params:xml:ns:carddav", "http://calendarserver.org/ns/"
DSID = "1234567"
HOME = f"/{DSID}/carddav/"
BOOK = f"{HOME}card/"
PARTITION = "p42-contacts.icloud.com"
PHOTO_HOST = "gateway.icloud.com"


def q(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


class FakeICloud:
    def __init__(self, username: str = "ethan@icloud.example", password: str = "abcd-efgh-ijkl-mnop", *, page_size: int = 100, supports_sync: bool = True, rewrite_on_put: bool = False, etag_on_put: bool = True) -> None:
        self.rewrite_on_put, self.etag_on_put = rewrite_on_put, etag_on_put
        self.username, self.password = username, password
        self.page_size = page_size
        self.supports_sync = supports_sync
        self.cards: dict[str, tuple[str, str, int]] = {}  # name -> (vcard, etag, seq)
        self.deleted: dict[str, int] = {}
        self.token_floor = 0
        self.requests: list[tuple[str, str, str]] = []
        self.writes: list[tuple[str, str]] = []  # (PUT | DELETE, card name) that succeeded
        self._seq = count(1)
        self.now = 0
        self.photos: dict[str, bytes] = {}  # path on gateway.icloud.com -> image bytes (Basic auth, like iCloud)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def put(self, name: str, vcard: str) -> None:
        self.now = next(self._seq)
        self.cards[name] = (vcard, f'"{hashlib.sha1(vcard.encode()).hexdigest()[:12]}-{self.now}"', self.now)
        self.deleted.pop(name, None)

    def delete(self, name: str) -> None:
        self.now = next(self._seq)
        self.cards.pop(name)
        self.deleted[name] = self.now

    def expire_tokens(self) -> None:
        self.token_floor = self.now

    def token(self, seq: int) -> str:
        return f"HwoQEgwAA{seq:06d}FT=-@RU=fake@S={seq}"

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.host, request.url.path))
        expected = "Basic " + base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
        if request.headers.get("authorization") != expected:
            return httpx.Response(401, headers={"WWW-Authenticate": 'Basic realm="iCloud"'})
        host, path = request.url.host, request.url.path
        body = fromstring(request.content) if request.content and request.method in ("PROPFIND", "REPORT") else None
        if request.method == "PROPFIND" and host == "contacts.icloud.com":
            if path in ("/", "/.well-known/carddav"):
                return _multistatus([_props(path, {q(DAV, "current-user-principal"): _href(f"/{DSID}/principal/")})])
            if path == f"/{DSID}/principal/":
                return _multistatus([_props(path, {q(CARD, "addressbook-home-set"): _href(f"https://{PARTITION}:443{HOME}")})])
        if host == PARTITION and request.method == "PROPFIND":
            depth = request.headers.get("depth", "0")
            if path == HOME:
                responses = [_props(HOME, {q(DAV, "resourcetype"): _types(q(DAV, "collection")), q(DAV, "displayname"): _text("Contacts")})]
                if depth == "1":
                    responses.append(_props(BOOK, {q(DAV, "resourcetype"): _types(q(DAV, "collection"), q(CARD, "addressbook")), q(DAV, "displayname"): _text("card"), q(DAV, "supported-report-set"): self._reports()}))
                return _multistatus(responses)
            if path == BOOK:
                responses = [_props(BOOK, {q(DAV, "resourcetype"): _types(q(DAV, "collection"), q(CARD, "addressbook"))})]
                if depth == "1":
                    responses += [_props(f"{BOOK}{name}.vcf", {q(DAV, "getetag"): _text(etag), q(DAV, "resourcetype"): _types()}) for name, (_, etag, _) in sorted(self.cards.items())]
                return _multistatus(responses)
        if host == PARTITION and request.method in ("PUT", "DELETE") and path.startswith(BOOK) and path.endswith(".vcf"):
            return self._write(request, path[len(BOOK) : -len(".vcf")])
        if host == PARTITION and request.method == "PROPFIND" and path.startswith(BOOK) and path.endswith(".vcf"):
            name = path[len(BOOK) : -len(".vcf")]
            if name not in self.cards:
                return httpx.Response(404)
            return _multistatus([_props(path, {q(DAV, "getetag"): _text(self.cards[name][1])})])
        if host == PHOTO_HOST and request.method == "GET":
            image = self.photos.get(path)
            return httpx.Response(200, content=image, headers={"Content-Type": "image/jpeg"}) if image is not None else httpx.Response(404)
        if host == PARTITION and request.method == "REPORT" and path == BOOK and body is not None:
            if body.tag == q(DAV, "sync-collection"):
                return self._sync(body)
            if body.tag == q(CARD, "addressbook-multiget"):
                return self._multiget(body)
        return httpx.Response(404)

    def _write(self, request: httpx.Request, name: str) -> httpx.Response:
        from urllib.parse import unquote

        name = unquote(name)
        current = self.cards.get(name)
        if request.headers.get("if-none-match") == "*" and current is not None:
            return httpx.Response(412)
        if_match = request.headers.get("if-match")
        if if_match and (current is None or current[1] != if_match):
            return httpx.Response(412)
        if request.method == "DELETE":
            if current is None:
                return httpx.Response(404)
            self.delete(name)
            self.writes.append(("DELETE", name))
            return httpx.Response(204)
        text = request.content.decode()
        if self.rewrite_on_put:
            lines = [line for line in text.split("\r\n") if line and not line.startswith(("PRODID", "REV"))]
            text = "\r\n".join([lines[0], lines[1], "PRODID:-//Apple Inc.//iCloud Web Address Book 2620B33//EN", *lines[2:-1], "REV:2026-12-19T00:00:00Z", lines[-1]]) + "\r\n"
        self.put(name, text)
        self.writes.append((request.method, name))
        return httpx.Response(201 if current is None else 204, headers={"ETag": self.cards[name][1]} if self.etag_on_put else {})

    def _reports(self):
        names = [(CARD, "addressbook-multiget"), (CARD, "addressbook-query")] + ([(DAV, "sync-collection")] if self.supports_sync else [])

        def write(element: ET.Element) -> None:
            for ns, name in names:
                ET.SubElement(ET.SubElement(ET.SubElement(element, q(DAV, "supported-report")), q(DAV, "report")), q(ns, name))

        return write

    def _sync(self, body: ET.Element) -> httpx.Response:
        if not self.supports_sync:
            return httpx.Response(403, content=b'<?xml version="1.0"?><d:error xmlns:d="DAV:"><d:supported-report/></d:error>')
        token = (body.findtext(q(DAV, "sync-token")) or "").strip()
        since = 0
        if token:
            since = int(token.rsplit("S=", 1)[-1]) if "S=" in token else -1
            if since < 0 or since <= self.token_floor or since > self.now:
                return httpx.Response(403, content=b'<?xml version="1.0"?><d:error xmlns:d="DAV:"><d:valid-sync-token/></d:error>')
        changes = sorted([(seq, name, False) for name, (_, _, seq) in self.cards.items() if seq > since] + ([(seq, name, True) for name, seq in self.deleted.items() if seq > since] if since else []))
        page, more = changes[: self.page_size], len(changes) > self.page_size
        responses = []
        for _, name, gone in page:
            href = f"{BOOK}{name}.vcf"
            responses.append(_status(href, 404) if gone else _props(href, {q(DAV, "getetag"): _text(self.cards[name][1])}))
        if more:
            responses.append(_status(BOOK, 507))
        upto = page[-1][0] if more else self.now
        return _multistatus(responses, sync_token=self.token(upto))

    def _multiget(self, body: ET.Element) -> httpx.Response:
        responses = []
        for href in body.findall(q(DAV, "href")):
            name = (href.text or "").rsplit("/", 1)[-1].removesuffix(".vcf")
            if name in self.cards:
                vcard, etag, _ = self.cards[name]
                responses.append(_props(href.text, {q(DAV, "getetag"): _text(etag), q(CARD, "address-data"): _text(vcard)}))
            else:
                responses.append(_status(href.text, 404))
        return _multistatus(responses)


def _text(value: str):
    def write(element: ET.Element) -> None:
        element.text = value

    return write


def _href(value: str):
    def write(element: ET.Element) -> None:
        ET.SubElement(element, q(DAV, "href")).text = value

    return write


def _types(*names: str):
    def write(element: ET.Element) -> None:
        for name in names:
            ET.SubElement(element, name)

    return write


def _props(href: str, props: dict) -> ET.Element:
    response = ET.Element(q(DAV, "response"))
    ET.SubElement(response, q(DAV, "href")).text = href
    propstat = ET.SubElement(response, q(DAV, "propstat"))
    prop = ET.SubElement(propstat, q(DAV, "prop"))
    for name, write in props.items():
        write(ET.SubElement(prop, name))
    ET.SubElement(propstat, q(DAV, "status")).text = "HTTP/1.1 200 OK"
    return response


def _status(href: str, status: int) -> ET.Element:
    response = ET.Element(q(DAV, "response"))
    ET.SubElement(response, q(DAV, "href")).text = href
    ET.SubElement(response, q(DAV, "status")).text = f"HTTP/1.1 {status} {'Not Found' if status == 404 else 'Insufficient Storage'}"
    return response


def _multistatus(responses: list[ET.Element], *, sync_token: str | None = None) -> httpx.Response:
    root = ET.Element(q(DAV, "multistatus"))
    root.extend(responses)
    if sync_token:
        ET.SubElement(root, q(DAV, "sync-token")).text = sync_token
    return httpx.Response(207, content=ET.tostring(root, encoding="utf-8", xml_declaration=True), headers={"Content-Type": "application/xml; charset=utf-8"})
