"""Google Contacts two-way over the People API, on the two-way sync engine.

An account (`provider: google`) is connected with OAuth (app/services/google_auth.py). A
`google_people` job imports, exports or does both, with the shared two-way config: an export
needs a scope and writes only once the job is turned on.

- **Pull** `people.connections.list` with `requestSyncToken`; later runs send the token and
  get only changes (deleted people included). Google expires an idle token after about 7 days: the
  run then lists everyone again, and linked people who are gone become tombstones with a review.
- **Mapping** `app/services/google_people_mapping.py`. Contact groups are tags (groups are
  created as needed); photos are fetched from the person's photo URL and pushed with
  `updateContactPhoto`.
- **Writes** `updateContact` with the person's `etag`, naming only the changed fields in
  `updatePersonFields` (so fields Weaver doesn't model, like user-defined ones, are left alone).
  An etag mismatch re-reads the person and merges it three ways.
- **Quotas and lag** writes are sequential, 429s back off. Google's sync index lags behind
  writes, so a read right after a write waits a moment, and a listing that still shows a person
  as it was before Weaver's write (an etag Weaver has already replaced) is skipped as an echo.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
from datetime import UTC, datetime
from typing import Any

from PIL import Image

from app.core.config import Settings
from app.core.storage import ContactStore
from app.schemas.contact import AccountConfig, Contact, Photo, Provenance, SourceRecord, SyncJob, SyncRun, SyncRunItem
from app.services.google_auth import GoogleAuthService
from app.services.google_people_mapping import (
    MY_CONTACTS,
    SOURCE,
    SYSTEM_GROUPS,
    WRITTEN_FIELDS,
    comparable,
    parse_person,
    serialize,
)
from app.services.ingest import ParsedRecord
from app.services.media import MediaService
from app.services.sync.engine import Gone, Pull, RemoteItem, Stale, SyncEngine, limits_for, resolve_scope
from app.services.sync.engine import PreconditionFailed as RemoteChanged
from app.services.sync.job_types import GooglePeopleJobConfig
from app.services.sync.people import EtagMismatch, NotFound, PeopleClient, SyncTokenExpired
from app.services.sync.people_fake import FakeGooglePeople

logger = logging.getLogger("weaver.google")
SEEN_ETAGS = 5  # etags Weaver replaced, remembered per person to spot a lagging read


class GoogleSyncError(RuntimeError):
    pass


class GooglePeopleConnector:
    source = SOURCE
    run_source = SOURCE
    system = "Google"

    def __init__(self, service: GooglePeopleService, account: AccountConfig, client: PeopleClient | None, state: dict[str, Any]) -> None:
        self.service = service
        self.account = account
        self.client = client  # None for a preview
        self.where = f"{account.username}'s Google Contacts"
        same = self.state_matches(state)
        self.group_names: dict[str, str] = dict(state.get("groups") or {}) if same else {}  # resourceName -> name (user groups)
        self._groups_loaded = False
        self._photo_to_push: bytes | None = None

    def namespace(self) -> dict[str, Any]:
        return {"account_id": self.account.account_id}

    def review_scope(self) -> dict[str, Any]:
        return {"account_id": self.account.account_id}

    def run_config(self) -> dict[str, Any]:
        return {"account_id": self.account.account_id}

    def state_matches(self, state: dict[str, Any]) -> bool:
        return state.get("account_id") == self.account.account_id

    def state(self, token: str | None) -> dict[str, Any]:
        return {"account_id": self.account.account_id, "sync_token": token, "groups": self.group_names}

    # ------------------------------------------------------------------ groups

    def _load_groups(self) -> None:
        if self._groups_loaded or self.client is None:
            return
        self.group_names = {g["resourceName"]: g["name"] for g in self.client.groups() if g.get("groupType") == "USER_CONTACT_GROUP"}
        self._groups_loaded = True

    def _memberships(self, tags: list[str]) -> list[dict]:
        """Tags as memberships, creating user groups that don't exist yet. myContacts is always kept."""
        self._load_groups()
        by_name = {name.casefold(): resource for resource, name in self.group_names.items()}
        system = {name.casefold(): resource for resource, name in SYSTEM_GROUPS.items()}
        resources = [MY_CONTACTS]
        for tag in tags:
            resource = system.get(tag.casefold()) or by_name.get(tag.casefold())
            if resource is None:
                created = self.client.create_group(tag)
                resource = created["resourceName"]
                self.group_names[resource] = created.get("name") or tag
                by_name[tag.casefold()] = resource
            if resource not in resources:
                resources.append(resource)
        return [{"contactGroupMembership": {"contactGroupResourceName": r}} for r in resources]

    def _body(self, desired: dict, fields: list[str]) -> dict:
        body = {f: desired.get(f) or [] for f in fields if f != "memberships"}
        if "memberships" in fields:
            body["memberships"] = self._memberships(desired.get("_tags") or [])
        return body

    # ------------------------------------------------------------------ People API I/O

    def pull(self, state: dict[str, Any]) -> Pull:
        state = state if self.state_matches(state) else {}
        self._load_groups()
        token = state.get("sync_token")
        expired = False
        try:
            people, new_token = self.client.connections(token)
        except SyncTokenExpired:
            expired = True
            people, new_token = self.client.connections(None)
        items = [_item(p, removed=bool((p.get("metadata") or {}).get("deleted"))) for p in people if p.get("resourceName")]
        return Pull(items=items, state=self.state(new_token), full=token is None or expired, cursor_before=token, cursor_after=new_token, expired=expired)

    def fetch(self, record_id: str) -> RemoteItem | None:
        person = self.client.get(record_id)
        return _item(person) if person else None

    def hydrate(self, item: RemoteItem) -> None:
        url = next((p.get("url") for p in (item.payload or {}).get("photos") or [] if not p.get("default") and p.get("url")), None)
        item.extras["photo"] = self.client.photo_bytes(url) if url else b""

    def is_echo(self, record: SourceRecord, item: RemoteItem) -> bool:
        if not item.etag:
            return False
        return item.etag == record.etag or item.etag in record.metadata.get("seen_etags", [])

    def check_fresh(self, contact: Contact, detail: dict[str, Any]) -> None:
        self._photo_to_push = None
        if detail.get("photo_sha"):
            photo = self.service.desired_photo(contact)
            if photo is not None and _sha(photo) != detail["photo_sha"]:
                raise Stale("photo changed since the plan")
            self._photo_to_push = photo

    def create(self, contact: Contact, detail: dict[str, Any]) -> RemoteItem:
        person = self.client.create(self._body(detail["person"], list(WRITTEN_FIELDS)))
        return self._after_write(person, [])

    def update(self, record: SourceRecord, detail: dict[str, Any]) -> RemoteItem:
        body = {"etag": record.etag, "resourceName": record.source_record_id, **self._body(detail["person"], detail["fields"])}
        try:
            person = self.client.update(record.source_record_id, body, detail["fields"]) if detail["fields"] else self.client.get(record.source_record_id)
        except EtagMismatch as exc:
            raise RemoteChanged(str(exc)) from exc
        except NotFound as exc:
            raise Gone(str(exc)) from exc
        if person is None:
            raise Gone(record.source_record_id)
        return self._after_write(person, [*record.metadata.get("seen_etags", []), record.etag])

    def _after_write(self, person: dict, seen: list) -> RemoteItem:
        metadata: dict[str, Any] = {}
        photo, self._photo_to_push = self._photo_to_push, None
        if photo is not None:
            seen = [*seen, person.get("etag")]
            person = self.client.update_photo(person["resourceName"], base64.b64encode(photo).decode()) or self.client.get(person["resourceName"]) or person
            metadata["photo_sha"] = _sha(photo)
            url = next((p.get("url") for p in person.get("photos") or [] if p.get("url")), None)
            metadata["google_photo_sha"] = _sha(self.client.photo_bytes(url) or b"") if url else None
        metadata["seen_etags"] = [e for e in seen if e][-SEEN_ETAGS:]
        item = _item(person)
        item.metadata = metadata
        return item

    def delete(self, record: SourceRecord) -> None:
        self.client.delete(record.source_record_id)

    def raw(self, item: RemoteItem) -> str:
        return json.dumps(item.payload, sort_keys=True, ensure_ascii=False)

    # ------------------------------------------------------------------ mapping

    def parse(self, item: RemoteItem, *, cursor: str | None = None) -> ParsedRecord:
        return parse_person(item.payload, self.group_names)

    def parse_record(self, record: SourceRecord) -> Contact:
        return parse_person({**json.loads(record.raw_payload), "resourceName": record.source_record_id}, self.group_names).fragment

    def project(self, contact: Contact) -> Contact:
        desired = serialize(contact)
        tags = desired.pop("_tags")
        groups = {**self.group_names, **{f"contactGroups/_tag{i}": tag for i, tag in enumerate(tags)}}
        desired["memberships"] = [{"contactGroupMembership": {"contactGroupResourceName": f"contactGroups/_tag{i}"}} for i in range(len(tags))]
        return parse_person({**desired, "resourceName": "people/weaver"}, groups).fragment

    def prepare_owned(self, parsed: ParsedRecord, item: RemoteItem) -> None:
        photo = item.extras.get("photo")
        if photo:
            parsed.record.metadata["google_photo_sha"] = _sha(photo)
            built = self.service.photo(photo, Provenance(source=SOURCE, source_record_id=item.record_id, source_field="photos[0]", imported_at=parsed.record.imported_at))
            if built:
                parsed.fragment.photos = [built]

    def merge_extras(self, contact: Contact, record: SourceRecord, item: RemoteItem, metadata: dict[str, Any], now: datetime) -> bool:
        photo = item.extras.get("photo")
        if not photo or _sha(photo) == record.metadata.get("google_photo_sha"):
            return False
        built = self.service.photo(photo, Provenance(source=SOURCE, source_record_id=item.record_id, source_field="photos[0]", imported_at=now))
        if not built:
            return False
        contact.photos = [built, *contact.photos[1:]]
        metadata["google_photo_sha"] = _sha(photo)
        metadata["photo_sha"] = _sha(self.service.photo_bytes(built))  # so the export doesn't push it straight back
        return True

    def plan_create(self, contact: Contact) -> dict[str, Any]:
        photo = self.service.desired_photo(contact)
        return {"person": serialize(contact), "photo_sha": _sha(photo) if photo else None}

    def plan_update(self, contact: Contact, record: SourceRecord) -> dict[str, Any] | None:
        desired = serialize(contact)
        base = json.loads(record.raw_payload)
        fields = [f for f in WRITTEN_FIELDS if f != "memberships" and comparable(desired, f) != comparable(base, f)]
        base_tags = {t.casefold() for t in parse_person({**base, "resourceName": record.source_record_id}, self.group_names).fragment.tags}
        if base_tags != {t.casefold() for t in desired["_tags"]}:
            fields.append("memberships")
        photo = self.service.desired_photo(contact)
        photo_sha = _sha(photo) if photo else None
        push_photo = photo_sha is not None and photo_sha != record.metadata.get("photo_sha")
        if not fields and not push_photo:
            return None
        return {"person": desired, "fields": fields, "etag": record.etag, "photo_sha": photo_sha if push_photo else None}


class GooglePeopleService:
    def __init__(self, store: ContactStore, auth: GoogleAuthService, media: MediaService, settings: Settings, engine: SyncEngine) -> None:
        self.store = store
        self.auth = auth
        self.media = media
        self.settings = settings
        self.engine = engine
        self.transport = None  # tests: an httpx transport for live-mode clients
        self.fakes: dict[str, FakeGooglePeople] = {}  # account_id -> account, when google_transport == "fake"
        self.sleep = None
        self.mutate_gap = 2.0

    def account(self, account_id: str) -> AccountConfig:
        account = self.store.get_account(account_id)
        if account is None or account.provider != "google":
            raise GoogleSyncError(f"No Google account {account_id!r}; connect one from Integrations")
        return account

    def client(self, account: AccountConfig) -> PeopleClient:
        kwargs: dict[str, Any] = {"mutate_gap": self.mutate_gap}
        if self.sleep is not None:
            kwargs["sleep"] = self.sleep
        if self.settings.google_transport == "fake":
            fake = self.fakes.setdefault(account.account_id, FakeGooglePeople())
            return PeopleClient(lambda _force: "fake-token", transport=fake.transport, **kwargs)
        return PeopleClient(lambda force: self.auth.access_token(account, force=force), transport=self.transport, **kwargs)

    def run_job(self, job: SyncJob, cfg: GooglePeopleJobConfig) -> list[SyncRun]:
        account = self.account(cfg.account_id)
        runs: list[SyncRun] = []
        with self.client(account) as client:
            connector = GooglePeopleConnector(self, account, client, job.state)
            if job.direction in ("import", "two_way"):
                runs.append(self.engine.run_import(job, connector, limits_for(cfg)))
            if job.direction in ("export", "two_way"):
                extra = {"scope": {"tag": cfg.tag, "address_book": cfg.address_book, "all_contacts": cfg.all_contacts}}
                runs.append(self.engine.run_export(job, connector, self._scope(cfg), apply=cfg.apply, limits=limits_for(cfg), run_config=extra))
                job.state = {**job.state, **connector.state(job.state.get("sync_token"))}
        return runs

    def preview(self, job: SyncJob, cfg: GooglePeopleJobConfig) -> list[SyncRunItem]:
        connector = GooglePeopleConnector(self, self.account(cfg.account_id), None, job.state)
        run = SyncRun(source_system=SOURCE, direction="export", started_at=self.engine.clock(), status="running", config={"preview": True})
        items, _ = self.engine.plan(run, job, connector, self._scope(cfg), limits_for(cfg), preview=True)
        for item in items:  # the preview names the person fields an update would send
            if item.action == "update":
                item.detail = {**item.detail, "fields": item.detail.get("fields") or []}
        return items

    def _scope(self, cfg: GooglePeopleJobConfig):
        try:
            return resolve_scope(self.store, cfg)
        except ValueError as exc:
            raise GoogleSyncError(str(exc)) from exc

    def desired_photo(self, contact: Contact) -> bytes | None:
        """The photo to send: Google takes up to a few MB, so the original (re-encoded if huge)."""
        photo = next((p for p in contact.photos if p.value), None)
        if photo is None:
            return None
        return self.photo_bytes(photo)

    @staticmethod
    def photo_bytes(photo: Photo) -> bytes:
        return base64.b64decode(photo.value)

    def photo(self, data: bytes, provenance: Provenance) -> Photo | None:
        try:
            with Image.open(io.BytesIO(data)) as image:
                mime = Image.MIME.get(image.format or "", "image/jpeg")
        except Exception:
            return None
        photo = Photo(value=base64.b64encode(data).decode(), size_bytes=len(data), mime_type=mime, provenance=provenance)
        return self.media.make_exchange_safe(photo, provenance=provenance)


def _item(person: dict, *, removed: bool = False) -> RemoteItem:
    return RemoteItem(record_id=person["resourceName"], payload=person, etag=person.get("etag"), removed=removed)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


__all__ = ["GooglePeopleConnector", "GooglePeopleService", "GoogleSyncError", "UTC"]
