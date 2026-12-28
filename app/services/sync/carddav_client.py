"""A CardDAV client, for iCloud and any RFC 6352 server.

- Discovery: `current-user-principal` on the start URL (or `/.well-known/carddav`), then the
  principal's `addressbook-home-set`, then the home's address books. iCloud answers on
  contacts.icloud.com and puts the home on a partition host (pNN-contacts.icloud.com).
- Changes: RFC 6578 `sync-collection`, following 507 truncation with the returned token; a
  rejected token raises `InvalidSyncToken` so the caller can do a full sync.
- Fallback for servers without sync-collection: a Depth 1 PROPFIND of every href and ETag.
- Cards: `addressbook-multiget` in batches.
- Writes: `PUT` with `If-None-Match: *` to create, `PUT` with `If-Match` to update,
  `DELETE` with `If-Match`. A 412 raises `PreconditionFailed`, a 404 `NotFound`. When the server
  doesn't return an ETag (it may rewrite the card), the new one is read with a PROPFIND.

Requests retry 429 / 503 with `Retry-After`. Client XML is built with ElementTree; responses are
parsed with defusedxml.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

import httpx
from defusedxml.ElementTree import fromstring

from app.services.sync.graph import _retry_after

logger = logging.getLogger("weaver.carddav_client")

DAV, CARD, CS = "DAV:", "urn:ietf:params:xml:ns:carddav", "http://calendarserver.org/ns/"
XML = {"Content-Type": "application/xml; charset=utf-8"}
MULTIGET_BATCH = 50


def q(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


class CardDAVError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class AuthenticationFailed(CardDAVError):
    pass


class InvalidSyncToken(CardDAVError):
    pass


class SyncNotSupported(CardDAVError):
    pass


class PreconditionFailed(CardDAVError):
    """412: the card changed (or, for a create, already exists) since the ETag Weaver sent."""


class NotFound(CardDAVError):
    pass


@dataclass(slots=True)
class AddressBook:
    url: str
    display_name: str | None
    supports_sync: bool
    versions: tuple[str, ...] = ()  # vCard versions from supported-address-data; empty: not advertised (3.0, RFC 6352)


@dataclass(slots=True)
class Changes:
    changed: dict[str, str | None]  # absolute href -> etag
    removed: list[str]
    token: str | None


BOOK_PROPS = [q(DAV, "resourcetype"), q(DAV, "displayname"), q(DAV, "supported-report-set"), q(CARD, "supported-address-data")]


def _book(href: str, props: dict[str, ET.Element]) -> AddressBook | None:
    kind = props.get(q(DAV, "resourcetype"))
    if kind is None or kind.find(q(CARD, "addressbook")) is None:
        return None
    reports = props.get(q(DAV, "supported-report-set"))
    supports_sync = reports is None or reports.find(f".//{q(DAV, 'sync-collection')}") is not None
    data = props.get(q(CARD, "supported-address-data"))
    versions = tuple(sorted({t.get("version") for t in data.iter(q(CARD, "address-data-type")) if t.get("version")})) if data is not None else ()
    name = props[q(DAV, "displayname")].text if q(DAV, "displayname") in props else None
    return AddressBook(url=href, display_name=name, supports_sync=supports_sync, versions=versions)


class CardDAVClient:
    def __init__(self, start_url: str, username: str, password: str, *, transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep, max_retries: int = 4, user_agent: str = "Weaver/1 (CardDAV sync)") -> None:
        self.start_url = start_url if start_url.endswith("/") else start_url + "/"
        self._http = httpx.Client(transport=transport, auth=(username, password), timeout=60, follow_redirects=True, headers={"User-Agent": user_agent})
        self.sleep = sleep
        self.max_retries = max_retries

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> CardDAVClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # ------------------------------------------------------------------ HTTP

    def request(self, method: str, url: str, body: bytes | None = None, *, depth: str | None = None, headers: dict[str, str] | None = None) -> httpx.Response:
        headers = {**(dict(XML) if body else {}), **(headers or {})}
        if depth is not None:
            headers["Depth"] = depth
        attempt = 0
        while True:
            response = self._http.request(method, url, content=body, headers=headers)
            logger.info("carddav %s %s -> %d", method, urlsplit(url).path, response.status_code)
            if response.status_code in (429, 503) and attempt < self.max_retries:
                self.sleep(min(120.0, _retry_after(response) or 2.0 ** attempt))
                attempt += 1
                continue
            if response.status_code == 401:
                raise AuthenticationFailed(f"{urlsplit(url).netloc} refused the username or password (for iCloud, use an app-specific password)", 401)
            return response

    def _multistatus(self, method: str, url: str, body: bytes, depth: str) -> tuple[str, list[ET.Element], ET.Element]:
        response = self.request(method, url, body, depth=depth)
        if response.status_code != 207:
            raise CardDAVError(f"{method} {urlsplit(url).path} answered {response.status_code}", response.status_code)
        root = fromstring(response.content)
        return str(response.url), root.findall(q(DAV, "response")), root

    def propfind(self, url: str, props: Iterable[str], depth: str = "0") -> list[tuple[str, dict[str, ET.Element]]]:
        """(absolute href, {property tag: element}) for each resource, 200 propstats only."""
        root = ET.Element(q(DAV, "propfind"))
        prop = ET.SubElement(root, q(DAV, "prop"))
        for name in props:
            ET.SubElement(prop, name)
        base, responses, _ = self._multistatus("PROPFIND", url, ET.tostring(root), depth)
        result = []
        for response in responses:
            found = {}
            for propstat in response.findall(q(DAV, "propstat")):
                if " 200" in (propstat.findtext(q(DAV, "status")) or ""):
                    prop = propstat.find(q(DAV, "prop"))
                    if prop is not None:
                        found.update({p.tag: p for p in prop})
            result.append((urljoin(base, (response.findtext(q(DAV, "href")) or "").strip()), found))
        return result

    # ------------------------------------------------------------------ discovery

    def discover(self) -> list[AddressBook]:
        principal = self._href_prop(self.start_url, q(DAV, "current-user-principal"))
        if principal is None:
            principal = self._href_prop(urljoin(self.start_url, "/.well-known/carddav"), q(DAV, "current-user-principal"))
        if principal is None:
            raise CardDAVError(f"{self.start_url} didn't name a principal (is it a CardDAV server?)")
        home = self._href_prop(principal, q(CARD, "addressbook-home-set"))
        if home is None:
            raise CardDAVError(f"The principal {principal} has no address book home")
        books = [book for href, props in self.propfind(home, BOOK_PROPS, depth="1") if (book := _book(href, props)) is not None]
        if not books:
            raise CardDAVError(f"No address books under {home}")
        return books

    def book(self, url: str) -> AddressBook:
        """One address book's properties (a configured URL, without discovery)."""
        found = [book for href, props in self.propfind(url, BOOK_PROPS) if (book := _book(href, props)) is not None]
        if not found:
            raise CardDAVError(f"{urlsplit(url).path} isn't an address book")
        return found[0]

    def _href_prop(self, url: str, name: str) -> str | None:
        try:
            [(base, props)] = self.propfind(url, [name])[:1]
        except AuthenticationFailed:
            raise
        except (CardDAVError, ValueError):
            return None
        element = props.get(name)
        href = element.findtext(q(DAV, "href")) if element is not None else None
        return urljoin(base, href.strip()) if href else None

    # ------------------------------------------------------------------ changes

    def sync(self, book_url: str, token: str | None) -> Changes:
        """Every change since `token` (all members when None), following 507 truncation."""
        changes = Changes(changed={}, removed=[], token=token)
        while True:
            root = ET.Element(q(DAV, "sync-collection"))
            ET.SubElement(root, q(DAV, "sync-token")).text = changes.token or ""
            ET.SubElement(root, q(DAV, "sync-level")).text = "1"
            ET.SubElement(ET.SubElement(root, q(DAV, "prop")), q(DAV, "getetag"))
            response = self.request("REPORT", book_url, ET.tostring(root), depth="1")
            if response.status_code in (403, 409) and b"valid-sync-token" in response.content:
                raise InvalidSyncToken("The server no longer knows this sync token", response.status_code)
            if response.status_code in (403, 405, 501) or (response.status_code == 400 and not changes.token):
                raise SyncNotSupported(f"sync-collection isn't supported ({response.status_code})", response.status_code)
            if response.status_code != 207:
                raise CardDAVError(f"sync-collection answered {response.status_code}", response.status_code)
            multistatus = fromstring(response.content)
            base = str(response.url)
            truncated = False
            for item in multistatus.findall(q(DAV, "response")):
                href = urljoin(base, (item.findtext(q(DAV, "href")) or "").strip())
                status = item.findtext(q(DAV, "status")) or ""
                if " 404" in status:
                    changes.changed.pop(href, None)
                    changes.removed.append(href)
                elif " 507" in status:
                    truncated = True
                elif href.rstrip("/") != book_url.rstrip("/"):
                    etag = item.find(f".//{q(DAV, 'getetag')}")
                    changes.changed[href] = etag.text if etag is not None else None
                    if href in changes.removed:
                        changes.removed.remove(href)
            changes.token = multistatus.findtext(q(DAV, "sync-token")) or changes.token
            if not truncated:
                return changes

    def etags(self, book_url: str) -> dict[str, str | None]:
        """Every card in the book and its ETag (for servers without sync-collection)."""
        result = {}
        for href, props in self.propfind(book_url, [q(DAV, "getetag"), q(DAV, "resourcetype")], depth="1"):
            if href.rstrip("/") == book_url.rstrip("/"):
                continue
            kind = props.get(q(DAV, "resourcetype"))
            if kind is not None and kind.find(q(DAV, "collection")) is not None:
                continue
            etag = props.get(q(DAV, "getetag"))
            result[href] = etag.text if etag is not None else None
        return result

    def multiget(self, book_url: str, hrefs: list[str]) -> list[tuple[str, str | None, str]]:
        """(absolute href, etag, vCard text) for each card that still exists."""
        cards = []
        for start in range(0, len(hrefs), MULTIGET_BATCH):
            root = ET.Element(q(CARD, "addressbook-multiget"))
            prop = ET.SubElement(root, q(DAV, "prop"))
            ET.SubElement(prop, q(DAV, "getetag"))
            ET.SubElement(prop, q(CARD, "address-data"))
            for href in hrefs[start : start + MULTIGET_BATCH]:
                ET.SubElement(root, q(DAV, "href")).text = urlsplit(href).path
            base, responses, _ = self._multistatus("REPORT", book_url, ET.tostring(root), "1")
            for item in responses:
                data = item.find(f".//{q(CARD, 'address-data')}")
                if data is None or not (data.text or "").strip():
                    continue
                etag = item.find(f".//{q(DAV, 'getetag')}")
                cards.append((urljoin(base, (item.findtext(q(DAV, "href")) or "").strip()), etag.text if etag is not None else None, data.text))
        return cards

    # ------------------------------------------------------------------ writes

    def put(self, href: str, vcard: str, *, etag: str | None = None, create: bool = False) -> str | None:
        """Write a card; returns its new ETag (None if the server won't say)."""
        headers = {"Content-Type": "text/vcard; charset=utf-8"}
        if create:
            headers["If-None-Match"] = "*"
        elif etag:
            headers["If-Match"] = etag
        response = self.request("PUT", href, vcard.encode(), headers=headers)
        self._raise_for_write("PUT", href, response)
        return response.headers.get("ETag") or self.getetag(href)

    def delete(self, href: str, *, etag: str | None = None) -> None:
        response = self.request("DELETE", href, headers={"If-Match": etag} if etag else None)
        if response.status_code == 404:
            return
        self._raise_for_write("DELETE", href, response)

    def getetag(self, href: str) -> str | None:
        try:
            [(_, props)] = self.propfind(href, [q(DAV, "getetag")])[:1]
        except (CardDAVError, ValueError):
            return None
        element = props.get(q(DAV, "getetag"))
        return element.text if element is not None else None

    def get(self, book_url: str, href: str) -> tuple[str | None, str] | None:
        """(etag, vCard) of one card, or None if it's gone."""
        cards = self.multiget(book_url, [href])
        return (cards[0][1], cards[0][2]) if cards else None

    @staticmethod
    def _raise_for_write(method: str, href: str, response: httpx.Response) -> None:
        if response.status_code == 412:
            raise PreconditionFailed(f"{method} {urlsplit(href).path}: the card changed on the server", 412)
        if response.status_code == 404:
            raise NotFound(f"{method} {urlsplit(href).path}: no such card", 404)
        if response.status_code not in (200, 201, 204):
            raise CardDAVError(f"{method} {urlsplit(href).path} answered {response.status_code}", response.status_code)
