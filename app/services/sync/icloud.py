"""iCloud contacts over CardDAV: pull and push. A connector on the two-way sync engine.

The account (`POST /admin/accounts`, provider `apple`) holds the Apple ID and an app-specific
password, encrypted. A job's `direction` is `import`, `export` or `two_way`; exports need a scope
and write only once the job is turned on, like every connector.

**Import.** Each run asks the address book for changes since the last sync token and fetches only
cards whose ETag changed. A card is keyed by its UID (source `apple_icloud`, whatever its PRODID),
so a card imported earlier from an exported .vcf is updated, not duplicated. Cards deleted in
iCloud are deleted in Weaver (restorable). When iCloud forgets the token, the run starts over with a
full sync and cards that are gone are treated the same way. Servers without sync-collection are
compared by ETag. The job keeps href -> (UID, ETag) in its state, since deletions arrive as bare
hrefs.

**Export.** A card is written whole, as the Apple profile, which replays the
card's unknown `X-*` lines so iCloud-only fields survive a Weaver edit. A create is a `PUT` with
`If-None-Match: *` to `<book>/<UID>.vcf`; an update a `PUT` with `If-Match`; a delete a
`DELETE` with `If-Match`. A 412 re-reads the card and merges it
three ways. The base kept for that merge is the card Weaver sent, not iCloud's rewrite of it, so
iCloud reformatting a card can't start a loop of pushes.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

from app.core.storage import ContactStore
from app.schemas.contact import AccountConfig, Contact, SourceRecord, SyncJob, SyncRun, SyncRunItem
from app.services.exporters.service import ExportService
from app.services.importers.apple_vcard import APPLE_SOURCE, AppleVCardImporter
from app.services.ingest import IngestService, ParsedRecord
from app.services.reviews import ReviewQueueService
from app.services.sync.carddav_client import (
    AddressBook,
    CardDAVClient,
    Changes,
    InvalidSyncToken,
    NotFound,
    PreconditionFailed,
    SyncNotSupported,
)
from app.services.sync.engine import (
    SIGNED_FIELDS,
    Gone,
    Pull,
    RemoteItem,
    SyncEngine,
    content_signature,
    limits_for,
    resolve_scope,
)
from app.services.sync.engine import PreconditionFailed as RemoteChanged
from app.services.sync.icloud_photos import ICloudPhotos, without_icloud_bytes
from app.services.sync.job_types import CardDAVJobConfig, ICloudJobConfig
from app.services.vcard.parser import parse_cards

logger = logging.getLogger("weaver.icloud")
SOURCE_SYSTEM = "icloud_carddav"


class ICloudSyncError(RuntimeError):
    pass


def dialect_for(cfg: Any, versions: tuple[str, ...]) -> str:
    """`apple` (vCard 3.0, Apple labels) or `vcard` (4.0). iCloud jobs are always Apple; a
    `carddav` job uses its `dialect`, or on `auto`: Apple for iCloud's servers, 4.0 when the book
    advertises it in supported-address-data, else 3.0 (Apple's profile is the 3.0 one)."""
    choice = getattr(cfg, "dialect", "apple")
    if choice != "auto":
        return choice
    host = (urlsplit(cfg.server_url).hostname or "").lower()
    if host == "icloud.com" or host.endswith(".icloud.com"):
        return "apple"
    return "vcard" if "4.0" in versions else "apple"


class CardDAVConnector:
    """One CardDAV address book (iCloud by default), as a sync-engine connector."""

    source = APPLE_SOURCE  # of its source records
    run_source = SOURCE_SYSTEM  # of its sync runs (the job type)
    system = "iCloud"
    vcard = True  # cards may come back without Weaver's own lines (see SyncEngine.merge_mirror)

    def __init__(self, service: ICloudSyncService, account: AccountConfig, client: CardDAVClient | None, cfg: ICloudJobConfig, state: dict[str, Any]) -> None:
        self.service = service
        self.account = account
        self.client = client  # None for a preview, which never calls the server
        self.cfg = cfg
        self.where = f"{account.username}'s iCloud contacts"
        same = self.state_matches(state)
        self.book_url: str | None = cfg.addressbook_url or (state.get("book_url") if same else None)
        self.known: dict[str, dict] = dict(state.get("hrefs") or {}) if same else {}
        self._run: dict[str, Any] = {}
        self.dialect: str | None = state.get("dialect") if same else None
        self.photos = ICloudPhotos(service.store, service.importer.media, client)

    def namespace(self) -> dict[str, Any]:
        return {"account_id": self.account.account_id}

    def review_scope(self) -> dict[str, Any]:
        return {"account_id": self.account.account_id}

    def run_config(self) -> dict[str, Any]:
        return {"account_id": self.account.account_id, "book_url": self.book_url, **self._run}

    def state_matches(self, state: dict[str, Any]) -> bool:
        return state.get("account_id") == self.account.account_id and state.get("server_url") == self.cfg.server_url

    def _book(self) -> str:
        if not self.book_url:
            books = self.client.discover()
            self._run["address_books"] = [b.display_name or b.url for b in books]
            self.book_url = books[0].url
            self._run["supports_sync"] = books[0].supports_sync
            self._learn_dialect(books[0])
        return self.book_url

    # ------------------------------------------------------------------ dialect

    def _learn_dialect(self, book: AddressBook | None) -> None:
        self.dialect = dialect_for(self.cfg, book.versions if book else ())
        self._run["dialect"] = self.dialect

    def profile(self) -> str:
        """The vCard flavour to write: `apple` or `vcard` (4.0)."""
        if self.dialect is None:
            book = None
            if self.client is not None and getattr(self.cfg, "dialect", "apple") == "auto":
                try:
                    book = self.client.book(self._book())
                except Exception:  # an unreadable property: fall back on the defaults
                    book = None
            self._learn_dialect(book)
        return self.dialect

    def desired(self, contact: Contact) -> str:
        return self.service.desired(contact, self.profile())

    def _state(self, token: str | None, supports_sync: bool) -> dict[str, Any]:
        return {"account_id": self.account.account_id, "server_url": self.cfg.server_url, "book_url": self.book_url, "supports_sync": supports_sync, "sync_token": token, "hrefs": self.known, "dialect": self.dialect}

    # ------------------------------------------------------------------ CardDAV I/O

    def pull(self, state: dict[str, Any]) -> Pull:
        state = state if self.state_matches(state) else {}
        supports_sync = state.get("supports_sync", True)
        book_url = self._book()
        supports_sync = self._run.get("supports_sync", supports_sync)
        token = state.get("sync_token")
        full = token is None
        if supports_sync:
            try:
                changes = self.client.sync(book_url, token)
            except InvalidSyncToken:
                self._run["token_expired"], full = True, True
                changes = self.client.sync(book_url, None)
            except SyncNotSupported:
                supports_sync = False
        if not supports_sync:  # compare every ETag instead
            listing = self.client.etags(book_url)
            changes = Changes(changed=listing, removed=[h for h in self.known if h not in listing], token=None)
            full = False  # removals are already explicit
        fetch = [href for href, etag in changes.changed.items() if etag is None or self.known.get(href, {}).get("etag") != etag]
        self._run["unchanged"] = len(changes.changed) - len(fetch)
        items: list[RemoteItem] = []
        for href, etag, text in self.client.multiget(book_url, fetch):
            items.append(self._item(href, etag, text))
        removed = set(changes.removed)
        if full:
            removed |= set(self.known) - set(changes.changed)
        for href in sorted(removed):
            entry = self.known.pop(href, None)
            if entry is not None:
                items.append(RemoteItem(record_id=entry["uid"], removed=True, extras={"href": href}))
        return Pull(items=items, state=self._state(changes.token, supports_sync), full=full, cursor_before=token, cursor_after=changes.token, expired=bool(self._run.get("token_expired")), listed_all=False)

    def _item(self, href: str, etag: str | None, text: str) -> RemoteItem:
        try:
            parsed = self._parse_text(text)
        except Exception as exc:  # reported as a failed item by the engine
            return RemoteItem(record_id=href, payload=text, etag=etag, extras={"href": href, "error": exc})
        self.known[href] = {"source": self.source, "uid": parsed.source_record_id, "etag": etag}
        return RemoteItem(record_id=parsed.source_record_id, payload=text, etag=etag, extras={"href": href, "parsed": parsed})

    def _href(self, record: SourceRecord) -> str:
        href = record.metadata.get("href") or next((h for h, e in self.known.items() if e.get("uid") == record.source_record_id), None)
        return href or urljoin(self._book(), quote(record.source_record_id, safe="") + ".vcf")

    def fetch(self, record_id: str) -> RemoteItem | None:
        href = next((h for h, e in self.known.items() if e.get("uid") == record_id), None) or urljoin(self._book(), quote(record_id, safe="") + ".vcf")
        found = self.client.get(self._book(), href)
        return self._item(href, found[0], found[1]) if found else None

    def hydrate(self, item: RemoteItem) -> None:
        pass  # photos are inside the card

    def is_echo(self, record: SourceRecord, item: RemoteItem) -> bool:
        return bool(record.etag) and record.etag == item.etag

    def check_fresh(self, contact: Contact, detail: dict[str, Any]) -> None:
        pass

    def create(self, contact: Contact, detail: dict[str, Any]) -> RemoteItem:
        href = urljoin(self._book(), quote(detail["uid"], safe="") + ".vcf")
        etag = self.client.put(href, detail["card"], create=True)
        return self._written(href, detail["uid"], etag, detail["card"])

    def update(self, record: SourceRecord, detail: dict[str, Any]) -> RemoteItem:
        href = self._href(record)
        try:
            etag = self.client.put(href, detail["card"], etag=record.etag)
        except PreconditionFailed as exc:
            raise RemoteChanged(str(exc)) from exc
        except NotFound as exc:
            raise Gone(str(exc)) from exc
        return self._written(href, record.source_record_id, etag, detail["card"])

    def _written(self, href: str, uid: str, etag: str | None, card: str) -> RemoteItem:
        self.known[href] = {"source": self.source, "uid": uid, "etag": etag}
        # The base is the card as sent: iCloud's rewrite of it (PRODID, REV, …) is never mistaken
        # for a change, and the next pull skips it by ETag.
        return RemoteItem(record_id=uid, payload=card, etag=etag, metadata={"href": href})

    def delete(self, record: SourceRecord) -> None:
        href = self._href(record)
        self.client.delete(href, etag=record.etag)
        self.known.pop(href, None)

    def raw(self, item: RemoteItem) -> str:
        return item.payload

    # ------------------------------------------------------------------ mapping

    def _parse_text(self, text: str) -> ParsedRecord:
        [card] = parse_cards(text)[:1]
        parsed = self.service.importer.parse_card(card, label=f"{self.system} {self.account.username}", source=self.source)
        self.photos.hydrate(parsed.fragment)  # iCloud photos are URLs that need this account's login
        return parsed

    def parse(self, item: RemoteItem, *, cursor: str | None = None) -> ParsedRecord:
        if "error" in item.extras:
            raise item.extras["error"]
        parsed = item.extras.get("parsed") or self._parse_text(item.payload)
        parsed.record.etag = item.etag
        parsed.record.metadata.update(href=item.extras.get("href"), account_id=self.account.account_id)
        return parsed

    def parse_record(self, record: SourceRecord) -> Contact:
        return self._parse_text(record.raw_payload).fragment

    def project(self, contact: Contact) -> Contact:
        return self._parse_text(self.desired(contact)).fragment

    def prepare_owned(self, parsed: ParsedRecord, item: RemoteItem) -> None:
        pass

    def merge_extras(self, contact: Contact, record: SourceRecord, item: RemoteItem, metadata: dict[str, Any], now: datetime) -> bool:
        """Photos live in the card: take iCloud's photo if only iCloud changed it."""
        new = self.parse(item).fragment
        key = lambda c: next((p.value for p in c.photos if p.value), None)  # noqa: E731
        base, incoming, mine = key(self.parse_record(record)), key(new), key(self.project(contact))
        if incoming == base or incoming == mine or mine != base:
            return False
        contact.photos = [*new.photos[:1], *contact.photos[1:]] if incoming else contact.photos[1:]
        return True

    def plan_create(self, contact: Contact) -> dict[str, Any]:
        card = self.desired(contact)
        return {"card": card, "uid": self._parse_text(card).source_record_id}

    def plan_update(self, contact: Contact, record: SourceRecord) -> dict[str, Any] | None:
        card = self.desired(contact)
        base, desired = self.parse_record(record), self._parse_text(card).fragment
        if content_signature(desired) == content_signature(base):
            # The same contact, but Apple shows a middle name kept in N: move it beside the name.
            if not (_middle_in_name(record.raw_payload) and not _middle_in_name(card)):
                return None
            return {"card": card, "etag": record.etag, "fields": ["name.middle"]}
        return {"card": card, "etag": record.etag, "fields": _changed_fields(base, desired)}


def _middle_in_name(text: str) -> bool:
    """Does the card's N have a middle name?"""
    names = [p.components() for card in parse_cards(text)[:1] for p in card.properties if p.name == "N"]
    return any(len(parts) > 2 and parts[2].strip() for parts in names)


class GenericCardDAVConnector(CardDAVConnector):
    """Any CardDAV server's address book: its own source and job type, a dialect per server."""

    source = "carddav"
    run_source = "carddav"
    system = "CardDAV"

    def __init__(self, service: ICloudSyncService, account: AccountConfig, client: CardDAVClient | None, cfg: CardDAVJobConfig, state: dict[str, Any]) -> None:
        super().__init__(service, account, client, cfg, state)
        self.where = f"{account.username} on {urlsplit(cfg.server_url).hostname or cfg.server_url}"


class ICloudSyncService:
    run_source = SOURCE_SYSTEM
    config_model: type = ICloudJobConfig
    provider = "apple"
    connector_cls: type[CardDAVConnector] = CardDAVConnector
    missing_account = "No Apple account {account_id!r}; add one with POST /admin/accounts (provider apple, your Apple ID, an app-specific password)"
    missing_password = "The Apple account {username} has no password; set an app-specific password from appleid.apple.com"

    def __init__(self, store: ContactStore, importer: AppleVCardImporter, ingest: IngestService, reveal, *, exporter: ExportService | None = None, reviews: ReviewQueueService | None = None, engine: SyncEngine | None = None) -> None:
        self.store = store
        self.importer = importer
        self.ingest = ingest
        self.exporter = exporter or ExportService()
        self.engine = engine or SyncEngine(store, ingest, reviews or ingest.reviews)
        self._reveal = reveal  # AuthService.reveal_secret
        self.transport = None  # tests: an httpx transport (a fake iCloud)
        self.sleep = None

    def account(self, account_id: str) -> tuple[AccountConfig, str]:
        account = self.store.get_account(account_id)
        if account is None or account.provider != self.provider:
            raise ICloudSyncError(self.missing_account.format(account_id=account_id))
        password = self._reveal(account)
        if not password:
            raise ICloudSyncError(self.missing_password.format(username=account.username))
        return account, password

    def client(self, cfg: ICloudJobConfig, account: AccountConfig, password: str) -> CardDAVClient:
        kwargs = {"sleep": self.sleep} if self.sleep else {}
        return CardDAVClient(cfg.server_url, account.username, password, transport=self.transport, **kwargs)

    def run_job(self, job: SyncJob, cfg: ICloudJobConfig) -> list[SyncRun]:
        account, password = self.account(cfg.account_id)
        runs: list[SyncRun] = []
        with self.client(cfg, account, password) as client:
            connector = self.connector_cls(self, account, client, cfg, job.state)
            if job.direction in ("import", "two_way"):
                runs.append(self.engine.run_import(job, connector, limits_for(cfg)))
                filled = connector.photos.backfill()
                if filled:
                    runs[-1].config["photos_fetched"] = filled
                    self.store.upsert_sync_run(runs[-1])
            if job.direction in ("export", "two_way"):
                extra = {"scope": {"tag": cfg.tag, "address_book": cfg.address_book, "all_contacts": cfg.all_contacts}}
                runs.append(self.engine.run_export(job, connector, self._scope(cfg), apply=cfg.apply, limits=limits_for(cfg), run_config=extra))
                job.state = {**job.state, **connector._state(job.state.get("sync_token"), job.state.get("supports_sync", True))}
        return runs

    def preview(self, job: SyncJob, cfg: ICloudJobConfig) -> list[SyncRunItem]:
        """What the job's next export would do: no CardDAV calls, no reviews, nothing saved."""
        account = self.store.get_account(cfg.account_id)
        if account is None:
            raise ICloudSyncError(self.missing_account.format(account_id=cfg.account_id))
        connector = self.connector_cls(self, account, None, cfg, job.state)
        run = SyncRun(source_system=self.run_source, direction="export", started_at=self.engine.clock(), status="running", config={"preview": True})
        items, _ = self.engine.plan(run, job, connector, self._scope(cfg), limits_for(cfg), preview=True)
        return items

    def _scope(self, cfg: ICloudJobConfig):
        try:
            return resolve_scope(self.store, cfg)
        except ValueError as exc:
            raise ICloudSyncError(str(exc)) from exc

    def desired(self, contact: Contact, profile: str = "apple") -> str:
        return self.exporter.export_contact(without_icloud_bytes(contact), profile)  # type: ignore[return-value]


class CardDAVSyncService(ICloudSyncService):
    """Two-way sync with any CardDAV server, on the same engine and connector as iCloud.
    The account is a `carddav` one: the server login and an app password, encrypted."""

    run_source = "carddav"
    config_model = CardDAVJobConfig
    provider = "carddav"
    connector_cls = GenericCardDAVConnector
    missing_account = "No CardDAV account {account_id!r}; add one with POST /admin/accounts (provider carddav, the login, an app password)"
    missing_password = "The CardDAV account {username} has no password; set the server's app password"

    def discover(self, account_id: str, server_url: str) -> list[AddressBook]:
        """The account's address books on `server_url`, for choosing one."""
        account, password = self.account(account_id)
        with CardDAVClient(server_url, account.username, password, transport=self.transport) as client:
            return client.discover()


def _changed_fields(before: Contact, after: Contact) -> list[str]:
    """The fields an update changes, for the preview."""
    return [name for name in SIGNED_FIELDS if content_signature(before, (name,)) != content_signature(after, (name,))]
