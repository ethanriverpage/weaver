"""Edits from devices over Weaver's own CardDAV server.

A device with write access (`carddav_write` on its app password) is a source of its own,
`carddav_client:<credential id>`, so every value it sets carries that provenance and can be traced
to the phone or laptop that set it.

- **Update.** The device sent `If-Match` with the ETag of the card it was served (the CardDAV layer
  checks it), so that card is the base of a three-way merge through the sync engine, with Weaver's
  current contact as the other side. What the device changed is taken; list items are added and
  removed one by one; nothing else is touched. The write bumps the contact's change counter, so
  every two-way connector pushes it on its next run.
- **Create.** The card goes through the import pipeline like any import: a new contact whose id is the
  file name the device chose (so the card stays at the href it was PUT to), or a merge review if it
  shares an email or phone with someone.
- **Delete.** The contact is deleted in Weaver, so it leaves every device, and the connections that
  are on delete their copies. It stays restorable (Recently deleted).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from app.core.storage import ContactStore
from app.schemas.contact import Contact, SourceRecord
from app.services.auth import Principal
from app.services.importers.apple_vcard import AppleVCardImporter
from app.services.ingest import IngestService, ParsedRecord
from app.services.sync.engine import RemoteItem, SyncEngine
from app.services.vcard.parser import Card, parse_cards

logger = logging.getLogger("weaver.carddav.writes")


class _DeviceSide:
    """Just enough of a sync-engine connector for a device's three-way merge."""

    system = "a device"
    vcard = True

    def __init__(self, writer: DeviceWriter, source: str, label: str, served: str) -> None:
        self.writer, self.source, self.label, self.served = writer, source, label, served
        self.where = label

    def namespace(self) -> dict[str, Any]:
        return {"device": self.label}

    def parse_record(self, record: SourceRecord) -> Contact:
        return self.writer.parse(parse_cards(self.served)[0], self.source, self.label).fragment

    def project(self, contact: Contact) -> Contact:
        return self.parse_record(None)  # the card the device was served is Weaver's side, as the device saw it

    def merge_extras(self, contact: Contact, record: SourceRecord, item: RemoteItem, metadata: dict[str, Any], now: datetime) -> bool:
        new = item.extras["parsed"].fragment
        key = lambda c: next((p.value for p in c.photos if p.value), None)  # noqa: E731
        base, incoming = key(self.parse_record(record)), key(new)
        if incoming == base:
            return False
        contact.photos = [*new.photos[:1], *contact.photos[1:]] if incoming else contact.photos[1:]
        return True


class DeviceWriter:
    def __init__(self, store: ContactStore, importer: AppleVCardImporter, ingest: IngestService, engine: SyncEngine) -> None:
        self.store = store
        self.importer = importer
        self.ingest = ingest
        self.engine = engine

    def parse(self, card: Card, source: str, label: str) -> ParsedRecord:
        return self.importer.parse_card(card, label=label, source=source)

    def _label(self, principal: Principal) -> str:
        credential = self.store.get_credential(principal.credential_id) if principal.credential_id else None
        return credential.label if credential else "a device"

    def update(self, contact: Contact, card: Card, served: str, source: str, principal: Principal) -> Contact:
        label = self._label(principal)
        parsed = self.parse(card, source, label)
        side = _DeviceSide(self, source, label, served)
        record = next((r for r in contact.source_records if r.source == source), None) or SourceRecord(source=source, source_record_id=parsed.source_record_id, raw_payload=served, imported_at=datetime.now(UTC))
        if record.source_record_id != parsed.source_record_id:  # keep one record per device and contact
            parsed.record.source_record_id = parsed.source_record_id = record.source_record_id
        changed, _ = self.engine.merge_mirror(side, contact, record, parsed, RemoteItem(record_id=record.source_record_id, payload=parsed.raw_payload, extras={"parsed": parsed}))
        logger.info("carddav_device_update contact_id=%s device=%s changed=%s", contact.contact_id, principal.credential_id, changed)
        return self.store.get(contact.contact_id) or contact

    def create(self, name: str, card: Card, source: str, principal: Principal, *, tag: str | None = None) -> str:
        label = self._label(principal)
        parsed = self.parse(card, source, label)
        parsed.fragment.contact_id = name
        if tag and tag.casefold() not in {t.casefold() for t in parsed.fragment.tags}:
            parsed.fragment.tags.append(tag)  # created in a tag-filtered book: keep it in that book
        parsed.record.metadata["device"] = label
        item = self.ingest.ingest(parsed)
        logger.info("carddav_device_create contact_id=%s device=%s action=%s", item.contact_id, principal.credential_id, item.action)
        return item.contact_id or name

    def delete(self, contact: Contact, source: str, principal: Principal) -> None:
        """Deleted on a device: deleted in Weaver, and by the next syncs everywhere. Restorable."""
        contact.retention_state = "deleted"
        contact.updated_at = datetime.now(UTC)
        self.store.upsert(contact)
        logger.info("carddav_device_delete contact_id=%s device=%s", contact.contact_id, principal.credential_id)
