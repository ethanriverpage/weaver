"""One-time backfill of the profile fields from the source records Weaver already holds.

Before profile fields existed, Google `userDefined` fields and `genders`, past organizations, and vCard GENDER lines
were kept raw but not mapped. Each record's stored payload, read with today's mappers, may now say
more than its contact holds. Without this, the first export would treat what the contact lacks as
removed in Weaver and push the removal, wiping a Google contact's custom fields, for example.

So once, at startup (before the scheduler), every active contact takes each record's profile
values it doesn't have yet: a scalar only when the contact has none, a list item only when the
contact doesn't have that value. Values edited away by hand (suppressions) are respected. The
backfill records that it ran in `sync_state`, so it never runs twice.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import insert, select, update

from app.core.storage import ContactStore
from app.db.tables import sync_state_table
from app.schemas.contact import Contact, SourceRecord
from app.services.google_people_mapping import SOURCE as GOOGLE_SOURCE
from app.services.google_people_mapping import parse_person
from app.services.importers.apple_vcard import AppleVCardImporter
from app.services.importers.google_csv import SOURCE as CSV_SOURCE
from app.services.importers.google_csv import GoogleCSVImporter
from app.services.ingest import SCALAR_DEFAULTS, get_path, list_key, set_path
from app.services.values import owners, value_key
from app.services.vcard.parser import parse_cards

logger = logging.getLogger("weaver.profile_backfill")

STATE = "profile_fields_backfill"
VERSION = 1
SCALARS = ("gender", "deceased", "how_we_met", "food_preferences")
LISTS = ("custom_fields", "past_organizations")
VCARD_SOURCES = ("apple_icloud", "vcard", "carddav")


def _owned_by(item: Any, record: SourceRecord) -> Any:
    """Provenance from this record as Weaver knows it (a parsed card's id may differ)."""
    for provenance in owners(item):
        provenance.source_record_id = record.source_record_id
    return item


class ProfileBackfill:
    def __init__(self, store: ContactStore, apple: AppleVCardImporter, csv: GoogleCSVImporter) -> None:
        self.store = store
        self.apple = apple
        self.csv = csv

    def done(self) -> bool:
        with self.store._connect() as connection:
            value = connection.execute(select(sync_state_table.c.value).where(sync_state_table.c.name == STATE)).scalar_one_or_none()
        return (value or 0) >= VERSION

    def _mark_done(self) -> None:
        t = sync_state_table
        with self.store._connect() as connection:
            if connection.execute(update(t).where(t.c.name == STATE).values(value=VERSION)).rowcount == 0:
                connection.execute(insert(t).values(name=STATE, value=VERSION))

    def run(self) -> int:
        """Backfill every active contact once. Returns how many contacts changed."""
        if self.done():
            return 0
        changed = failed = 0
        for contact in self.store.list():
            try:
                if self.apply(contact):
                    self.store.upsert(contact)
                    changed += 1
            except Exception:  # one unreadable record must not stop the rest
                failed += 1
                logger.exception("profile_backfill_failed contact_id=%s", contact.contact_id)
        if failed:
            logger.warning("profile_backfill_incomplete changed=%d failed=%d (it runs again at the next start)", changed, failed)
            return changed
        self._mark_done()
        logger.info("profile_backfill_done changed=%d", changed)
        return changed

    def parse(self, record: SourceRecord) -> Contact | None:
        """The record's payload through today's mapper (photos skipped: they aren't profile fields)."""
        if record.source in VCARD_SOURCES or record.source.startswith("carddav_client:"):
            cards = parse_cards(record.raw_payload)
            if not cards:
                return None
            card = cards[0]
            card.properties = [p for p in card.properties if p.name != "PHOTO"]
            return self.apple.parse_card(card, source=record.source).fragment
        if record.source == GOOGLE_SOURCE:
            person = json.loads(record.raw_payload)
            return parse_person({**person, "resourceName": record.source_record_id, "photos": []}, {}).fragment
        if record.source == CSV_SOURCE:
            return self.csv.parse_row(json.loads(record.raw_payload), index=0, label=None).fragment
        return None

    def apply(self, contact: Contact) -> bool:
        region = self.store.default_region
        changed = False
        for record in contact.source_records:
            if not record.raw_payload or record.raw_payload == "{}":
                continue
            fragment = self.parse(record)
            if fragment is None:
                continue
            held = {(s.field, s.value) for s in contact.suppressed if (s.source, s.source_record_id) == (record.source, record.source_record_id)}

            for path in SCALARS:
                provenance = fragment.field_provenance.get(path)
                if provenance is None or any(field == path for field, _ in held):
                    continue
                if get_path(contact, path) not in (None, "", SCALAR_DEFAULTS.get(path)):
                    continue
                set_path(contact, path, get_path(fragment, path))
                provenance.source_record_id = record.source_record_id
                contact.field_provenance[path] = provenance
                changed = True
            for name in LISTS:
                items = list(getattr(contact, name))
                for item in getattr(fragment, name):
                    if (name, list_key(name, item, region)) in held:
                        continue
                    key = value_key(name, item, region)
                    if any(value_key(name, existing, region) == key for existing in items):
                        continue
                    items.append(_owned_by(item, record))
                    changed = True
                setattr(contact, name, items)
        return changed
