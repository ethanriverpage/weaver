"""CardDAV server: RFC 6352 over RFC 4918 WebDAV, with RFC 6578 sync-collection.

Layout (the tenant slug names the address book home):

    /carddav/                                   root: points clients at the principal
    /carddav/principals/{username}/             principal
    /carddav/addressbooks/{tenant}/             address book home
    /carddav/addressbooks/{tenant}/{book}/      address book ("contacts" = everything, others by tag)
    /carddav/addressbooks/{tenant}/{book}/{contact_id}.vcf

Changes are tracked by the store's global change counter (`contacts.sync_seq`): a sync token is
the counter value, and a contact written after it is either a change (still in the book) or a
deletion (merged, deleted, or no longer carrying the book's tag).

Writes are per device: an app password with `carddav_write` may `PUT` and `DELETE` cards;
every other device stays read-only (403 `need-privileges`, and read-only privileges advertised).

- `PUT` to an existing card (`If-Match` checked against the ETag the device was served, else 412)
  is a three-way merge through the sync engine, with the card as served as the base: what the
  device changed is taken, recorded as source `carddav_client:<credential id>`, and fans out to
  every connector on its next run. `PUT` to a new name (`If-None-Match: *` honoured)
  creates a contact through the import pipeline, with the name as its id so the card stays where the
  device put it; a shared email or phone opens a merge review as usual. The server rewrites the
  card, so no ETag is returned and the device reads it back.
- `DELETE` deletes the contact in Weaver, restorable from Recently deleted, and so from every
  device and, on the next syncs, from every connected address book.
"""

from __future__ import annotations

import hashlib
import re
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal
from urllib.parse import quote, unquote, urlparse
from xml.etree import ElementTree as ET

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError
from defusedxml.ElementTree import fromstring as safe_fromstring

from app.core.config import Settings
from app.core.storage import ContactStore
from app.schemas.contact import AddressBook, Contact
from app.services.auth import Principal
from app.services.exporters.vcard import VCardExporter
from app.services.vcard.parser import Card, parse_cards

if TYPE_CHECKING:
    from app.services.device_writes import DeviceWriter

Profile = Literal["apple", "generic"]
DAV, CARD, CS = "DAV:", "urn:ietf:params:xml:ns:carddav", "http://calendarserver.org/ns/"
for _prefix, _ns in (("d", DAV), ("card", CARD), ("cs", CS)):
    ET.register_namespace(_prefix, _ns)

DEFAULT_BOOK = AddressBook(book_id="contacts", display_name="Weaver Contacts", description="Every contact in Weaver")
VCARD_TYPE = "text/vcard; charset=utf-8"
XML_TYPE = "application/xml; charset=utf-8"
ALLOW = "OPTIONS, GET, HEAD, PROPFIND, REPORT, PUT, DELETE"
DEVICE_SOURCE = "carddav_client"
_CARD_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,127}$")
SYNC_TOKEN = re.compile(r"^urn:x-weaver:sync:(\d+)$")
# Apple's clients (iOS/iPadOS dataaccessd, macOS Contacts / AddressBook) get the vCard 3.0 Apple
# profile; everyone else (DAVx5, Thunderbird, Evolution, vdirsyncer, …) gets vCard 4.0.
_APPLE_AGENTS = ("dataaccessd", "addressbook", "ios/", "macos/", "mac os x", "mac+os+x", "iphone", "ipad", "ios contacts")
MAX_BODY = 1024 * 1024
ADDRESS_DATA = f"{{{CARD}}}address-data"


def q(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


@dataclass(slots=True)
class DavResult:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)


class DavError(Exception):
    def __init__(self, status: int, message: str = "", precondition: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.precondition = precondition


@dataclass(slots=True, frozen=True)
class Resource:
    kind: Literal["root", "principal", "home", "book", "card"]
    href: str
    book: AddressBook | None = None
    contact: Contact | None = None


Writer = Callable[[ET.Element], None]


def device_source(principal: Principal) -> str | None:
    return f"{DEVICE_SOURCE}:{principal.credential_id}" if principal.credential_id else None


class CardDAVService:
    def __init__(self, store: ContactStore, settings: Settings, *, writer: DeviceWriter | None = None) -> None:
        self.store = store
        self.settings = settings
        self.writer = writer  # device writes; None keeps every address book read-only
        self.tenant = settings.weaver_tenant_slug
        self.exporters: dict[str, VCardExporter] = {"apple": VCardExporter("apple"), "generic": VCardExporter("generic")}
        self._cards: OrderedDict[tuple[str, int, str], tuple[bytes, str]] = OrderedDict()

    # ------------------------------------------------------------------ paths and books

    def principal_href(self, principal: Principal) -> str:
        return f"/carddav/principals/{quote(principal.username)}/"

    @property
    def home_href(self) -> str:
        return f"/carddav/addressbooks/{quote(self.tenant)}/"

    def book_href(self, book: AddressBook) -> str:
        return f"{self.home_href}{book.book_id}/"

    def card_href(self, book: AddressBook, contact: Contact) -> str:
        return f"{self.book_href(book)}{quote(contact.contact_id)}.vcf"

    def books(self) -> list[AddressBook]:
        return [DEFAULT_BOOK, *(b for b in self.store.list_address_books() if b.book_id != DEFAULT_BOOK.book_id)]

    def book(self, book_id: str) -> AddressBook | None:
        return next((b for b in self.books() if b.book_id == book_id), None)

    @staticmethod
    def is_member(book: AddressBook, contact: Contact, device: str | None = None) -> bool:
        if contact.retention_state != "active":
            return False
        if device and any(t.source == device and t.weaver_retention_state == "tombstoned" for t in contact.tombstones):
            return False  # this device deleted it before deletes were automatic; its review is still open
        return book.tag is None or book.tag.casefold() in {t.casefold() for t in contact.tags}

    def members(self, book: AddressBook, device: str | None = None) -> list[Contact]:
        return [c for c in self.store.list() if self.is_member(book, c, device)]

    def writable(self, principal: Principal) -> bool:
        if self.writer is None or not principal.credential_id:
            return False
        credential = self.store.get_credential(principal.credential_id)
        return bool(credential and credential.carddav_write)

    def resolve(self, path: str, principal: Principal) -> Resource | None:
        parts = [unquote(p) for p in path.strip("/").split("/") if p]
        if parts and parts[0] == "carddav":
            parts = parts[1:]
        if not parts:
            return Resource("root", "/carddav/")
        if parts[0] == "principals" and len(parts) == 2 and parts[1] == principal.username:
            return Resource("principal", self.principal_href(principal))
        if parts[0] != "addressbooks" or len(parts) < 2 or parts[1] != self.tenant:
            return None
        if len(parts) == 2:
            return Resource("home", self.home_href)
        book = self.book(parts[2])
        if book is None or len(parts) > 4:
            return None
        if len(parts) == 3:
            return Resource("book", self.book_href(book), book=book)
        if not parts[3].endswith(".vcf"):
            return None
        contact = self.store.get(parts[3].removesuffix(".vcf"))
        if contact is None or not self.is_member(book, contact, device_source(principal)):
            return None
        return Resource("card", self.card_href(book, contact), book=book, contact=contact)

    # ------------------------------------------------------------------ profiles and cards

    def detect_profile(self, user_agent: str | None) -> Profile:
        agent = (user_agent or "").lower()
        return "apple" if any(marker in agent for marker in _APPLE_AGENTS) else "generic"

    def profile_for(self, principal: Principal, user_agent: str | None) -> Profile:
        """The device's pinned profile (set on its app password), else detected from the User-Agent."""
        if principal.credential_id:
            credential = self.store.get_credential(principal.credential_id)
            if credential and credential.carddav_profile == "apple":
                return "apple"
            if credential and credential.carddav_profile == "generic":
                return "generic"
        return self.detect_profile(user_agent)

    def card(self, contact: Contact, profile: str) -> tuple[bytes, str]:
        """(body, strong ETag) for a contact in a profile; cached per contact write."""
        key = (contact.contact_id, contact.sync_seq, profile)
        if key in self._cards:
            self._cards.move_to_end(key)
            return self._cards[key]
        body = self.exporters[profile].serialize(contact).encode("utf-8")
        result = (body, f'"{hashlib.sha256(body).hexdigest()[:32]}"')
        self._cards[key] = result
        if len(self._cards) > 20000:
            self._cards.popitem(last=False)
        return result

    # ------------------------------------------------------------------ methods

    def options(self) -> DavResult:
        return DavResult(200, headers={"DAV": "1, 3, addressbook", "Allow": ALLOW})

    def get(self, path: str, principal: Principal, user_agent: str | None, if_none_match: str | None, *, head: bool = False) -> DavResult:
        resource = self.resolve(path, principal)
        if resource is None:
            raise DavError(404, "Not found")
        if resource.kind != "card" or resource.contact is None:
            raise DavError(405, "Only address object resources can be fetched with GET")
        body, etag = self.card(resource.contact, self.profile_for(principal, user_agent))
        if if_none_match and (if_none_match.strip() == "*" or etag in [t.strip() for t in if_none_match.split(",")]):
            return DavResult(304, headers={"ETag": etag})
        return DavResult(200, b"" if head else body, {"ETag": etag, "Content-Type": VCARD_TYPE})

    def propfind(self, path: str, principal: Principal, user_agent: str | None, depth: str | None, body: bytes) -> DavResult:
        resource = self.resolve(path, principal)
        if resource is None:
            raise DavError(404, "Not found")
        mode, requested = _parse_propfind(body)
        profile = self.profile_for(principal, user_agent)
        targets = [resource]
        if (depth or "infinity").strip() != "0":  # Depth: infinity is answered like Depth: 1
            targets += self._children(resource, device_source(principal))
        return _multistatus([self._propstat_response(t, principal, profile, mode, requested) for t in targets])

    def report(self, path: str, principal: Principal, user_agent: str | None, body: bytes) -> DavResult:
        resource = self.resolve(path, principal)
        if resource is None:
            raise DavError(404, "Not found")
        root = _parse_xml(body)
        if resource.kind != "book" or resource.book is None:
            raise DavError(403, "Reports are supported on address books only", precondition=q(DAV, "supported-report"))
        profile = self.profile_for(principal, user_agent)
        if root.tag == q(CARD, "addressbook-multiget"):
            return self._multiget(resource.book, root, principal, profile)
        if root.tag == q(CARD, "addressbook-query"):
            return self._query(resource.book, root, principal, profile)
        if root.tag == q(DAV, "sync-collection"):
            return self._sync(resource.book, root, principal, profile)
        raise DavError(403, f"Unsupported report {root.tag}", precondition=q(DAV, "supported-report"))

    # ------------------------------------------------------------------ PROPFIND

    def _children(self, resource: Resource, device: str | None = None) -> list[Resource]:
        if resource.kind == "home":
            return [Resource("book", self.book_href(b), book=b) for b in self.books()]
        if resource.kind == "book" and resource.book:
            return [Resource("card", self.card_href(resource.book, c), book=resource.book, contact=c) for c in self.members(resource.book, device)]
        return []

    def _propstat_response(self, resource: Resource, principal: Principal, profile: Profile, mode: str, requested: list[ET.Element]) -> ET.Element:
        available = self._properties(resource, principal, profile)
        if mode in ("allprop", "propname"):
            # address-data is only ever sent when asked for by name.
            found: dict[str, Writer | None] = {name: writer for name, writer in available.items() if name != ADDRESS_DATA}
            return _response(resource.href, found, [], names_only=mode == "propname")
        found = {}
        missing: list[str] = []
        for element in requested:
            if element.tag == ADDRESS_DATA and resource.contact is not None:
                version = element.get("version")  # `<card:address-data version="4.0"/>` picks the vCard version
                body, _ = self.card(resource.contact, "apple" if version == "3.0" else "generic" if version == "4.0" else profile)
                found[element.tag] = _text(body.decode("utf-8"))
            elif element.tag in available:
                found[element.tag] = available[element.tag]
            else:
                missing.append(element.tag)
        return _response(resource.href, found, missing)

    def _properties(self, resource: Resource, principal: Principal, profile: Profile) -> dict[str, Writer]:
        """Every property this resource has (address-data is handled separately)."""
        principal_href = self.principal_href(principal)
        props: dict[str, Writer] = {
            q(DAV, "current-user-principal"): _href(principal_href),
            q(DAV, "current-user-privilege-set"): _write_privileges if self.writable(principal) else _privileges,
        }
        if resource.kind == "root":
            props[q(DAV, "resourcetype")] = _types(q(DAV, "collection"))
            props[q(DAV, "displayname")] = _text("Weaver")
        elif resource.kind == "principal":
            props[q(DAV, "resourcetype")] = _types(q(DAV, "principal"))
            props[q(DAV, "displayname")] = _text(principal.username)
            props[q(DAV, "principal-URL")] = _href(principal_href)
            props[q(CARD, "addressbook-home-set")] = _href(self.home_href)
        elif resource.kind == "home":
            props[q(DAV, "resourcetype")] = _types(q(DAV, "collection"))
            props[q(DAV, "displayname")] = _text("Weaver")
            props[q(DAV, "owner")] = _href(principal_href)
        elif resource.kind == "book" and resource.book:
            token = self.store.current_seq()
            book = resource.book
            props.update({
                q(DAV, "resourcetype"): _types(q(DAV, "collection"), q(CARD, "addressbook")),
                q(DAV, "displayname"): _text(book.display_name),
                q(DAV, "owner"): _href(principal_href),
                q(CARD, "addressbook-description"): _text(book.description or (f"Contacts tagged {book.tag}" if book.tag else "")),
                q(CS, "getctag"): _text(str(token)),
                q(DAV, "sync-token"): _text(f"urn:x-weaver:sync:{token}"),
                q(DAV, "supported-report-set"): _supported_reports,
                q(CARD, "supported-address-data"): _address_data_types,
                q(CARD, "max-resource-size"): _text(str(10 * 1024 * 1024)),
            })
        elif resource.kind == "card" and resource.contact:
            body, etag = self.card(resource.contact, profile)
            props.update({
                q(DAV, "resourcetype"): _types(),
                q(DAV, "getetag"): _text(etag),
                q(DAV, "getcontenttype"): _text(VCARD_TYPE),
                q(DAV, "getcontentlength"): _text(str(len(body))),
            })
        return props

    # ------------------------------------------------------------------ writes

    def put(self, path: str, principal: Principal, user_agent: str | None, body: bytes, *, if_match: str | None, if_none_match: str | None, content_type: str | None) -> DavResult:
        book, name, contact = self._write_target(path, principal)
        if content_type and not content_type.lower().startswith(("text/vcard", "text/x-vcard", "text/directory")):
            raise DavError(415, "Cards must be text/vcard", precondition=q(CARD, "supported-address-data"))
        if len(body) > MAX_BODY:
            raise DavError(413, "Card too large", precondition=q(CARD, "max-resource-size"))
        try:
            cards = parse_cards(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise DavError(400, f"Not a vCard: {exc}", precondition=q(CARD, "valid-address-data")) from exc
        if len(cards) != 1:
            raise DavError(400, "A card resource holds exactly one vCard", precondition=q(CARD, "valid-address-data"))
        profile = self.profile_for(principal, user_agent)
        if contact is not None:
            served, etag = self.card(contact, profile)
            if if_none_match and if_none_match.strip() == "*":
                raise DavError(412, "A card already exists here")
            if if_match and etag not in [t.strip() for t in if_match.split(",")] and if_match.strip() != "*":
                raise DavError(412, "The card changed since the device read it")
            self.writer.update(contact, cards[0], served.decode("utf-8"), device_source(principal), principal)
            return DavResult(204)
        if if_match:
            raise DavError(412, "No card here to match")
        if not _CARD_NAME.match(name) or self.store.get(name) is not None:
            raise DavError(409, "Use a new, simple file name for a new card", precondition=q(CARD, "no-uid-conflict"))
        self.writer.create(name, cards[0], device_source(principal), principal, tag=book.tag)
        return DavResult(201, headers={"Location": f"{self.book_href(book)}{quote(name)}.vcf"})

    def delete(self, path: str, principal: Principal, user_agent: str | None, *, if_match: str | None) -> DavResult:
        _, _, contact = self._write_target(path, principal)
        if contact is None:
            raise DavError(404, "Not found")
        _, etag = self.card(contact, self.profile_for(principal, user_agent))
        if if_match and etag not in [t.strip() for t in if_match.split(",")] and if_match.strip() != "*":
            raise DavError(412, "The card changed since the device read it")
        self.writer.delete(contact, device_source(principal), principal)
        return DavResult(204)

    def _write_target(self, path: str, principal: Principal) -> tuple[AddressBook, str, Contact | None]:
        if not self.writable(principal):
            raise DavError(403, "This device can't change contacts; allow writes on its device password in the console", precondition=q(DAV, "need-privileges"))
        parts = [unquote(p) for p in path.strip("/").split("/") if p]
        if parts and parts[0] == "carddav":
            parts = parts[1:]
        if len(parts) != 4 or parts[0] != "addressbooks" or parts[1] != self.tenant or not parts[3].endswith(".vcf"):
            raise DavError(405, "Only cards inside an address book can be written")
        book = self.book(parts[2])
        if book is None:
            raise DavError(409, "No such address book")
        name = parts[3].removesuffix(".vcf")
        resource = self.resolve(path, principal)
        return book, name, resource.contact if resource is not None else None

    # ------------------------------------------------------------------ REPORTs

    def _report_props(self, root: ET.Element) -> list[ET.Element]:
        prop = root.find(q(DAV, "prop"))
        return list(prop) if prop is not None else [ET.Element(q(DAV, "getetag"))]

    def _card_response(self, book: AddressBook, contact: Contact, principal: Principal, profile: Profile, requested: list[ET.Element]) -> ET.Element:
        resource = Resource("card", self.card_href(book, contact), book=book, contact=contact)
        return self._propstat_response(resource, principal, profile, "prop", requested)

    def _multiget(self, book: AddressBook, root: ET.Element, principal: Principal, profile: Profile) -> DavResult:
        requested = self._report_props(root)
        responses = []
        for href_el in root.findall(q(DAV, "href")):
            href = urlparse((href_el.text or "").strip()).path
            target = self.resolve(href, principal)
            if target is None or target.kind != "card" or target.book is None or target.book.book_id != book.book_id or target.contact is None:
                responses.append(_status_response(href, 404))
            else:
                responses.append(self._card_response(book, target.contact, principal, profile, requested))
        return _multistatus(responses)

    def _query(self, book: AddressBook, root: ET.Element, principal: Principal, profile: Profile) -> DavResult:
        requested = self._report_props(root)
        matcher = _compile_filter(root.find(q(CARD, "filter")))
        limit = _int(root.findtext(f"{q(CARD, 'limit')}/{q(CARD, 'nresults')}"))
        responses = []
        for contact in self.members(book, device_source(principal)):
            body, _ = self.card(contact, profile)
            if matcher(body.decode("utf-8")):
                if limit is not None and len(responses) >= limit:
                    responses.append(_status_response(self.book_href(book), 507))
                    break
                responses.append(self._card_response(book, contact, principal, profile, requested))
        return _multistatus(responses)

    def _sync(self, book: AddressBook, root: ET.Element, principal: Principal, profile: Profile) -> DavResult:
        requested = self._report_props(root)
        token_text = (root.findtext(q(DAV, "sync-token")) or "").strip()
        current = self.store.current_seq()  # read before listing: later writes land in the next sync
        limit = _int(root.findtext(f"{q(DAV, 'limit')}/{q(DAV, 'nresults')}"))
        since = 0
        if not token_text:
            changed = sorted(self.members(book, device_source(principal)), key=lambda c: c.sync_seq)  # initial sync: no deletions
        else:
            match = SYNC_TOKEN.match(token_text)
            if not match or int(match[1]) > current or int(match[1]) < self.store.current_seq("contacts_floor"):
                raise DavError(403, "Unknown sync token; do a full sync", precondition=q(DAV, "valid-sync-token"))
            since = int(match[1])
            changed = [c for c in self.store.list_changed_since(since) if c.sync_seq <= current]
        truncated = limit is not None and len(changed) > limit
        if truncated:
            changed = changed[:limit]
            current = changed[-1].sync_seq if changed else since
        responses = []
        for contact in changed:
            if self.is_member(book, contact, device_source(principal)):
                responses.append(self._card_response(book, contact, principal, profile, requested))
            else:
                responses.append(_status_response(self.card_href(book, contact), 404))
        if truncated:
            responses.append(_status_response(self.book_href(book), 507))  # more to fetch with the new token
        return _multistatus(responses, sync_token=f"urn:x-weaver:sync:{current}")


# ---------------------------------------------------------------------- XML helpers


def _int(text: str | None) -> int | None:
    return int(text.strip()) if text and text.strip().isdigit() else None


def _parse_xml(body: bytes) -> ET.Element:
    if len(body) > MAX_BODY:
        raise DavError(413, "Request body too large")
    try:
        return safe_fromstring(body)
    except (ParseError, DefusedXmlException, ValueError) as exc:  # malformed, or DTDs / entities refused
        raise DavError(400, f"Malformed or refused XML: {type(exc).__name__}") from exc


def _parse_propfind(body: bytes) -> tuple[str, list[ET.Element]]:
    if not body.strip():
        return "allprop", []
    root = _parse_xml(body)
    if root.tag != q(DAV, "propfind"):
        raise DavError(400, "Expected a DAV:propfind body")
    if root.find(q(DAV, "propname")) is not None:
        return "propname", []
    prop = root.find(q(DAV, "prop"))
    return ("prop", list(prop)) if prop is not None else ("allprop", [])


def _text(value: str) -> Writer:
    def write(element: ET.Element) -> None:
        element.text = value

    return write


def _href(href: str) -> Writer:
    def write(element: ET.Element) -> None:
        ET.SubElement(element, q(DAV, "href")).text = href

    return write


def _types(*names: str) -> Writer:
    def write(element: ET.Element) -> None:
        for name in names:
            ET.SubElement(element, name)

    return write


def _privileges(element: ET.Element) -> None:
    for name in ("read", "read-current-user-privilege-set"):
        ET.SubElement(ET.SubElement(element, q(DAV, "privilege")), q(DAV, name))


def _write_privileges(element: ET.Element) -> None:
    for name in ("read", "read-current-user-privilege-set", "write", "write-content", "bind", "unbind"):
        ET.SubElement(ET.SubElement(element, q(DAV, "privilege")), q(DAV, name))


def _supported_reports(element: ET.Element) -> None:
    for ns, name in ((CARD, "addressbook-multiget"), (CARD, "addressbook-query"), (DAV, "sync-collection")):
        report = ET.SubElement(ET.SubElement(element, q(DAV, "supported-report")), q(DAV, "report"))
        ET.SubElement(report, q(ns, name))


def _address_data_types(element: ET.Element) -> None:
    for version in ("3.0", "4.0"):
        ET.SubElement(element, q(CARD, "address-data-type"), {"content-type": "text/vcard", "version": version})


def _response(href: str, found: dict[str, Writer | None], missing: Iterable[str], *, names_only: bool = False) -> ET.Element:
    response = ET.Element(q(DAV, "response"))
    ET.SubElement(response, q(DAV, "href")).text = href
    if found:
        propstat = ET.SubElement(response, q(DAV, "propstat"))
        prop = ET.SubElement(propstat, q(DAV, "prop"))
        for name, writer in found.items():
            element = ET.SubElement(prop, name)
            if writer is not None and not names_only:
                writer(element)
        ET.SubElement(propstat, q(DAV, "status")).text = "HTTP/1.1 200 OK"
    missing = list(missing)
    if missing:
        propstat = ET.SubElement(response, q(DAV, "propstat"))
        prop = ET.SubElement(propstat, q(DAV, "prop"))
        for name in missing:
            ET.SubElement(prop, name)
        ET.SubElement(propstat, q(DAV, "status")).text = "HTTP/1.1 404 Not Found"
    return response


_REASONS = {404: "Not Found", 507: "Insufficient Storage"}


def _status_response(href: str, status: int) -> ET.Element:
    response = ET.Element(q(DAV, "response"))
    ET.SubElement(response, q(DAV, "href")).text = href
    ET.SubElement(response, q(DAV, "status")).text = f"HTTP/1.1 {status} {_REASONS.get(status, '')}".rstrip()
    return response


def _multistatus(responses: list[ET.Element], *, sync_token: str | None = None) -> DavResult:
    root = ET.Element(q(DAV, "multistatus"))
    root.extend(responses)
    if sync_token is not None:
        ET.SubElement(root, q(DAV, "sync-token")).text = sync_token
    return DavResult(207, ET.tostring(root, encoding="utf-8", xml_declaration=True), {"Content-Type": XML_TYPE})


def error_body(precondition: str | None, message: str) -> bytes:
    root = ET.Element(q(DAV, "error"))
    if precondition:
        ET.SubElement(root, precondition)
    ET.SubElement(root, q("urn:x-weaver", "message")).text = message
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


# ---------------------------------------------------------------------- addressbook-query filters


def _compile_filter(filter_el: ET.Element | None) -> Callable[[str], bool]:
    """RFC 6352 §10.5 filters, evaluated against the card as served: prop-filter (with
    is-not-defined and text-match: equals / contains / starts-with / ends-with, negate-condition,
    i;unicode-casemap / i;ascii-casemap / i;octet collations), combined with anyof / allof.
    param-filter is not supported and never matches."""
    prop_filters = filter_el.findall(q(CARD, "prop-filter")) if filter_el is not None else []
    if filter_el is None or not prop_filters:
        return lambda _card: True
    test_all = filter_el.get("test", "anyof") == "allof"

    def matches(card_text: str) -> bool:
        [card] = parse_cards(card_text)
        results = (_prop_filter_matches(pf, card) for pf in prop_filters)
        return all(results) if test_all else any(results)

    return matches


def _prop_filter_matches(prop_filter: ET.Element, card: Card) -> bool:
    props = card.all(prop_filter.get("name") or "")
    if prop_filter.find(q(CARD, "is-not-defined")) is not None:
        return not props
    if prop_filter.findall(q(CARD, "param-filter")):
        return False
    text_matches = prop_filter.findall(q(CARD, "text-match"))
    if not text_matches:
        return bool(props)
    values = [p.text for p in props]
    results = (_text_match(tm, values) for tm in text_matches)
    return all(results) if prop_filter.get("test", "anyof") == "allof" else any(results)


def _text_match(element: ET.Element, values: list[str]) -> bool:
    collation = element.get("collation", "i;unicode-casemap")
    fold: Callable[[str], str] = str.casefold if collation == "i;unicode-casemap" else str.lower if collation == "i;ascii-casemap" else str
    needle = fold(element.text or "")
    ops: dict[str, Callable[[str], bool]] = {"equals": lambda v: v == needle, "contains": lambda v: needle in v, "starts-with": lambda v: v.startswith(needle), "ends-with": lambda v: v.endswith(needle)}
    op = ops.get(element.get("match-type", "contains"), ops["contains"])
    hit = any(op(fold(v)) for v in values)
    return not hit if element.get("negate-condition") == "yes" else hit
