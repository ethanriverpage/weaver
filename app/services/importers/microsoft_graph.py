"""Microsoft Graph contact importer (`GET /me/contacts`, the `contact` resource).

Each contact is keyed by its Graph `id`. Every top-level property is kept as a raw field; what
has a canonical home is mapped with provenance. Properties with no canonical field
(`officeLocation`, `profession`, `fileAs`, `yomiCompanyName`, `initials`) stay raw only and are
listed in the source record metadata.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from app.schemas.contact import Address, Event, LabeledValue, Note, RawField, Relationship, ServiceHandle, SourceRecord
from app.schemas.imports import ImportItem, ImportReport
from app.services.exporters.microsoft_graph import WEAVER_ID_PROPERTY, strip_weaver_block
from app.services.ingest import FragmentBuilder, IngestService, ParsedRecord

SOURCE = "microsoft_365"
# Outlook stores a birthday without a year in one of these years.
_NO_YEAR = {"1604", "1601", "4501"}
_ADDRESSES = (("homeAddress", "home"), ("businessAddress", "work"), ("otherAddress", "other"))
_PHONES = (("mobilePhone", "mobile"), ("businessPhones", "work"), ("homePhones", "home"))
_RAW_ONLY = ("officeLocation", "profession", "fileAs", "yomiCompanyName", "initials")


class MicrosoftGraphImporter:
    def __init__(self, ingest: IngestService) -> None:
        self.ingest = ingest

    def import_contacts(self, payloads: list[dict], cursor: str | None = None, *, label: str | None = None) -> ImportReport:
        report = ImportReport(label=label)
        for index, payload in enumerate(payloads):
            try:
                parsed = self.parse_contact(payload, cursor=cursor)
            except Exception as exc:
                report.add(ImportItem(index=index, action="failed", source=SOURCE, source_record_id=payload.get("id"), display_name=payload.get("displayName"), error=f"{type(exc).__name__}: {exc}"))
                continue
            report.add(self.ingest.ingest(parsed, index=index))
        return report.finish()

    def parse_contact(self, payload: dict, *, cursor: str | None = None) -> ParsedRecord:
        record_id = payload.get("id")
        if not record_id:
            raise ValueError("Graph contact has no id")
        raw_payload = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        now = datetime.now(UTC)
        b = FragmentBuilder(SOURCE, record_id, now)
        contact = b.contact

        for key, value in payload.items():
            if value is not None and value != [] and value != {}:
                contact.raw_fields.append(RawField(name=key.upper(), value=value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), line=f"{key}={json.dumps(value, ensure_ascii=False)}", source=SOURCE, source_record_id=record_id))

        for path, key in (
            ("name.prefix", "title"),
            ("name.first", "givenName"),
            ("name.middle", "middleName"),
            ("name.last", "surname"),
            ("name.suffix", "generation"),
            ("name.phonetic_first", "yomiGivenName"),
            ("name.phonetic_last", "yomiSurname"),
            ("nickname", "nickName"),
            ("organization.company", "companyName"),
            ("organization.department", "department"),
            ("organization.title", "jobTitle"),
        ):
            b.set(path, _text(payload.get(key)), key)
        given, surname = contact.name.first, contact.name.last
        fallback = " ".join(p for p in (given, surname) if p) or contact.organization.company or record_id
        b.set("display_name", _text(payload.get("displayName")) or fallback, "displayName")

        for idx, email in enumerate(payload.get("emailAddresses") or []):
            # Graph's `name` is the display name shown for the address, not a label.
            if email.get("address"):
                contact.emails.append(LabeledValue(value=email["address"], type="email", is_primary=idx == 0, provenance=b.prov(f"emailAddresses[{idx}]")))
        first_phone = True
        for key, label in _PHONES:
            values = payload.get(key)
            for idx, value in enumerate([values] if isinstance(values, str) else values or []):
                if _text(value):
                    field = key if isinstance(values, str) else f"{key}[{idx}]"
                    contact.phones.append(LabeledValue(value=value.strip(), label=label, type="tel", is_primary=first_phone, provenance=b.prov(field)))
                    first_phone = False
        if _text(payload.get("businessHomePage")):
            contact.urls.append(LabeledValue(value=payload["businessHomePage"].strip(), label="work", type="url", provenance=b.prov("businessHomePage")))
        for key, label in _ADDRESSES:
            address = payload.get(key) or {}
            fields = {"street": _street(address.get("street")), "city": _text(address.get("city")), "region": _text(address.get("state")), "postal_code": _text(address.get("postalCode")), "country": _text(address.get("countryOrRegion"))}
            if any(fields.values()):
                contact.addresses.append(Address(**fields, label=label, provenance=b.prov(key)))
        for idx, value in enumerate(payload.get("imAddresses") or []):
            if _text(value):
                service = value.split(":", 1)[0].lower() if ":" in value else None
                contact.im_handles.append(ServiceHandle(value=value.strip(), service=service, is_primary=idx == 0, provenance=b.prov(f"imAddresses[{idx}]")))
        if _text(payload.get("spouseName")):
            contact.relationships.append(Relationship(value=payload["spouseName"].strip(), label="spouse", provenance=b.prov("spouseName")))
        for idx, child in enumerate(payload.get("children") or []):
            if _text(child):
                contact.relationships.append(Relationship(value=child.strip(), label="child", provenance=b.prov(f"children[{idx}]")))
        for key, label in (("manager", "manager"), ("assistantName", "assistant")):
            if _text(payload.get(key)):
                contact.relationships.append(Relationship(value=payload[key].strip(), label=label, provenance=b.prov(key)))
        birthday = _text(payload.get("birthday"))
        if birthday:
            date = birthday[:10]
            omit = date[:4] in _NO_YEAR
            contact.events.append(Event(kind="birthday", value=f"--{date[5:7]}-{date[8:10]}" if omit else date, omit_year=omit, provenance=b.prov("birthday")))
        notes = strip_weaver_block(_text(payload.get("personalNotes")))  # the block Weaver's exporter appends
        if notes:
            contact.notes.append(Note(value=notes, provenance=b.prov("personalNotes")))
        contact.tags = [c for c in dict.fromkeys(payload.get("categories") or []) if _text(c)]

        weaver_id = next((p.get("value") for p in payload.get("singleValueExtendedProperties") or [] if p.get("id", "").lower() == WEAVER_ID_PROPERTY.lower()), None)
        metadata = {"weaver_contact_id": weaver_id, "parentFolderId": payload.get("parentFolderId"), "createdDateTime": payload.get("createdDateTime"), "lastModifiedDateTime": payload.get("lastModifiedDateTime"), "raw_only": [k for k in _RAW_ONLY if payload.get(k)]}
        record = SourceRecord(source=SOURCE, source_record_id=record_id, raw_payload=raw_payload, imported_at=now, etag=payload.get("@odata.etag"), change_key=payload.get("changeKey"), sync_cursor=cursor, metadata={k: v for k, v in metadata.items() if v})
        return ParsedRecord(source=SOURCE, source_record_id=record_id, raw_payload=raw_payload, fragment=contact, record=record)


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _street(value: object) -> str | None:
    text = _text(value)
    return text.replace("\r\n", "\n") if text else None
