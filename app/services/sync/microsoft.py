"""Two-way sync with an Exchange mailbox over Microsoft Graph, on the two-way sync engine.

**Import** reads `contacts/delta` and keeps the `deltaLink` in the job's state, so each run
fetches only changes. The first run, and any run after Graph expires the token (410), is a full
sync; a record of this mailbox folder missing from a full sync counts as deleted in Outlook, like
an `@removed` entry. Photos come from `photo/$value`.

A Graph record is either:

- **owned**: imported from Outlook and never written by Weaver. Re-imports use the ingest rule (the
  record's own values are replaced; values owned by others raise conflicts).
- a **mirror**: Weaver has written to it (created it, or pushed changes). Its values are Weaver's
  projected out, so a re-import is a three-way diff against the last payload Weaver saw: a field
  Outlook changed is taken if Weaver hasn't changed it since, and is a conflict if both changed.
  List items (emails, phones, …) and categories are added and removed one by one.

**Export** plans, per contact in the job's scope, a `create` (POST), an `update`
(PATCH with only the changed properties and `If-Match`), and a photo upload. The plan is
written only once the job is turned on (`apply` in its config). Writes refresh the record's base payload and changeKey, so the next delta skips
Weaver's own changes. Exchange may restamp a contact (new changeKey, same content) later on;
that is read again but isn't counted as a change by the circuit breaker. A 412 re-reads the item and merges Outlook's change (a conflict if
both sides changed); the push is retried on the next run, never forced.

**Deletes**: the Outlook items of a contact deleted in Weaver, and the extra copies a merge
leaves, are deleted; a contact that was only untagged gets a `downstream_delete` review first.

The mirror logic itself (three-way merge, plan / apply, fan-out, storm protection) is the
connector-agnostic engine in `app/services/sync/engine.py`. `GraphConnector` is its
Microsoft side: Graph I/O, the Graph JSON mapping, and photos (a separate Graph endpoint).
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import time
from datetime import UTC, datetime
from typing import Any

from PIL import Image

from app.core.config import Settings
from app.core.storage import ContactStore
from app.schemas.contact import AccountConfig, Contact, Photo, Provenance, SourceRecord, SyncJob, SyncRun, SyncRunItem
from app.services.conflicts import ConflictService
from app.services.exporters.service import ExportService
from app.services.importers.microsoft_graph import SOURCE, MicrosoftGraphImporter
from app.services.ingest import ParsedRecord
from app.services.media import MediaService
from app.services.microsoft_auth import MicrosoftAuthService
from app.services.reviews import ReviewQueueService
from app.services.sync.engine import Gone, Limits, Pull, RemoteItem, Scope, Stale, SyncEngine
from app.services.sync.engine import PreconditionFailed as RemoteChanged
from app.services.sync.graph import GraphClient, NotFound, PreconditionFailed, SyncStateGone
from app.services.sync.graph_fake import FakeGraph
from app.services.sync.job_types import MicrosoftJobConfig

# Properties that have to be sent explicitly to clear them in Graph (absent means "leave it").
CLEARED = {"homeAddress": {}, "businessAddress": {}, "otherAddress": {}, "birthday": None, "spouseName": None, "manager": None, "assistantName": None}
# Graph's delta feed cuts `personalNotes` off at 255 characters without saying so. Anything near that is
# read again on its own, or the cut would be merged as if someone had shortened the notes in Outlook.
DELTA_NOTES_LIMIT = 250
READ_ONLY = {"id", "changeKey", "@odata.etag", "@odata.context", "parentFolderId", "createdDateTime", "lastModifiedDateTime", "singleValueExtendedProperties"}


class MicrosoftSyncError(RuntimeError):
    pass


class GraphConnector:
    """One mailbox contact folder, as a sync-engine connector."""

    source = SOURCE
    system = "Outlook"

    def __init__(self, service: MicrosoftSyncService, account: AccountConfig, client: GraphClient | None, folder_id: str | None) -> None:
        self.service = service
        self.account = account
        self.client = client  # None for a preview, which never calls Graph
        self.folder_id = folder_id
        self.folder = folder_id or "default"
        self.where = f"{account.username}'s Outlook"
        self._photo_to_push: bytes | None = None

    def namespace(self) -> dict[str, Any]:
        return {"account_id": self.account.account_id, "folder": self.folder}

    def review_scope(self) -> dict[str, Any]:
        return {"account_id": self.account.account_id}

    def run_config(self) -> dict[str, Any]:
        return {"account_id": self.account.account_id, "folder": self.folder}

    def state_matches(self, state: dict[str, Any]) -> bool:
        return state.get("folder") == self.folder and state.get("account_id") == self.account.account_id

    # ------------------------------------------------------------------ Graph I/O

    def pull(self, state: dict[str, Any]) -> Pull:
        start = f"{_base(self.folder_id)}/contacts/delta"
        link = state.get("delta_link")
        expired = False
        try:
            payloads, new_link = self.client.delta(link or start)
        except SyncStateGone:
            expired = True
            payloads, new_link = self.client.delta(start)
        items = [self._whole(_item(p, removed="@removed" in p)) for p in payloads if p.get("id")]
        return Pull(items=items, state={"delta_link": new_link, "folder": self.folder, "account_id": self.account.account_id}, full=link is None or expired, cursor_before=link, cursor_after=new_link, expired=expired)

    def _whole(self, item: RemoteItem) -> RemoteItem:
        """The item with its full notes, which the delta feed may have cut off."""
        if item.removed or len((item.payload.get("personalNotes") or "").encode("utf-16-le")) // 2 < DELTA_NOTES_LIMIT:
            return item
        return self.fetch(item.record_id) or RemoteItem(record_id=item.record_id, payload=item.payload, removed=True)  # deleted since the feed was read

    def fetch(self, record_id: str) -> RemoteItem | None:
        try:
            return _item(self.client.request("GET", f"/me/contacts/{record_id}").json())
        except NotFound:
            return None

    def hydrate(self, item: RemoteItem) -> None:
        if "photo" not in item.extras:
            item.extras["photo"] = self.client.get_bytes(f"/me/contacts/{item.record_id}/photo/$value")

    def is_echo(self, record: SourceRecord, item: RemoteItem) -> bool:
        return bool(record.change_key) and record.change_key == item.change_key  # our own write coming back

    def same_content(self, record: SourceRecord, item: RemoteItem) -> bool:
        """Whether the item says exactly what Weaver last saw, photo included. Exchange gives a contact a
        new changeKey by itself some time after a write, so a new changeKey alone isn't an edit."""
        if _content(json.loads(record.raw_payload or "{}")) != _content(item.payload):
            return False
        self.hydrate(item)
        photo = item.extras["photo"]
        return (_sha(photo) if photo else None) == record.metadata.get("graph_photo_sha")

    def check_fresh(self, contact: Contact, detail: dict[str, Any]) -> None:
        self._photo_to_push = None
        if detail.get("photo_sha"):
            photo = self.service.desired_photo(contact)
            if photo is not None and _sha(photo) != detail["photo_sha"]:
                raise Stale("photo changed since the plan")
            self._photo_to_push = photo

    def create(self, contact: Contact, detail: dict[str, Any]) -> RemoteItem:
        payload = self.client.request("POST", f"{_base(self.folder_id)}/contacts", json=detail["body"]).json()
        return self._after_write(payload)

    def update(self, record: SourceRecord, detail: dict[str, Any]) -> RemoteItem:
        headers = {"If-Match": record.etag} if record.etag else {}
        try:
            payload = self.client.request("PATCH", f"/me/contacts/{record.source_record_id}", json=detail["body"], headers=headers).json()
        except PreconditionFailed as exc:
            raise RemoteChanged(str(exc)) from exc
        except NotFound as exc:
            raise Gone(str(exc)) from exc
        return self._after_write(payload)

    def _after_write(self, payload: dict) -> RemoteItem:
        metadata: dict[str, Any] = {}
        photo, self._photo_to_push = self._photo_to_push, None
        if photo is not None:
            self.client.request("PUT", f"/me/contacts/{payload['id']}/photo/$value", content=photo, headers={"Content-Type": "image/jpeg"})
            payload = self.client.get(f"/me/contacts/{payload['id']}")  # the photo changed the changeKey
            metadata["photo_sha"] = _sha(photo)
            metadata["graph_photo_sha"] = _sha(self.client.get_bytes(f"/me/contacts/{payload['id']}/photo/$value") or b"")
        item = _item(payload)
        item.metadata = metadata
        return item

    def delete(self, record: SourceRecord) -> None:
        try:
            self.client.request("DELETE", f"/me/contacts/{record.source_record_id}")
        except NotFound:
            pass

    def raw(self, item: RemoteItem) -> str:
        return json.dumps(item.payload, sort_keys=True, ensure_ascii=False)

    # ------------------------------------------------------------------ mapping

    def parse(self, item: RemoteItem, *, cursor: str | None = None) -> ParsedRecord:
        return self.service.importer.parse_contact(item.payload, cursor=cursor)

    def parse_record(self, record: SourceRecord) -> Contact:
        return self.service.importer.parse_contact({**json.loads(record.raw_payload), "id": record.source_record_id}).fragment

    def project(self, contact: Contact) -> Contact:
        return self.service.importer.parse_contact({**self.service.desired(contact), "id": "weaver"}).fragment

    def prepare_owned(self, parsed: ParsedRecord, item: RemoteItem) -> None:
        photo = item.extras.get("photo")
        if photo:
            parsed.record.metadata["graph_photo_sha"] = _sha(photo)
            built = self.service.photo(photo, Provenance(source=SOURCE, source_record_id=item.record_id, source_field="photo", imported_at=parsed.record.imported_at))
            if built:
                parsed.fragment.photos = [built]

    def merge_extras(self, contact: Contact, record: SourceRecord, item: RemoteItem, metadata: dict[str, Any], now: datetime) -> bool:
        photo = item.extras.get("photo")
        if photo is None or _sha(photo) == record.metadata.get("graph_photo_sha"):
            return False
        built = self.service.photo(photo, Provenance(source=SOURCE, source_record_id=item.record_id, source_field="photo", imported_at=now))
        if not built:
            return False
        contact.photos = [built, *contact.photos[1:]]
        metadata["graph_photo_sha"] = _sha(photo)
        metadata["photo_sha"] = _sha(_exchange_bytes(built))  # so the export doesn't push it straight back
        return True

    def plan_create(self, contact: Contact) -> dict[str, Any]:
        photo = self.service.desired_photo(contact)
        return {"body": self.service.desired(contact), "photo_sha": _sha(photo) if photo else None}

    def plan_update(self, contact: Contact, record: SourceRecord) -> dict[str, Any] | None:
        desired = self.service.desired(contact)
        body = _diff(json.loads(record.raw_payload), desired)
        if not record.metadata.get("mirror"):
            body["singleValueExtendedProperties"] = desired["singleValueExtendedProperties"]
        photo = self.service.desired_photo(contact)
        photo_sha = _sha(photo) if photo else None
        push_photo = photo_sha is not None and photo_sha != record.metadata.get("photo_sha")
        if not body and not push_photo:
            return None
        return {"body": body, "etag": record.etag, "photo_sha": photo_sha if push_photo else None}


class MicrosoftSyncService:
    def __init__(self, store: ContactStore, importer: MicrosoftGraphImporter, exporter: ExportService, conflicts: ConflictService, media: MediaService, reviews: ReviewQueueService, auth: MicrosoftAuthService, settings: Settings, engine: SyncEngine | None = None) -> None:
        self.store = store
        self.importer = importer
        self.exporter = exporter
        self.conflicts = conflicts
        self.media = media
        self.reviews = reviews
        self.auth = auth
        self.settings = settings
        self.engine = engine or SyncEngine(store, importer.ingest, reviews)
        self.transport = None  # tests: an httpx transport for live-mode clients
        self.fakes: dict[str, FakeGraph] = {}  # account_id -> mailbox, when graph_transport == "fake"
        self.sleep = time.sleep

    # ------------------------------------------------------------------ entry points

    def account(self, account_id: str) -> AccountConfig:
        account = self.store.get_account(account_id)
        if account is None or account.provider != "microsoft":
            raise MicrosoftSyncError(f"No Microsoft account {account_id!r}; connect one at /integrations/microsoft/connect")
        return account

    def client(self, account: AccountConfig) -> GraphClient:
        if self.settings.graph_transport == "fake":
            fake = self.fakes.setdefault(account.account_id, FakeGraph())
            return GraphClient(lambda _force: "fake-token", transport=fake.transport, sleep=self.sleep)
        return GraphClient(lambda force: self.auth.access_token(account, force=force), transport=self.transport, sleep=self.sleep)

    def connector(self, account: AccountConfig, client: GraphClient | None, folder_id: str | None) -> GraphConnector:
        return GraphConnector(self, account, client, folder_id)

    def scope(self, cfg: MicrosoftJobConfig) -> Scope:
        return Scope(all_contacts=cfg.all_contacts, tag=self._scope_tag(cfg))

    @staticmethod
    def limits(cfg: MicrosoftJobConfig) -> Limits:
        return Limits(max_writes=cfg.max_writes, max_change_percent=cfg.max_change_percent)

    def run_job(self, job: SyncJob, cfg: MicrosoftJobConfig) -> list[SyncRun]:
        account = self.account(cfg.account_id)
        runs: list[SyncRun] = []
        with self.client(account) as client:
            connector = self.connector(account, client, cfg.folder_id)
            if job.direction in ("import", "two_way"):
                runs.append(self.engine.run_import(job, connector, self.limits(cfg)))
            if job.direction in ("export", "two_way"):
                extra = {"folder_id": cfg.folder_id, "scope": {"tag": cfg.tag, "address_book": cfg.address_book, "all_contacts": cfg.all_contacts}}
                runs.append(self.engine.run_export(job, connector, self.scope(cfg), apply=cfg.apply, limits=self.limits(cfg), run_config=extra))
        return runs

    def preview(self, job: SyncJob, cfg: MicrosoftJobConfig) -> list[SyncRunItem]:
        """What the job's next export would do: no Graph calls, no reviews opened, nothing saved."""
        connector = self.connector(self.account(cfg.account_id), None, cfg.folder_id)
        run = SyncRun(source_system=SOURCE, direction="export", started_at=datetime.now(UTC), status="running", config={"preview": True})
        items, _ = self.engine.plan(run, job, connector, self.scope(cfg), self.limits(cfg), preview=True)
        return items

    # ------------------------------------------------------------------ helpers

    def _scope_tag(self, cfg: MicrosoftJobConfig) -> str | None:
        if cfg.address_book:
            book = next((b for b in self.store.list_address_books() if b.book_id == cfg.address_book), None)
            if book is None or not book.tag:
                raise MicrosoftSyncError(f"Address book {cfg.address_book!r} doesn't exist or has no tag")
            return book.tag
        return cfg.tag

    def desired(self, contact: Contact) -> dict:
        return self.exporter.export_contact(contact, "microsoft")  # type: ignore[return-value]

    def desired_photo(self, contact: Contact) -> bytes | None:
        photo = next((p for p in contact.photos if p.value), None)
        if photo is None:
            return None
        if not any(a.kind == "exchange_safe" for a in photo.artifacts):
            try:
                photo = self.media.make_exchange_safe(photo)
            except Exception:  # an unreadable image is simply not sent
                return None
        return _exchange_bytes(photo)

    def photo(self, data: bytes, provenance: Provenance) -> Photo | None:
        try:
            with Image.open(io.BytesIO(data)) as image:
                mime = Image.MIME.get(image.format or "", "image/jpeg")
        except Exception:
            return None
        photo = Photo(value=base64.b64encode(data).decode(), size_bytes=len(data), mime_type=mime, provenance=provenance)
        return self.media.make_exchange_safe(photo, provenance=provenance)


# ---------------------------------------------------------------------- module helpers


def _item(payload: dict, *, removed: bool = False) -> RemoteItem:
    return RemoteItem(record_id=payload["id"], payload=payload, removed=removed, change_key=payload.get("changeKey"), etag=payload.get("@odata.etag"))


def _content(payload: dict) -> dict:
    """What a person can edit in a Graph contact: no ids or stamps, and nothing for an empty property."""
    return {k: v for k, v in payload.items() if k not in READ_ONLY and not k.startswith("@") and v not in (None, "", [], {})}


def _base(folder_id: str | None) -> str:
    return f"/me/contactFolders/{folder_id}" if folder_id else "/me"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _exchange_bytes(photo: Photo) -> bytes:
    artifact = next(a for a in photo.artifacts if a.kind == "exchange_safe")
    return base64.b64decode(artifact.value)


def _norm(key: str, value: Any) -> Any:
    if value is None or value == "" or value == [] or value == {}:
        return None
    if key == "emailAddresses":
        return [e.get("address", "").strip().lower() for e in value if e.get("address")] or None
    if key == "birthday":
        return str(value)[:10]
    if key == "categories":
        return sorted(c.casefold() for c in value) or None
    if isinstance(value, dict):
        cleaned = {k: _norm(k, v) for k, v in value.items()}
        return {k: v for k, v in cleaned.items() if v is not None} or None
    if isinstance(value, list):
        return [_norm(key, v) for v in value if _norm(key, v) is not None] or None
    if isinstance(value, str):
        return value.replace("\r\n", "\n").strip() or None
    return value


def _diff(base: dict, desired: dict) -> dict:
    """The properties to PATCH: those whose value differs from what Graph last had."""
    body = {k: v for k, v in desired.items() if k not in READ_ONLY and _norm(k, base.get(k)) != _norm(k, v)}
    for key, empty in CLEARED.items():
        if key not in desired and _norm(key, base.get(key)) is not None:
            body[key] = empty
    return body
